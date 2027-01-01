"""残薬の照合は、訪問の申告、現物と使用、処方元の予測を合算・保存しない。"""
import time
import uuid

import pytest

import homecare_links
import homecare_testkit as kit
import homecare_visits as visits
import pharmacy_api as api
import pharmacy_expected as expected
import pharmacy_home_observations as home
import pharmacy_prescriptions as rx
from rx_separate_testkit import create_separate
from rx_testkit import historical, line


def issue(db, actor, patient, *, name="合成薬A", drugs=None, institution="合成医院"):
    drug = line(name, days=14, amount="2", started_on="2026-01-05", ended_on="2026-01-18")
    values = {"patient_id": patient, "institution": institution, "issued_on": "2026-01-05",
              "prescription_kind": "regular", "lines": drugs or [drug]}
    return rx.create(db, values, actor=actor, expected_digest=rx.draft(db, values)["digest"])


def count(db, actor, record, quantity, **fields):
    drug = record["lines"][0]
    values = dict(patient_id=record["patient_id"], drug_name=drug["drug_name"], quantity=quantity, unit="錠",
                  reuse=True, code_system=drug["code_system"], drug_code=drug["drug_code"])
    return api.write(db, "residual.save", {"values": {**values, **fields}}, actor=actor)["record"]


def read(db, record, **kwargs):
    before = db.total_changes
    request = {"patient": record["patient_id"], "part": "evidence", "prescription": record["prescription_id"]}
    result = api.read(db, "residuals", request, registry=kit.REGISTRY, **kwargs)
    assert db.total_changes == before
    return result


def visit(db, actor, patient):
    return visits.create(db, kit.REGISTRY, {"patient_id": patient, "staff_id": actor,
                         "kind": "pharmacy.home_visit", "visit_date": "2026-01-08", "status": "done"}, actor=actor)


def observation(db, actor, seen, record, covers, includes, version=0, days=5):
    return api.write(db, "supply-observation.save", {
        "expected_version": version, "expected_basis_version": record["version"], "confirm": days is not None,
        "values": {"patient_id": record["patient_id"], "visit_id": seen["visit_id"],
                   "basis_prescription_id": record["prescription_id"], "remaining_days": days,
                   "includes_visit_day": includes, "covers": covers}},
        actor=actor, registry=kit.REGISTRY)["record"]


def use(db, actor, record, row, *, cancel=False, amount=3):
    body = {"item_key": row["item_key"], "expected_version": row["version"],
            "prescription": record["prescription_id"]}
    if cancel:
        body.update(reason="合成の取消")
    else:
        body.update(prescription_version=record["version"], line_no=1, used_quantity=amount)
    return api.write(db, "residual.cancel-use" if cancel else "residual.use", body,
                     actor=actor, registry=kit.REGISTRY)["record"]


def place(db, actor, seen, item, source, where):
    patient = seen["patient_id"]
    choices = api.read(db, "home-observations", {"patient": patient}, registry=kit.REGISTRY)["targets"]
    targets = [{k: t[k] for k in (*home._IDS, "digest")} for t in choices if t.get("item_key") == item["item_key"]]
    values = dict(patient_id=patient, visit_id=seen["visit_id"], visit_version=seen["version"], place_kind="bag",
                  place=where, timing="morning", starts_on="2026-01-08", ends_on="2026-01-09", result="set",
                  source=source, precision="minute", observed_at="2026-01-08T10:00", targets=targets)
    body = dict(actor=actor, request_key=f"{int(time.time()*1000)}-{uuid.uuid4().hex}", values=values,
                expected_version=0)
    api.write(db, "home-observation.save", body, actor=actor, staff_id=actor, registry=kit.REGISTRY)


def adjustment(db, actor, record, observed, kind="runout"):
    return api.write(db, "supply.adjust", {
        "patient": record["patient_id"], "kind": kind, "date": "2026-01-13", "reason": "合成の残薬",
        "basis_prescription": record["prescription_id"], "expected_basis_version": record["version"],
        "observation": observed["observation_id"], "expected_observation_version": observed["version"]},
        actor=actor, registry=kit.REGISTRY)["record"]


def test_use_warning_follows_dispensing_content_instead_of_revision_number(db):
    actor, patient = kit.staff_and_patient(db)
    record = issue(db, actor, patient)
    key = record["prescription_id"]
    used = use(db, actor, record, count(db, actor, record, 10))

    def check(*, changed, active=True):
        item, = read(db, record)["counts"]
        assert ("in_use" in item["reasons"]) == active
        assert ("old_version" in item["reasons"]) == (changed and active)
        assert item["remaining"] == (7 if active else 10)

    check(changed=False)
    rx.update(db, key, {"note": "合成の注記"}, expected_version=record["version"], actor=actor)
    check(changed=False)
    rx.confirm_periods(db, key, expected_version=rx.prescription(db, key)["version"], actor=actor, registry=kit.REGISTRY)
    check(changed=False)
    values = {"lines": [line(days=15, amount="2", started_on="2026-01-05", ended_on="2026-01-19")],
              "prep_groups": [], "mixes": []}
    rx.update(db, key, values, expected_version=rx.prescription(db, key)["version"], actor=actor,
              expected_digest=rx.draft(db, values, prescription_id=key)["digest"])
    check(changed=True)
    use(db, actor, record, used, cancel=True)
    check(changed=True, active=False)


def test_correctable_dates_do_not_change_the_course(db):
    actor, patient = kit.staff_and_patient(db)
    record = issue(db, actor, patient)
    seen = visit(db, actor, patient)
    version = 0
    for covers, includes, day in (("all", True, 13), ("all", False, 14), ("previous", True, 27), ("previous", False, 28)):
        obs = observation(db, actor, seen, record, covers, includes, version)
        version = obs["version"]
        result = read(db, record)
        assert result == read(db, record)
        forecast = result["supply"]["forecast"]
        assert forecast["observed"]["dates"] == dict.fromkeys(("next", "runout"), f"2026-01-{day}")
        assert result["counts"] == [] and result["supply"]["scope"] == "source"
        assert forecast["dates"]["runout"]["calculated"] == "2026-01-19"
        assert rx.prescription(db, record["prescription_id"])["lines"] == record["lines"]
    observation(db, actor, seen, record, None, None, version, days=None)
    supply = read(db, record)["supply"]
    assert "observed" not in supply["forecast"] and supply["observations"][0]["remaining_days"] is None


def test_correction_scope_and_outdated_basis(db):
    actor, patient = kit.staff_and_patient(db)
    record = issue(db, actor, patient)
    seen = visit(db, actor, patient)
    obs = observation(db, actor, seen, record, "all", True)
    for kind in ("next", "runout"):
        adjustment(db, actor, record, obs, kind)
    before = read(db, record)
    upcoming, runout = before["supply"]["adjustments"]
    assert upcoming["active"] and upcoming["period_conflict"] is None
    assert runout["active"] and runout["period_conflict"] is True
    key = record["prescription_id"]
    values = {"lines": [line(days=15, amount="2", started_on="2026-01-05", ended_on="2026-01-19")],
              "prep_groups": [], "mixes": []}
    rx.update(db, key, values, expected_version=record["version"], actor=actor,
              expected_digest=rx.draft(db, values, prescription_id=key)["digest"])
    after = read(db, record)
    assert after["revision"] != before["revision"] and after["version"] == record["version"] + 1
    assert after["supply"]["observations"][0]["old_version"]
    assert "observed" not in after["supply"]["forecast"]
    assert after["supply"]["forecast"]["dates"]["runout"]["correction"]["observation_state"] == "old_version"


@pytest.mark.parametrize("day,conflict", [(11, False), (19, True)])
def test_source_correction_uses_the_first_explicit_end_across_same_day_papers(db, day, conflict):
    actor, patient = kit.staff_and_patient(db)
    first = issue(db, actor, patient, drugs=[line("合成薬B", drug_code="690000002", days=6,
                                                 started_on="2026-01-05", ended_on="2026-01-10")])
    later = create_separate(db, {"patient_id": patient, "institution": "合成医院", "issued_on": "2026-01-05",
                                 "prescription_kind": "regular",
                                 "lines": [line(days=14, started_on="2026-01-05", ended_on="2026-01-18")]}, actor=actor)
    api.write(db, "supply.adjust", {"patient": patient, "kind": "runout", "date": f"2026-01-{day}",
                                     "reason": "合成の補正", "basis_prescription": later["prescription_id"],
                                     "expected_basis_version": later["version"]}, actor=actor, registry=kit.REGISTRY)
    count(db, actor, first, 4)
    observed = observation(db, actor, visit(db, actor, patient), later, "all", True)
    early = read(db, first)
    assert len(early["counts"]) == 1 and not read(db, later)["counts"]
    supply = read(db, later)["supply"]
    assert supply == early["supply"]
    assert supply["adjustments"][0]["basis_prescription_id"] == later["prescription_id"]
    assert supply["forecast"]["observed"]["observation_id"] == observed["observation_id"]
    assert supply["forecast"]["runout_basis"]["prescription_id"] == first["prescription_id"]
    assert supply["forecast"]["dates"]["runout"]["calculated"] == "2026-01-11"
    assert supply["adjustments"][0]["period_conflict"] is conflict
    assert "runout_basis" not in expected.correctable(db, patient)[0]


def test_last_paper_only_as_needed_keeps_the_days_observed_for_the_source(db):
    actor, patient = kit.staff_and_patient(db)
    first = issue(db, actor, patient)
    later = create_separate(db, {"patient_id": patient, "institution": "合成医院", "issued_on": "2026-01-05",
                                 "prescription_kind": "regular",
                                 "lines": [line("合成頓用薬", form="2", drug_code="690000002", times=6)]}, actor=actor)
    observed = observation(db, actor, visit(db, actor, patient), later, "all", True)
    supply = read(db, first)["supply"]
    assert supply == read(db, later)["supply"]
    assert supply["observations"][0]["basis_prescription_id"] == later["prescription_id"]
    forecast = supply["forecast"]
    assert forecast["observed"]["observation_id"] == observed["observation_id"]
    assert forecast["observed"]["dates"]["runout"] == "2026-01-13"
    assert forecast["dates"]["runout"] == {"calculated": "2026-01-19", "correction": None}
    assert not supply["adjustments"] and not expected.correctable(db, patient)


def test_use_cancellation_and_recount_do_not_sum_balances(db):
    actor, patient = kit.staff_and_patient(db)
    record = issue(db, actor, patient)
    initial = read(db, record)
    recorder = kit.staff(db, actor)["staff_id"]
    row = count(db, recorder, record, 10, counted_at="2026-01-08T09:00")
    measured = read(db, record)
    used = use(db, actor, record, row)
    with pytest.raises(ValueError, match="residual_duplicate"):
        use(db, actor, record, used)
    with pytest.raises(ValueError, match="bad_transition"):
        api.write(db, "residual.take-back", {"item_key": row["item_key"], "expected_version": used["version"],
                                            "values": {}}, actor=actor)
    # Historical combination only. Current writes disallow taking back an item while a use is active.
    db.execute("""UPDATE pharmacy_residual_items SET taken_at='2026-01-08T12:00', taken_by=?, taken_quantity=2,
                  disposition='returned_to', disposition_to='合成先' WHERE item_key=?""", (actor, row["item_key"]))
    active = read(db, record)
    item, = active["counts"]
    assert item["remaining"] == 5 and item["uses"][0]["scope"] == "selected"
    assert item["recorded_by"] == recorder and item["uses"][0]["created_by"] == actor
    assert {"taken_back", "in_use"} <= set(item["reasons"])
    db.execute("UPDATE pharmacy_residual_items SET quantity=4 WHERE item_key=?", (row["item_key"],))
    inconsistent, = read(db, record)["counts"]
    assert inconsistent["remaining"] is None and "check_balance" in inconsistent["reasons"]
    db.execute("UPDATE pharmacy_residual_items SET quantity=10 WHERE item_key=?", (row["item_key"],))
    use(db, actor, record, used, cancel=True)
    cancelled = read(db, record)
    item, = cancelled["counts"]
    assert item["remaining"] == 8 and item["uses"][0]["cancelled_by"] == actor
    count(db, actor, record, 4, counted_at="2026-01-09T09:00")
    recounted = read(db, record)
    old, new = recounted["counts"]
    assert "recounted" in old["reasons"] and old["remaining"] is None and new["remaining"] == 4
    assert len({r["revision"] for r in (initial, measured, active, cancelled, recounted)}) == 5
    assert read(db, record) == recounted


def test_half_units_references_and_missing_values(db):
    actor, patient = kit.staff_and_patient(db)
    record = issue(db, actor, patient, drugs=[line("合成錠", usage="朝", days=7), line("合成錠", 2, usage="夕", days=7)])
    other = issue(db, actor, patient, institution="合成医院乙")
    before = read(db, record)
    count(db, actor, record, 6, drug_code="690000002")
    assert read(db, record) == before
    count(db, actor, record, 0.5, unit="包", reuse=False, counted_at="2026-01-08T09:00")
    item, = read(db, record)["counts"]
    assert item["candidate_lines"] == [1, 2] and item["remaining"] == 0.5
    assert set(item["reasons"]) == {"multiple_lines", "check_unit", "reuse_unconfirmed"}
    count(db, actor, record, 0, counted_at="2026-01-08T09:01")
    assert read(db, record)["counts"][-1]["remaining"] == 0
    count(db, actor, record, None, counted_at="2026-01-08T09:02")
    assert "not_measured" in read(db, record)["counts"][-1]["reasons"]
    count(db, actor, record, 1.1234567890123456, counted_at="2026-01-08T09:03")
    uncertain = read(db, record)["counts"][-1]
    assert "check_balance" in uncertain["reasons"] and uncertain["remaining"] is None
    last = count(db, actor, record, 3, counted_at="2026-01-08T09:04")
    api.write(db, "residual.save", {"item_key": last["item_key"], "expected_version": last["version"],
                                    "values": {"quantity": None}}, actor=actor)
    assert "cleared" in read(db, record)["counts"][-1]["reasons"]
    row = count(db, actor, record, 10, counted_at="2026-01-08T09:05")
    use(db, actor, other, row, amount=0.5)
    cross = read(db, record)["counts"][-1]
    assert cross["remaining"] == 9.5 and cross["uses"][0]["scope"] == "other_source"
    old = historical(db, {"patient_id": patient, "institution": "合成旧", "issued_on": "2026-01-01",
                          "lines": [{"drug_name": "合成薬旧", "days": 7}]}, actor=actor)
    count(db, actor, old, 2, drug_code="", code_system="")
    assert "name_only" in read(db, old)["counts"][0]["reasons"]


def test_two_reports_on_one_item_and_cancelled_visit(db):
    actor, patient = kit.staff_and_patient(db)
    record = issue(db, actor, patient)
    seen = visit(db, actor, patient)
    row = count(db, actor, record, 10, visit_id=seen["visit_id"])
    place(db, actor, seen, row, "self", "自宅")
    place(db, actor, seen, row, "facility", "施設")
    before = read(db, record)
    item, = before["counts"]
    assert item["remaining"] == 10
    assert {p["source"] for p in before["places"]} == {"self", "facility"}
    assert all(not p["witnessed"] and p["targets"][0]["item_key"] == item["item_key"] for p in before["places"])
    visits.update(db, kit.REGISTRY, seen["visit_id"], {"status": "cancelled"},
                  expected_version=seen["version"], actor=actor)
    after = read(db, record)
    assert before["revision"] != after["revision"]
    cancelled, = after["counts"]
    assert cancelled["remaining"] is None and "visit_cancelled" in cancelled["reasons"]
    assert all(p["stale"] for p in after["places"])


def test_patient_and_request_scope(db):
    actor, patient = kit.staff_and_patient(db)
    homecare_links.link(db, patient, 11, actor=actor)
    record = issue(db, actor, patient)
    seen = visit(db, actor, patient)
    api.write(db, "residual.check", {"expected_version": 0, "values": {
        "patient_id": patient, "visit_id": seen["visit_id"], "state": "unchecked"}}, actor=actor)
    before = read(db, record, allowed={11})
    declaration, = before["visits"]
    assert declaration["scope"] == "unknown" and declaration["state"] == "unchecked"
    other = issue(db, actor, kit.patient(db, actor)["patient_id"])
    count(db, actor, other, 10)
    assert read(db, record, allowed={11}) == before
    with pytest.raises(ValueError, match="project_not_allowed"):
        read(db, record, allowed={12})
    with pytest.raises(ValueError, match="not_found"):
        read(db, {**record, "prescription_id": other["prescription_id"]})
    with pytest.raises(ValueError, match="bad_request"):
        api.read(db, "residuals", {"part": "evidence", "patient": patient, "prescription": record["prescription_id"],
                                   "visit": seen["visit_id"]}, registry=kit.REGISTRY)


def test_later_visit_check_and_its_cancellation_change_only_the_count_basis_in_scope(db):
    actor, patient = kit.staff_and_patient(db)
    record = issue(db, actor, patient)
    saved = count(db, actor, record, 14, counted_at="2026-01-01T09:00")
    seen = visit(db, actor, patient)
    initial, = read(db, record)["counts"]
    api.write(db, "residual.check", {"expected_version": 0, "values": {
        "patient_id": patient, "visit_id": seen["visit_id"], "state": "none"}}, actor=actor)
    held, = read(db, record)["counts"]
    assert (held["quantity"], held["remaining"], held["available_after_reservations"]) == (14, 14, None)
    assert held["count_reasons"] == ["declared_none"] and held["related_visit_ids"] == [seen["visit_id"]]
    api.write(db, "residual.save", {"item_key": saved["item_key"], "expected_version": saved["version"],
                                    "values": {"note": "合成の注記"}}, actor=actor)
    count(db, actor, record, 9, drug_code="690000002")
    edited, = read(db, record)["counts"]
    assert edited["count_revision"] == held["count_revision"]
    visits.update(db, kit.REGISTRY, seen["visit_id"], {"status": "cancelled"},
                  actor=actor, expected_version=seen["version"])
    restored, = read(db, record)["counts"]
    assert restored["available_after_reservations"] == 14
    assert len({item["count_revision"] for item in (initial, held, restored)}) == 3
