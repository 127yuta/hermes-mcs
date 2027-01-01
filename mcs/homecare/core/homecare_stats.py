"""統計（#905 系の画面）: 台帳が把握している数字を1面に集めた読取り。書込みは一切しない。

集計は事実だけで、請求や算定の判断は人が行う。月末にまとめて苦しむ元（記録の未確定・メモの未記入・
保険の未登録）を早く数で示すことが、この面の役目。
"""
import datetime
import sqlite3

import homecare_availability
import homecare_locations as locations
import homecare_records as records
import homecare_statistics
import homecare_tasks
import homecare_visits as visits
import homecare_visit_limits as visit_limits


def _table_exists(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _week(day, first_day=0):
    start = records.week_start(day, first_day)
    return start, (datetime.date.fromisoformat(start) + datetime.timedelta(days=6)).isoformat()


def _month_bounds(day):
    start = day.replace(day=1)
    following = datetime.date(day.year + (day.month == 12), day.month % 12 + 1, 1)
    return start.isoformat(), (following - datetime.timedelta(days=1)).isoformat()


def _scalar(db, sql, params=()):
    row = db.execute(sql, params).fetchone()
    return row[0] if row else 0


def _visit_stats(db, registry, today):
    """今日・今週・今月の訪問の数。状態別・種類別・緊急と取消しの分。"""
    day = today.isoformat()
    week_start, week_end = _week(today)
    month_start, month_end = _month_bounds(today)
    # 週は月をまたぎ得るので、月と週の和の範囲で読んでからそれぞれに分ける
    rows = db.execute(
        f"SELECT status,kind,visit_date,start_time,staff_id FROM {visits.CARE_VISITS} WHERE visit_date>=? AND visit_date<=?",
        (min(month_start, week_start), max(month_end, week_end))).fetchall()
    month_rows = [row for row in rows if month_start <= row["visit_date"] <= month_end]
    today_rows = [row for row in rows if row["visit_date"] == day]
    week_rows = [row for row in rows if week_start <= row["visit_date"] <= week_end]

    def tally(subset):
        out = {"planned": 0, "done": 0, "cancelled": 0, "total": len(subset)}
        for row in subset:
            out[row["status"]] += 1
        return out

    by_kind = {}
    emergency = 0
    for row in month_rows:
        if row["status"] != "done":
            continue
        by_kind[row["kind"]] = by_kind.get(row["kind"], 0) + 1
        if row["kind"] in registry.urgent_kinds:
            emergency += 1
    done_month = sum(1 for row in month_rows if row["status"] == "done")
    cancelled_month = sum(1 for row in month_rows if row["status"] == "cancelled")
    return {
        "today": {**tally(today_rows),
                  "timeless": sum(1 for row in today_rows if row["status"] == "planned" and not row["start_time"]),
                  "unassigned": sum(1 for row in today_rows if row["status"] == "planned" and row["staff_id"] is None)},
        "week": tally(week_rows),
        "month": {**tally(month_rows), "by_kind": by_kind, "emergency_done": emergency,
                  "cancel_share": round(cancelled_month / (done_month + cancelled_month), 3) if done_month + cancelled_month else 0},
    }


def _weekly_guide_declarations(registry, today):
    """有効なモジュールが宣言した、職員ごとの週の確認。適用日つき規則と対象種類の宣言を結び付ける。"""
    guides = []
    for module in getattr(registry, "modules", ()):
        families = {}
        for rule in getattr(module, "visit_limit_rules", ()):
            # 保険の別や回数の例外で分かれる患者の規則は、職員の負荷の確認に足さない。
            if rule.unit == "staff" and not rule.coverage and not rule.exception:
                families.setdefault((rule.group, rule.count_unit), []).append(rule)
        for (group, count_unit), rules in sorted(families.items()):
            guides.append({"module": module, "group": group, "count_unit": count_unit, "rules": rules,
                           "week": _week(today, module.week_first_day)})
    return sorted(guides, key=lambda guide: (guide["week"][0], guide["module"].name))


def _weekly_guide_rows(db, week, kinds):
    """One occupation's lead-assigned visits in its own week and counting kinds; companions stay in the general load only."""
    marks = ",".join("?" for _ in kinds)
    return [dict(row) for row in db.execute(
        f"SELECT visit_id,staff_id,kind,visit_date,round_id,status FROM {visits.CARE_VISITS} "
        f"WHERE visit_date>=? AND visit_date<=? AND status IN ('planned','done') AND staff_id IS NOT NULL "
        f"AND kind IN ({marks}) ORDER BY visit_date,visit_id", (*week, *kinds))]


def _evaluate_weekly_guide(db, declaration):
    """Evaluate one staff-week rule family without mixing it into another occupation's tally."""
    module, group, count_unit = declaration["module"], declaration["group"], declaration["count_unit"]
    rules, week = declaration["rules"], declaration["week"]
    kinds = tuple(module.visit_counting.get(group, ()))
    guide = {"owner": module.name, "owner_label": module.label, "rule_group": group, "unit": count_unit,
             "kinds": list(kinds), "period": list(week), "status": "ok", "over": [], "criteria": [],
             "limit": None, "source": "", "over_ids": set(), "counts": {}}
    if not kinds:
        guide["status"] = "unavailable"
        return guide
    rows = _weekly_guide_rows(db, week, kinds)
    by_staff = {}
    over_ids = set()
    seen = {}
    for row in rows:
        staff_rows = by_staff.setdefault(row["staff_id"], [])
        staff_rows.append(row)
        try:
            rule = visit_limits.applicable(rules, "staff", row["visit_date"], group=group, count_unit=count_unit)
        except ValueError:
            continue
        seen[(rule.name, rule.since or "", rule.value)] = rule
        if visit_limits.count_for_rule(rule, staff_rows, merge_rounds=False) > rule.value:
            over_ids.add(row["staff_id"])
    try:
        current = visit_limits.applicable(rules, "staff", week[1], group=group, count_unit=count_unit)
    except ValueError:
        current = None
    if current is None and not seen:
        guide["status"] = "out_of_scope"
    applicable_rules = list(seen.values()) or ([current] if current else [])
    counting_rule = current or (applicable_rules[-1] if applicable_rules else rules[-1])
    counts = {staff_id: visit_limits.count_for_rule(counting_rule, counted, merge_rounds=False)
              for staff_id, counted in by_staff.items()}
    values = sorted({rule.value for rule in applicable_rules})
    guide.update(limit=current.value if current else values[0] if len(values) == 1 else None,
                 source=current.source if current else "",
                 criteria=[rule.evidence() for rule in applicable_rules],
                 over_ids=over_ids, counts=counts)
    return guide


def _weekly_guide(db, declaration):
    """Read one guide; a read failure is explicit instead of a false zero."""
    try:
        return _evaluate_weekly_guide(db, declaration)
    except sqlite3.Error:
        module, group, count_unit = declaration["module"], declaration["group"], declaration["count_unit"]
        return {"owner": module.name, "owner_label": module.label, "rule_group": group, "unit": count_unit,
                "kinds": list(module.visit_counting.get(group, ())), "period": list(declaration["week"]),
                "status": "unavailable", "over": [], "criteria": [], "limit": None, "source": "",
                "over_ids": set(), "counts": {}}


def _staff_counts(db, week, kinds=(), *, joined=False):
    """1週間の実施と予定の職員ごとの件数。同一 round_id（施設巡回）は1件にまとめる。``joined`` は同行した訪問も数える。"""
    only = f"AND kind IN ({','.join('?' for _ in kinds)}) " if kinds else ""
    return {row["staff_id"]: row["c"] for row in db.execute(
        "SELECT staff_id, COUNT(DISTINCT CASE WHEN round_id IS NOT NULL "
        "THEN 'r:' || round_id ELSE 'v:' || visit_id END) AS c "
        f"FROM {visits.STAFF_VISITS} WHERE visit_date>=? AND visit_date<=? AND status IN ('planned','done') "
        f"AND {visits.CARE_KIND} {'' if joined else 'AND companion=0 '}{only}GROUP BY staff_id", (*week, *sorted(kinds)))}


def _staff_load(db, registry, today):
    """職員ごとの今週の件数と稼働の目安。職種固有の週の確認は請求の判断ではない。

    件数は週の残りに入っている予定も数える — 負荷の確認は週の途中でこそ意味がある。
    一般の勤務負荷は1日の目安と同じく同行を含み、職種固有の確認は主担当の訪問だけを、
    そのモジュールの週・対象種類・適用日つき規則で数える（#1342・#1343・#1994）。
    """
    counts = _staff_counts(db, _week(today), joined=True)
    guides = [_weekly_guide(db, declaration) for declaration in _weekly_guide_declarations(registry, today)]
    out = []
    staff_rows = list(db.execute(
        "SELECT s.staff_id,s.name,"
        "CASE WHEN a.staff_id IS NULL THEN :weekdays ELSE a.weekdays END AS weekdays,"
        "CASE WHEN a.staff_id IS NULL THEN :daily_target ELSE a.daily_target END AS daily_target "
        "FROM staff s LEFT JOIN staff_availability a USING(staff_id) WHERE s.active=1 ORDER BY s.name",
        homecare_availability.DEFAULTS))
    # 既定値は設定行がない職員に限り、保存済みの値が壊れていても補わない。
    for staff in staff_rows:
        weekdays = len([d for d in staff["weekdays"].split(",") if d != ""])
        target_day = staff["daily_target"]
        out.append({"staff_id": staff["staff_id"], "name": staff["name"], "week_count": counts.get(staff["staff_id"], 0),
                    "week_target": weekdays * target_day})
        for guide in guides:
            if staff["staff_id"] in guide["over_ids"]:
                guide["over"].append({"staff_id": staff["staff_id"], "name": staff["name"],
                                      "week_count": guide["counts"].get(staff["staff_id"], 0)})
    for guide in guides:
        del guide["over_ids"], guide["counts"]
    return {"items": out, "weekly_guides": guides,
            "note": "職種固有の週の確認は目安で、請求や算定の判断ではありません"}


def _module_parts(db, registry, day):
    """The shipped modules' overview items by section (#1025); each reads only its own tables."""
    month_start, month_end = _month_bounds(day)
    parts = {"patients": {}, "records": {}}
    for module in registry.bundled:
        overview_part = getattr(module.statistics, "overview", None)
        if overview_part is None:
            continue
        for section, values in overview_part(db, day.isoformat(), month_start, month_end).items():
            if section not in parts:
                raise ValueError(f"a module adds an unknown statistics section: {section}")
            homecare_statistics.merge(parts[section], values, section)
    return parts


def _patient_stats(db, today, extra=None):
    """患者の数と、記録の穴（保険・位置・次の予定・担当・長期の空白）。"""
    day = today.isoformat()
    active = _scalar(db, "SELECT COUNT(*) FROM patients WHERE status='active'")
    hospitalized = _scalar(
        db, "SELECT COUNT(DISTINCT a.patient_id) FROM patient_absences a "
            "JOIN patients p ON p.patient_id=a.patient_id "
            "WHERE p.status='active' AND a.started_on<=? "
            "AND (a.ended_on IS NULL OR a.ended_on>=?) AND a.kind='hospital'", (day, day))
    no_location = sum(point is None for _, point, _ in locations.patient_points(db, active_only=True))
    no_next_where = ("FROM patients p WHERE p.status='active' "
                     f"AND NOT EXISTS (SELECT 1 FROM {visits.CARE_VISITS} v WHERE v.patient_id=p.patient_id "
                     "AND v.status='planned' AND v.visit_date>=?)")
    no_team_where = ("FROM patients p WHERE p.status='active' "
                     "AND NOT EXISTS (SELECT 1 FROM care_team ct JOIN staff s USING(staff_id) "
                     "WHERE ct.patient_id=p.patient_id AND ct.ended_at IS NULL AND s.active=1)")
    no_next = _scalar(db, "SELECT COUNT(*) " + no_next_where, (day,))
    no_team = _scalar(db, "SELECT COUNT(*) " + no_team_where)

    # The same sets as the counts, so the screen can open each patient; bounded like the stale list.
    def first_patients(where, params=()):
        return [{"patient_id": row["patient_id"], "name": row["name"]} for row in db.execute(
            "SELECT p.patient_id,p.name " + where + " ORDER BY p.patient_id LIMIT 20", params)]
    cutoff = (today - datetime.timedelta(days=14)).isoformat()
    stale = []
    for row in db.execute(
            "SELECT p.patient_id,p.name,MAX(v.visit_date) AS last_done, "
            f"EXISTS(SELECT 1 FROM {visits.CARE_VISITS} fv WHERE fv.patient_id=p.patient_id "
            "AND fv.visit_date>=? AND fv.status='planned') AS has_planned "
            "FROM patients p "
            f"JOIN {visits.CARE_VISITS} v ON v.patient_id=p.patient_id AND v.status='done' "
            "WHERE p.status='active' GROUP BY p.patient_id "
            "HAVING MAX(v.visit_date)<=? "
            "ORDER BY last_done ASC, p.patient_id ASC LIMIT 20",
            (day, cutoff)):
        gap = (today - datetime.date.fromisoformat(row["last_done"])).days
        stale.append({"patient_id": row["patient_id"], "name": row["name"], "days_since": gap,
                      "has_planned": bool(row["has_planned"])})
    # The modules' items sit after the location count, where the screen has always read them.
    head = {"active": active, "hospitalized": hospitalized, "no_location": no_location}
    homecare_statistics.merge(head, extra or {}, "patients")
    return homecare_statistics.merge(head, {
        "no_next": no_next, "no_team": no_team,
        "no_next_patients": first_patients(no_next_where, (day,)), "no_team_patients": first_patients(no_team_where),
        "stale": stale}, "patients")


def _record_stats(db, today, extra=None):
    """記録と文書の進み具合。未確定・未記入は月末の負担の元。"""
    month_start, month_end = _month_bounds(today)
    done_count = _scalar(db, f"SELECT COUNT(*) FROM {visits.CARE_VISITS} WHERE visit_date>=? AND visit_date<=? AND status='done'",
                         (month_start, month_end))
    out = {"month_done": done_count, "memo_written": None, "memo_missing": None}
    if _table_exists(db, "visit_memos"):
        memo_count = _scalar(
            db, f"SELECT COUNT(DISTINCT v.visit_id) FROM {visits.CARE_VISITS} v JOIN visit_memos m USING(visit_id) "
                "WHERE v.status='done' AND v.visit_date>=? AND v.visit_date<=?", (month_start, month_end))
        out.update(memo_written=memo_count, memo_missing=done_count - memo_count)
    return homecare_statistics.merge(out, extra or {}, "records")


def _output_stats(db, today):
    """出力と渡した記録の数。刷ったのに渡した記録がない相手は確認の負担。"""
    out = {}
    if not (_table_exists(db, "schedule_output_summaries") and _table_exists(db, "schedule_handovers")):
        return out
    month = today.strftime("%Y-%m")
    issued = _scalar(db, "SELECT COUNT(*) FROM schedule_output_summaries WHERE month=?", (month,))
    handed = _scalar(
        db, "SELECT COUNT(*) FROM schedule_handovers h WHERE h.month=? AND h.reverses IS NULL "
            "AND NOT EXISTS (SELECT 1 FROM schedule_handovers r WHERE r.reverses=h.handover_id)", (month,))
    # 出したのに有効な渡した記録がない相手の数。月と相手の対で数える
    rows = db.execute(
        "SELECT s.recipient_type,s.recipient_id FROM schedule_output_summaries s WHERE s.month=? AND NOT EXISTS ("
        "SELECT 1 FROM schedule_handovers h WHERE h.recipient_type=s.recipient_type "
        "AND h.recipient_id=s.recipient_id AND h.month=s.month AND h.reverses IS NULL "
        "AND NOT EXISTS (SELECT 1 FROM schedule_handovers r WHERE r.reverses=h.handover_id))", (month,)).fetchall()
    return {"schedules_issued_month": issued, "handovers_month": handed, "issued_without_handover": len(rows)}


def _notice_stats(db, registry, today):
    """お知らせの未確認。見落としは確認の負担。お知らせは読取りのたびに計算される。"""
    import homecare_notices
    listing = homecare_notices.listing(db, registry, today.isoformat())
    out = {"open": len(listing["items"]), "high": listing["counts"]["high"],
           "acked": listing["counts"]["acked"]}
    if listing.get("unavailable"):
        # The counts are partial: the screen must not read them as complete zeros.
        out["unavailable"] = len(listing["unavailable"])
    return out


def _collab_stats(db, today, now_hhmm):
    """事業所内の連絡（未確認・未解決）とタスク（状態・期限超過・担当別）の集計。"""
    day = today.isoformat()
    tasks = None
    if _table_exists(db, "tenant_tasks"):
        row = db.execute(
            "SELECT "
            "COALESCE(SUM(t.status='open'), 0) AS open_cnt, "
            "COALESCE(SUM(t.status='in_progress'), 0) AS in_progress_cnt, "
            "COALESCE(SUM(t.status='done'), 0) AS done_cnt, "
            "COALESCE(SUM(t.status='cancelled'), 0) AS cancelled_cnt, "
            f"COALESCE(SUM(t.status IN ('open','in_progress') AND t.due_date IS NOT NULL AND {homecare_tasks.OVERDUE_SQL}), 0) AS overdue_cnt "
            "FROM tenant_tasks t",
            (day, day, now_hhmm)).fetchone()
        open_cnt = row["open_cnt"]
        in_progress_cnt = row["in_progress_cnt"]
        done_cnt = row["done_cnt"]
        cancelled_cnt = row["cancelled_cnt"]
        overdue_cnt = row["overdue_cnt"]
        denom = open_cnt + in_progress_cnt + done_cnt
        by_assignee = []
        for arow in db.execute(
                "SELECT t.assignee_staff_id AS staff_id, COALESCE(s.name, '未割当') AS name, "
                "COALESCE(SUM(t.status='open'), 0) AS open_cnt, "
                "COALESCE(SUM(t.status='in_progress'), 0) AS in_progress_cnt, "
                "COALESCE(SUM(t.status='done'), 0) AS done_cnt, "
                f"COALESCE(SUM(t.status IN ('open','in_progress') AND t.due_date IS NOT NULL AND {homecare_tasks.OVERDUE_SQL}), 0) AS overdue_cnt "
                "FROM tenant_tasks t LEFT JOIN staff s ON s.staff_id=t.assignee_staff_id "
                "WHERE t.status IN ('open','in_progress','done') "
                "GROUP BY t.assignee_staff_id "
                "ORDER BY (t.assignee_staff_id IS NULL), name",
                (day, day, now_hhmm)):
            by_assignee.append({
                "staff_id": arow["staff_id"],
                "name": arow["name"],
                "open": arow["open_cnt"],
                "in_progress": arow["in_progress_cnt"],
                "done": arow["done_cnt"],
                "overdue": arow["overdue_cnt"],
            })
        tasks = {
            "open": open_cnt,
            "in_progress": in_progress_cnt,
            "done": done_cnt,
            "cancelled": cancelled_cnt,
            "overdue": overdue_cnt,
            "completion_rate": round(done_cnt / denom, 3) if denom else None,
            "by_assignee": by_assignee,
        }
    messages = None
    if _table_exists(db, "tenant_messages"):
        unresolved = _scalar(
            db, "SELECT COUNT(*) FROM tenant_messages WHERE archived_at IS NULL AND needs_resolution=1 AND resolved_at IS NULL")
        unconfirmed = None
        if _table_exists(db, "tenant_message_mentions") and _table_exists(db, "tenant_message_acks"):
            unconfirmed = _scalar(
                db, "SELECT COUNT(DISTINCT m.message_id) FROM tenant_messages m "
                    "JOIN tenant_message_mentions mm ON mm.message_id=m.message_id "
                    "LEFT JOIN tenant_message_acks a ON a.message_id=m.message_id AND a.staff_id=mm.staff_id "
                    "WHERE m.archived_at IS NULL AND a.staff_id IS NULL")
        messages = {"unconfirmed": unconfirmed, "unresolved": unresolved}
    return {"tasks": tasks, "messages": messages}


def overview(db, registry, today=None, *, now_hhmm=None):
    """台帳の数字を全部まとめた1枚。読取りだけで、画面から見えないものは計算しない。"""
    observed = visits.site_now()
    day = datetime.date.fromisoformat(today) if isinstance(today, str) else (today or observed.date())
    effective_hhmm = observed.strftime("%H:%M") if now_hhmm is None else now_hhmm
    parts = _module_parts(db, registry, day)
    return {"date": day.isoformat(),
            "visits": _visit_stats(db, registry, day),
            "staff_load": _staff_load(db, registry, day),
            "patients": _patient_stats(db, day, parts["patients"]),
            "records": _record_stats(db, day, parts["records"]),
            "outputs": _output_stats(db, day),
            "notices": _notice_stats(db, registry, day),
            "collaboration": _collab_stats(db, day, effective_hhmm)}
