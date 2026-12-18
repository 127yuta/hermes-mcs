"""統計の読取り: 台帳の数字を1面に — 完全合成。書込みがないことを確かめる。"""
import pytest

import homecare_api
import homecare_catalog
import homecare_records
import homecare_store
import homecare_visits

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def db(tmp_path):
    connection = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    yield connection
    connection.close()


@pytest.fixture
def world(tmp_path):
    db = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    actor = homecare_records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
                                    actor=None, registry=REGISTRY)["staff_id"]
    pid = homecare_records.create(db, "patient", {"name": "合成 患者", "phone": "0"}, actor=actor, registry=REGISTRY)["patient_id"]
    yield db, actor, pid
    db.close()


def _read(db, day="2026-01-12"):
    return homecare_api.read(db, "stats", {"day": day}, registry=REGISTRY, mcs_patients=list)


def test_empty_ledger_returns_zeroed_sections(db):
    result = _read(db)
    assert result["visits"]["month"]["total"] == 0
    assert result["patients"]["active"] == 0
    assert result["patients"]["no_next"] == 0
    assert result["patients"]["no_team"] == 0
    assert result["records"]["month_done"] == 0
    assert result["notices"]["open"] == 0
    assert result["date"] == "2026-01-12"


def test_record_counts_distinguish_unavailable_memos_from_no_memos(db, monkeypatch):
    import homecare_stats

    exists = homecare_stats._table_exists
    monkeypatch.setattr(homecare_stats, "_table_exists", lambda conn, table: table != "visit_memos" and exists(conn, table))
    records = _read(db)["records"]
    assert records["month_done"] == 0 and records["memo_written"] is None and records["memo_missing"] is None


def test_counts_follow_the_ledger(world):
    db, actor, pid = world
    day = "2026-01-12"  # 月曜
    homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                          "visit_date": day, "start_time": "10:00", "status": "done"}, actor=actor)
    homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.emergency_visit",
                                          "visit_date": day, "start_time": "14:00", "status": "planned"}, actor=actor)
    result = homecare_api.read(db, "stats", {"day": day}, registry=REGISTRY, mcs_patients=list)
    assert result["visits"]["today"]["done"] == 1
    assert result["visits"]["today"]["planned"] == 1
    assert result["visits"]["month"]["emergency_done"] == 0
    assert result["patients"]["active"] == 1
    assert result["patients"]["no_next"] == 0  # 当日の予定がある
    assert result["patients"]["no_team"] == 1  # 担当の登録がない
    load = {row["staff_id"]: row for row in result["staff_load"]["items"]}
    assert load[actor]["week_count"] == 2
    assert load[actor]["week_target"] == 40  # 平日5日 × 目安8件
    assert result["records"]["month_done"] == 1
    assert result["records"]["memo_missing"] == 1


def test_patient_holes_follow_team_and_visits(world):
    import homecare_team

    db, actor, pid = world
    day = "2026-01-12"
    result = homecare_api.read(db, "stats", {"day": day}, registry=REGISTRY, mcs_patients=list)
    assert (result["patients"]["no_next"], result["patients"]["no_team"]) == (1, 1)
    homecare_team.assign(db, REGISTRY, pid, actor, "pharmacy.primary_pharmacist", expected_assignments=[], actor=actor)
    homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                          "visit_date": day, "start_time": "10:00", "status": "planned"}, actor=actor)
    result = homecare_api.read(db, "stats", {"day": day}, registry=REGISTRY, mcs_patients=list)
    assert (result["patients"]["no_next"], result["patients"]["no_team"]) == (0, 0)


def test_memos_reduce_the_missing_count(world):
    db, actor, pid = world
    day = "2026-01-12"
    visit = homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                                  "visit_date": day, "start_time": "10:00", "status": "done"}, actor=actor)
    before = homecare_api.read(db, "stats", {"day": day}, registry=REGISTRY, mcs_patients=list)
    assert before["records"]["memo_missing"] == 1
    homecare_api.write(db, "visit_memo.add", {"actor": actor, "visit": visit["visit_id"], "body": "合成のメモ"},
                       registry=REGISTRY, allowed=set(), mcs_patients=list)
    after = homecare_api.read(db, "stats", {"day": day}, registry=REGISTRY, mcs_patients=list)
    assert after["records"]["memo_missing"] == 0
    assert after["records"]["memo_written"] == 1


def test_over_weekly_guide_flags_over_40(world):
    db, actor, pid = world
    for offset in range(6):
        day = f"2026-01-{12 + offset:02d}"
        for index in range(8):
            homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                                  "visit_date": day, "start_time": "10:00", "status": "planned"}, actor=actor)
    result = homecare_api.read(db, "stats", {"day": "2026-01-17"}, registry=REGISTRY, mcs_patients=list)
    flagged = result["staff_load"]["over_weekly_guide"]
    assert len(flagged) == 1 and flagged[0]["week_count"] == 48
    assert "請求" in result["staff_load"]["note"]


def test_stats_is_a_pure_read(world):
    db, actor, pid = world
    tables = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    before = {t: db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables}
    _read(db)
    after = {t: db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables}
    assert before == after

def test_week_spans_month_boundary_and_excludes_next_week(world):
    """月をまたぐ週: 月末側の訪問も週に数え、同じ月の翌週の予定は混ぜない。"""
    db, actor, pid = world
    for day in ("2025-12-30", "2026-01-01", "2026-01-06"):
        homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                              "visit_date": day, "start_time": "10:00", "status": "planned"}, actor=actor)
    result = homecare_api.read(db, "stats", {"day": "2026-01-01"}, registry=REGISTRY, mcs_patients=list)
    assert result["visits"]["week"]["total"] == 2  # 12/29週: 12/30 と 1/1
    assert result["visits"]["month"]["total"] == 2  # 1月: 1/1 と 1/6


def test_staff_load_counts_the_rest_of_the_week(world):
    """週の途中の読取りでも、残りの曜日に入っている予定は負荷に数える。"""
    db, actor, pid = world
    homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                          "visit_date": "2026-01-15", "start_time": "10:00", "status": "planned"},
                           actor=actor)
    result = homecare_api.read(db, "stats", {"day": "2026-01-12"}, registry=REGISTRY, mcs_patients=list)
    load = {row["staff_id"]: row for row in result["staff_load"]["items"]}
    assert load[actor]["week_count"] == 1


def test_staff_and_visit_gaps_share_a_fixed_number_of_reads(world):
    import homecare_availability

    db, actor, pid = world

    def measured_read():
        statements = []
        db.set_trace_callback(statements.append)
        try:
            result = _read(db)
        finally:
            db.set_trace_callback(None)
        return result, len(statements)

    _, initial = measured_read()
    other = homecare_records.create(db, "staff", {"name": "合成 職員"}, actor=actor, registry=REGISTRY)["staff_id"]
    with homecare_store.transaction(db):
        homecare_availability.set_tx(db, other, {**homecare_availability.DEFAULTS, "weekdays": "0,4", "daily_target": 3},
                                     expected_version=0, actor=actor)
    second = homecare_records.create(db, "patient", {"name": "合成 2", "phone": "0"},
                                     actor=actor, registry=REGISTRY)["patient_id"]
    for patient in (pid, second):
        homecare_visits.create(db, REGISTRY, {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit",
                                              "visit_date": "2025-12-29", "status": "done"}, actor=actor)
    for patient, status in ((pid, "cancelled"), (second, "planned")):
        homecare_visits.create(db, REGISTRY, {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit",
                                              "visit_date": "2026-01-12", "status": status}, actor=actor)

    result, expanded = measured_read()
    assert expanded == initial
    assert result["patients"]["no_next"] == 1
    assert {row["patient_id"]: row["has_planned"] for row in result["patients"]["stale"]} == {pid: False, second: True}
    load = {row["staff_id"]: row for row in result["staff_load"]["items"]}
    assert load[other]["week_target"] == 6
    assert load[actor]["week_count"] == 1
    assert result["visits"]["month"]["cancel_share"] == 1

