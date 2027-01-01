"""統計の読取り: 台帳の数字を1面に — 完全合成。書込みがないことを確かめる。"""
import datetime

import pytest

import homecare_api
import homecare_catalog
import homecare_modules
import homecare_stats
import homecare_store
import homecare_team
import homecare_testkit
import homecare_visits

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
    flagged = result["staff_load"]["over_weekly_guide"]
    assert len(flagged) == 1 and flagged[0]["week_count"] == 48
    assert "請求" in result["staff_load"]["note"]


def test_staff_weekly_guide_identifies_its_kinds_and_counts_overnight_work_once(world):
    db, actor, pid = world
    values = {"patient_id": pid, "staff_id": actor, "visit_date": "2026-05-31", "kind": "pharmacy.home_visit"}
    # Sunday closes the load table's week and opens the week of the 40-visit check (#1342).
    for _ in range(40):
        homecare_visits.create(db, REGISTRY, {**values, "visit_date": "2026-06-01", "status": "planned"}, actor=actor)
    assert _read(db, "2026-05-31")["staff_load"]["over_weekly_guide"] == []
    homecare_visits.create(db, REGISTRY, {**values, "status": "done", "actual_start_time": "23:40",
                                          "actual_end_time": "00:25", "actual_end_next_day": 1}, actor=actor)
    homecare_visits.create(db, REGISTRY, {**values, "kind": "pharmacy.online", "status": "done"}, actor=actor)
    homecare_visits.create(db, REGISTRY, {**values, "status": "cancelled"}, actor=actor)
    load = _read(db, "2026-05-31")["staff_load"]
    assert load["weekly_guide_kinds"] == ["pharmacy.home_visit"]
    assert load["weekly_guide_periods"] == [["2026-05-31", "2026-06-06"]]
    assert load["items"][0]["week_count"] == 2
    assert load["over_weekly_guide"][0]["week_count"] == 41
    following = _read(db, "2026-06-01")["staff_load"]
    assert following["items"][0]["week_count"] == 40 and following["over_weekly_guide"][0]["week_count"] == 41
    saturday = _read(db, "2026-05-30")["staff_load"]
    assert saturday["items"][0]["week_count"] == 2 and saturday["over_weekly_guide"] == []


def test_staff_load_counts_a_round_once_and_orders_guides_by_week_start(world):
    db, actor, pid = world
    monday = homecare_modules.Module("synthetic", "合成", week_first_day=0,
                                     visit_kinds={"synthetic.visit": "合成訪問"},
                                     visit_counting={"synthetic.weekly": ("synthetic.visit",)})
    registry = homecare_modules.Registry([REGISTRY.module("pharmacy"), monday])
    with homecare_store.transaction(db):
        db.executemany("INSERT INTO visits(patient_id,staff_id,kind,visit_date,created_at,updated_at) VALUES(?,?,?,?,1,1)",
                       [(pid, actor, "synthetic.visit", "2026-05-25")] * 42
                       + [(pid, actor, "pharmacy.home_visit", "2026-06-01")] * 40)
        facility = homecare_testkit.old_row(db, "facilities", name="合成施設")
        rid = homecare_testkit.old_row(db, "visit_rounds", facility_id=facility, staff_id=actor, round_date="2026-05-31")
        for patient in (pid, homecare_testkit.old_row(db, "patients", name="合成患者")):
            homecare_testkit.old_row(db, "visits", patient_id=patient, staff_id=actor, kind="pharmacy.home_visit",
                                     visit_date="2026-05-31", round_id=rid)
        homecare_testkit.old_row(db, "visits", patient_id=pid, staff_id=actor, kind="pharmacy.task.collection",
                                 visit_date="2026-05-31")
    load = homecare_stats._staff_load(db, registry, datetime.date(2026, 5, 31))
    assert load["items"][0]["week_count"] == 43
    assert load["weekly_guide_kinds"] == ["pharmacy.home_visit", "synthetic.visit"]
    assert load["weekly_guide_periods"] == [["2026-05-25", "2026-05-31"], ["2026-05-31", "2026-06-06"]]
    assert [row["week_count"] for row in load["over_weekly_guide"]] == [42, 41]


def test_the_weekly_guide_without_a_module_covers_every_visit_of_the_monday_week(world):
    db, _, _ = world
    load = homecare_stats._staff_load(db, homecare_modules.Registry([]), datetime.date(2026, 1, 14))
    assert (load["weekly_guide_kinds"], load["weekly_guide_periods"]) == ([], [["2026-01-12", "2026-01-18"]])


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


def _insert_stats_patients(db, count):
    staff = homecare_testkit.old_row(db, "staff", name="合成 職員")
    ids = []
    with homecare_store.transaction(db):
        for _index in range(count):
            patient_id = homecare_testkit.old_row(db, "patients", name="合成 同名")
            ids.append(patient_id)
            homecare_testkit.old_row(db, "visits", patient_id=patient_id, staff_id=staff,
                                     kind="pharmacy.home_visit", visit_date="2025-12-20", status="done")
    return ids


def _stats_page(db, cursor, **params):
    return homecare_api.read(db, "stats-patients", {"cursor": cursor, **params}, registry=REGISTRY, mcs_patients=list)


def _collect_stats_list(db, overview, category):
    key = {"no_next": "no_next_patients", "no_team": "no_team_patients", "stale": "stale"}[category]
    rows = list(overview["patients"][key])
    cursor = overview["patients"]["patient_lists"][category]["next_cursor"]
    pages = []
    while cursor is not None:
        page = _stats_page(db, cursor, day=overview["date"], category=category)
        pages.append(page)
        rows.extend(page["items"])
        cursor = page["next_cursor"]
    return rows, pages


@pytest.mark.parametrize("count", [0, 1, 19, 20, 21, 41])
def test_stats_patient_lists_page_to_the_end(db, count):
    ids = _insert_stats_patients(db, count)
    overview = _read(db)
    patients = overview["patients"]
    assert patients["no_next"] == patients["no_team"] == patients["stale_total"] == count
    by_category = {}
    for category in ("no_next", "no_team", "stale"):
        rows, pages = _collect_stats_list(db, overview, category)
        by_category[category] = [row["patient_id"] for row in rows]
        assert by_category[category] == ids
        assert len(by_category[category]) == len(set(by_category[category])) == count
        assert patients["patient_lists"][category]["total"] == count
        assert [row["name"] for row in rows] == ["合成 同名"] * count
        if count <= 20:
            assert pages == [] and patients["patient_lists"][category]["next_cursor"] is None
        elif count == 21:
            assert [len(page["items"]) for page in pages] == [1]
            assert rows[-1]["patient_id"] == ids[-1]
        else:
            assert [len(page["items"]) for page in pages] == [20, 1]
        assert pages == [] or (pages[-1]["more"] is False and pages[-1]["next_cursor"] is None)
    # 同じ患者が複数の区分にいても、一覧はそれぞれの定義と並びで独立に辿れる。
    assert by_category["no_next"] == by_category["no_team"] == by_category["stale"]


def test_stats_patient_list_definitions_stay_separate_at_denominator_boundaries(db):
    staff = homecare_testkit.old_row(db, "staff", name="合成 職員")

    def patient(name, done_on=None):
        patient_id = homecare_testkit.old_row(db, "patients", name=name)
        if done_on is not None:
            homecare_testkit.old_row(db, "visits", patient_id=patient_id, staff_id=staff,
                                     kind="pharmacy.home_visit", visit_date=done_on, status="done")
        return patient_id

    def visit(patient_id, day, status):
        homecare_testkit.old_row(db, "visits", patient_id=patient_id, staff_id=staff,
                                 kind="pharmacy.home_visit", visit_date=day, status=status)

    newest = patient("合成 新しい", "2026-01-01")
    outside_boundary = patient("合成 境界の外", "2025-12-30")
    on_boundary = patient("合成 境界", "2025-12-29")
    older = patient("合成 入院中", "2025-12-20")
    visit(on_boundary, "2026-01-20", "planned")
    visit(older, "2026-01-20", "cancelled")
    db.execute("INSERT INTO care_team(patient_id,staff_id,role,started_at,started_by) VALUES(?,?,?,?,?)",
               (on_boundary, staff, "pharmacy.primary_pharmacist", 1, staff))
    homecare_testkit.old_row(db, "patient_absences", patient_id=older, kind="hospital",
                             started_on="2026-01-10", ended_on=None)

    patients = _read(db)["patients"]
    no_next = [row["patient_id"] for row in patients["no_next_patients"]]
    no_team = [row["patient_id"] for row in patients["no_team_patients"]]
    stale = {row["patient_id"]: row for row in patients["stale"]}
    # 当日を含む将来予約だけが予定なしを外し、中止は予定に戻さない。入院中でも利用中の分母は変えない。
    assert no_next == [newest, outside_boundary, older]
    assert no_team == [newest, outside_boundary, older]
    assert list(stale) == [older, on_boundary]
    assert stale[older]["days_since"] == 23 and stale[older]["has_planned"] is False
    assert stale[on_boundary]["days_since"] == 14 and stale[on_boundary]["has_planned"] is True


def test_stats_no_team_counts_only_current_assignments_of_active_staff(db):
    active = homecare_testkit.old_row(db, "staff", name="合成 有効")
    inactive = homecare_testkit.old_row(db, "staff", name="合成 退職", active=0)
    assigned = homecare_testkit.old_row(db, "patients", name="合成 担当あり")
    inactive_holder = homecare_testkit.old_row(db, "patients", name="合成 担当退職")
    ended = homecare_testkit.old_row(db, "patients", name="合成 担当終了")
    rows = [
        (assigned, active, None, None),
        (inactive_holder, inactive, None, None),
        (ended, active, 2, active),
    ]
    db.executemany("INSERT INTO care_team(patient_id,staff_id,role,started_at,started_by,ended_at,ended_by) "
                   "VALUES(?,?,'pharmacy.primary_pharmacist',1,?,?,?)",
                   [(patient, staff, active, ended_at, ended_by) for patient, staff, ended_at, ended_by in rows])
    patients = _read(db)["patients"]
    assert [row["patient_id"] for row in patients["no_team_patients"]] == [inactive_holder, ended]


def test_stats_patient_pages_reject_changed_ledger_and_mismatched_day_or_category(world):
    db, actor, pid = world
    other = homecare_testkit.staff(db, actor, name="合成 別職員", codes=("pharmacy.pharmacist",))["staff_id"]
    inserted = [homecare_testkit.old_row(db, "patients", name="合成 同名") for _index in range(20)]
    overview = _read(db)
    cursor = overview["patients"]["patient_lists"]["no_next"]["next_cursor"]
    assert cursor is not None
    page = _stats_page(db, cursor, day="2026-01-12", category="no_next")
    assert [row["patient_id"] for row in page["items"]] == [inserted[-1]]
    with pytest.raises(ValueError, match="^bad_request$"):
        _stats_page(db, cursor, day="2026-01-13", category="no_next")
    with pytest.raises(ValueError, match="^bad_request$"):
        _stats_page(db, cursor, day="2026-01-12", category="no_team")
    homecare_team.assign(db, REGISTRY, pid, other, "pharmacy.primary_pharmacist", expected_assignments=[], actor=other)
    with pytest.raises(ValueError, match="^stale_client$"):
        _stats_page(db, cursor, day="2026-01-12", category="no_next")


def test_stats_patient_page_queries_stay_bounded_and_reads_write_nothing(db):
    ids = _insert_stats_patients(db, 41)
    overview = _read(db)
    cursor = overview["patients"]["patient_lists"]["stale"]["next_cursor"]
    tables = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    before = {table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in tables}
    queries = []
    db.set_trace_callback(queries.append)
    try:
        second = _stats_page(db, cursor, day=overview["date"], category="stale")
        third = _stats_page(db, second["next_cursor"], day=overview["date"], category="stale")
    finally:
        db.set_trace_callback(None)
    after = {table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in tables}
    assert before == after
    assert [len(page["items"]) for page in (second, third)] == [20, 1]
    assert [row["patient_id"] for row in second["items"] + third["items"]] == ids[20:]
    selects = [sql for sql in queries if sql.lstrip().upper().startswith("SELECT")]
    assert len(selects) == 4  # 2頁とも、版の確認と20件+終端確認の2文だけ。


def test_stats_patient_page_errors_are_not_empty_pages(db, monkeypatch):
    _insert_stats_patients(db, 21)
    overview = _read(db)
    cursor = overview["patients"]["patient_lists"]["no_next"]["next_cursor"]

    def broken(*_args, **_kwargs):
        raise RuntimeError("合成の取得失敗")

    monkeypatch.setattr(homecare_stats, "_patient_rows", broken)
    with pytest.raises(RuntimeError, match="合成の取得失敗"):
        _stats_page(db, cursor)
    with pytest.raises(ValueError, match="^project_not_allowed$"):
        homecare_api.read(db, "stats-patients", {"cursor": cursor}, registry=REGISTRY, mcs_patients=list, allowed=set())


@pytest.mark.parametrize("cursor", [None, "", "bad"])
def test_stats_patient_page_rejects_a_missing_or_malformed_cursor(db, cursor):
    with pytest.raises(ValueError, match="^bad_request$"):
        _stats_page(db, cursor)


@pytest.mark.parametrize("signed_in", [True, False])
def test_stats_patient_pages_require_the_original_reader(db, signed_in):
    reader, other = [homecare_testkit.old_row(db, "staff", name="合成 職員") for _ in range(2)]
    ids = _insert_stats_patients(db, 41)

    def read(staff, cursor=None):
        params = {"day": "2026-01-12"}
        if cursor is not None:
            params["cursor"] = cursor
        # A query naming the original reader cannot override the signed-in member.
        if signed_in or staff is not None:
            params["actor"] = str(reader if signed_in else staff)
        context = {"staff_id": staff, "auth_method": "session"} if signed_in else None
        return homecare_api.read(db, "stats-patients" if cursor else "stats", params,
                                 registry=REGISTRY, actor_context=context)

    before = db.total_changes
    overview = read(reader)
    for category, page in overview["patients"]["patient_lists"].items():
        cursor = page["next_cursor"]
        for expected in (ids[20:40], ids[40:]):
            with pytest.raises(ValueError, match="^stale_client$"):
                read(other, cursor)
            with pytest.raises(ValueError, match="^stale_client$"):
                _stats_page(db, cursor)
            result = read(reader, cursor)
            assert result["category"] == category
            assert [row["patient_id"] for row in result["items"]] == expected
            cursor = result["next_cursor"]
        assert cursor is None
    anonymous = _read(db)["patients"]["patient_lists"]["no_next"]["next_cursor"]
    with pytest.raises(ValueError, match="^stale_client$"):
        read(reader, anonymous)
    assert db.total_changes == before
