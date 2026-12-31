"""残薬活用の二重控除、薬の同一性、日数案と確定の分離。"""
from copy import deepcopy

import pytest

import homecare_links
import homecare_testkit as kit
import homecare_visits
import pharmacy_api
import pharmacy_inquiries
import pharmacy_prescriptions as rx
from homecare_store import transaction
from rx_testkit import historical, line


@pytest.fixture
def world(tmp_path):
    db = kit.connect(tmp_path / "ledger.db")
    actor = kit.first_staff(db)["staff_id"]
    clerk = kit.staff(db, actor)["staff_id"]
    pid = kit.patient(db, actor)["patient_id"]
    homecare_links.link(db, pid, 11, actor=actor)
    drug = line("合成薬A", days=7, amount="2", started_on="2026-12-10")
    record = rx.create(db, {"patient_id": pid, "issued_on": "2026-12-10", "lines": [drug]}, actor=actor)
    saved = pharmacy_api.write(db, "residual.save", {"values": {
        "patient_id": pid, "drug_name": "合成薬A", "quantity": 14, "unit": "錠", "reuse": True,
        "code_system": drug["code_system"], "drug_code": drug["drug_code"]}}, actor=clerk)["record"]
    yield db, actor, clerk, saved, record
    db.close()


def use(db, actor, row, record, op="use", allowed=None, **values):
    body = {"item_key": row["item_key"], "expected_version": row["version"],
            "prescription": record["prescription_id"], **values}
    if op != "cancel-use":
        body["prescription_version"] = record["version"]
    return pharmacy_api.write(db, "residual." + op, body, actor=actor, registry=kit.REGISTRY, allowed=allowed)


def _schedule(scope="line", number=1, status="confirmed", value=None, **period):
    target = {"scope": scope}
    if scope != "prescription":
        target["number"] = number
    item = {"kind": "schedule", "status": status, "origin": {"kind": "manual"}, "targets": [target], **period}
    if status == "confirmed":
        item["value"] = value or {"pattern": "weekdays", "weekdays": ["mon"]}
    return item


def _course(world, instructions, *, start="2027-01-04", days=15, amount="2", **fields):
    db, actor, _, row, _ = world
    drugs = [line(row["drug_name"], days=days, amount=amount, started_on=start, **fields),
             line("合成薬B", rp_no=2, days=15, amount="2", started_on=start, drug_code="690000002")]
    values = {"patient_id": row["patient_id"], "issued_on": "2027-01-04", "lines": drugs, "instructions": instructions}
    return rx.create(db, values, actor=actor, expected_digest=rx.draft(db, values)["digest"])


@pytest.mark.parametrize("scope", ["line", "rp", "prescription"])
def test_weekly_quantity_only_and_cancel(world, scope):
    db, actor, _, row, _ = world
    target = _course(world, [_schedule(scope, starts_on="2027-01-04", ends_on="2027-01-18")])
    key = target["prescription_id"]
    params = {"patient": row["patient_id"], "id": key, "residual": "1"}
    shown, = pharmacy_api.read(db, "prescriptions", params)["items"]
    assert shown["residual_day_reasons"] == ["schedule", "schedule" if scope == "prescription" else ""]
    before = db.total_changes
    plan = use(db, actor, row, target, "preview", used_quantity=6)["plan"]
    assert plan["suggested_days"] is plan["suggested_end"] is None
    for op in ("preview", "use"):
        with pytest.raises(ValueError, match="residual_days_unavailable"):
            use(db, actor, row, target, op, days=3)
    assert db.total_changes == before
    saved = use(db, actor, row, target, used_quantity=6)["record"]
    assert saved["remaining"] == 8
    entry, = saved["uses"]
    assert entry["suggested_days"] is entry["suggested_end"] is None
    recovered = use(db, actor, saved, target, "cancel-use", reason="合成の訂正")["record"]
    assert recovered["remaining"] == 14
    assert rx.prescription(db, key) == target


@pytest.mark.parametrize("item", [
    _schedule(status="conflict"), _schedule(status="unknown"), _schedule(status="omitted"),
    _schedule(value={"pattern": "every_other_day"}),
    _schedule(value={"pattern": "cycle", "on_days": 3, "off_days": 1, "cycles": 2, "phase": "on"}),
    _schedule(value={"pattern": "specific_dates", "dates": ["2027-01-04", "2027-01-07"]}),
    _schedule(value={"pattern": "daily"}, timings=["morning"]),
    _schedule(value={"pattern": "daily"}, starts_on="2027-01-05"),
    _schedule(value={"pattern": "daily", "dose_days": 7, "calendar_days": 15}),
    _schedule(value={"pattern": "daily", "quantity": {"meaning": "day", "basis": "product", "unit": "錠", "amount": "1"}}),
])
def test_unresolved_or_partial_course_never_supplies_consecutive_days(world, item):
    db, actor, _, row, _ = world
    target = _course(world, [item], timings=["morning", "evening"], per_day=2)
    plan = use(db, actor, row, target, "preview", used_quantity=6)["plan"]
    assert plan["suggested_days"] is plan["suggested_end"] is None
    with pytest.raises(ValueError, match="residual_days_unavailable"):
        use(db, actor, row, target, days=3)


@pytest.mark.parametrize("instructions", [
    [], [_schedule(status="none")], [_schedule(status="not_applicable")], [_schedule("rp", 2)],
    [_schedule(ends_on="2027-01-03")], [_schedule(starts_on="2027-01-19")],
    [_schedule(value={"pattern": "daily", "dose_days": 15, "calendar_days": 15})],
])
def test_only_applicable_schedules_exclude_daily_use_and_partial_doses_do_not_round(world, instructions):
    db, actor, _, row, _ = world
    target = _course(world, instructions)
    for args in ({"days": 3}, {"used_quantity": 6}):
        plan = use(db, actor, row, target, "preview", **args)["plan"]
        assert (plan["suggested_days"], plan["suggested_end"]) == (3, "2027-01-06")
    partial = use(db, actor, row, target, "preview", used_quantity=5)["plan"]
    assert partial["suggested_days"] is partial["suggested_end"] is None


@pytest.mark.parametrize("kind,text,allowed", [
    ("1", "漸減", False), ("3", "隔日", False), ("5", "指定曜日のみ", False),
    ("2", "一包化", True), ("4", "粉砕", True),
])
def test_ordinary_packaging_is_distinct_from_dosing_supplements(world, kind, text, allowed):
    db, actor, _, row, _ = world
    target = _course(world, [], supplements=[{"kind": kind, "text": text}])
    plan = use(db, actor, row, target, "preview", used_quantity=6)["plan"]
    assert plan["suggested_days"] == (3 if allowed else None)
    if not allowed:
        with pytest.raises(ValueError, match="residual_days_unavailable"):
            use(db, actor, row, target, days=3)


@pytest.mark.parametrize("basis,allowed", [("product", False), ("potency", True)])
def test_same_number_and_unit_do_not_prove_the_dose_basis(world, basis, allowed):
    db, actor, _, row, _ = world
    qty = {"meaning": "day", "amount": "2", "unit": "錠", "basis": basis}
    target = _course(world, [_schedule(value={"pattern": "daily", "quantity": qty})], potency="2")
    plan = use(db, actor, row, target, "preview", used_quantity=6)["plan"]
    assert plan["suggested_days"] == (3 if allowed else None)


def test_morning_exception_does_not_block_an_evening_only_line(world):
    db, actor, _, row, _ = world
    target = _course(world, [_schedule("prescription", timings=["morning"])], timings=["evening"], per_day=1)
    assert use(db, actor, row, target, days=3)["record"]["remaining"] == 8


@pytest.mark.parametrize("exception", [
    _schedule(starts_on="2027-01-11"),
    _schedule(value={"pattern": "specific_dates", "dates": ["2027-01-03", "2027-01-11"]}),
])
def test_days_stop_at_exception_and_do_not_substitute_the_issue_date(world, exception):
    db, actor, _, row, _ = world
    target = _course(world, [exception], days=5, amount="1")
    assert use(db, actor, row, target, "preview", days=5)["plan"]["suggested_end"] == "2027-01-08"
    with pytest.raises(ValueError, match="residual_days_unavailable"):
        use(db, actor, row, target, days=8)
    unknown = _course(world, [], start=None)
    plan = use(db, actor, row, unknown, "preview", days=3)["plan"]
    assert plan["suggested_days"] == 3 and plan["suggested_end"] is None


def test_changed_schedule_invalidates_preview_and_explicit_clear_restores_daily_use(world):
    db, actor, _, row, before = world
    key = before["prescription_id"]
    assert use(db, actor, row, before, "preview", days=3)["plan"]["suggested_days"] == 3

    def revise(current, instructions):
        values = {"lines": [line(days=7, amount="2", started_on="2026-12-10")],
                  "prep_groups": [], "mixes": [], "instructions": instructions}
        draft = rx.draft(db, values, prescription_id=key)
        return rx.update(db, key, values, expected_version=current["version"], actor=actor, expected_digest=draft["digest"])

    weekly = revise(before, [_schedule()])
    with pytest.raises(ValueError, match="version_conflict"):
        use(db, actor, row, before, days=3)
    with pytest.raises(ValueError, match="residual_days_unavailable"):
        use(db, actor, row, weekly, days=3)
    cleared = revise(weekly, [])
    assert "instructions" not in cleared
    assert use(db, actor, row, cleared, days=3)["record"]["remaining"] == 8


def test_unread_instruction_set_is_not_an_empty_edition(world, monkeypatch):
    db, actor, _, row, target = world
    monkeypatch.setattr(rx.instruction_store, "attach", lambda *args, **kwargs: None)
    before = db.total_changes
    for op in ("preview", "use"):
        with pytest.raises(ValueError, match="residual_days_unavailable"):
            use(db, actor, row, target, op, days=3)
    assert db.total_changes == before
    assert use(db, actor, row, target, "preview", used_quantity=6)["plan"]["suggested_days"] is None


@pytest.fixture
def limit_world(tmp_path):
    db = kit.connect(tmp_path / "ledger.db")
    actor = kit.first_staff(db)["staff_id"]
    clerk = kit.staff(db, actor)["staff_id"]
    pid = kit.patient(db, actor)["patient_id"]
    homecare_links.link(db, pid, 11, actor=actor)
    drug = line("合成薬A", days=28, amount="2", started_on="2027-01-04", ended_on="2027-01-31")
    record = rx.create(db, {"patient_id": pid, "issued_on": "2027-01-04", "lines": [drug]}, actor=actor)
    saved = pharmacy_api.write(db, "residual.save", {"values": {
        "patient_id": pid, "drug_name": "合成薬A", "quantity": 60, "unit": "錠", "reuse": True,
        "code_system": drug["code_system"], "drug_code": drug["drug_code"]}}, actor=clerk)["record"]
    yield db, actor, clerk, saved, record
    db.close()


@pytest.mark.parametrize("days,end", [(27, "2027-01-30"), (28, "2027-01-31")])
def test_days_within_the_confirmed_course_remain_valid(limit_world, days, end):
    db, actor, _, row, record = limit_world
    plan = use(db, actor, row, record, "preview", days=days)["plan"]
    assert (plan["used_quantity"], plan["suggested_days"], plan["suggested_end"]) == (2 * days, days, end)


@pytest.mark.parametrize("days", [29])
def test_days_beyond_the_confirmed_course_stop_without_a_write(limit_world, days):
    db, actor, _, row, record = limit_world
    before = db.total_changes
    for op in ("preview", "use"):
        with pytest.raises(ValueError, match="residual_amount_exceeds") as caught:
            use(db, actor, row, record, op, days=days)
        assert caught.value.fields == ["days"]
        assert caught.value.comparison == {"limit_days": 28, "limit_quantity": 56.0, "unit": "錠", "basis": "course"}
    assert db.total_changes == before
    current, = pharmacy_api.read(db, "residuals", {"patient": row["patient_id"]})["items"]
    assert current["remaining"] == 60 and not current["uses"]


@pytest.mark.parametrize("amount,days,end", [(55.5, None, None), (56, 28, "2027-01-31")])
def test_decimal_quantity_at_or_below_the_confirmed_course_is_not_rounded(limit_world, amount, days, end):
    db, actor, _, row, record = limit_world
    plan = use(db, actor, row, record, "preview", used_quantity=amount)["plan"]
    assert (plan["used_quantity"], plan["suggested_days"], plan["suggested_end"]) == (amount, days, end)


@pytest.mark.parametrize("amount", [56.5, 59])
def test_quantity_beyond_the_confirmed_course_stops_without_a_write(limit_world, amount):
    db, actor, _, row, record = limit_world
    before = db.total_changes
    for op in ("preview", "use"):
        with pytest.raises(ValueError, match="residual_amount_exceeds") as caught:
            use(db, actor, row, record, op, used_quantity=amount)
        assert caught.value.fields == ["used_quantity"]
        assert caught.value.comparison["limit_quantity"] == 56.0
    assert db.total_changes == before
    current, = pharmacy_api.read(db, "residuals", {"patient": row["patient_id"]})["items"]
    assert current["remaining"] == 60 and not current["uses"]


def test_full_confirmed_quantity_leaves_the_excess_and_cancel_restores_it_once(limit_world):
    db, actor, _, row, record = limit_world
    used = use(db, actor, row, record, used_quantity=56)["record"]
    assert used["remaining"] == 4 and used["uses"][0]["suggested_days"] == 28
    reverted = use(db, actor, used, record, "cancel-use", reason="合成の訂正")["record"]
    assert reverted["remaining"] == 60
    assert len(reverted["uses"]) == 1 and reverted["uses"][0]["cancelled_at"] is not None


def test_a_plainly_shortened_course_has_its_own_lower_limit(limit_world):
    db, actor, clerk, row, _ = limit_world
    shortened = line("合成薬A", days=21, amount="2", started_on="2027-01-04", ended_on="2027-01-24")
    target = rx.create(db, {"patient_id": row["patient_id"], "issued_on": "2027-01-04", "lines": [shortened]}, actor=actor)
    assert use(db, actor, row, target, "preview", used_quantity=42)["plan"]["suggested_days"] == 21
    with pytest.raises(ValueError, match="residual_amount_exceeds"):
        use(db, actor, row, target, used_quantity=42.5)


def test_use_rejects_mismatched_units_without_deducting(world):
    db, actor, clerk, row, record = world
    changed = pharmacy_api.write(db, "residual.save", {"item_key": row["item_key"], "expected_version": row["version"],
                                                       "values": {"unit": "包"}}, actor=clerk)["record"]
    with pytest.raises(ValueError, match="invalid_fields"):
        use(db, actor, changed, record, used_quantity=1)
    current, = pharmacy_api.read(db, "residuals", {"patient": row["patient_id"]})["items"]
    assert current["remaining"] == 14 and current["unit"] == "包" and not current["uses"]


@pytest.mark.parametrize("days", [6, 7])
def test_use_once_even_with_two_receipts_and_separate_confirmation(world, days):
    db, actor, clerk, row, record = world
    pid = row["patient_id"]
    rid = record["prescription_id"]
    for channel in ("fax", "original"):
        receipt = pharmacy_api.write(db, "receipt.record", {"values": {
            "patient_id": pid, "channel": channel, "received_at": "2026-12-10T09:00"}}, actor=clerk)["record"]
        pharmacy_api.write(db, "receipt.link", {"id": receipt["receipt_id"], "expected_version": 1,
                                              "prescription": rid}, actor=clerk)
    record = rx.prescription(db, rid)
    changes = db.total_changes
    plan = use(db, actor, row, record, "preview", days=days)["plan"]
    assert plan["suggested_days"] == days and plan["suggested_end"] == f"2026-12-{9 + days}"
    assert db.total_changes == changes
    used = use(db, actor, row, record, used_quantity=2 * days)["record"]
    assert used["remaining"] == 14 - 2 * days
    with pytest.raises(ValueError, match="version_conflict"):
        use(db, actor, row, record, days=days)
    with pytest.raises(ValueError, match="residual_duplicate"):
        use(db, actor, used, record, used_quantity=1)
    with pytest.raises(ValueError, match="bad_transition"):
        pharmacy_api.write(db, "residual.remove", {"item_key": used["item_key"], "expected_version": used["version"],
                                                  "reason": "合成"}, actor=clerk)
    assert rx.prescription(db, rid) == record
    with pytest.raises(ValueError, match="invalid_fields"):
        use(db, actor, used, record, "cancel-use", reason="")
    reverted = use(db, actor, used, record, "cancel-use", reason="合成の訂正")["record"]
    assert reverted["remaining"] == 14 and reverted["uses"][0]["cancelled_by"] == actor
    corrected = use(db, actor, reverted, record, used_quantity=3)["record"]
    assert corrected["remaining"] == 11 and corrected["uses"][0]["suggested_days"] is None
    with pytest.raises(ValueError, match="pharmacist_required"):
        rx.confirm_periods(db, rid, expected_version=record["version"], actor=clerk, registry=kit.REGISTRY)
    assert rx.confirm_periods(db, rid, expected_version=record["version"], actor=actor,
                              registry=kit.REGISTRY)["period_confirmed_by"] == actor


def test_reject_wrong_scope_drug_version_amount_and_actor(world):
    db, actor, clerk, row, record = world
    with pytest.raises(ValueError, match="pharmacist_required"):
        use(db, clerk, row, record, used_quantity=2)
    with pytest.raises(ValueError, match="project_not_allowed"):
        use(db, actor, row, record, allowed={12}, used_quantity=2)
    with pytest.raises(ValueError, match="version_conflict"):
        use(db, actor, row, {**record, "version": 2}, days=1)
    for amount in (0, -1, 15, True, float("nan")):
        with pytest.raises(ValueError, match="invalid_fields"):
            use(db, actor, row, record, used_quantity=amount)
    foreign = kit.patient(db, actor, name="合成 乙")["patient_id"]
    for patient in (foreign, row["patient_id"]):
        target = historical(db, {"patient_id": patient, "issued_on": "2026-12-11",
                            "lines": [{"drug_name": "合成薬A", "code_system": "synthetic", "drug_code": "B"}]}, actor=actor)
        with pytest.raises(ValueError, match="invalid_fields"):
            use(db, actor, row, target, used_quantity=1)
    disabled = pharmacy_api.write(db, "residual.save", {"item_key": row["item_key"], "expected_version": 1,
                                                       "values": {"reuse": False}}, actor=clerk)["record"]
    with pytest.raises(ValueError, match="bad_transition"):
        use(db, actor, disabled, record, used_quantity=1)


def test_name_fallback_without_daily_quantity_has_no_plan(world):
    db, actor, clerk, row, _ = world
    pid = row["patient_id"]
    old = historical(db, {"patient_id": pid, "issued_on": "2026-12-11", "lines": [{"drug_name": "合成薬B"}]}, actor=actor)
    saved = pharmacy_api.write(db, "residual.save", {"values": {
        "patient_id": pid, "drug_name": "合成薬B", "quantity": 3, "unit": "錠", "reuse": True}}, actor=clerk)["record"]
    with pytest.raises(ValueError, match="invalid_fields"):
        use(db, actor, saved, old, days=1)
    assert use(db, actor, saved, old, used_quantity=1)["record"]["uses"][0]["suggested_days"] is None


def test_name_only_match_never_converts_days_but_keeps_quantity_and_cancel(world):
    db, actor, clerk, _, record = world
    pid = record["patient_id"]
    saved = pharmacy_api.write(db, "residual.save", {"values": {
        "patient_id": pid, "drug_name": "合成薬A", "quantity": 6, "unit": "錠", "reuse": True}}, actor=clerk)["record"]
    for op in ("preview", "use"):
        with pytest.raises(ValueError, match="residual_days_unavailable"):
            use(db, actor, saved, record, op, days=3)
    plan = use(db, actor, saved, record, "preview", used_quantity=6)["plan"]
    assert plan["suggested_days"] is plan["suggested_end"] is None
    used = use(db, actor, saved, record, used_quantity=6)["record"]
    assert used["remaining"] == 0
    entry, = used["uses"]
    assert entry["suggested_days"] is entry["suggested_end"] is None
    recovered = use(db, actor, used, record, "cancel-use", reason="合成の訂正")["record"]
    assert recovered["remaining"] == 6


def test_adding_a_product_code_does_not_let_a_recount_charge_the_same_prescription_again(world):
    db, actor, clerk, row, _ = world
    pid = row["patient_id"]
    drug = "合成薬B"
    old = historical(db, {"patient_id": pid, "issued_on": "2026-12-11", "lines": [{"drug_name": drug}]}, actor=actor)
    values = {"patient_id": pid, "drug_name": drug, "quantity": 3, "unit": "錠", "reuse": True}
    saved = pharmacy_api.write(db, "residual.save", {"values": values}, actor=clerk)["record"]
    used = use(db, actor, saved, old, used_quantity=1)["record"]
    updated = rx.update(db, old["prescription_id"], {"lines": [line(drug, days=3)], "prep_groups": [], "mixes": []},
                        expected_version=old["version"], actor=actor)
    counted = pharmacy_api.write(db, "residual.save", {"values": {**values, "quantity": 2}}, actor=clerk)["record"]
    for op in ("preview", "use"):
        with pytest.raises(ValueError, match="residual_duplicate"):
            use(db, actor, counted, updated, op, used_quantity=1)
    assert db.execute("SELECT count(*) FROM pharmacy_residual_uses WHERE cancelled_at IS NULL").fetchone()[0] == 1
    use(db, actor, used, updated, "cancel-use", reason="合成の訂正")
    with pytest.raises(ValueError, match="residual_days_unavailable"):
        use(db, actor, counted, updated, "preview", days=1)
    reused = use(db, actor, counted, updated, used_quantity=1)["record"]
    assert reused["remaining"] == 1 and reused["uses"][0]["suggested_days"] is None


def test_two_coded_products_with_the_same_name_still_have_separate_balances(world):
    db, actor, clerk, row, record = world
    name = row["drug_name"]
    other = line(name, rp_no=2, days=7, drug_code="690000002")
    target = rx.update(db, record["prescription_id"],
                       {"lines": [line(name, days=7), other], "prep_groups": [], "mixes": []},
                       expected_version=record["version"], actor=actor)
    values = {key: row[key] for key in ("patient_id", "drug_name", "code_system", "quantity", "reuse", "unit")}
    second = pharmacy_api.write(db, "residual.save", {"values": {**values, "drug_code": other["drug_code"]}},
                                actor=clerk)["record"]
    assert use(db, actor, row, target, used_quantity=2)["record"]["remaining"] == 12
    assert use(db, actor, second, target, used_quantity=1)["record"]["remaining"] == 13


def test_recount_supersedes_without_visit_and_cannot_charge_same_rx_again(world):
    db, actor, clerk, row, record = world
    used = use(db, actor, row, record, days=1)["record"]
    values = {k: row[k] for k in ("patient_id", "drug_name", "code_system", "drug_code", "reuse", "unit")}
    newer = pharmacy_api.write(db, "residual.save", {"values": {**values, "quantity": 12}}, actor=clerk)["record"]
    latest, older = pharmacy_api.read(db, "residuals", {"patient": row["patient_id"]})["items"]
    assert older["recounted_on"] and not latest["recounted_on"]
    with pytest.raises(ValueError, match="residual_duplicate"):
        use(db, actor, newer, record, days=1)
    original = use(db, actor, used, record, "cancel-use", reason="合成の訂正")["record"]
    with pytest.raises(ValueError, match="residual_recounted"):
        use(db, actor, original, record, "preview", days=1)
    assert use(db, actor, newer, record, days=1)["record"]["remaining"] == 10


def test_multiple_rps_choose_one_and_compare_content(world):
    db, actor, _, row, record = world
    rid = record["prescription_id"]
    updated = rx.update(db, rid, {"lines": [line(rp_no=1, days=7, amount="2"), line(rp_no=2, days=7, amount="3")],
                                  "prep_groups": [], "mixes": []}, actor=actor, expected_version=1)
    for args in ({}, {"line_no": 3}, {"line_no": True}):
        with pytest.raises(ValueError, match="invalid_fields"):
            use(db, actor, row, updated, days=2, **args)
    saved = use(db, actor, row, updated, days=2, line_no=2)["record"]
    assert saved["remaining"] == 8
    entry, = saved["uses"]
    assert (entry["rp_no"], entry["line_no"]) == (2, 2)

    def changed():
        return pharmacy_api.read(db, "residuals", {"patient": row["patient_id"]})["items"][0]["uses"][0]["content_changed"]

    rx.update(db, rid, {"received_at": "2026-12-10T09:00"}, expected_version=2, actor=actor)
    assert not changed()
    rx.update(db, rid, {"prescription_kind": "temporary"}, expected_version=3, actor=actor)
    assert changed()


def test_newer_visit_wins_over_late_entry_and_removal_restores_previous(world):
    db, actor, clerk, row, record = world
    pharmacy_api.write(db, "residual.remove", {"item_key": row["item_key"], "expected_version": 1,
                                              "reason": "合成の訂正"}, actor=clerk)
    values = {k: row[k] for k in ("patient_id", "drug_name", "code_system", "drug_code", "quantity", "reuse", "unit")}

    def count(date):
        visit = homecare_visits.create(db, kit.REGISTRY, {"patient_id": row["patient_id"], "visit_date": date,
                                       "kind": "pharmacy.home_visit"}, actor=actor)
        return pharmacy_api.write(db, "residual.save", {"values": {**values, "visit_id": visit["visit_id"]}},
                                  actor=clerk)["record"]

    newer = count("2026-12-08")
    older = count("2026-12-01")
    listed, = pharmacy_api.read(db, "residuals", {"patient": row["patient_id"], "visit": older["visit_id"]})["items"]
    assert listed["recounted_on"] == "2026-12-08"
    with pytest.raises(ValueError, match="residual_recounted"):
        use(db, actor, older, record, days=1)
    pharmacy_api.write(db, "residual.remove", {"item_key": newer["item_key"], "expected_version": 1,
                                              "reason": "合成の訂正"}, actor=clerk)
    assert use(db, actor, older, record, days=1)["record"]["remaining"] == 12


@pytest.fixture
def visit_counts(world):
    db, actor, clerk, row, _ = world
    pid = row["patient_id"]
    pharmacy_api.write(db, "residual.remove", {"item_key": row["item_key"], "expected_version": 1,
                                              "reason": "合成の訂正"}, actor=clerk)
    values = {k: row[k] for k in ("patient_id", "drug_name", "code_system", "drug_code", "quantity", "reuse", "unit")}

    def visit(date):
        return homecare_visits.create(db, kit.REGISTRY, {"patient_id": pid, "visit_date": date,
                                      "kind": "pharmacy.home_visit"}, actor=actor)

    first_visit, second_visit = visit("2026-12-01"), visit("2026-12-08")
    older = pharmacy_api.write(db, "residual.save", {"values": {**values, "visit_id": first_visit["visit_id"]}},
                               actor=clerk)["record"]
    newer = pharmacy_api.write(db, "residual.save", {"values": {**values, "visit_id": second_visit["visit_id"]}},
                               actor=clerk)["record"]
    return older, newer, second_visit


def test_cancelled_visit_with_active_use_still_blocks_earlier_count_for_another_rx(world, visit_counts):
    db, actor, _, _, record = world
    older, newer, visit = visit_counts
    pid = older["patient_id"]
    other = rx.create(db, {"patient_id": pid, "issued_on": "2026-12-17",
                           "lines": [line(days=7, amount="2")]}, actor=actor)
    used = use(db, actor, newer, record, days=7)["record"]
    assert used["remaining"] == 0
    homecare_visits.update(db, kit.REGISTRY, visit["visit_id"], {"status": "cancelled"},
                           expected_version=visit["version"], actor=actor)

    def recounted_on():
        item, = pharmacy_api.read(db, "residuals", {"patient": pid, "id": older["item_key"]})["items"]
        return item["recounted_on"]

    assert recounted_on() == visit["visit_date"]
    assert pharmacy_api.read(db, "residuals", {"patient": pid, "part": "previsit"})["items"] == []
    for op in ("preview", "use"):
        with pytest.raises(ValueError, match="residual_recounted"):
            use(db, actor, older, other, op, days=7)
    use(db, actor, used, record, "cancel-use", reason="合成の訂正")
    assert recounted_on() is None
    reopened, = pharmacy_api.read(db, "residuals", {"patient": pid, "part": "previsit"})["items"]
    assert reopened["item_key"] == older["item_key"]
    assert use(db, actor, older, other, days=7)["record"]["remaining"] == 0


def test_cancelled_visit_does_not_recount_or_allow_use_or_new_links(world, visit_counts):
    db, actor, clerk, _, record = world
    older, newer, second_visit = visit_counts
    pid = older["patient_id"]
    existing_inquiry = pharmacy_api.write(db, "inquiry.save", {"values": {
        "patient_id": pid, "visit_id": second_visit["visit_id"], "kind": "proposal",
        "category": "residual", "content": "合成の提案"}}, actor=clerk)["record"]
    existing_check_visit = homecare_visits.create(db, kit.REGISTRY, {
        "patient_id": pid, "visit_date": "2026-12-09", "kind": "pharmacy.home_visit"}, actor=actor)
    pharmacy_api.write(db, "residual.check", {"expected_version": 0, "values": {
        "patient_id": pid, "visit_id": existing_check_visit["visit_id"], "state": "none"}}, actor=clerk)
    with pytest.raises(ValueError, match="residual_recounted"):
        use(db, actor, older, record, days=1)

    homecare_visits.update(db, kit.REGISTRY, second_visit["visit_id"], {"status": "cancelled"},
                           expected_version=second_visit["version"], actor=actor)
    homecare_visits.update(db, kit.REGISTRY, existing_check_visit["visit_id"], {"status": "cancelled"},
                           expected_version=existing_check_visit["version"], actor=actor)
    listed = {item["item_key"]: item for item in pharmacy_api.read(db, "residuals", {"patient": pid})["items"]}
    assert listed[newer["item_key"]]["visit_cancelled"] is True
    assert listed[older["item_key"]]["visit_cancelled"] is False and listed[older["item_key"]]["recounted_on"] is None
    with pytest.raises(ValueError, match="bad_transition"):
        use(db, actor, newer, record, "preview", days=1)
    with pytest.raises(ValueError, match="bad_transition"):
        use(db, actor, newer, record, days=1)
    assert use(db, actor, older, record, days=1)["record"]["remaining"] == 12

    # 取り消した訪問への新規の結び付けは受取・残薬・残薬の有無・照会のすべてで拒否する。
    cancelled_id = second_visit["visit_id"]
    with pytest.raises(ValueError, match="visit_cancelled"):
        pharmacy_api.write(db, "receipt.record", {"values": {
            "patient_id": pid, "channel": "visit_family", "received_at": "2026-12-08T10:00",
            "visit_id": cancelled_id}}, actor=clerk)
    with pytest.raises(ValueError, match="visit_cancelled"):
        pharmacy_api.write(db, "residual.save", {"values": {
            "patient_id": pid, "visit_id": cancelled_id, "drug_name": "合成薬B", "quantity": 2, "unit": "錠"}},
            actor=clerk)
    with pytest.raises(ValueError, match="visit_cancelled"):
        pharmacy_api.write(db, "residual.check", {"expected_version": 0, "values": {
            "patient_id": pid, "visit_id": cancelled_id, "state": "none"}}, actor=clerk)
    with pytest.raises(ValueError, match="visit_cancelled"):
        pharmacy_api.write(db, "inquiry.save", {"values": {
            "patient_id": pid, "visit_id": cancelled_id, "kind": "proposal",
            "category": "residual", "content": "合成の新規提案"}}, actor=clerk)

    # 既にある記録の同じ訪問のままの訂正・取消しは通る。
    edited = pharmacy_api.write(db, "residual.save", {"item_key": newer["item_key"], "expected_version": newer["version"],
                                "values": {"quantity": 10}}, actor=clerk)["record"]
    assert edited["quantity"] == 10
    rechecked = pharmacy_api.write(db, "residual.check", {"expected_version": 1, "values": {
        "patient_id": pid, "visit_id": existing_check_visit["visit_id"], "state": "unchecked"}}, actor=clerk)["record"]
    assert rechecked["state"] == "unchecked"
    edited_inquiry = pharmacy_api.write(db, "inquiry.save", {"id": existing_inquiry["inquiry_id"],
                                        "expected_version": existing_inquiry["version"],
                                        "values": {"patient_id": pid, "visit_id": cancelled_id, "kind": "proposal",
                                                   "category": "residual", "content": "合成の訂正提案"}}, actor=clerk)["record"]
    assert edited_inquiry["content"] == "合成の訂正提案"


@pytest.mark.parametrize("kind", ["regular", "temporary"])
def test_opening_the_outlook_does_not_repeat_or_change_a_residual_use(world, kind):
    db, actor, _, row, _ = world
    drug = {"days": 7, "amount": "2", "timings": ["morning"], "per_day": 1}
    values = {"patient_id": row["patient_id"], "issued_on": "2026-12-10", "institution": "合成医院",
              "lines": [line("合成薬A", started_on="2026-12-10", **drug)]}
    record = rx.create(db, values, actor=actor)
    used = use(db, actor, row, record, used_quantity=6)["record"]
    values = {**values, "issued_on": "2026-12-17", "prescription_kind": kind,
              "lines": [line("合成薬A", started_on="2026-12-17", **drug)]}
    draft, stored = deepcopy(values), list(db.iterdump())

    def preview(**opened):
        return pharmacy_api.write(db, "prescription.preview", {"values": values, **opened},
                                  actor=actor, registry=kit.REGISTRY)

    plain = preview()
    assert "next_regular_outlook" not in plain
    for _ in range(2):
        shown = preview(next_regular_outlook=True)
        outlook = shown.pop("next_regular_outlook")
        assert shown == plain
        item, = outlook["current"]
        assert (item["position"], item["drug_name"], item["timing"]) == (1, "合成薬A", "morning")
        if kind == "regular":
            assert (outlook["status"], outlook["expanded"]) == ("ready", True)
            assert item["text"] == "今回の朝は包装指定なし。次回は同じ構成なら包装指定なしが候補"
            detail, = outlook["details"]
            assert (detail["drug_name"], detail["label"], detail["period_confirmed"]) == (
                "合成薬A", "次回に照合する", False)
        else:
            assert (outlook["status"], outlook["expanded"], outlook["details"]) == ("temporary_only", False, None)
            assert item["text"] == "今回の朝は臨時・包装指定なし。次回の見通しは未判定"
    # 残薬の使用記録は1件のまま。見通しを開いても控除も処方も増えない。
    assert values == draft and list(db.iterdump()) == stored
    assert used["remaining"] == 8 and len(used["uses"]) == 1


def inquiry_write(db, actor, action, body):
    with transaction(db):
        return pharmacy_inquiries.write_tx(db, "inquiry." + action, body, actor=actor, registry=kit.REGISTRY)


def test_inquiry_linked_reflection_returns_the_existing_use_without_a_second_write(world):
    db, actor, _, row, original = world
    reflected = rx.create(db, {"patient_id": row["patient_id"], "issued_on": "2026-12-10", "institution": "合成反映先",
                               "lines": [line("合成薬A", days=5, amount="2", started_on="2026-12-10")]}, actor=actor)
    asked = inquiry_write(db, actor, "save", {"values": {
        "patient_id": row["patient_id"], "prescription_id": original["prescription_id"], "kind": "inquiry",
        "category": "residual", "target_drug": row["drug_name"], "content": "合成の照会", "rationale": "合成の理由",
        "to_whom": "合成先", "channel": "phone", "residual_item_key": row["item_key"]}})
    sent = inquiry_write(db, actor, "send", {"id": asked["inquiry_id"], "expected_version": asked["version"],
                                             "sent_at": "2026-12-10T08:00"})
    answered = inquiry_write(db, actor, "answer", {"id": sent["inquiry_id"], "expected_version": sent["version"],
                                                   "answered_at": "2026-12-10T09:00", "answer": "合成回答",
                                                   "answer_source": "合成先"})
    resolved = inquiry_write(db, actor, "resolve", {"id": answered["inquiry_id"], "expected_version": answered["version"],
                                                    "status": "reflected",
                                                    "reflected_prescription_id": reflected["prescription_id"]})

    used = use(db, actor, row, original, used_quantity=2)["record"]
    before = db.total_changes
    for op in ("preview", "use"):
        with pytest.raises(ValueError, match="residual_duplicate") as caught:
            use(db, actor, used, reflected, op, used_quantity=2)
        comparison = caught.value.comparison
        assert comparison["inquiry_ids"] == [resolved["inquiry_id"]]
        assert comparison["existing_uses"][0]["use_id"] == used["uses"][0]["use_id"]
    assert db.total_changes == before
    assert db.execute("SELECT count(*) FROM pharmacy_residual_uses WHERE cancelled_at IS NULL").fetchone()[0] == 1
    recovered = use(db, actor, used, original, "cancel-use", reason="合成の取消")["record"]
    assert recovered["remaining"] == 14
