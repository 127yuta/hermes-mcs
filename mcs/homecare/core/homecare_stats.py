"""統計（#905 系の画面）: 台帳が把握している数字を1面に集めた読取り。書込みは一切しない。

集計は事実だけで、請求や算定の判断は人が行う。月末にまとめて苦しむ元（記録の未確定・メモの未記入・
保険の未登録）を早く数で示すことが、この面の役目。
"""
from collections import Counter
import datetime

import homecare_availability as availability
import homecare_locations as locations
import homecare_records as records
import homecare_visits as visits
from snapshot_access import table_exists as _table_exists


def _week_bounds(day):
    monday = day - datetime.timedelta(days=day.weekday())
    return monday.isoformat(), (monday + datetime.timedelta(days=6)).isoformat()


def _scalar(db, sql, params=()):
    row = db.execute(sql, params).fetchone()
    return row[0] if row else 0


def _visit_stats(db, day, week, month):
    """月をまたぐ週も含めて一度だけ読み、期間別の件数と職員別の週間件数を返す。"""
    week_start, week_end = week
    month_start, month_end = month
    rows = db.execute(
        "SELECT status,kind,visit_date,start_time,staff_id FROM visits WHERE visit_date>=? AND visit_date<=?",
        (min(month_start, week_start), max(month_end, week_end)))
    totals = {key: {"planned": 0, "done": 0, "cancelled": 0, "total": 0}
              for key in ("today", "week", "month")}
    today = totals["today"]
    today.update(timeless=0, unassigned=0)
    by_kind = Counter()
    weekly = Counter()
    for row in rows:
        date, status = row["visit_date"], row["status"]
        if date == day:
            today[status] += 1
            if status == "planned":
                today["timeless"] += not row["start_time"]
                today["unassigned"] += row["staff_id"] is None
        if week_start <= date <= week_end:
            totals["week"][status] += 1
            if status in ("planned", "done"):
                weekly[row["staff_id"]] += 1
        if month_start <= date <= month_end:
            totals["month"][status] += 1
            if status == "done":
                by_kind[row["kind"]] += 1
    for counts in totals.values():
        counts["total"] = counts["planned"] + counts["done"] + counts["cancelled"]
    monthly = totals["month"]
    settled = monthly["done"] + monthly["cancelled"]
    monthly.update(by_kind=dict(by_kind),
                   emergency_done=sum(n for kind, n in by_kind.items() if "emergency" in kind),
                   cancel_share=round(monthly["cancelled"] / settled, 3) if settled else 0)
    return totals, weekly


def _staff_load(db, counts):
    """職員ごとの今週の件数と稼働の目安。週40回の確認の目安は請求の判断ではない。

    件数は週の残りに入っている予定も数える — 負荷の確認は週の途中でこそ意味がある。
    """
    out = []
    schedules = availability.all_staff(db)
    over_weekly = []
    for staff in db.execute("SELECT staff_id,name FROM staff WHERE active=1 ORDER BY name"):
        schedule = schedules.get(staff["staff_id"], availability.DEFAULTS)
        weekdays = sum(d != "" for d in schedule["weekdays"].split(","))
        week_count = counts.get(staff["staff_id"], 0)
        item = {"staff_id": staff["staff_id"], "name": staff["name"], "week_count": week_count}
        out.append({**item, "week_target": weekdays * schedule["daily_target"]})
        if week_count > 40:
            over_weekly.append(item)
    return {"items": out, "over_weekly_guide": over_weekly,
            "note": "週40回は目安の確認で、請求や算定の判断ではありません"}


def _patient_stats(db, today):
    """患者の数と、記録の穴（保険・位置・次の予定・担当・長期の空白）。"""
    day = today.isoformat()
    active = _scalar(db, "SELECT COUNT(*) FROM patients WHERE status='active'")
    hospitalized = _scalar(
        db, "SELECT COUNT(DISTINCT patient_id) FROM patient_absences WHERE started_on<=? "
            "AND (ended_on IS NULL OR ended_on>=?) AND kind='hospital'", (day, day))
    no_location = sum(not locations.matches_address(address, digest) for address, digest in db.execute(
        "SELECT p.address,l.address_sha256 FROM patients p LEFT JOIN patient_locations l USING(patient_id) "
        "WHERE p.status='active'"))
    no_next = {row[0] for row in db.execute(
        "SELECT p.patient_id FROM patients p WHERE p.status='active' "
        "AND NOT EXISTS (SELECT 1 FROM visits v WHERE v.patient_id=p.patient_id "
        "AND v.status='planned' AND v.visit_date>=?)", (day,))}
    no_team = _scalar(
        db, "SELECT COUNT(*) FROM patients p WHERE p.status='active' "
            "AND NOT EXISTS (SELECT 1 FROM care_team ct JOIN staff s USING(staff_id) "
            "WHERE ct.patient_id=p.patient_id AND ct.ended_at IS NULL AND s.active=1)")
    no_coverage = None
    if _table_exists(db, "pharmacy_patient_coverages"):
        no_coverage = _scalar(
            db, "SELECT COUNT(*) FROM patients p WHERE p.status='active' AND NOT EXISTS (SELECT 1 FROM "
                "pharmacy_patient_coverages c WHERE c.patient_id=p.patient_id)")
    stale = []
    for row in db.execute(
            "SELECT p.patient_id,p.name,MAX(v.visit_date) AS last_done FROM patients p "
            "JOIN visits v ON v.patient_id=p.patient_id AND v.status='done' "
            "WHERE p.status='active' GROUP BY p.patient_id"):
        gap = (today - datetime.date.fromisoformat(row["last_done"])).days
        if gap >= 14:
            stale.append({"patient_id": row["patient_id"], "name": row["name"], "days_since": gap,
                          "has_planned": row["patient_id"] not in no_next})
    return {"active": active, "hospitalized": hospitalized, "no_location": no_location,
            "no_coverage": no_coverage, "no_next": len(no_next), "no_team": no_team,
            "stale": sorted(stale, key=lambda row: -row["days_since"])[:20]}


def _record_stats(db, month, done_count):
    """記録と文書の進み具合。未確定・未記入は月末の負担の元。"""
    month_start, month_end = month
    out = {"month_done": done_count, "memo_written": None, "memo_missing": None}
    if _table_exists(db, "visit_memos"):
        memo_count = _scalar(
            db, "SELECT COUNT(DISTINCT v.visit_id) FROM visits v JOIN visit_memos m USING(visit_id) "
                "WHERE v.status='done' AND v.visit_date>=? AND v.visit_date<=?", (month_start, month_end))
        out.update(memo_written=memo_count, memo_missing=done_count - memo_count)
    if _table_exists(db, "pharmacy_visit_records"):
        out["rx_records_draft"] = _scalar(
            db, "SELECT COUNT(*) FROM pharmacy_visit_records WHERE status='draft'")
        out["rx_records_confirmed_month"] = _scalar(
            db, "SELECT COUNT(*) FROM pharmacy_visit_records r JOIN visits v USING(visit_id) "
                "WHERE r.status='confirmed' AND v.visit_date>=? AND v.visit_date<=?", (month_start, month_end))
    if _table_exists(db, "pharmacy_reports"):
        out["rx_reports_draft"] = _scalar(
            db, "SELECT COUNT(*) FROM pharmacy_reports WHERE status='draft'")
    if _table_exists(db, "pharmacy_care_plans"):
        out["care_plans_draft"] = _scalar(
            db, "SELECT COUNT(*) FROM pharmacy_care_plans WHERE status='draft'")
    return out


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
    missing = _scalar(
        db, "SELECT COUNT(*) FROM schedule_output_summaries s WHERE s.month=? AND NOT EXISTS ("
        "SELECT 1 FROM schedule_handovers h WHERE h.recipient_type=s.recipient_type "
        "AND h.recipient_id=s.recipient_id AND h.month=s.month AND h.reverses IS NULL "
        "AND NOT EXISTS (SELECT 1 FROM schedule_handovers r WHERE r.reverses=h.handover_id))", (month,))
    return {"schedules_issued_month": issued, "handovers_month": handed, "issued_without_handover": missing}


def _notice_stats(db, registry, today):
    """お知らせの未確認。見落としは確認の負担。お知らせは読取りのたびに計算される。"""
    import homecare_notices
    listing = homecare_notices.listing(db, registry, today.isoformat())
    return {"open": len(listing["items"]), "high": listing["counts"]["high"],
            "acked": listing["counts"]["acked"]}


def overview(db, registry, today=None):
    """台帳の数字を全部まとめた1枚。読取りだけで、画面から見えないものは計算しない。"""
    if isinstance(today, str):
        today = datetime.date.fromisoformat(today)
    day = today or datetime.date.fromisoformat(visits.site_today())
    date = day.isoformat()
    month = records.month_bounds(date[:7])
    counts, weekly = _visit_stats(db, date, _week_bounds(day), month)
    return {"date": date,
            "visits": counts,
            "staff_load": _staff_load(db, weekly),
            "patients": _patient_stats(db, day),
            "records": _record_stats(db, month, counts["month"]["done"]),
            "outputs": _output_stats(db, day),
            "notices": _notice_stats(db, registry, day)}
