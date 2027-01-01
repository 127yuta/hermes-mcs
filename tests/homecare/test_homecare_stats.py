"""統計の読取り: 台帳の数字を1面に — 完全合成。書込みがないことを確かめる。"""
import datetime
import sqlite3

import pytest

import homecare_api
import homecare_catalog
import homecare_modules
import homecare_stats
import homecare_store
import homecare_testkit
import homecare_visits
import homecare_visit_limits

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def world(db):
    return db, *homecare_testkit.staff_and_patient(db)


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


def test_urgent_visits_are_counted_by_declaration_not_by_spelling(world):
    db, actor, pid = world
    nursing = homecare_modules.Module(
        "nursing", "合成職種", visit_kinds={"nursing.sudden_call": "合成の急な訪問", "nursing.non_emergency": "合成の訪問"},
        urgent_kinds=("nursing.sudden_call",))
    registry = homecare_modules.Registry([homecare_catalog.AVAILABLE["pharmacy"], nursing])
    for kind in ("nursing.sudden_call", "nursing.non_emergency", "pharmacy.emergency_visit", "pharmacy.emergency_joint",
                 "pharmacy.home_visit"):
        homecare_visits.create(db, registry, {"patient_id": pid, "staff_id": actor, "kind": kind,
                                              "visit_date": "2026-01-12", "status": "done"}, actor=actor)
    month = homecare_stats.overview(db, registry, today="2026-01-12", now_hhmm="10:00")["visits"]["month"]
    assert month["done"] == 5 and month["emergency_done"] == 3


def test_task_overdue_counts_include_earlier_today_due_times(world):
    import homecare_stats
    import homecare_tasks

    db, actor, _pid = world
    day = "2026-01-12"
    made = {}
    for key, due_date, due_time in (
            ("earlier", day, "09:00"), ("timeless", day, ""), ("later", day, "11:00"), ("yesterday", "2026-01-11", "")):
        made[key] = homecare_tasks.create(db, {"title": f"合成タスク{key}", "assignee_staff_id": actor,
                                               "due_date": due_date, "due_time": due_time}, actor=actor)["task_id"]
    db.execute("UPDATE tenant_tasks SET status='in_progress' WHERE task_id IN (?,?)",
               (made["later"], made["yesterday"]))
    result = homecare_stats.overview(db, REGISTRY, today=day, now_hhmm="10:00")
    tasks = result["collaboration"]["tasks"]
    assert tasks["overdue"] == 2
    assignee = next(row for row in tasks["by_assignee"] if row["staff_id"] == actor)
    assert assignee["overdue"] == 2


def test_patient_holes_follow_team_and_visits(world):
    import homecare_team

    db, actor, pid = world
    day = "2026-01-12"
    result = homecare_api.read(db, "stats", {"day": day}, registry=REGISTRY, mcs_patients=list)
    assert (result["patients"]["no_next"], result["patients"]["no_team"]) == (1, 1)
    # The lists behind the counts name the same patients, so the screen can open each one.
    assert [row["patient_id"] for row in result["patients"]["no_next_patients"]] == [pid]
    assert [row["patient_id"] for row in result["patients"]["no_team_patients"]] == [pid]
    homecare_team.assign(db, REGISTRY, pid, actor, "pharmacy.primary_pharmacist", expected_assignments=[], actor=actor)
    homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                          "visit_date": day, "start_time": "10:00", "status": "planned"}, actor=actor)
    result = homecare_api.read(db, "stats", {"day": day}, registry=REGISTRY, mcs_patients=list)
    assert (result["patients"]["no_next"], result["patients"]["no_team"]) == (0, 0)
    assert result["patients"]["no_next_patients"] == result["patients"]["no_team_patients"] == []


def test_memos_reduce_the_missing_count(world):
    db, actor, pid = world
    day = "2026-01-12"
    visit = homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                                  "visit_date": day, "start_time": "10:00", "status": "done"}, actor=actor)
    before = homecare_api.read(db, "stats", {"day": day}, registry=REGISTRY, mcs_patients=list)
    assert before["records"]["memo_missing"] == 1
    homecare_api.write(db, "visit_memo.add", {"actor": actor, "visit": visit["visit_id"], "body": "合成のメモ"},
                       registry=REGISTRY, allowed=None, mcs_patients=list)
    after = homecare_api.read(db, "stats", {"day": day}, registry=REGISTRY, mcs_patients=list)
    assert after["records"]["memo_missing"] == 0
    assert after["records"]["memo_written"] == 1


@pytest.mark.parametrize("staff_count", [0, 128])
def test_staff_load_reads_availability_without_per_staff_queries(db, staff_count):
    with homecare_store.transaction(db):
        db.executemany("INSERT INTO staff(name,created_at,updated_at) VALUES(?,1,1)",
                       ((f"合成{i}",) for i in range(staff_count)))
        db.execute("INSERT INTO staff_availability(staff_id,weekdays,daily_target) "
                   "SELECT staff_id,'1,3',5 FROM staff WHERE staff_id%2=0")
    queries = []
    db.set_trace_callback(queries.append)
    try:
        load = homecare_stats._staff_load(db, REGISTRY, datetime.date(2026, 5, 31))
    finally:
        db.set_trace_callback(None)
    assert len(load["items"]) == staff_count
    assert all(row["week_target"] == (40 if row["staff_id"] % 2 else 10) for row in load["items"])
    # 負荷の週、薬局の週、稼働設定を含む在籍職員の一覧。
    assert sum(sql.lstrip().upper().startswith("SELECT") for sql in queries) == 3


def test_staff_load_uses_defaults_only_for_missing_availability(db):
    missing = homecare_testkit.old_row(db, "staff", name="合成B")
    empty = homecare_testkit.old_row(db, "staff", name="合成A")
    saved = homecare_testkit.old_row(db, "staff", name="合成A")
    inactive = homecare_testkit.old_row(db, "staff", name="合成C", active=0)
    db.executemany("INSERT INTO staff_availability(staff_id,weekdays,daily_target) VALUES(?,?,?)",
                   [(empty, "", 8), (saved, "0,0,,bad", 3.5), (inactive, "1,2", 4)])
    items = _read(db)["staff_load"]["items"]
    assert [row["name"] for row in items] == ["合成A", "合成A", "合成B"]
    # 保存済みの曜日は空要素だけを除き、重複もそのまま数える。
    assert {row["staff_id"]: row["week_target"] for row in items} == {missing: 40, empty: 0, saved: 10.5}


@pytest.mark.parametrize("weekdays,daily_target,error", [(None, 6, AttributeError), ("1,4", None, TypeError)])
def test_staff_load_does_not_default_nulls_in_saved_availability(db, weekdays, daily_target, error):
    staff_id = homecare_testkit.old_row(db, "staff", name="合成")
    # 本表の NOT NULL 制約を保ち、破損した行の読取りだけを同名の一時表で模す。
    db.execute("CREATE TEMP TABLE staff_availability AS SELECT ? AS staff_id, ? AS weekdays, ? AS daily_target",
               (staff_id, weekdays, daily_target))
    with pytest.raises(error):
        homecare_stats._staff_load(db, REGISTRY, datetime.date(2026, 5, 31))


def test_over_weekly_guide_flags_over_40(world):
    db, actor, pid = world
    for offset in range(6):
        day = f"2026-01-{12 + offset:02d}"
        for index in range(8):
            homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                                  "visit_date": day, "start_time": "10:00", "status": "planned"}, actor=actor)
    result = homecare_api.read(db, "stats", {"day": "2026-01-17"}, registry=REGISTRY, mcs_patients=list)
    guide, = result["staff_load"]["weekly_guides"]
    assert len(guide["over"]) == 1 and guide["over"][0]["week_count"] == 48
    assert "請求" in result["staff_load"]["note"]


def test_staff_weekly_guide_uses_the_rule_counting_group_and_counts_overnight_work_once(world):
    db, actor, pid = world
    values = {"patient_id": pid, "staff_id": actor, "visit_date": "2026-05-31", "kind": "pharmacy.home_visit"}
    # Sunday closes the load table's week and opens the week of the 40-visit check (#1342).
    for _ in range(40):
        homecare_visits.create(db, REGISTRY, {**values, "visit_date": "2026-06-01", "status": "planned"}, actor=actor)
    assert _read(db, "2026-05-31")["staff_load"]["weekly_guides"][0]["over"] == []
    homecare_visits.create(db, REGISTRY, {**values, "status": "done", "actual_start_time": "23:40",
                                          "actual_end_time": "00:25", "actual_end_next_day": 1}, actor=actor)
    homecare_visits.create(db, REGISTRY, {**values, "kind": "pharmacy.online", "status": "done"}, actor=actor)
    homecare_visits.create(db, REGISTRY, {**values, "status": "cancelled"}, actor=actor)
    load = _read(db, "2026-05-31")["staff_load"]
    guide, = load["weekly_guides"]
    assert guide["kinds"] == list(REGISTRY.module("pharmacy").visit_counting["pharmacy.monthly"])
    assert guide["period"] == ["2026-05-31", "2026-06-06"]
    assert (guide["limit"], guide["unit"], guide["source"]) == (40, "visits", "まちそいの従来の目安（#646・#442）")
    assert load["items"][0]["week_count"] == 2
    assert guide["over"][0]["week_count"] == 42
    following = _read(db, "2026-06-01")["staff_load"]
    assert following["items"][0]["week_count"] == 40 and following["weekly_guides"][0]["over"][0]["week_count"] == 42
    saturday = _read(db, "2026-05-30")["staff_load"]
    assert saturday["items"][0]["week_count"] == 2 and saturday["weekly_guides"][0]["over"] == []


def test_staff_load_counts_round_children_separately_and_keeps_each_occupations_week_apart(world):
    db, actor, pid = world
    monday = homecare_modules.Module(
        "synthetic", "合成", week_first_day=0,
        visit_kinds={"synthetic.visit": "合成訪問"},
        visit_counting={"synthetic.weekly": ("synthetic.visit",)},
        visit_limit_rules=(homecare_visit_limits.Rule("staff_weekly", "staff", 40, group="synthetic.weekly",
                                                      source="合成の週の目安"),))
    registry = homecare_modules.Registry([REGISTRY.module("pharmacy"), monday])
    with homecare_store.transaction(db):
        db.executemany("INSERT INTO visits(patient_id,staff_id,kind,visit_date,created_at,updated_at) VALUES(?,?,?,?,1,1)",
                       [(pid, actor, "synthetic.visit", "2026-05-25")] * 42
                       + [(pid, actor, "pharmacy.home_visit", "2026-06-01")] * 39)
        facility = homecare_testkit.old_row(db, "facilities", name="合成施設")
        rid = homecare_testkit.old_row(db, "visit_rounds", facility_id=facility, staff_id=actor, round_date="2026-05-31")
        for patient in (pid, homecare_testkit.old_row(db, "patients", name="合成患者")):
            homecare_testkit.old_row(db, "visits", patient_id=patient, staff_id=actor, kind="pharmacy.home_visit",
                                     visit_date="2026-05-31", round_id=rid)
        homecare_testkit.old_row(db, "visits", patient_id=pid, staff_id=actor, kind="pharmacy.task.collection",
                                 visit_date="2026-05-31")
    load = homecare_stats._staff_load(db, registry, datetime.date(2026, 5, 31))
    assert load["items"][0]["week_count"] == 43
    assert [guide["owner"] for guide in load["weekly_guides"]] == ["synthetic", "pharmacy"]
    assert [guide["period"] for guide in load["weekly_guides"]] == [["2026-05-25", "2026-05-31"],
                                                                    ["2026-05-31", "2026-06-06"]]
    assert [guide["over"][0]["week_count"] for guide in load["weekly_guides"]] == [42, 41]


def test_one_occupations_visit_is_not_added_to_anothers_weekly_threshold(world):
    db, actor, pid = world
    clinic = homecare_modules.Module("clinic", "診療所", visit_kinds={"clinic.visit": "診療"},
                                     visit_counting={"clinic.monthly": ("clinic.visit",)})
    registry = homecare_modules.Registry([REGISTRY.module("pharmacy"), clinic])
    with homecare_store.transaction(db):
        db.executemany("INSERT INTO visits(patient_id,staff_id,kind,visit_date,created_at,updated_at) VALUES(?,?,?,?,1,1)",
                       [(pid, actor, "pharmacy.home_visit", "2026-01-12")] * 40
                       + [(pid, actor, "clinic.visit", "2026-01-12")])
    load = homecare_stats._staff_load(db, registry, datetime.date(2026, 1, 12))
    assert load["items"][0]["week_count"] == 41
    guide, = load["weekly_guides"]
    assert guide["owner"] == "pharmacy" and guide["over"] == []


def test_a_staff_weekly_guide_can_count_visit_days_instead_of_visits(world):
    db, actor, pid = world
    rule = homecare_visit_limits.Rule("staff_weekly_days", "staff", 3, group="clinic.weekly",
                                      count_unit="days", source="合成の日数の目安")
    clinic = homecare_modules.Module("clinic", "診療所", visit_kinds={"clinic.visit": "診療"},
                                     visit_counting={"clinic.weekly": ("clinic.visit",)}, visit_limit_rules=(rule,))
    registry = homecare_modules.Registry([clinic])
    with homecare_store.transaction(db):
        db.executemany("INSERT INTO visits(patient_id,staff_id,kind,visit_date,created_at,updated_at) VALUES(?,?,?,?,1,1)",
                       [(pid, actor, "clinic.visit", day) for day in
                        ("2026-05-25", "2026-05-25", "2026-05-26", "2026-05-27", "2026-05-27")])
    load = homecare_stats._staff_load(db, registry, datetime.date(2026, 5, 27))
    guide, = load["weekly_guides"]
    assert load["items"][0]["week_count"] == 5
    assert (guide["unit"], guide["limit"], guide["over"]) == ("days", 3, [])
    with homecare_store.transaction(db):
        db.execute("INSERT INTO visits(patient_id,staff_id,kind,visit_date,created_at,updated_at) VALUES(?,?,?,?,1,1)",
                   (pid, actor, "clinic.visit", "2026-05-28"))
    guide, = homecare_stats._staff_load(db, registry, datetime.date(2026, 5, 28))["weekly_guides"]
    assert guide["over"][0]["week_count"] == 4


def test_a_monthly_counting_group_alone_is_not_a_staff_weekly_guide(world):
    db, actor, pid = world
    clinic = homecare_modules.Module("clinic", "診療所", visit_kinds={"clinic.visit": "診療"},
                                     visit_counting={"clinic.monthly": ("clinic.visit",)})
    registry = homecare_modules.Registry([clinic])
    with homecare_store.transaction(db):
        db.executemany("INSERT INTO visits(patient_id,staff_id,kind,visit_date,created_at,updated_at) VALUES(?,?,?,?,1,1)",
                       [(pid, actor, "clinic.visit", "2026-01-12")] * 41)
    load = homecare_stats._staff_load(db, registry, datetime.date(2026, 1, 12))
    assert load["items"][0]["week_count"] == 41 and load["weekly_guides"] == []


def test_companions_count_in_general_load_but_not_in_an_occupations_own_weekly_check(world):
    db, actor, pid = world
    companion = homecare_testkit.staff(db, actor, "合成 同行", ("pharmacy.pharmacist",))["staff_id"]
    with homecare_store.transaction(db):
        ids = []
        for _ in range(41):
            cursor = db.execute("INSERT INTO visits(patient_id,staff_id,kind,visit_date,created_at,updated_at) "
                                "VALUES(?,?,?,?,1,1)", (pid, actor, "pharmacy.home_visit", "2026-01-12"))
            ids.append(cursor.lastrowid)
        db.executemany("INSERT INTO visit_staff(visit_id,staff_id,role) VALUES(?,?,?)",
                       [(visit_id, companion, "同行") for visit_id in ids])
    load = homecare_stats._staff_load(db, REGISTRY, datetime.date(2026, 1, 12))
    assert {row["staff_id"]: row["week_count"] for row in load["items"]} == {actor: 41, companion: 41}
    guide, = load["weekly_guides"]
    assert [row["staff_id"] for row in guide["over"]] == [actor]


def test_a_staff_weekly_guide_uses_the_revision_effective_on_each_visit_date(world):
    db, actor, pid = world
    rules = (homecare_visit_limits.Rule("staff_weekly", "staff", 2, group="clinic.weekly", source="合成旧規則"),
             homecare_visit_limits.Rule("staff_weekly", "staff", 4, group="clinic.weekly", since="2026-05-27",
                                        source="合成新規則"))
    clinic = homecare_modules.Module("clinic", "診療所", week_first_day=0,
                                     visit_kinds={"clinic.visit": "診療"},
                                     visit_counting={"clinic.weekly": ("clinic.visit",)},
                                     visit_limit_rules=rules)
    registry = homecare_modules.Registry([clinic])
    with homecare_store.transaction(db):
        db.executemany("INSERT INTO visits(patient_id,staff_id,kind,visit_date,created_at,updated_at) VALUES(?,?,?,?,1,1)",
                       [(pid, actor, "clinic.visit", day) for day in
                        ("2026-05-25", "2026-05-26", "2026-05-27", "2026-05-28")])
    guide, = homecare_stats._staff_load(db, registry, datetime.date(2026, 5, 28))["weekly_guides"]
    assert guide["over"] == [] and guide["limit"] == 4
    assert [criterion["source"] for criterion in guide["criteria"]] == ["合成旧規則", "合成新規則"]
    with homecare_store.transaction(db):
        db.execute("INSERT INTO visits(patient_id,staff_id,kind,visit_date,created_at,updated_at) VALUES(?,?,?,?,1,1)",
                   (pid, actor, "clinic.visit", "2026-05-29"))
    guide, = homecare_stats._staff_load(db, registry, datetime.date(2026, 5, 28))["weekly_guides"]
    assert guide["over"][0]["week_count"] == 5


def test_a_weekly_guide_read_failure_is_explicit_and_the_general_load_remains(db, monkeypatch):
    homecare_testkit.first_staff(db)
    monkeypatch.setattr(homecare_stats, "_weekly_guide_rows",
                        lambda *_args: (_ for _ in ()).throw(sqlite3.OperationalError("synthetic read failure")))
    load = homecare_stats._staff_load(db, REGISTRY, datetime.date(2026, 1, 12))
    assert len(load["items"]) == 1
    guide, = load["weekly_guides"]
    assert guide["status"] == "unavailable" and guide["over"] == []


def test_a_staff_weekly_guide_without_target_kinds_is_unavailable_and_the_general_load_remains(world):
    db, actor, pid = world
    rule = homecare_visit_limits.Rule("staff_weekly", "staff", 40, group="clinic.weekly", source="合成の週の目安")
    clinic = homecare_modules.Module("clinic", "診療所", visit_kinds={"clinic.visit": "診療"},
                                     visit_counting={"clinic.weekly": ()}, visit_limit_rules=(rule,))
    registry = homecare_modules.Registry([clinic])
    with homecare_store.transaction(db):
        db.execute("INSERT INTO visits(patient_id,staff_id,kind,visit_date,created_at,updated_at) VALUES(?,?,?,?,1,1)",
                   (pid, actor, "clinic.visit", "2026-01-12"))
    load = homecare_stats._staff_load(db, registry, datetime.date(2026, 1, 12))
    assert load["items"][0]["week_count"] == 1
    guide, = load["weekly_guides"]
    assert guide["status"] == "unavailable" and guide["over"] == []


def test_the_weekly_guide_without_a_module_is_out_of_scope_instead_of_all_visits(world):
    db, _, _ = world
    load = homecare_stats._staff_load(db, homecare_modules.Registry([]), datetime.date(2026, 1, 14))
    assert load["weekly_guides"] == []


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

