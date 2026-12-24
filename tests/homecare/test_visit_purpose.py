"""訪問の目的と要請の保存・旧画面との互換性を合成の訪問で確認する。"""
import json

import pytest

import homecare_catalog
import homecare_modules
import homecare_monthly
import homecare_records as records
import homecare_route_candidates
import homecare_store
import homecare_visits as visits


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
