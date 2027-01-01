"""統計（#905 系の画面）: 台帳が把握している数字を1面に集めた読取り。書込みは一切しない。

集計は事実だけで、請求や算定の判断は人が行う。月末にまとめて苦しむ元（記録の未確定・メモの未記入・
保険の未登録）を早く数で示すことが、この面の役目。
"""
import base64
import binascii
import datetime
import json

import homecare_availability
import homecare_locations as locations
import homecare_records as records
import homecare_statistics
import homecare_tasks
import homecare_visits as visits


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


def _weekly_guides(registry):
    """モジュールの宣言から、週の始まりの曜日ごとに週次計上の対象種類を集める。"""
    guides = {}
    for module in getattr(registry, "modules", ()):
        kinds = {kind for group, members in module.visit_counting.items() if "weekly" in group for kind in members}
        if kinds:
            guides.setdefault(module.week_first_day, set()).update(kinds)
    return guides


def _staff_counts(db, week, kinds=(), *, joined=False):
    """1週間の実施と予定の職員ごとの件数。同一 round_id（施設巡回）は1件にまとめる。``joined`` は同行した訪問も数える。"""
    only = f"AND kind IN ({','.join('?' for _ in kinds)}) " if kinds else ""
    return {row["staff_id"]: row["c"] for row in db.execute(
        "SELECT staff_id, COUNT(DISTINCT CASE WHEN round_id IS NOT NULL "
        "THEN 'r:' || round_id ELSE 'v:' || visit_id END) AS c "
        f"FROM {visits.STAFF_VISITS} WHERE visit_date>=? AND visit_date<=? AND status IN ('planned','done') "
        f"AND {visits.CARE_KIND} {'' if joined else 'AND companion=0 '}{only}GROUP BY staff_id", (*week, *sorted(kinds)))}


def _staff_load(db, registry, today):
    """職員ごとの今週の件数と稼働の目安。週40回の確認の目安は請求の判断ではない。

    件数は週の残りに入っている予定も数える — 負荷の確認は週の途中でこそ意味がある。
    稼働の件数は1日の目安と同じく同行を含み、週40回の確認は担当した訪問だけを数える。
    稼働の目安は月曜〜日曜、週40回の確認はモジュールが宣言した週で数える（#1342）。
    """
    counts = _staff_counts(db, _week(today), joined=True)
    guides = [(_week(today, first_day), kinds) for first_day, kinds in sorted(_weekly_guides(registry).items())]
    guides = guides or [(_week(today), set())]
    guide_counts = [_staff_counts(db, week, kinds) for week, kinds in guides]
    out = []
    over_weekly = []
    # 既定値は設定行がない職員に限り、保存済みの値が壊れていても補わない。
    for staff in db.execute(
            "SELECT s.staff_id,s.name,"
            "CASE WHEN a.staff_id IS NULL THEN :weekdays ELSE a.weekdays END AS weekdays,"
            "CASE WHEN a.staff_id IS NULL THEN :daily_target ELSE a.daily_target END AS daily_target "
            "FROM staff s LEFT JOIN staff_availability a USING(staff_id) WHERE s.active=1 ORDER BY s.name",
            homecare_availability.DEFAULTS):
        weekdays = len([d for d in staff["weekdays"].split(",") if d != ""])
        target_day = staff["daily_target"]
        out.append({"staff_id": staff["staff_id"], "name": staff["name"], "week_count": counts.get(staff["staff_id"], 0),
                    "week_target": weekdays * target_day})
        for counted in guide_counts:
            if counted.get(staff["staff_id"], 0) > 40:
                over_weekly.append({"staff_id": staff["staff_id"], "name": staff["name"],
                                    "week_count": counted[staff["staff_id"]]})
    return {"items": out, "weekly_guide_kinds": sorted(kind for _, kinds in guides for kind in kinds),
            "weekly_guide_periods": [list(week) for week, _ in guides], "over_weekly_guide": over_weekly,
            "note": "週40回は目安の確認で、請求や算定の判断ではありません"}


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


PATIENT_LIST_PAGE_SIZE = 20
_PATIENT_LIST_CATEGORIES = frozenset({"no_next", "no_team", "stale"})
_CURSOR_KEYS = frozenset({"v", "category", "day", "revision", "scope", "staff", "total", "last"})


def _ledger_revision(db):
    """The audit generation whose matching pages may be concatenated."""
    row = db.execute("SELECT COALESCE(max(event_id),0) FROM audit_events").fetchone()
    return row[0]


def _no_next_where():
    return ("FROM patients p WHERE p.status='active' "
            f"AND NOT EXISTS (SELECT 1 FROM {visits.CARE_VISITS} v WHERE v.patient_id=p.patient_id "
            "AND v.status='planned' AND v.visit_date>=?)")


def _no_team_where():
    return ("FROM patients p WHERE p.status='active' "
            "AND NOT EXISTS (SELECT 1 FROM care_team ct JOIN staff s USING(staff_id) "
            "WHERE ct.patient_id=p.patient_id AND ct.ended_at IS NULL AND s.active=1)")


def _stale_cutoff(today):
    return (today - datetime.timedelta(days=14)).isoformat()


def _stale_rows(db, today, *, after=None, limit, include_total=False):
    day = today.isoformat()
    having = "HAVING MAX(v.visit_date)<=?"
    args = [day, _stale_cutoff(today)]
    if after is not None:
        last_done, patient_id = after
        having += " AND (MAX(v.visit_date)>? OR (MAX(v.visit_date)=? AND p.patient_id>?))"
        args.extend((last_done, last_done, patient_id))
    args.append(limit)
    total = "COUNT(*) OVER () AS total_count," if include_total else ""
    return db.execute(
        "SELECT p.patient_id,p.name,MAX(v.visit_date) AS last_done, " + total +
        f"EXISTS(SELECT 1 FROM {visits.CARE_VISITS} fv WHERE fv.patient_id=p.patient_id "
        "AND fv.visit_date>=? AND fv.status='planned') AS has_planned "
        "FROM patients p "
        f"JOIN {visits.CARE_VISITS} v ON v.patient_id=p.patient_id AND v.status='done' "
        "WHERE p.status='active' GROUP BY p.patient_id "
        f"{having} ORDER BY last_done ASC, p.patient_id ASC LIMIT ?",
        args).fetchall()


def _patient_rows(db, category, today, *, after=None, limit, include_total=False):
    if category == "stale":
        return _stale_rows(db, today, after=after, limit=limit, include_total=include_total)
    where = _no_next_where() if category == "no_next" else _no_team_where()
    total = ",COUNT(*) OVER () AS total_count" if include_total else ""
    sql = "SELECT p.patient_id,p.name" + total + " " + where
    args = [today.isoformat()] if category == "no_next" else []
    if after is not None:
        sql += " AND p.patient_id>?"
        args.append(after)
    sql += " ORDER BY p.patient_id LIMIT ?"
    args.append(limit)
    return db.execute(sql, args).fetchall()


def _patient_key(category, row):
    if category == "stale":
        return [row["last_done"], row["patient_id"]]
    return row["patient_id"]


def _patient_item(category, row, today):
    item = {"patient_id": row["patient_id"], "name": row["name"]}
    if category == "stale":
        item.update(days_since=(today - datetime.date.fromisoformat(row["last_done"])).days,
                    has_planned=bool(row["has_planned"]))
    return item


def _encode_page_cursor(category, day, revision, total, last, staff_id):
    payload = {"v": 1, "category": category, "day": day, "revision": revision,
               "scope": "office", "staff": staff_id, "total": total, "last": last}
    raw = json.dumps(payload, separators=(",", ":")).encode("ascii")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_page_cursor(value):
    if not isinstance(value, str) or not value or len(value) > 300 or not value.isascii():
        raise ValueError("bad_request")
    try:
        padded = value + "=" * (-len(value) % 4)
        payload = json.loads(base64.b64decode(padded, altchars=b"-_", validate=True).decode("ascii"))
    except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError, ValueError):
        raise ValueError("bad_request") from None
    if type(payload) is not dict or set(payload) != _CURSOR_KEYS or type(payload["v"]) is not int or payload["v"] != 1:
        raise ValueError("bad_request")
    category = payload["category"]
    day = payload["day"]
    revision = payload["revision"]
    last = payload["last"]
    if (not isinstance(category, str) or category not in _PATIENT_LIST_CATEGORIES or not records.calendar_date(day)
            or type(revision) is not int or not 0 <= revision <= 2**63 - 1
            or type(payload["total"]) is not int or not 0 <= payload["total"] <= 2**63 - 1
            or payload["scope"] != "office"
            or (payload["staff"] is not None and (type(payload["staff"]) is not int or not 0 < payload["staff"] <= 2**63 - 1))):
        raise ValueError("bad_request")
    if category == "stale":
        if (type(last) is not list or len(last) != 2 or not records.calendar_date(last[0])
                or type(last[1]) is not int or not 0 < last[1] <= 2**63 - 1):
            raise ValueError("bad_request")
    elif type(last) is not int or not 0 < last <= 2**63 - 1:
        raise ValueError("bad_request")
    return {"category": category, "day": day, "revision": revision, "total": payload["total"], "staff": payload["staff"],
            "last": tuple(last) if category == "stale" else last}


def _list_metadata(category, total, rows, today, revision, staff_id):
    cursor = None
    if total > len(rows) and rows:
        cursor = _encode_page_cursor(category, today.isoformat(), revision, total, _patient_key(category, rows[-1]), staff_id)
    return {"total": total, "next_cursor": cursor}


def patient_page(db, cursor, *, day=None, category=None, staff_id=None):
    """The next bounded page behind one patient count, tied to the original reader and ledger revision."""
    state = _decode_page_cursor(cursor)
    if ((day not in (None, "") and day != state["day"])
            or (category not in (None, "") and category != state["category"])):
        raise ValueError("bad_request")
    if state["staff"] != staff_id:
        raise ValueError("stale_client")
    revision = _ledger_revision(db)
    if revision != state["revision"]:
        raise ValueError("stale_client")
    today = datetime.date.fromisoformat(state["day"])
    total = state["total"]
    rows = _patient_rows(db, state["category"], today, after=state["last"], limit=PATIENT_LIST_PAGE_SIZE + 1)
    page = rows[:PATIENT_LIST_PAGE_SIZE]
    more = len(rows) > PATIENT_LIST_PAGE_SIZE
    return {"category": state["category"], "day": state["day"], "revision": revision, "total": total,
            "items": [_patient_item(state["category"], row, today) for row in page], "more": more,
            "next_cursor": _encode_page_cursor(state["category"], state["day"], revision, total,
                                               _patient_key(state["category"], page[-1]), staff_id) if more and page else None}


def _patient_stats(db, today, extra=None, *, staff_id=None):
    """患者の数と、記録の穴（保険・位置・次の予定・担当・長期の空白）。"""
    day = today.isoformat()
    active = _scalar(db, "SELECT COUNT(*) FROM patients WHERE status='active'")
    hospitalized = _scalar(
        db, "SELECT COUNT(DISTINCT a.patient_id) FROM patient_absences a "
            "JOIN patients p ON p.patient_id=a.patient_id "
            "WHERE p.status='active' AND a.started_on<=? "
            "AND (a.ended_on IS NULL OR a.ended_on>=?) AND a.kind='hospital'", (day, day))
    no_location = sum(point is None for _, point, _ in locations.patient_points(db, active_only=True))
    revision = _ledger_revision(db)
    first = {category: _patient_rows(db, category, today, limit=PATIENT_LIST_PAGE_SIZE, include_total=True)
             for category in ("no_next", "no_team", "stale")}
    counts = {category: first[category][0]["total_count"] if first[category] else 0
              for category in ("no_next", "no_team", "stale")}
    lists = {category: _list_metadata(category, counts[category], first[category], today, revision, staff_id)
             for category in ("no_next", "no_team", "stale")}
    # The modules' items sit after the location count, where the screen has always read them.
    head = {"active": active, "hospitalized": hospitalized, "no_location": no_location}
    homecare_statistics.merge(head, extra or {}, "patients")
    return homecare_statistics.merge(head, {
        "no_next": counts["no_next"], "no_team": counts["no_team"], "stale_total": counts["stale"],
        "no_next_patients": [_patient_item("no_next", row, today) for row in first["no_next"]],
        "no_team_patients": [_patient_item("no_team", row, today) for row in first["no_team"]],
        "stale": [_patient_item("stale", row, today) for row in first["stale"]],
        "patient_list_revision": revision, "patient_lists": lists}, "patients")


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


def overview(db, registry, today=None, *, now_hhmm=None, staff_id=None):
    """台帳の数字を全部まとめた1枚。読取りだけで、画面から見えないものは計算しない。"""
    observed = visits.site_now()
    day = datetime.date.fromisoformat(today) if isinstance(today, str) else (today or observed.date())
    effective_hhmm = observed.strftime("%H:%M") if now_hhmm is None else now_hhmm
    parts = _module_parts(db, registry, day)
    return {"date": day.isoformat(),
            "visits": _visit_stats(db, registry, day),
            "staff_load": _staff_load(db, registry, day),
            "patients": _patient_stats(db, day, parts["patients"], staff_id=staff_id),
            "records": _record_stats(db, day, parts["records"]),
            "outputs": _output_stats(db, day),
            "notices": _notice_stats(db, registry, day),
            "collaboration": _collab_stats(db, day, effective_hhmm)}
