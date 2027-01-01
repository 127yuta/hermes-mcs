"""実測時点・現物・移動の合成回帰。登録順、服用の予定日、全体回答を実測に使わない。"""
from decimal import Decimal

import pytest

import homecare_api
import homecare_store
import homecare_testkit as kit
import homecare_visits as visits
import pharmacy_api as api
import pharmacy_records_reports as reports
import pharmacy_residual_reservations as reservations
from test_pharmacy_residual_evidence import count, issue, read
from test_pharmacy_residual_uses import use


def visit(db, actor, patient, day="2026-01-08", **fields):
    return visits.create(db, kit.REGISTRY, dict(patient_id=patient, staff_id=actor, visit_date=day,
                         kind="pharmacy.home_visit", status="done", **fields), actor=actor)


def listing(db, patient, **query):
    before = db.total_changes
    result = api.read(db, "residuals", {"patient": patient, **query}, registry=kit.REGISTRY)
    assert db.total_changes == before
    return result


def latest(db, row):
    item, = listing(db, row["patient_id"], id=row["item_key"])["items"]
    return item


def take(db, actor, row, amount, stamp, **fields):
    return api.write(db, "residual.take-back", {
        "item_key": row["item_key"], "expected_version": row["version"], **fields,
        "values": {"taken_at": stamp, "taken_by": actor, "taken_quantity": amount,
                   "disposition": "kept_at_office", "disposition_to": "合成保管先"}}, actor=actor)["record"]


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("morning,afternoon", [(14, 0), (0, 14), (14, None)])
def test_actual_visit_intervals_replace_in_either_entry_order(db, reverse, morning, afternoon):
    actor, patient = kit.staff_and_patient(db)
    target = issue(db, actor, patient)
    am = visit(db, actor, patient, actual_start_time="09:00", actual_end_time="09:20")
    pm = visit(db, actor, patient, actual_start_time="15:00", actual_end_time="15:20")
    observations = [(am, morning), (pm, afternoon)]
    for seen, quantity in reversed(observations) if reverse else observations:
        count(db, actor, target, quantity, visit_id=seen["visit_id"])
    rows = {item["visit_id"]: item for item in listing(db, patient)["items"]}
    old, current = rows[am["visit_id"]], rows[pm["visit_id"]]
    assert old["counted_until"] == "2026-01-08T09:20"
    assert old["available_quantity"] is None and current["available_quantity"] == afternoon
    assert ("count_missing" if afternoon is None else "recounted") in old["count_reasons"]
    page = listing(db, patient, part="previsit")
    assert page["total"] == 1 and page["available_total"] == int(bool(afternoon))
    assert page["items"][0]["item_key"] == current["item_key"]
    if morning:
        with pytest.raises(ValueError, match="residual_recounted"):
            use(db, actor, old, target, used_quantity=1)
    if afternoon:
        assert use(db, actor, current, target, used_quantity=1)["record"]["remaining"] == 13


@pytest.mark.parametrize("times", [({}, {}), ({"actual_start_time": "09:00"}, {"actual_start_time": "15:00"}),
                                   ({"actual_start_time": "09:00", "actual_end_time": "15:00"},
                                    {"actual_start_time": "15:00", "actual_end_time": "16:00"})])
def test_plan_missing_end_and_touching_intervals_are_not_measurement_order(db, times):
    actor, patient = kit.staff_and_patient(db)
    target = issue(db, actor, patient)
    for start, fields in zip(("15:00", "09:00"), times, strict=True):
        seen = visit(db, actor, patient, start_time=start, **fields)
        count(db, actor, target, 14, visit_id=seen["visit_id"])
    result = listing(db, patient, part="previsit")
    assert result["total"] == 1 and result["available_total"] == 0
    assert len(result["items"][0]["related_item_keys"]) == 1
    for row in listing(db, patient)["items"]:
        assert row["recounted_on"] is None and "count_order" in row["count_reasons"]
        for op in ("preview", "use"):
            with pytest.raises(ValueError, match="residual_recounted"):
                use(db, actor, row, target, op, used_quantity=1)


def test_visit_time_correction_invalidates_only_the_affected_review(db):
    actor, patient = kit.staff_and_patient(db)
    target = issue(db, actor, patient)
    first = visit(db, actor, patient, actual_start_time="09:00", actual_end_time="09:20")
    second = visit(db, actor, patient, actual_start_time="15:00", actual_end_time="15:20")
    count(db, actor, target, 0, visit_id=first["visit_id"])
    current = count(db, actor, target, 14, visit_id=second["visit_id"])
    shown = use(db, actor, current, target, "preview", used_quantity=1)
    other = count(db, actor, target, 7, drug_code="690000002")
    assert latest(db, current)["count_revision"] == shown["count_revision"]
    visits.update(db, kit.REGISTRY, second["visit_id"], {"actual_start_time": "08:00", "actual_end_time": "08:30"},
                  expected_version=second["version"], actor=actor)
    assert latest(db, other)["count_revision"] == other["count_revision"]
    with pytest.raises(ValueError, match="version_conflict"):
        use(db, actor, current, target, used_quantity=1, count_revision=shown["count_revision"])
    with pytest.raises(ValueError, match="residual_recounted"):
        use(db, actor, current, target, used_quantity=1)


@pytest.mark.parametrize("uncoded_first", [False, True])
def test_code_and_name_in_one_visit_require_a_distinct_physical_reference(db, uncoded_first):
    actor, patient = kit.staff_and_patient(db)
    target = issue(db, actor, patient)
    seen = visit(db, actor, patient)
    name_only = dict(code_system="", drug_code="")
    first, second = (name_only, {}) if uncoded_first else ({}, name_only)
    row = count(db, actor, target, 14, visit_id=seen["visit_id"], **first)
    use(db, actor, row, target, used_quantity=14)
    with pytest.raises(ValueError, match="residual_duplicate") as conflict:
        line = target["lines"][0]
        values = dict(patient_id=patient, visit_id=seen["visit_id"], quantity=14, unit="錠",
                      drug_name=line["drug_name"], drug_code=line["drug_code"], code_system=line["code_system"])
        homecare_api.write(db, "pharmacy/residual.save", {"actor": actor, "values": {**values, **second}}, registry=kit.REGISTRY,
                           allowed=None, actor_context={"staff_id": actor, "resident": True, "auth_method": "session"})
    assert homecare_api.error_body(conflict.value)["residual_candidates"] == [
        {"item_key": row["item_key"], "version": latest(db, row)["version"]}]
    separate = count(db, actor, target, 0.5, visit_id=seen["visit_id"], stock_ref="合成別包", **second)
    assert separate["available_quantity"] == 0.5 and not separate["related_item_keys"]
    assert latest(db, row)["remaining"] == 0


def test_old_name_only_duplicate_is_not_merged_or_authorized(db):
    actor, patient = kit.staff_and_patient(db)
    target = issue(db, actor, patient)
    seen = visit(db, actor, patient)
    row = count(db, actor, target, 14, visit_id=seen["visit_id"])
    # 旧版では同一訪問でコードありと名称だけの二行を登録できた。
    db.execute("""INSERT INTO pharmacy_residual_items(patient_id,visit_id,drug_name,unit,quantity,reuse,
                  actor_staff_id,created_at,updated_at) SELECT patient_id,visit_id,drug_name,unit,quantity,reuse,
                  actor_staff_id,created_at,updated_at FROM pharmacy_residual_items WHERE item_key=?""", (row["item_key"],))
    evidence = read(db, target)
    assert len(evidence["counts"]) == 2
    for item in evidence["counts"]:
        assert item["quantity"] == 14 and item["available_quantity"] is None and "stock_unknown" in item["reasons"]
        with pytest.raises(ValueError, match="residual_recounted"):
            use(db, actor, item, target, used_quantity=1)


@pytest.mark.parametrize("late_link", [False, True])
@pytest.mark.parametrize("when,reason", [("2026-01-10T09:00", "stock_unknown"), (None, "movement_order"),
                                         ("2026-01-02T09:00", None)])
def test_name_then_code_then_rename_keeps_earlier_movements(db, late_link, when, reason):
    actor, patient = kit.staff_and_patient(db)
    target = issue(db, actor, patient)
    renamed = issue(db, actor, patient, name="合成薬B", institution="合成別医院")
    first = count(db, actor, target, 14, code_system="", drug_code="", counted_at="2026-01-01T09:00")
    used = use(db, actor, first, target, used_quantity=14, **({"used_at": when} if when else {}))["record"]
    if late_link:
        new = count(db, actor, renamed, 14, counted_at="2026-01-08T09:00")
        plan = use(db, actor, new, renamed, "preview", used_quantity=14)
    link = count(db, actor, target, 14, counted_at="2026-01-04T09:00")
    if late_link:
        with pytest.raises(ValueError, match="version_conflict"):
            use(db, actor, new, renamed, used_quantity=14, count_revision=plan["count_revision"])
    else:
        new = count(db, actor, renamed, 14, counted_at="2026-01-08T09:00")
    separate = count(db, actor, renamed, 14, stock_ref="合成別包")
    distinct = count(db, actor, renamed, 14, drug_code="690000002")
    current = latest(db, new)
    assert current["related_item_keys"] == [first["item_key"], link["item_key"]]
    assert latest(db, separate)["available_quantity"] == latest(db, distinct)["available_quantity"] == 14
    if reason:
        assert current["count_reasons"] == [reason] and current["available_quantity"] is None
        for op in ("preview", "use"):
            with pytest.raises(ValueError, match="residual_recounted"):
                use(db, actor, new, renamed, op, used_quantity=14)
        with pytest.raises(ValueError, match="residual_recounted"):
            take(db, actor, new, 14, "2026-01-11T09:00")
    else:
        assert current["available_quantity"] == 14
    use(db, actor, used, target, "cancel-use", reason="合成訂正")
    restored = latest(db, new)
    assert restored["count_revision"] != current["count_revision"] and restored["available_quantity"] == 14


@pytest.mark.parametrize("when,available", [(None, None), ("2026-01-02T12:00", 14), ("2026-01-10T12:00", 0)])
def test_recount_is_not_a_second_supply_and_cancellation_does_not_add_stock(db, when, available):
    actor, patient = kit.staff_and_patient(db)
    target = issue(db, actor, patient)
    later = issue(db, actor, patient, institution="合成別医院")
    first = count(db, actor, target, 14, counted_at="2026-01-01T09:00")
    used = use(db, actor, first, target, used_quantity=14, **({"used_at": when} if when else {}))["record"]
    new = count(db, actor, target, 14, counted_at="2026-01-08T09:00")
    assert new["available_quantity"] == available and new["remaining"] == 14
    if not available:
        with pytest.raises(ValueError, match="residual_recounted|invalid_fields"):
            use(db, actor, new, later, used_quantity=1)
    else:
        assert use(db, actor, new, later, "preview", used_quantity=14)["plan"]["used_quantity"] == 14
    use(db, actor, used, target, "cancel-use", reason="合成訂正")
    current = latest(db, new)
    assert current["available_quantity"] == 14 and current["count_revision"] != new["count_revision"]
    with pytest.raises(ValueError, match="version_conflict"):
        use(db, actor, new, later, used_quantity=1, count_revision=new["count_revision"])


@pytest.mark.parametrize("when,amount,available", [("2026-01-07T10:00", 4, 14),
                                                   ("2026-01-09T10:00", 14, 0),
                                                   ("2026-01-09T10:00", 4.5, 9.5)])
def test_take_from_old_row_rechecks_latest_measurement_and_preview(db, when, amount, available):
    actor, patient = kit.staff_and_patient(db)
    target = issue(db, actor, patient)
    old = count(db, actor, target, 14, counted_at="2026-01-01T09:00")
    new = count(db, actor, target, 14, counted_at="2026-01-08T09:00")
    plan = use(db, actor, new, target, "preview", used_quantity=1)
    with pytest.raises(ValueError, match="version_conflict"):
        take(db, actor, old, amount, when, count_revision=old["count_revision"])
    taken = take(db, actor, old, amount, when)
    assert taken["taken_quantity"] == amount and taken["recounted_on"] == "2026-01-08"
    assert taken["later_counts"] == [{"item_key": new["item_key"], "visit_id": None, "visit_date": None,
                                      "counted_at": "2026-01-08T09:00"}]
    row = latest(db, new)
    assert (row["quantity"], row["remaining"], row["available_quantity"]) == (14, 14, available)
    assert listing(db, patient, part="previsit")["items"][0]["available_quantity"] == available
    with pytest.raises(ValueError, match="version_conflict"):
        use(db, actor, new, target, used_quantity=1, count_revision=plan["count_revision"])
    if available < 14:
        with pytest.raises(ValueError, match="invalid_fields"):
            use(db, actor, new, target, used_quantity=14)
    if available:
        assert use(db, actor, row, target, used_quantity=available)["record"]["available_quantity"] == 0


def test_take_after_use_on_another_row_cannot_overdraw(db):
    actor, patient = kit.staff_and_patient(db)
    target = issue(db, actor, patient)
    old = count(db, actor, target, 14, counted_at="2026-01-01T09:00")
    new = count(db, actor, target, 14, counted_at="2026-01-08T09:00")
    use(db, actor, new, target, used_quantity=14)
    with pytest.raises(ValueError, match="residual_recounted"):
        take(db, actor, old, 1, "2026-01-09T09:00")
    assert latest(db, old)["taken_at"] is None


def test_new_none_unchecked_and_recount_keep_the_original_quantity(db):
    actor, patient = kit.staff_and_patient(db)
    target = issue(db, actor, patient)
    old = count(db, actor, target, 14, counted_at="2026-01-01T09:00")
    seen = visit(db, actor, patient)
    for version, state, reason in [(0, "none", "declared_none"), (1, "unchecked", "unchecked")]:
        api.write(db, "residual.check", {"expected_version": version, "values": {
            "patient_id": patient, "visit_id": seen["visit_id"], "state": state}}, actor=actor)
        current = latest(db, old)
        assert current["quantity"] == 14 and current["available_quantity"] is None
        assert reason in current["count_reasons"] and seen["visit_id"] in current["related_visit_ids"]
        shown, = listing(db, patient, part="previsit")["items"]
        assert shown["review_visits"] == [dict(visit_id=seen["visit_id"], visit_date=seen["visit_date"], reason=reason)]
        with pytest.raises(ValueError, match="residual_recounted"):
            use(db, actor, old, target, used_quantity=1)
    new = count(db, actor, target, 4, counted_at="2026-01-09T09:00")
    assert use(db, actor, new, target, used_quantity=4)["record"]["remaining"] == 0
    page = listing(db, patient, part="previsit")
    assert page["total"] == 1 and page["available_total"] == 0
    assert page["items"][0]["used_quantity"] == 4 and page["items"][0]["quantity"] == 4


def test_report_draft_confirmation_conflict_and_correction(db):
    actor, patient = kit.staff_and_patient(db)
    target = issue(db, actor, patient)
    old = count(db, actor, target, 14, counted_at="2026-01-01T09:00")
    seen = visit(db, actor, patient)
    values = dict(patient_id=patient, visit_id=seen["visit_id"], leftover_none=True, patient_specific="合成の確認")
    with homecare_store.transaction(db):
        report = reports.create_tx(db, values, actor=actor)
    assert latest(db, old)["count_revision"] == old["count_revision"]
    with homecare_store.transaction(db):
        reports.confirm_tx(db, kit.REGISTRY, report["record_id"], actor=actor, expected_version=1)
    assert latest(db, old)["count_reasons"] == ["declared_none"]
    api.write(db, "residual.check", {"expected_version": 0, "values": {
        "patient_id": patient, "visit_id": seen["visit_id"], "state": "unchecked"}}, actor=actor)
    assert latest(db, old)["count_reasons"] == ["declaration_conflict"]
    with homecare_store.transaction(db):
        reports.correct_tx(db, report["record_id"], dict(values, leftover_none=False),
                           actor=actor, expected_version=2, reason="合成訂正")
    assert latest(db, old)["count_reasons"] == ["unchecked"]
    visits.update(db, kit.REGISTRY, seen["visit_id"], {"status": "cancelled"}, actor=actor,
                  expected_version=seen["version"])
    current = latest(db, old)
    assert current["available_quantity"] == 14 and current["count_revision"] != old["count_revision"]


def test_no_visit_no_timestamp_is_not_ranked_by_save_order(db):
    actor, patient = kit.staff_and_patient(db)
    target = issue(db, actor, patient)
    first = count(db, actor, target, 0)
    second = count(db, actor, target, 14)
    assert latest(db, first)["count_reasons"] == second["count_reasons"] == ["count_order"]
    with pytest.raises(ValueError, match="residual_recounted"):
        use(db, actor, second, target, used_quantity=1)
    assert listing(db, patient, part="previsit-count")["available_total"] == 0


def test_distinct_packages_survive_paging_and_a_late_take_before_an_already_used_recount(db):
    actor, patient = kit.staff_and_patient(db)
    target = issue(db, actor, patient)
    old = count(db, actor, target, 14, counted_at="2026-01-01T09:00")
    new = count(db, actor, target, 14, counted_at="2026-01-08T09:00")
    use(db, actor, new, target, used_quantity=14)
    take(db, actor, old, 4, "2026-01-05T09:00")
    for number in range(6):
        count(db, actor, target, 1, stock_ref=f"合成別包{number}")
    page = listing(db, patient, part="previsit")
    summary = listing(db, patient, part="previsit-count")
    tail = listing(db, patient, part="previsit", before=page["items"][-1]["item_key"])
    assert page["revision"] == summary["revision"] == tail["revision"]
    assert page["total"] == summary["total"] == tail["total"] == 7
    assert page["available_total"] == summary["available_total"] == tail["available_total"] == 6
    assert len(page["items"]) == 5 and page["more"] and not tail["more"]
    assert tail["items"][-1]["item_key"] == new["item_key"]
    assert tail["items"][-1]["remaining"] == 0


def test_changed_basis_requires_the_same_quantity_to_be_reconfirmed(db):
    actor, patient = kit.staff_and_patient(db)
    target = issue(db, actor, patient)
    row = count(db, actor, target, 0.5)
    body = {"item_key": row["item_key"], "expected_version": row["version"]}
    for values in ({"drug_code": "690000002"}, {"unit": "包", "quantity": 0.5, "quantity_confirmed": 1},
                   {"counted_at": "2026-01-08T25:99"}, {"stock_ref": "合成別包"}):
        with pytest.raises(ValueError, match="invalid_fields"):
            api.write(db, "residual.save", {**body, "values": values}, actor=actor)
    edited = api.write(db, "residual.save", {**body, "values": {"note": "合成の注記"}}, actor=actor)["record"]
    assert edited["count_revision"] == row["count_revision"]
    confirmed = api.write(db, "residual.save", {**body, "expected_version": edited["version"], "values": {
        "quantity": 0.5, "unit": "包", "quantity_confirmed": True}}, actor=actor)["record"]
    assert confirmed["count_revision"] != row["count_revision"] and confirmed["quantity"] == 0.5


def test_visit_readback_has_the_visit_edition_and_autosave_does_not_edit_history(db):
    actor, patient = kit.staff_and_patient(db)
    target = issue(db, actor, patient)
    seen = visit(db, actor, patient)
    old = count(db, actor, target, 14, visit_id=seen["visit_id"])
    state = listing(db, patient, visit=seen["visit_id"])["check"]
    assert state["visit_version"] == seen["version"] and state["visit_cancelled"] is False
    count(db, actor, target, 0, counted_at="2026-01-09T09:00")
    body = dict(item_key=old["item_key"], expected_version=old["version"],
                expected_visit_version=seen["version"], values={"quantity": 7})
    with pytest.raises(ValueError, match="residual_recounted"):
        api.write(db, "residual.save", body, actor=actor)
    cancelled = visits.update(db, kit.REGISTRY, seen["visit_id"], {"status": "cancelled"},
                              expected_version=seen["version"], actor=actor)
    state = listing(db, patient, visit=seen["visit_id"])["check"]
    assert state["visit_version"] == cancelled["version"] and state["visit_cancelled"] is True
    with pytest.raises(ValueError, match="visit_cancelled"):
        api.write(db, "residual.save", dict(body, expected_visit_version=cancelled["version"]), actor=actor)
    assert latest(db, old)["quantity"] == 14


def test_list_and_previsit_subtract_the_same_reservations_once(db, monkeypatch):
    actor, patient = kit.staff_and_patient(db)
    target = issue(db, actor, patient)
    row = count(db, actor, target, 14.5)
    reserved = {row["item_key"]: Decimal("14.5")}
    calls = []

    def quantities(connection, pid, items, *, unconfirmed, destinations):
        assert not unconfirmed and not destinations
        assert connection is db and pid == patient
        calls.append([item["item_key"] for item in items])
        return reserved

    monkeypatch.setattr(reservations, "reserved_quantities", quantities)
    listed = latest(db, row)
    assert listed["remaining"] == listed["available_quantity"] == listed["reserved_quantity"] == 14.5
    assert listed["available_after_reservations"] == 0
    total = listing(db, patient, part="previsit-count")
    assert (total["total"], total["available_total"]) == (1, 0)
    reserved[row["item_key"]] = Decimal("14")
    first = listing(db, patient, part="previsit")
    assert first["revision"] != total["revision"] and first["available_total"] == 1
    item, = first["items"]
    assert item["available_after_reservations"] == item["available_quantity"] == 0.5
    assert item["remaining"] == 14.5 and item["used_quantity"] == 0
    assert calls == [[row["item_key"]]] * 3
