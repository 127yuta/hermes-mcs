"""Ledger notices: computed on read, acknowledgement suppresses the exact key until its date or a state change."""
import sqlite3
import time

import pytest

import homecare_catalog
import homecare_notices as notices
import homecare_records as records
from homecare_store import Conflict
import homecare_visits as visits

REGISTRY = homecare_catalog.registry(["pharmacy"])
TODAY = time.strftime("%Y-%m-%d", time.localtime())


def _setup(db):
    actor = records.create(db, "staff", {"name": "合成 職員", "qualifications": ["pharmacy.pharmacist"]},
                           actor=None, registry=REGISTRY)["staff_id"]
    patient = records.create(db, "patient", {"name": "合成 花子", "phone": "000"}, actor=actor, registry=REGISTRY)["patient_id"]
    return actor, patient


def test_patient_without_a_next_visit_is_listed_and_disappears_when_planned(db):
    actor, patient = _setup(db)
    listed = notices.listing(db, REGISTRY, TODAY)
    keys = [row["notice_id"] for row in listed["items"]]
    assert any(row.endswith(f"patient:{patient}") and "no_next_visit" in row for row in keys)
    assert listed["counts"]["high"] == 1 and listed["counts"]["normal"] == 0
    visits.create(db, REGISTRY, {"patient_id": patient, "kind": "pharmacy.home_visit", "visit_date": "2099-01-01",
                                 "start_time": "10:00"}, actor=actor)
    assert notices.listing(db, REGISTRY, TODAY)["items"] == []


def test_overdue_planned_visit_is_listed_per_visit(db):
    actor, patient = _setup(db)
    visit = visits.create(db, REGISTRY, {"patient_id": patient, "kind": "pharmacy.home_visit",
                                         "visit_date": "2020-01-01", "start_time": "10:00"}, actor=actor)
    listed = notices.listing(db, REGISTRY, TODAY)
    overdue = [row for row in listed["items"] if row["rule"] == "core.overdue_visit"]
    assert len(overdue) == 1 and overdue[0]["visit_id"] == visit["visit_id"]
    assert overdue[0]["priority"] == "normal" and overdue[0]["due"] == "2020-01-01"
    assert REGISTRY.visit_kinds["pharmacy.home_visit"] in overdue[0]["detail"]
    assert "pharmacy.home_visit" not in overdue[0]["detail"]
    # done or cancelled visits no longer count
    visits.update(db, REGISTRY, visit["visit_id"], {"status": "done", "staff_id": actor},
                  expected_version=1, actor=actor)
    assert [row for row in notices.listing(db, REGISTRY, TODAY)["items"] if row["rule"] == "core.overdue_visit"] == []


def test_ack_hides_the_exact_key_and_the_date_brings_it_back(db):
    actor, patient = _setup(db)
    key = f"core:core.no_next_visit:patient:{patient}"
    values = {"notice_id": key, "_registry": REGISTRY, "until": "2026-12-02"}
    notices.ack(db, {**values, "today": "2026-12-01"}, actor=actor)
    listed = notices.listing(db, REGISTRY, "2026-12-02", include_acked=True)
    assert listed["items"] == [] and len(listed["acked_items"]) == 1 and listed["counts"]["acked"] == 1
    with pytest.raises(Conflict, match="^version_conflict$"):
        notices.ack(db, {**values, "today": "2026-12-02"}, actor=actor)
    assert any(row["notice_id"] == key for row in notices.listing(db, REGISTRY, "2026-12-03")["items"])
    renewed = notices.ack(db, {**values, "today": "2026-12-03", "until": "2026-12-04"}, actor=actor)
    assert notices.live_acks(db, "2026-12-03")[key]["ack_id"] == renewed["ack_id"]


def test_staff_change_does_not_create_a_second_ack_or_disclose_an_out_of_scope_ack(db):
    actor, patient = _setup(db)
    other = records.create(db, "staff", {"name": "合成 交代"}, actor=actor, registry=REGISTRY)["staff_id"]
    key = f"core:core.no_next_visit:patient:{patient}"
    values = {"notice_id": key, "_registry": REGISTRY, "today": TODAY, "note": "合成の確認"}
    first = notices.ack(db, values, actor=actor)
    with pytest.raises(ValueError, match="^project_not_allowed$"):
        notices.ack(db, values, actor=other, patients=set())
    with pytest.raises(Conflict, match="^version_conflict$"):
        notices.ack(db, {**values, "note": "交代後の確認"}, actor=other, patients={patient})
    assert db.execute("SELECT count(*) FROM notice_acks").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM audit_events WHERE kind='notice.ack'").fetchone()[0] == 1
    assert notices.live_acks(db, TODAY)[key]["acked_by"] == actor
    notices.unack(db, first["ack_id"], actor=actor)
    again = notices.ack(db, values, actor=other)
    assert again["ack_id"] != first["ack_id"]
    notices.unack(db, again["ack_id"], actor=other)
    assert key not in notices.live_acks(db, TODAY)


def test_unack_brings_the_notice_back_and_nothing_is_deleted(db):
    actor, patient = _setup(db)
    key = f"core:core.no_next_visit:patient:{patient}"
    written = notices.ack(db, {"notice_id": key, "until": "2099-12-31", "_registry": REGISTRY, "today": TODAY}, actor=actor)
    notices.unack(db, written["ack_id"], actor=actor)
    assert any(row["notice_id"] == key for row in notices.listing(db, REGISTRY, TODAY)["items"])
    row = db.execute("SELECT unacked_at FROM notice_acks WHERE ack_id=?", (written["ack_id"],)).fetchone()
    assert row["unacked_at"] is not None
    kinds = [r["kind"] for r in db.execute("SELECT kind FROM audit_events ORDER BY at").fetchall()]
    assert "notice.ack" in kinds and "notice.unack" in kinds


def test_ack_requires_until_or_a_reason_and_a_live_notice(db):
    actor, patient = _setup(db)
    key = f"core:core.no_next_visit:patient:{patient}"
    with pytest.raises(records.InvalidFields):
        notices.ack(db, {"notice_id": key, "_registry": REGISTRY, "today": TODAY}, actor=actor)
    # reason alone is enough: the key carries the state it answers
    notices.ack(db, {"notice_id": key, "note": "家族と調整中", "_registry": REGISTRY, "today": TODAY}, actor=actor)
    with pytest.raises(ValueError, match="not_found"):
        notices.ack(db, {"notice_id": "core:core.overdue_visit:visit:99999", "until": "2099-01-01",
                         "_registry": REGISTRY, "today": TODAY}, actor=actor)
    with pytest.raises(ValueError, match="not_found"):
        notices.unack(db, 99999, actor=actor)


def test_query_count_does_not_grow_with_patients(db):
    actor = records.create(db, "staff", {"name": "合成 職員"}, actor=None, registry=REGISTRY)["staff_id"]
    for n in range(50):
        records.create(db, "patient", {"name": f"合成 {n}号", "phone": "000"}, actor=actor, registry=REGISTRY)
    small = _count_queries(db)
    for n in range(50, 300):
        records.create(db, "patient", {"name": f"合成 {n}号", "phone": "000"}, actor=actor, registry=REGISTRY)
    large = _count_queries(db)
    assert small == large


def _count_queries(db):
    statements = []
    db.set_trace_callback(statements.append)
    try:
        notices.listing(db, REGISTRY, TODAY)
    finally:
        db.set_trace_callback(None)
    return len(statements)


def test_api_routes_round_trip(db):
    import homecare_api
    actor, patient = _setup(db)
    key = f"core:core.no_next_visit:patient:{patient}"
    read = homecare_api.read(db, "notices", {}, registry=REGISTRY, mcs_patients=[])
    assert any(row["notice_id"] == key for row in read["items"])
    written = homecare_api.write(db, "notice.ack",
                                 {"actor": actor, "values": {"notice_id": key, "until": "2099-12-31"}}, registry=REGISTRY, allowed=None, mcs_patients=[])
    assert written["record"]["notice_key"] == key
    with pytest.raises(Conflict, match="^version_conflict$"):
        homecare_api.write(db, "notice.ack", {"actor": actor, "today": "2100-01-01",
                           "values": {"notice_id": key, "note": "合成の再確認"}},
                           registry=REGISTRY, allowed=None, mcs_patients=[])
    read = homecare_api.read(db, "notices", {"acked": "1"}, registry=REGISTRY, mcs_patients=[])
    assert read["items"] == [] and read["counts"]["acked"] == 1
    homecare_api.write(db, "notice.unack", {"actor": actor, "id": written["record"]["ack_id"]}, registry=REGISTRY, allowed=None, mcs_patients=[])
    assert any(row["notice_id"] == key for row in homecare_api.read(db, "notices", {}, registry=REGISTRY,
                                                                    mcs_patients=[])["items"])


def test_counts_are_rule_aggregates_without_patients_and_follow_the_staff_scope(db):
    actor, patient = _setup(db)
    records.create(db, "patient", {"name": "合成 次郎", "phone": "000"}, actor=actor, registry=REGISTRY)["patient_id"]
    out = notices.counts(db, REGISTRY, TODAY)
    assert out == [{"rule": "core.no_next_visit", "label": "次の訪問が決まっていない", "priority": "high", "count": 2}]
    assert all("patient" not in row and "patient_id" not in row for row in out)
    # the staff scope counts only the patients of the member's open care-team rows
    import homecare_team
    homecare_team.assign(db, REGISTRY, patient, actor, "pharmacy.primary_pharmacist", expected_assignments=[], actor=actor)
    mine = notices.counts(db, REGISTRY, TODAY, staff_id=actor)
    assert mine[0]["count"] == 1
    # an acked notice leaves the count
    key = f"core:core.no_next_visit:patient:{patient}"
    notices.ack(db, {"notice_id": key, "until": "2099-12-31", "_registry": REGISTRY, "today": TODAY}, actor=actor)
    assert notices.counts(db, REGISTRY, TODAY, staff_id=actor) == []


@pytest.mark.parametrize("error", [sqlite3.OperationalError, AttributeError, IndexError, OSError])
def test_a_failing_module_hook_is_named_instead_of_vanishing(db, error):
    """#1208: a module hook that raises must surface as unavailable — never fold into zero notices."""
    from types import SimpleNamespace

    def broken(conn, today):
        raise error("synthetic corruption")

    module = SimpleNamespace(name="nursing", label="訪問看護", visit_kinds={}, notices={},
                             api=SimpleNamespace(notices=broken), importers={})
    registry = SimpleNamespace(modules=[module], visit_kinds={})
    listed = notices.listing(db, registry, TODAY)
    assert listed["items"] == [], "core のお知らせが無い合成台帳"
    assert listed["unavailable"] == [{"module": "nursing", "label": "訪問看護"}], \
        "失敗は0件と区別して名前つきで返る"

    failed = []
    notices.counts(db, registry, TODAY, unavailable=failed)
    assert failed == listed["unavailable"], "counts でも同じ失敗が拾える"

    for missing in (None, {}, [None], [{"rule": "nursing.invalid"}]):
        module.api = SimpleNamespace(notices=lambda conn, today, result=missing: result)
        assert notices.listing(db, registry, TODAY)["unavailable"] == failed

    # 0件と失敗は別物: フックが直れば unavailable は消える
    module.api = SimpleNamespace(notices=lambda conn, today: [])
    assert "unavailable" not in notices.listing(db, registry, TODAY)


def test_a_working_module_hook_still_contributes_notices(db):
    """#1208: the failure surfacing must not disturb modules whose hook answers normally."""
    from types import SimpleNamespace
    module = SimpleNamespace(
        name="nursing", label="訪問看護", visit_kinds={},
        notices={"nursing.no_visit_plan": {"label": "訪問計画がありません", "priority": "normal"}},
        api=SimpleNamespace(notices=lambda conn, today: [
            {"rule": "nursing.no_visit_plan", "patient_id": 1, "key": "patient:1"}]),
        importers={})
    registry = SimpleNamespace(modules=[module], visit_kinds={})
    listed = notices.listing(db, registry, TODAY)
    assert [row["rule"] for row in listed["items"]] == ["nursing.no_visit_plan"]
    assert "unavailable" not in listed, "正常なモジュールで失敗の印は出ない"
    good = module.api.notices(db, TODAY)
    module.api = SimpleNamespace(notices=lambda conn, today: [*good, None])
    partial = notices.listing(db, registry, TODAY)
    assert partial["items"] == listed["items"]
    assert partial["unavailable"] == [{"module": "nursing", "label": "訪問看護"}]


def test_the_pharmacy_rules_are_listed_as_high_and_add_no_row(db):
    _setup(db)
    listed = notices.listing(db, REGISTRY, TODAY)
    declared = {code: rule["priority"] for code, rule in listed["rules"].items() if code.startswith("pharmacy.")}
    assert declared == dict.fromkeys(
        ("pharmacy.rx_overdue", "pharmacy.runout_before_visit", "pharmacy.rx_without_visit"), "high")
    assert {row["rule"] for row in listed["items"]} == {"core.no_next_visit"}
