"""訪問の目的と要請の保存・旧画面との互換性を合成の訪問で確認する。"""
import json

import pytest

import homecare_catalog
import homecare_history
import homecare_modules
import homecare_monthly
import homecare_records as records
import homecare_route_candidates
import homecare_store
import homecare_visits as visits
import pharmacy_api
import pharmacy_module
import pharmacy_prescriptions
from rx_testkit import historical


@pytest.fixture
def world(tmp_path):
    registry = homecare_catalog.registry(["pharmacy"])
    db = homecare_store.connect(tmp_path / "homecare.db", registry.modules)
    actor = records.create(db, "staff", {"name": "合成 職員", "qualifications": ["pharmacy.pharmacist"]},
                           actor=None, registry=registry)["staff_id"]
    patient = records.create(db, "patient", {"name": "合成 花子", "phone": "000-0000-0000"},
                             actor=actor, registry=registry)["patient_id"]
    yield db, registry, actor, dict(patient_id=patient, staff_id=actor, visit_date="2026-12-20", kind="core.other")
    db.close()


def test_month_and_route_decode_purposes(world):
    db, registry, actor, values = world
    codes = ["core.purpose.other"]
    visits.create(db, registry, dict(values, staff_id=None, purposes=codes), actor=actor)
    patient, = homecare_monthly.review(db, registry, "2026-12")["patients"]
    candidate, = homecare_route_candidates.unassigned(db, None, values["visit_date"], registry)
    assert patient["visits"][0]["purposes"] == candidate["purposes"] == codes


def test_purpose_round_trip_and_legacy_edit(world):
    db, registry, actor, values = world
    codes = ["pharmacy.purpose.leftover", "core.purpose.other", "pharmacy.purpose.set"]
    original = visits.create(db, registry, dict(values, purposes=codes, kind="pharmacy.emergency_visit",
                             request_note="合成の要請", request_on="2026-12-19", purpose_note="あ" * 100,
                             status="done", outcome="合成の結果"), actor=actor)
    vid = original["visit_id"]
    disabled = homecare_modules.Registry([], bundled=registry.modules)
    edited = visits.update(db, disabled, vid, {"note": "合成メモ"}, expected_version=1, actor=actor)
    assert edited["purposes"] == codes and edited["request_note"] == "合成の要請"
    assert visits.purpose_labels(disabled, codes) == ["残薬の確認と調整", "その他", "薬のセット・配置"]
    with pytest.raises(records.InvalidFields):
        visits.create(db, disabled, dict(values, purposes=codes), actor=actor)
    with pytest.raises(homecare_store.Conflict):
        visits.update(db, registry, vid, {}, expected_version=1, actor=actor)
    cleared = visits.update(db, registry, vid, {"kind": "core.other", "status": "planned"},
                            expected_version=2, actor=actor)
    assert cleared["request_on"] is None and cleared["request_note"] == cleared["outcome"] == ""
    before = json.loads(db.execute("SELECT before_json FROM audit_events WHERE kind='visit.update' "
                                   "ORDER BY event_id DESC LIMIT 1").fetchone()[0])
    assert before["purposes"] == codes and before["outcome"] == "合成の結果"
    assert visits.for_patient(db, values["patient_id"])[0]["note"] == "合成メモ"


@pytest.mark.parametrize("bad", [
    {"purposes": "[]"}, {"purposes": ["core.purpose.other"] * 2}, {"purposes": ["unknown"]},
    {"purposes": ["pharmacy.purpose." + code for code in ("set", "routine", "leftover", "discharge")]},
    {"purpose_note": "あ" * 101}, {"outcome": "予定"}, {"request_note": "定期"},
    {"kind": "pharmacy.emergency_visit", "request_on": "2026-12-21"},
    {"cause": "core.cause.phone", "cause_ref": "visit:99"},
])
def test_refuse_invalid_details(world, bad):
    db, registry, actor, values = world
    with pytest.raises(records.InvalidFields):
        visits.create(db, registry, values | bad, actor=actor)
    assert visits.create(db, registry, values, actor=actor)["purposes"] == []


def test_mcs_cause_is_checked_in_the_patient_room_on_create_and_edit(world):
    from contextlib import contextmanager

    import homecare_api
    import homecare_links

    db, registry, actor, values = world
    homecare_links.link(db, values["patient_id"], 11, actor=actor)
    other = records.create(db, "patient", {"name": "合成 別人", "phone": "000"}, actor=actor,
                           registry=registry)["patient_id"]
    homecare_links.link(db, other, 12, actor=actor)
    observed = []

    @contextmanager
    def reader(projects):
        assert list(projects) == [11]

        def render(channel, *, part, source, message):
            observed.append((part, source, message))
            return (source, message) == (11, 27)
        yield [{"project_id": 11, "patient_name": "合成 花子", "project_type": "patient"}], render

    def save(ref, allowed, **target):
        fields = dict(cause="core.cause.mcs_post", cause_ref=ref)
        return homecare_api.write(db, "visit.update" if target else "visit.create",
                                  dict(actor=actor, values=fields if target else values | fields, **target),
                                  registry=registry, allowed=allowed, sheet_reader=reader)["record"]

    for ref, allowed in (("mcs:12:27", {11}), ("mcs:12:27", None), ("mcs:11:28", {11}), ("mcs:11:0", None)):
        with pytest.raises(records.InvalidFields):
            save(ref, allowed)
    row = save("mcs:11:27", {11})
    assert observed == [("visit-cause", 11, 28), ("visit-cause", 11, 27)]
    with pytest.raises(records.InvalidFields):
        save("mcs:12:27", None, id=row["visit_id"], expected_version=row["version"])
    changed = visits.update(db, registry, row["visit_id"], {"note": "合成の追記"},
                            expected_version=row["version"], actor=actor)
    assert changed["cause_ref"] == "mcs:11:27"


def _instruction_module():
    def validate(db, patient_id, target_id, version, *, self_id=None):
        row = db.execute("SELECT version,cancelled_at FROM synthetic_instructions WHERE patient_id=? AND instruction_id=?",
                         (patient_id, target_id)).fetchone()
        return row is not None and row["version"] == version and row["cancelled_at"] is None

    return homecare_modules.Module(
        "clinic", "合成診療",
        visit_cause_targets=(homecare_modules.VisitCauseTarget(
            "診療指示", "instruction", ("core.cause.physician_order",), validate),))


def test_versioned_cause_targets_distinguish_owner_kind_version_patient_and_cancellation(world):
    db, registry, actor, values = world
    patient_id = values["patient_id"]
    rx = historical(db, {"patient_id": patient_id, "issued_on": "2026-12-01",
                         "lines": [{"drug_name": "合成薬", "days": 14}]}, actor=actor)
    db.execute("CREATE TABLE synthetic_instructions("
               "instruction_id INTEGER PRIMARY KEY,patient_id INTEGER NOT NULL,version INTEGER NOT NULL,"
               "cancelled_at REAL)")
    db.execute("INSERT INTO synthetic_instructions VALUES(?,?,1,NULL)", (rx["prescription_id"], patient_id))
    clinic = _instruction_module()
    registries = [homecare_modules.Registry(list(order))
                  for order in ((clinic, pharmacy_module.MODULE), (pharmacy_module.MODULE, clinic))]
    rx_ref = visits.cause_target_reference("pharmacy", "prescription", rx["prescription_id"], rx["version"])
    instruction_ref = visits.cause_target_reference("clinic", "instruction", rx["prescription_id"], 1)
    assert rx_ref != instruction_ref

    # 同じ番号でも所有元と種別が違えば別の根拠で、モジュールの登録順にも依存しない。
    for multi in registries:
        assert visits.create(db, multi, dict(values, cause="core.cause.rx_change", cause_ref=rx_ref),
                             actor=actor)["cause_ref"] == rx_ref
        assert visits.create(db, multi, dict(values, cause="core.cause.physician_order", cause_ref=instruction_ref),
                             actor=actor)["cause_ref"] == instruction_ref
    multi = registries[0]
    for cause, ref in (("core.cause.rx_change", instruction_ref), ("core.cause.physician_order", rx_ref),
                       ("core.cause.phone", rx_ref)):
        with pytest.raises(records.InvalidFields):
            visits.create(db, multi, dict(values, cause=cause, cause_ref=ref), actor=actor)

    other = records.create(db, "patient", {"name": "合成 別人", "phone": "000"}, actor=actor,
                           registry=registry)["patient_id"]
    other_rx = historical(db, {"patient_id": other, "issued_on": "2026-12-01",
                               "lines": [{"drug_name": "合成薬", "days": 14}]}, actor=actor)
    wrong_patient = visits.cause_target_reference("pharmacy", "prescription",
                                                  other_rx["prescription_id"], other_rx["version"])
    with pytest.raises(records.InvalidFields):
        visits.create(db, multi, dict(values, cause="core.cause.rx_change", cause_ref=wrong_patient), actor=actor)

    choices = pharmacy_api.read(db, "prescriptions", {"patient": patient_id, "part": "cause-targets"},
                                registry=multi)
    choice, = choices["items"]
    assert choice == {"prescription_id": rx["prescription_id"], "version": rx["version"],
                      "issued_on": "2026-12-01", "institution": "", "drug_name": "合成薬"}
    assert choices["more"] is False

    voided = pharmacy_prescriptions.void(db, rx["prescription_id"], "reissued", "", superseded_by=None,
                                         expected_version=rx["version"], actor=actor)
    voided_ref = visits.cause_target_reference("pharmacy", "prescription", rx["prescription_id"], voided["version"])
    with pytest.raises(records.InvalidFields):
        visits.create(db, multi, dict(values, cause="core.cause.rx_change", cause_ref=voided_ref), actor=actor)
    assert pharmacy_api.read(db, "prescriptions", {"patient": patient_id, "part": "cause-targets"},
                             registry=multi)["items"] == []
    legacy_voided = visits.create(db, multi, dict(values, cause="core.cause.rx_change",
                                                  cause_ref=f"prescription:{rx['prescription_id']}"), actor=actor)
    assert legacy_voided["cause_ref"] == f"prescription:{rx['prescription_id']}"
    restored = pharmacy_prescriptions.restore(db, rx["prescription_id"], "合成の取消しの誤り",
                                              expected_version=voided["version"], actor=actor)
    restored_ref = visits.cause_target_reference("pharmacy", "prescription", rx["prescription_id"], restored["version"])
    kept = visits.create(db, multi, dict(values, cause="core.cause.rx_change", cause_ref=restored_ref), actor=actor)

    import homecare_api
    receipt_body = {"actor": actor, "values": dict(values, cause="core.cause.rx_change", cause_ref=restored_ref),
                    "request_key": "synthetic-cause-receipt"}
    before = db.execute("SELECT count(*) FROM visits WHERE cause_ref=?", (restored_ref,)).fetchone()[0]
    answered = homecare_api.write(db, "visit.create", receipt_body, registry=multi, allowed=None)["record"]
    repeated = homecare_api.write(db, "visit.create", receipt_body, registry=multi, allowed=None)["record"]
    assert repeated["visit_id"] == answered["visit_id"]
    assert db.execute("SELECT count(*) FROM visits WHERE cause_ref=?", (restored_ref,)).fetchone()[0] == before + 1

    db.execute("UPDATE pharmacy_prescriptions SET version=version+1 WHERE prescription_id=?", (rx["prescription_id"],))
    with pytest.raises(records.InvalidFields):
        visits.create(db, multi, dict(values, cause="core.cause.rx_change", cause_ref=restored_ref), actor=actor)
    assert visits.visit(db, kept["visit_id"])["cause_ref"] == restored_ref
    fields = homecare_history.of_visit(db, kept["visit_id"], registry=multi)["items"][0]["fields"]
    shown = {row["field"]: row.get("after") for row in fields}
    assert shown["きっかけ"] == "処方の変更"
    assert shown["関連する記録"] == f"処方 {rx['prescription_id']}（版 {restored['version']}）"
    kept = visits.update(db, multi, kept["visit_id"], {"note": "当時の根拠を保つ合成の追記"},
                         expected_version=kept["version"], actor=actor)
    assert kept["cause_ref"] == restored_ref

    db.execute("UPDATE synthetic_instructions SET version=2 WHERE instruction_id=?", (rx["prescription_id"],))
    with pytest.raises(records.InvalidFields):
        visits.create(db, multi, dict(values, cause="core.cause.physician_order", cause_ref=instruction_ref), actor=actor)
    db.execute("UPDATE synthetic_instructions SET version=1,cancelled_at=1 WHERE instruction_id=?",
               (rx["prescription_id"],))
    with pytest.raises(records.InvalidFields):
        visits.create(db, multi, dict(values, cause="core.cause.physician_order", cause_ref=instruction_ref), actor=actor)

    disabled = homecare_modules.Registry([], bundled=[pharmacy_module.MODULE, clinic])
    with pytest.raises(records.InvalidFields):
        visits.create(db, disabled, dict(values, cause="core.cause.rx_change", cause_ref=restored_ref), actor=actor)
    kept = visits.update(db, disabled, kept["visit_id"], {"note": "職種停止後の合成の追記"},
                         expected_version=kept["version"], actor=actor)
    assert kept["cause_ref"] == restored_ref

    def broken_validate(db, patient_id, target_id, version, *, self_id=None):
        raise RuntimeError("合成の照合失敗")

    broken = homecare_modules.Module(
        "broken", "合成故障", visit_cause_targets=(homecare_modules.VisitCauseTarget(
            "故障記録", "broken", ("core.cause.phone",), broken_validate),))
    broken_registry = homecare_modules.Registry([broken, pharmacy_module.MODULE])
    broken_ref = visits.cause_target_reference("broken", "broken", 1, 1)
    with pytest.raises(records.InvalidFields):
        visits.create(db, broken_registry, dict(values, cause="core.cause.phone", cause_ref=broken_ref), actor=actor)


def test_versioned_visit_targets_follow_assignment_and_cancellation_and_legacy_refs_still_read(world):
    db, registry, actor, values = world
    other_staff = records.create(db, "staff", {"name": "合成 次郎", "qualifications": []}, actor=actor,
                                 registry=registry)["staff_id"]
    target = visits.create(db, registry, values, actor=actor)
    first_ref = visits.cause_target_reference("core", "visit", target["visit_id"], target["version"])
    linked = visits.create(db, registry, dict(values, cause="core.cause.phone", cause_ref=first_ref), actor=actor)
    assert linked["cause_ref"] == first_ref

    moved = visits.update(db, registry, target["visit_id"], {"staff_id": other_staff},
                          expected_version=target["version"], actor=actor)
    with pytest.raises(records.InvalidFields):
        visits.create(db, registry, dict(values, cause="core.cause.phone", cause_ref=first_ref), actor=actor)
    moved_ref = visits.cause_target_reference("core", "visit", target["visit_id"], moved["version"])
    assert visits.create(db, registry, dict(values, cause="core.cause.phone", cause_ref=moved_ref),
                         actor=actor)["cause_ref"] == moved_ref

    cancelled = visits.update(db, registry, target["visit_id"], {"status": "cancelled"},
                              expected_version=moved["version"], actor=actor)
    cancelled_ref = visits.cause_target_reference("core", "visit", target["visit_id"], cancelled["version"])
    with pytest.raises(records.InvalidFields):
        visits.create(db, registry, dict(values, cause="core.cause.phone", cause_ref=cancelled_ref), actor=actor)
    self_ref = visits.cause_target_reference("core", "visit", linked["visit_id"], linked["version"])
    with pytest.raises(records.InvalidFields):
        visits.update(db, registry, linked["visit_id"], {"cause": "core.cause.phone", "cause_ref": self_ref},
                      expected_version=linked["version"], actor=actor)

    rx = historical(db, {"patient_id": values["patient_id"], "issued_on": "2026-12-01",
                         "lines": [{"drug_name": "合成薬", "days": 14}]}, actor=actor)
    assert visits.create(db, registry, dict(values, cause="core.cause.rx_change",
                                            cause_ref=f"prescription:{rx['prescription_id']}"),
                         actor=actor)["cause_ref"] == f"prescription:{rx['prescription_id']}"
    assert visits.create(db, registry, dict(values, cause="core.cause.phone",
                                            cause_ref=f"visit:{target['visit_id']}"),
                         actor=actor)["cause_ref"] == f"visit:{target['visit_id']}"
