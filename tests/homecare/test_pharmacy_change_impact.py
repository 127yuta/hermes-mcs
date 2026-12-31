"""処方訂正の逆引き。完全合成の一時台帳に限る。"""
import json
import time
import uuid

import pytest

import homecare_api
from homecare_fields import InvalidFields
import homecare_links
import homecare_store
import homecare_testkit as kit
import homecare_visits
import pharmacy_change_impact as impact
import pharmacy_dispensing as dispensing
import pharmacy_home_observations as home
import pharmacy_prescriptions as rx
from rx_testkit import line

DAY = "2026-12-12"


def _lines():
    return [line("合成薬A錠5mg", days=7, amount="2", started_on=DAY),
            line("合成薬A錠10mg", days=7, started_on=DAY, drug_code="690000002")]


@pytest.fixture
def case(tmp_path):
    db = kit.connect(tmp_path / "synthetic.db")
    actor, patient = kit.staff_and_patient(db)
    homecare_links.link(db, patient, 11, actor=actor)
    options = {"registry": kit.REGISTRY, "actor_context": {"resident": True, "auth_method": "session", "staff_id": actor},
               "allowed": {11}}
    record = rx.create(db, {"patient_id": patient, "issued_on": DAY, "institution": "合成医院", "lines": _lines()}, actor=actor)
    key = record["prescription_id"]

    def write(op, **body):
        return homecare_api.write(db, "pharmacy/" + op, {"actor": actor, **body}, **options)["record"]

    def read(version=1, **params):
        return homecare_api.read(db, "pharmacy/change-impact", {
            "patient": patient, "prescription": key, "version": version, **params}, **options)

    yield db, actor, patient, key, options, write, read
    db.close()


def _order(write, key, version=1):
    order = write("dispensing.create", prescription=key, expected_version=version)
    return write("dispensing.step", id=order["order_id"], step="input", action="done", expected_version=order["version"])


def _pack_course(db, patient, actor):
    drugs = [line("合成薬A錠5mg", 1, days=14, amount="2", per_day=2, timings=["morning", "evening"],
                  started_on=DAY, drug_code="690000001"),
             line("合成薬B錠5mg", 2, days=14, amount="2", per_day=2, timings=["morning", "evening"],
                  started_on=DAY, drug_code="690000002")]
    group = {"group_no": 1, "kind": "one_pack", "positions": [1, 2], "timings": [], "label": "合成包", "note": ""}
    values = {"patient_id": patient, "issued_on": DAY, "institution": "合成医院",
              "lines": drugs, "prep_groups": [group], "mixes": []}
    # 最初の合成処方と同日・同一処方元だが、別の処方を確認してから登録する。
    before = db.total_changes
    shown = rx.draft(db, values)
    registration = shown["registration"]
    assert registration["count"] == 1
    choice = {"action": "separate", "reason": "distinct", "review": registration["review"]}
    selected = rx.draft(db, values, registration_choice=choice)
    assert selected["digest"] == registration["digests"]["distinct"] != shown["digest"]
    assert db.total_changes == before
    for unreviewed in ({}, {"expected_digest": shown["digest"]},
                       {"registration_choice": choice, "expected_digest": shown["digest"]}):
        with pytest.raises(InvalidFields) as error:
            rx.create(db, values, actor=actor, **unreviewed)
        assert error.value.fields == ["expected_digest"] and db.total_changes == before
    return rx.create(db, values, actor=actor, registration_choice=choice, expected_digest=selected["digest"])


def _target(row):
    return {key: row[key] for key in (*home._IDS, "digest")}


def _observe_pack(db, actor, patient, key, options, write, *, linked=True):
    visit = homecare_visits.create(db, kit.REGISTRY, {"patient_id": patient, "staff_id": actor,
                                  "kind": "pharmacy.home_visit", "visit_date": "2026-12-20"}, actor=actor)
    material = homecare_api.read(db, "pharmacy/home-observations", {"patient": patient}, **options)
    targets = [_target(row) for row in material["targets"] if row["prescription_id"] == key] if linked else []
    values = dict(patient_id=patient, visit_id=visit["visit_id"], visit_version=visit["version"],
                  place_kind="calendar", place="自宅", timing="evening", starts_on=DAY, ends_on="2026-12-25",
                  result="set", source="direct", precision="minute", observed_at="2026-12-20T10:00", targets=targets)
    return write("home-observation.save", request_key=f"{int(time.time() * 1000)}-{uuid.uuid4().hex}",
                 values=values, expected_version=0)


def _stop_change(db, actor, patient, old, *, position=1):
    stop = {"relation": "stop", "previous": {"prescription_id": old["prescription_id"], "version": 1,
            "position": position}, "timings": ["evening"], "starts_on": "2026-12-20", "first_timing": "evening",
            "evidence": "prescription", "confirmation": "confirmed"}
    values = {"patient_id": patient, "issued_on": "2026-12-20", "institution": "合成変更医院",
              "lines": [line("合成薬C錠5mg", days=7, started_on="2026-12-20", drug_code="690000003")],
              "prep_groups": [], "mixes": [], "medication_changes": [stop]}
    created = rx.create(db, values, actor=actor, expected_digest=rx.draft(db, values)["digest"])
    return created, stop


def _proposal(write, patient, key):
    return write("inquiry.save", values={"patient_id": patient, "prescription_id": key, "kind": "proposal",
                 "category": "other", "content": "合成の照会", "channel": "phone", "to_whom": "合成医師",
                 "rationale": "合成の検討"})["inquiry_id"]


def _record_use_and_reflection(write, patient, key, version):
    drug = _lines()[0]
    left = write("residual.save", values={"patient_id": patient, "drug_name": drug["drug_name"], "quantity": 14,
                "unit": "錠", "reuse": True, "code_system": drug["code_system"], "drug_code": drug["drug_code"]})
    write("residual.use", item_key=left["item_key"], expected_version=1, prescription=key,
          prescription_version=version, used_quantity=2)
    inquiry = _proposal(write, patient, key)
    write("inquiry.send", id=inquiry, expected_version=1, sent_at=DAY + "T10:00")
    write("inquiry.answer", id=inquiry, expected_version=2, answered_at=DAY + "T11:00", answer="1剤だけ変更",
          answer_source="合成の電話")
    write("inquiry.resolve", id=inquiry, expected_version=3, status="partial", reflected_prescription_id=key,
          prescription_version=version, reflected_scope="合成薬A錠5mgのみ")


def test_legacy_paper_order_keeps_its_working_edition_and_never_substitutes_current(case, monkeypatch):
    from test_pharmacy_work_instructions import _legacy_digest

    db, actor, patient, key, _, write, read = case

    def revise(version, split, expiry):
        values = {"paper_origin": {"split": {"total": 3, "current": split}, "expires_on": expiry}}
        draft = rx.draft(db, values, prescription_id=key, expected_version=version)
        return rx.update(db, key, values, actor=actor, expected_version=version, expected_digest=draft["digest"])

    working = revise(1, 1, "2026-12-16")
    with monkeypatch.context() as previous:
        previous.setattr(dispensing, "content_digest", _legacy_digest)
        order = _order(write, key, working["version"])
        _record_use_and_reflection(write, patient, key, working["version"])

    def detail(version, group):
        result = read(version)
        assert {row["kind"] for row in result["items"]} == {"order", "inquiry", "residual"}
        assert all(row["group"] == group for row in result["items"])
        return read(version, detail="order", id=order["order_id"], revision=result["revision"])["detail"]

    assert detail(2, "history")["saved"] == working
    expiry = revise(2, 1, "2026-12-17")
    same = detail(3, "history")
    assert same["saved"] == working and same["current"] == expiry
    corrected = revise(3, 2, "2026-12-17")
    changed = detail(4, "review")
    assert changed["saved"] == working and changed["current"] == corrected
    assert changed["order"]["stale"] and changed["order"]["content_version"] == working["version"]
    for history in ({}, {2: corrected}, {2: {**working, "paper_origin": corrected["paper_origin"]}}):
        monkeypatch.setattr(impact, "archived_prescriptions", lambda *args, history=history: history)
        assert detail(4, "review")["saved"] is None


def test_only_referenced_orders_lines_and_partial_inquiry_follow_the_change(case):
    db, actor, patient, key, _, write, read = case
    assert read()["items"] == []
    order = _order(write, key)
    other = rx.create(db, {"patient_id": patient, "issued_on": DAY, "institution": "別の合成医院", "lines": _lines()}, actor=actor)
    _order(write, other["prescription_id"])
    _record_use_and_reflection(write, patient, key, 1)
    rx.confirm_periods(db, key, expected_version=1, actor=actor, registry=kit.REGISTRY)
    confirmed = read(2)
    assert confirmed["origin"]["kind"] == "confirm-periods"
    assert len(confirmed["items"]) == 3 and all(row["group"] == "history" for row in confirmed["items"])
    assert impact.stale_orders(db, {patient}) == []
    rx.update(db, key, {"lines": _lines()[::-1], "prep_groups": [], "mixes": []}, expected_version=2, actor=actor)
    before = db.total_changes
    result = read(3)
    rows = {row["kind"]: row for row in result["items"]}
    assert len(result["items"]) == 3 and all(row["group"] == "review" for row in result["items"])
    assert rows["inquiry"]["roles"] == ["original", "reflected"]
    assert rows["inquiry"]["reflected_scope"] == "合成薬A錠5mgのみ"
    assert rows["residual"]["position"] == 1
    assert rows["order"]["id"] == order["order_id"]
    current, = impact.stale_orders(db, {patient})
    assert not impact.stale_orders(db, set())
    assert current["stale"] == rows["order"]["stale"] and current["ready"] == rows["order"]["ready"]
    for kind, row in rows.items():
        detail = read(3, detail=kind, id=row["id"], revision=result["revision"])["detail"]
        assert detail["saved"]["lines"][0]["drug_name"] == "合成薬A錠5mg"
        assert detail["current"]["lines"][0]["drug_name"] == "合成薬A錠10mg"
    assert db.total_changes == before


def test_pack_review_joins_an_explicit_change_to_the_observed_pack_without_estimating_work(case):
    db, actor, patient, _, options, write, read = case
    old = _pack_course(db, patient, actor)
    key = old["prescription_id"]
    _order(write, key)
    observed = _observe_pack(db, actor, patient, key, options, write)
    unlinked = _observe_pack(db, actor, patient, key, options, write, linked=False)
    before = read(prescription=key)
    assert all("pack_review" not in row for row in before["items"])

    change, stop = _stop_change(db, actor, patient, old)
    writes = db.total_changes
    current = read(prescription=key)
    assert current["revision"] != before["revision"]
    with pytest.raises(ValueError, match="version_conflict"):
        read(prescription=key, revision=before["revision"], detail="home", id=observed["observation_id"])
    changed = read(prescription=change["prescription_id"])
    assert len(changed["items"]) == 2
    for listing in (current, changed):
        linked, = [r for r in listing["items"] if r["kind"] == "home" and r["id"] == observed["observation_id"]]
        assert len(linked["pack_review"]) == 6
        assert all(i["observed_set"] and i["reasons"] == ["collection_unknown"] for i in linked["pack_review"])
    assert db.total_changes == writes
    rx.update(db, key, {"note": "合成の変更"}, expected_version=1, actor=actor)
    result = read(2, prescription=key)
    assert result["revision"] != before["revision"] and "pack_review" not in result["unavailable"]
    row, = [row for row in result["items"] if row["kind"] == "home" and row["id"] == observed["observation_id"]]
    assert row["group"] == "review"
    reviews = row["pack_review"]
    assert [item["reference"]["date"] for item in reviews] == [f"2026-12-{day}" for day in range(20, 26)]
    first = reviews[0]
    assert first["reference"] == {
        "change": {"prescription_id": change["prescription_id"], "version": 1},
        "origin": {"prescription_id": key, "version": 1},
        "observation": {"observation_id": observed["observation_id"], "version": 1},
        "date": "2026-12-20", "timing": "evening", "place_kind": "calendar", "place": "自宅"}
    assert first["group"] == "unknown" and first["reasons"] == ["basis", "collection_unknown", "not_witnessed"]
    assert first["changed"] == [{"position": 1, "drug_name": "合成薬A錠5mg"}]
    assert first["pending"] == [] and first["planned_companions"] == [{"position": 2, "drug_name": "合成薬B錠5mg"}]
    assert not first["observed_set"] and first["handling"] == {}
    detail, = first["medication_changes"]
    assert detail == dict(stop, origin_position=1, drug_name="合成薬A錠5mg")
    assert all(not {"received", "taken", "collection", "removed", "repacked", "reset"} & item.keys() for item in reviews)
    assert all(item["handling"] == {} for item in reviews)
    loose, = [row for row in result["items"] if row["kind"] == "home" and row["id"] == unlinked["observation_id"]]
    assert any("target_unknown" in item["reasons"] for item in loose["pack_review"])


@pytest.mark.parametrize("damage", ["duplicate_audit", "wrong_digest"])
def test_pack_review_leaves_an_unverified_order_unavailable(case, damage):
    db, actor, patient, _, options, write, read = case
    old = _pack_course(db, patient, actor)
    key = old["prescription_id"]
    _order(write, key)
    _observe_pack(db, actor, patient, key, options, write)
    _stop_change(db, actor, patient, old)
    rx.update(db, key, {"note": "合成の変更"}, expected_version=1, actor=actor)
    if damage == "duplicate_audit":
        created = db.execute("SELECT after_json FROM audit_events WHERE kind='pharmacy.prescription.create' AND entity_id=?",
                             (key,)).fetchone()
        homecare_store.audit(db, actor, "pharmacy.prescription.create", key, None, json.loads(created["after_json"]))
    else:
        db.execute("UPDATE pharmacy_dispensing_orders SET content_digest=? WHERE prescription_id=?", ("a" * 64, key))
    db.commit()

    result = read(2, prescription=key)
    assert "pack_review" in result["unavailable"]
    assert all("pack_review" not in row for row in result["items"])


def test_pack_review_keeps_voided_changes_historical_and_excludes_wrong_patients(case):
    db, actor, patient, _, options, write, read = case
    old = _pack_course(db, patient, actor)
    key = old["prescription_id"]
    _order(write, key)
    _observe_pack(db, actor, patient, key, options, write)
    change, _ = _stop_change(db, actor, patient, old)
    rx.void(db, change["prescription_id"], "entry_error", "", expected_version=1, actor=actor)
    row, = [r for r in read(prescription=key)["items"] if r["kind"] == "home"]
    assert row["group"] == "history" and row["pack_review"]
    assert all(i["group"] == "history" and not i["observed_set"] for i in row["pack_review"])
    rx.void(db, key, "wrong_patient", "", expected_version=1, actor=actor)
    assert not any(r["kind"] == "home" for r in read(2, prescription=change["prescription_id"])["items"])


def test_order_compares_infusion_units_only_with_its_verified_edition(case):
    db, actor, patient, _, _, write, read = case
    flow = {"kind": "continuous_infusion", "status": "confirmed", "origin": {"kind": "manual"},
            "targets": [{"scope": "line", "number": 1}], "value": {"route": "continuous_sc",
            "rate": {"amount": "0.5", "numerator_unit": "mL", "time_unit": "hour"}}}
    values = {"patient_id": patient, "issued_on": DAY, "institution": "合成薬局", "instructions": [flow],
              "lines": [line("合成注射薬", form="5", unit="管", route="continuous_sc")]}
    saved = rx.create(db, values, actor=actor, expected_digest=rx.draft(db, values)["digest"])
    key = saved["prescription_id"]
    order = _order(write, key)

    def detail(version):
        revision = read(version, prescription=key)["revision"]
        return read(version, prescription=key, detail="order", id=order["order_id"], revision=revision)["detail"]

    assert "instruction_comparison" not in detail(1)
    flow["value"]["rate"].update(numerator_unit="mg", time_unit="day")
    correction = {"instructions": [flow]}
    draft = rx.draft(db, correction, prescription_id=key, expected_version=1)
    current = rx.update(db, key, correction, actor=actor, expected_version=1, expected_digest=draft["digest"])
    result = detail(2)
    assert result["saved"] == saved and result["current"] == current
    assert result["instruction_comparison"] == {"status": "uncomparable", "items": [{
        "kind": "continuous_infusion", "status": "uncomparable", "changed_axes": [], "uncomparable_axes": ["rate"],
        "previous_positions": [1], "current_positions": [1], "previous_number": 1, "current_number": 1,
    }]}


def test_edition_numbers_follow_current_order_and_only_sealed_removals_are_compared(case):
    db, actor, patient, _, _, write, read = case

    def flow(time, *, amount="0.5", unit="mL"):
        return {"kind": "continuous_infusion", "status": "confirmed", "origin": {"kind": "manual"},
                "targets": [{"scope": "line", "number": 1}], "value": {"route": "continuous_sc",
                "change_kind": "rate_change", "applied_at": f"{DAY}T{time}+09:00",
                "rate": {"amount": amount, "numerator_unit": unit, "time_unit": "hour"}}}

    def correct(version, items):
        values = {"instructions": items}
        draft = rx.draft(db, values, prescription_id=key, expected_version=version)
        return rx.update(db, key, values, actor=actor, expected_version=version, expected_digest=draft["digest"])

    def detail(version, kind, target):
        before = db.total_changes
        revision = read(version, prescription=key)["revision"]
        result = read(version, prescription=key, detail=kind, id=target, revision=revision)["detail"]
        assert db.total_changes == before
        return result

    def sent():
        inquiry = _proposal(write, patient, key)
        write("inquiry.send", id=inquiry, expected_version=1, sent_at=DAY + "T10:00")
        return inquiry

    original = rx.create(db, {"patient_id": patient, "issued_on": DAY, "institution": "合成薬局",
                         "lines": [line("合成注射薬", form="5", unit="管", route="continuous_sc")]}, actor=actor)
    key = original["prescription_id"]
    unsealed = sent()
    first, later = "18:00:12", "19:30:15"
    saved = correct(1, [flow(first), flow(later)])
    order = _order(write, key, 2)["order_id"]
    current = correct(2, [flow(later, amount="0.4"), flow(first, unit="mg")])
    compared = detail(3, "order", order)
    assert compared["saved"] == saved and compared["current"] == current
    assert [(item["previous_number"], item["current_number"], item["status"], item["changed_axes"],
             item["uncomparable_axes"]) for item in compared["instruction_comparison"]["items"]] == [
        (2, 1, "different", ["rate"], []), (1, 2, "uncomparable", [], ["rate"])]

    correct(3, [])
    removed = detail(4, "order", order)
    assert removed["current"]["instructions"] == [] and removed["current"]["instruction_state"] == "cleared"
    assert [(item["previous_number"], item["current_number"], item["uncomparable_axes"])
            for item in removed["instruction_comparison"]["items"]] == [(1, None, ["presence"]), (2, None, ["presence"])]
    cleared = sent()
    correct(4, [flow(first)])
    restored = detail(5, "inquiry", cleared)
    assert restored["saved"] == removed["current"]
    added, = restored["instruction_comparison"]["items"]
    assert added["previous_number"] is None and added["current_number"] == 1
    unknown = detail(5, "inquiry", unsealed)
    assert unknown["saved"] == original and "instruction_comparison" not in unknown
    for inquiry, expected in [(cleared, removed["current"]), (unsealed, original)]:
        write("inquiry.answer", id=inquiry, expected_version=2, answered_at=DAY + "T11:00", answer="変更",
              answer_source="合成の電話")
        write("inquiry.resolve", id=inquiry, expected_version=3, status="partial", reflected_prescription_id=key,
              prescription_version=5, reflected_scope="合成注射薬のみ")
        reflected = detail(5, "inquiry", inquiry)
        assert reflected["inquiry"]["sent_prescription"] == expected
        assert reflected["saved"] == reflected["current"] == restored["current"]
        assert "instruction_comparison" not in reflected


def test_missing_digest_void_restore_and_explicit_replacement(case):
    db, actor, patient, key, _, write, read = case
    write("dispensing.create", prescription=key, expected_version=1)
    initial = read()
    assert initial["items"][0]["group"] == "unknown"
    replacement = rx.create(db, {"patient_id": patient, "issued_on": DAY, "lines": _lines()}, actor=actor)
    assert read()["items"] == initial["items"]
    rx.void(db, key, "reissued", "", expected_version=1, actor=actor, superseded_by=replacement["prescription_id"])
    assert read(2)["origin"]["kind"] == "void"
    assert [row["reasons"] for row in read(2)["items"]] == [["voided"], ["successor"]]
    assert read(prescription=replacement["prescription_id"])["items"][0]["reasons"] == ["predecessor"]
    rx.restore(db, key, "合成の訂正", expected_version=2, actor=actor)
    restored = read(3)
    assert restored["origin"]["kind"] == "restore" and restored["items"] == initial["items"]
    with pytest.raises(ValueError, match="version_conflict"):
        read()


def test_page_and_detail_recheck_snapshot_actor_and_patient(case):
    db, actor, patient, key, options, write, read = case
    _proposal(write, patient, key)

    def measure():
        calls = []
        db.set_trace_callback(lambda sql: calls.append(sql.split()[0]))
        try:
            result = read()
        finally:
            db.set_trace_callback(None)
        return result, calls.count("SELECT") + calls.count("WITH")

    single, count = measure()
    for _ in range(50):
        _proposal(write, patient, key)
    first, many = measure()
    assert count == many
    assert first["more"] and len(first["items"]) == 50
    assert len(read(offset=50, revision=first["revision"])["items"]) == 1
    with pytest.raises(ValueError, match="version_conflict"):
        read(offset=50, revision=single["revision"])
    other = kit.patient(db, actor)["patient_id"]
    foreign = rx.create(db, {"patient_id": other, "issued_on": DAY, "lines": _lines()}, actor=actor)
    with pytest.raises(ValueError, match="not_found"):
        read(prescription=foreign["prescription_id"])
    options["actor_context"]["staff_id"] = kit.staff(db, actor)["staff_id"]
    with pytest.raises(ValueError, match="pharmacist_required"):
        read()
    options["actor_context"]["staff_id"] = actor
    options["allowed"] = set()
    with pytest.raises(ValueError, match="project_not_allowed"):
        read(detail="inquiry", id=1, revision=first["revision"])
    assert "合成の照会" not in json.dumps(first, ensure_ascii=False)


def test_only_a_linked_problem_use_and_plan_follow_the_changed_prescription(db):
    from wish_testkit import GoalWorld

    w = GoalWorld(db)
    key = rx.create(db, dict(patient_id=w.patient, issued_on="2026-12-10", lines=[line(days=7)]),
                    actor=w.actor)["prescription_id"]
    w.problem = w.save("problem.link", id=w.problem["problem_id"], expected_version=w.problem["version"],
                       patient_id=w.patient, relation="prescription",
                       source=dict(kind="prescription", source_id=key, row_key=1, source_version="1"))
    w.scope.update(version=w.problem["version"])
    use = w.outcome(w.proposal(rid=key), prescription=key, position=1)
    w.goal(use)
    for version, group in ((1, "history"), (2, "review")):
        if version == 2:
            rx.update(db, key, dict(lines=[line(days=8)], mixes=[], prep_groups=[]), expected_version=1, actor=w.actor)
        result = w.read("change-impact", prescription=key, version=version)
        rows = {r["kind"]: r for r in result["items"] if r["kind"] != "inquiry"}
        assert set(rows) == {"plan", "intervention", "problem"}
        for kind, row in rows.items():
            assert row["group"] == group
            assert w.read("change-impact", prescription=key, version=version, revision=result["revision"],
                          detail=kind, id=row["id"])["detail"][kind]
    w.wish(None, w.wish_id, response="withdrawn")
    assert "plan" not in {r["kind"] for r in w.read("change-impact", prescription=key, version=2)["items"]}


def test_missing_paper_evidence_does_not_hide_the_order(case, monkeypatch):
    import sqlite3

    db, actor, patient, key, _, write, read = case
    order = _order(write, key)

    def unavailable(*args):
        raise sqlite3.OperationalError("synthetic read conflict")

    monkeypatch.setattr(impact.documents, "impacts", unavailable)
    before = db.total_changes
    result = read()
    assert result["unavailable"] == ["document"] and result["items"][0]["id"] == order["order_id"]
    assert db.total_changes == before


def test_corrected_hearing_stays_in_the_selected_field_and_recipient(db, monkeypatch):
    from test_pharmacy_reuse import BODY, choice, post, reports, save, session

    world, args, docs = reports(db, monkeypatch)
    actor, patient, visit, ident = args
    key = world.rx("2026-12-10")["prescription_id"]
    for doc in docs:
        world.generate(doc)
    save(db, choice(db, args, "doctor", start=BODY.index("来月")))
    for doc in docs:
        world.generate(doc)
    post(db, actor, patient, visit, op="withdraw", id=ident, expected_version=1, reason="合成の撤回")
    rx.update(db, key, dict(lines=[line(days=8)], mixes=[], prep_groups=[]), expected_version=1, actor=actor)
    before = db.total_changes
    result = homecare_api.read(db, "pharmacy/change-impact", dict(patient=patient, prescription=key, version=2),
                               registry=kit.REGISTRY, actor_context=session(actor))
    assert len(result["items"]) == 2 and all(x["group"] == "review" for x in result["items"])
    by_role = {x["recipient_relation"]: x for x in result["items"]}
    assert "hearing_fields" not in by_role["caremanager"]
    assert by_role["physician"]["hearing_fields"] == {"key_message": ["発言が撤回されました"]}
    assert all("prescription_list" in x["fields"] for x in result["items"])
    assert db.total_changes == before and BODY not in json.dumps(result, ensure_ascii=False)


def test_one_document_field_keeps_two_reasons_without_copying_another_edition():
    shared = dict(patient_id=1, document_id=2, version=3, confirmed_version=1, recipient_organization_id=4,
                  recipient_contact_id=None, recipient_relation="physician")
    row = dict(shared, fields={"prescription_changes": "処方の変更"}, reasons=["changed"], group="review")
    hearing = dict(shared, field="prescription_changes", reason="発言の変更")
    impact.documents.combine([row], [hearing, hearing, dict(hearing, confirmed_version=2, reason="別の版"),
                                     dict(hearing, recipient_contact_id=5, reason="別の宛先")])
    assert row["reasons"] == ["changed"]
    assert row["hearing_fields"] == {"prescription_changes": ["発言の変更"]}


def test_cause_checks_the_linked_version_even_without_a_prescription_edit(case):
    import homecare_visits as visits

    db, actor, patient, key, _, write, read = case
    visit = visits.create(db, kit.REGISTRY, dict(patient_id=patient, staff_id=actor, kind="pharmacy.home_visit",
                          visit_date=DAY, start_time="10:00", status="planned"), actor=actor)["visit_id"]
    link = write("change-cause.create", prescription_id=key, visit_id=visit, expected_prescription_version=1,
                 expected_target_version=1)
    prior = read()
    assert prior["items"][0]["group"] == "history"
    assert read(detail="cause", id=link["cause_id"], revision=prior["revision"])["detail"]["visit"]["visit_date"] == DAY
    for version, (fields, reason) in enumerate((({"purpose_note": "訂正後の目的"}, "basis"),
                                               ({"status": "cancelled"}, "target_cancelled")), 1):
        visits.update(db, kit.REGISTRY, visit, fields, expected_version=version, actor=actor)
        with pytest.raises(ValueError, match="version_conflict"):
            read(detail="cause", id=link["cause_id"], revision=prior["revision"])
        prior = read()
        item, = prior["items"]
        assert item["group"] == "review" and item["reasons"] == ["same", reason]
        assert (item["target_version"], item["live_version"]) == (1, version + 1)
        detail = read(detail="cause", id=item["id"], revision=prior["revision"])["detail"]
        assert detail["target_unavailable"] and "visit" not in detail

    inquiry = _proposal(write, patient, key)
    write("inquiry.send", id=inquiry, expected_version=1, sent_at=DAY + "T10:00")
    write("change-cause.create", prescription_id=key, inquiry_id=inquiry, expected_prescription_version=1,
          expected_target_version=2)
    write("inquiry.answer", id=inquiry, expected_version=2, answered_at=DAY + "T11:00", answer="後の回答",
          answer_source="合成の電話")
    current = read()
    item, = [r for r in current["items"] if r["kind"] == "cause" and r["inquiry_id"]]
    assert item["group"] == "review" and "basis" in item["reasons"]
    detail = read(detail="cause", id=item["id"], revision=current["revision"])["detail"]
    assert detail["target_unavailable"] and "inquiry" not in detail


def test_goal_keeps_its_original_use_as_the_only_prescription_link(db):
    from wish_testkit import GoalWorld

    w = GoalWorld(db)
    key = rx.create(db, dict(patient_id=w.patient, issued_on="2026-12-10", lines=[line(days=7)]),
                    actor=w.actor)["prescription_id"]
    inquiry = w.proposal(rid=key)
    use = w.outcome(inquiry, prescription=key, position=1)
    w.goal(use)
    w.save("outcome.record", patient=w.patient, id=inquiry, expected_version=1, inquiry_version=2,
           target_version=1, reflection_version=None, supersedes=use["outcome_id"],
           values=dict(kind="use", result="unused", informant="本人", source_kind="direct", precision="minute",
                       observed_at=DAY + "T10:30", evidence="合成の訂正", prescription_id=key, position=1, reason="再確認"))
    rx.update(db, key, dict(lines=[line(days=8)], mixes=[], prep_groups=[]), expected_version=1, actor=w.actor)
    result = w.read("change-impact", prescription=key, version=2)
    plan, = [r for r in result["items"] if r["kind"] == "plan"]
    assert plan["saved_version"] == 1 and plan["group"] == "review"
    assert not any(r["kind"] == "intervention" and r["id"] == use["outcome_id"] for r in result["items"])
    detail = w.read("change-impact", prescription=key, version=2, detail="plan", id=plan["id"], revision=result["revision"])
    assert detail["detail"]["plan"]["use_id"] == use["outcome_id"]


def test_transmitted_and_partly_reflected_prescriptions_keep_their_own_editions(case):
    db, actor, patient, key, _, write, read = case
    other = rx.create(db, {"patient_id": patient, "issued_on": DAY, "institution": "合成別院", "lines": _lines()}, actor=actor)
    destination = other["prescription_id"]
    inquiry = _proposal(write, patient, key)
    write("inquiry.send", id=inquiry, expected_version=1, sent_at=DAY + "T10:00")
    write("inquiry.answer", id=inquiry, expected_version=2, answered_at=DAY + "T11:00", answer="1剤だけ変更",
          answer_source="合成の電話")
    write("inquiry.resolve", id=inquiry, expected_version=3, status="partial", reflected_prescription_id=destination,
          prescription_version=1, reflected_scope="合成薬A錠5mgのみ")
    rx.update(db, key, dict(lines=_lines()[::-1], prep_groups=[], mixes=[]), expected_version=1, actor=actor)
    original = read(2)
    item, = original["items"]
    assert item["roles"] == ["original"] and not item["reflected_scope"]
    assert item["saved_version"] == 1 and item["group"] == "review" and item["reasons"] == ["sent_edition"]
    detail = read(2, detail="inquiry", id=inquiry, revision=original["revision"])["detail"]
    assert detail["saved"]["version"] == detail["inquiry"]["sent_prescription_version"] == 1
    assert detail["saved"]["prescription_id"] == key and detail["saved"]["lines"][0]["drug_name"] == "合成薬A錠5mg"
    reflected, = read(prescription=destination)["items"]
    assert reflected["roles"] == ["reflected"] and reflected["reflected_scope"] == "合成薬A錠5mgのみ"
    assert reflected["group"] == "history"
    rx.void(db, key, "wrong_patient", "合成の取り違え", expected_version=2, actor=actor)
    with pytest.raises(ValueError, match="version_conflict"):
        read(3)


def test_goal_keeps_only_the_prescription_link_effective_when_it_was_recorded(db):
    from wish_testkit import GoalWorld

    w = GoalWorld(db)
    key = rx.create(db, dict(patient_id=w.patient, issued_on=DAY, lines=[line(days=7)]), actor=w.actor)["prescription_id"]
    w.goal(goal="根拠を結ぶ前の目標")
    w.problem = w.save("problem.link", id=w.problem["problem_id"], expected_version=w.problem["version"],
                       patient_id=w.patient, relation="prescription",
                       source=dict(kind="prescription", source_id=key, row_key=1, source_version="1"))
    w.scope.update(version=w.problem["version"])
    original = w.goal()
    link = db.execute("SELECT link_id FROM pharmacy_problem_links WHERE problem_id=?", (w.problem["problem_id"],)).fetchone()[0]
    w.problem = w.save("problem.unlink", id=w.problem["problem_id"], expected_version=w.problem["version"],
                       patient_id=w.patient, link_id=link, expected_link_version=1)
    w.scope.update(version=w.problem["version"])
    w.goal(goal="根拠を外した後の目標")
    rx.update(db, key, dict(lines=[line(days=8)], mixes=[], prep_groups=[]), expected_version=1, actor=w.actor)
    before = db.total_changes
    result = w.read("change-impact", prescription=key, version=2)
    row, = result["items"]
    assert row["kind"] == "plan" and row["id"] == original and row["group"] == "review" and row["saved_version"] == 1
    detail = w.read("change-impact", prescription=key, version=2, revision=result["revision"], detail="plan", id=original)
    assert detail["detail"]["plan"]["stale"] and db.total_changes == before


def test_document_without_evidence_marks_document_unjudged_not_clean(db, monkeypatch):
    from test_pharmacy_reuse import reports, session

    world, args, docs = reports(db, monkeypatch)
    actor, patient, _, _ = args
    key = world.rx("2026-12-10")["prescription_id"]
    # 根拠が紐付いていない訪問報告書（binding_json の evidence が空）は未判定（unavailable=["document"]）とする
    doc_id = docs[0]["document_id"]
    row = db.execute("SELECT binding_json FROM documents WHERE document_id=?", (doc_id,)).fetchone()
    binding = json.loads(row["binding_json"])
    binding["evidence"] = {}
    db.execute("UPDATE documents SET binding_json=? WHERE document_id=?",
               (json.dumps(binding, ensure_ascii=False), doc_id))
    db.commit()
    result = homecare_api.read(db, "pharmacy/change-impact", dict(patient=patient, prescription=key, version=1),
                               registry=kit.REGISTRY, actor_context=session(actor))
    assert "document" in result["unavailable"]


def test_one_inquiry_keeps_both_editions_of_the_same_prescription(case):
    db, actor, patient, key, _, write, read = case
    inquiry = _proposal(write, patient, key)
    write("inquiry.send", id=inquiry, expected_version=1, sent_at=DAY + "T10:00")
    write("inquiry.answer", id=inquiry, expected_version=2, answered_at=DAY + "T11:00", answer="変更",
          answer_source="合成の電話")
    rx.update(db, key, dict(lines=_lines()[::-1], prep_groups=[], mixes=[]), expected_version=1, actor=actor)
    write("inquiry.resolve", id=inquiry, expected_version=3, status="partial", reflected_prescription_id=key,
          prescription_version=2, reflected_scope="合成薬A錠5mgのみ")
    before = db.total_changes
    result = read(2)
    item, = result["items"]
    assert item["roles"] == ["original", "reflected"]
    assert item["sent_prescription_version"] == 1 and item["saved_version"] == 2
    assert item["group"] == "review" and item["reasons"] == ["sent_edition", "same"]
    detail = read(2, detail="inquiry", id=inquiry, revision=result["revision"])["detail"]
    assert detail["inquiry"]["sent_prescription"]["lines"][0]["drug_name"] == "合成薬A錠5mg"
    assert detail["saved"]["lines"][0]["drug_name"] == "合成薬A錠10mg"
    assert db.total_changes == before
