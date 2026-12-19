"""Home-care register aggregates for the dated office statistics report."""
from collections import Counter, defaultdict
from datetime import date, timedelta
import json

import pharmacy_expected
from office_report import UNREAD, average, day_at, middle, ratio


def _visit_where(r):
    """The optional home-care cohort filter; ``r.kind`` itself is whitelisted by office_report.options."""
    if r.kind in ("staff", "patient"):
        return " AND v." + r.kind + "_id=?", [r.value]
    if r.kind == "facility":
        return (""" AND EXISTS(SELECT 1 FROM patient_residencies x WHERE x.patient_id=v.patient_id
                    AND x.facility_id=? AND x.started_on<=v.visit_date
                    AND (x.ended_on IS NULL OR x.ended_on>=v.visit_date))""", [r.value])
    return "", []


def _text_day(value):
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def _table_exists(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def patients(r, db, today, linked):
    people = {p: (status, day_at(created)) for p, status, created in db.execute(
        "SELECT patient_id,status,created_at FROM patients")}
    active = {p for p, (status, _) in people.items() if status == "active"}
    suspended = sum(status == "suspended" for status, _ in people.values())
    ended_now = sum(status == "ended" for status, _ in people.values())
    new = [d for _, d in people.values() if r.start <= d <= r.end]
    ended = {}
    for p, at, before, after in db.execute(
            "SELECT entity_id,at,before_json,after_json FROM audit_events WHERE kind='patient.update' "
            "AND at>=? AND at<? ORDER BY event_id", (r.lo, r.hi)):
        if json.loads(before)["status"] != "ended" and json.loads(after)["status"] == "ended":
            ended[p] = day_at(at)
    r.trend("新規登録", new)
    r.trend("終了", ended.values())
    r.add("患者の増減", ("新規登録", len(new), "人"), ("終了への変更（実人数）", len(ended), "人"),
          ("登録数と終了人数の差", len(new) - len(ended), "人"))
    day = str(today)
    residents = {p for p, in db.execute(
        "SELECT patient_id FROM patient_residencies WHERE started_on<=? AND (ended_on IS NULL OR ended_on>=?)",
        (day, day))}
    coverage = defaultdict(set)
    for p, kind in db.execute(
            "SELECT patient_id,kind FROM pharmacy_patient_coverages "
            "WHERE started_on<=? AND (ended_on='' OR ended_on>=?)", (day, day)):
        if p in active:
            coverage[kind].add(p)
    absence = defaultdict(set)
    for p, kind in db.execute(
            "SELECT DISTINCT patient_id,kind FROM patient_absences "
            "WHERE started_on<=? AND (ended_on IS NULL OR ended_on>=?)", (day, day)):
        if p in active:
            absence[kind].add(p)
    recent = {p for p, in db.execute(
        "SELECT DISTINCT patient_id FROM visits WHERE status='done' AND visit_date BETWEEN date(?,'-29 days') AND ?",
        (day, day))}
    r.add("利用中の患者・現在", ("利用中", len(active), "人"), ("休止中", suspended, "人"), ("終了", ended_now, "人"),
          ("施設入居", len(active & residents), "人"),
          ("施設登録なし（個人宅を含む）", len(active - residents), "人"),
          ("医療保険", len(coverage["medical"]), "人"), ("介護保険", len(coverage["care"]), "人"),
          ("入院中", len(absence["hospital"]), "人"), ("外泊中", len(absence["overnight"]), "人"),
          ("MCS未連携", len(active - linked), "人"),
          ("30日間に訪問実施記録なし", len(active - recent), "人"),
          ("登録からの平均日数（休止期間を含む）",
           average([(today - people[p][1]).days for p in active if people[p][1] <= today]), "日"))


def visits(r, db, today=None):
    cohort, cohort_args = _visit_where(r)
    args = [r.start.isoformat(), r.end.isoformat(), *cohort_args]
    rows = [dict(row) for row in db.execute(
        """SELECT v.visit_id,v.patient_id,v.staff_id,v.visit_date,v.start_time,v.status,v.kind,v.created_at,
                  v.series_id,v.round_id FROM visits v WHERE v.visit_date BETWEEN ? AND ?""" + cohort +
        " ORDER BY visit_date,visit_id", args)]
    done = [v for v in rows if v["status"] == "done"]
    planned = [v for v in rows if v["status"] == "planned"]
    cancelled = len(rows) - len(done) - len(planned)
    if today is None:
        import homecare_visits
        today_str = homecare_visits.site_today()
    else:
        today_str = str(today)
    overdue_planned = sum(v["visit_date"] < today_str for v in planned)
    people = defaultdict(list)
    staff = Counter()
    hours, days, kinds = Counter(), Counter(), Counter()
    for visit in done:
        day = date.fromisoformat(visit["visit_date"])
        people[visit["patient_id"]].append(day)
        staff[visit["staff_id"]] += 1
        days[day.weekday()] += 1
        start = visit["start_time"]
        hours["時刻未定" if not start else "午前" if start < "12:00" else "午後" if start < "18:00" else "18時以降"] += 1
        kinds[visit["kind"]] += 1
    gaps = [(b - a).days for dates in people.values() for a, b in zip(dates, dates[1:])]
    r.trend("訪問実施", (v["visit_date"] for v in done))
    r.trend("訪問予定", (v["visit_date"] for v in planned))
    r.trend("訪問中止", (v["visit_date"] for v in rows if v["status"] == "cancelled"))
    emergency = kinds["pharmacy.emergency_visit"] + kinds["pharmacy.emergency_joint"]
    regular = kinds["pharmacy.home_visit"]
    r.add("訪問の予実対比", ("予定合計（中止を含む）", len(rows)), ("実施", len(done)),
          ("未実施・予定", len(planned)), ("期日超過（予定のまま）", overdue_planned),
          ("中止", cancelled), ("達成率（中止を除く）", ratio(len(done), len(done) + len(planned)), "%"))
    r.add("訪問日別の実績", ("登録訪問（中止を含む）", len(rows)), ("現在も予定", len(planned)),
          ("実施", len(done)), ("中止", cancelled), ("実施率", ratio(len(done), len(rows)), "%"),
          ("中止率", ratio(cancelled, len(rows)), "%"), ("実施患者", len(people), "人"),
          ("実施職員", len(staff), "人"), ("実施職員あたり", average(list(staff.values())), "件"),
          ("定期訪問", regular), ("定期訪問の割合", ratio(regular, len(done)), "%"),
          ("緊急訪問・緊急共同指導", emergency), ("緊急の割合", ratio(emergency, len(done)), "%"),
          ("定期シリーズ外の実施（臨時を含む）", sum(v["series_id"] is None for v in done)),
          ("臨時の割合", ratio(sum(v["series_id"] is None for v in done), len(done)), "%"),
          ("当日登録", sum(str(day_at(v["created_at"])) == v["visit_date"] for v in rows)),
          ("施設巡回で訪問した患者", len({v["patient_id"] for v in done if v["round_id"] is not None}), "人"),
          ("訪問間隔・平均", average(gaps), "日"), ("訪問間隔・中央値", middle(gaps), "日"))
    r.add("実施回数と時間帯", *((f"{n}回" if n < 5 else "5回以上",
          sum(min(len(ds), 5) == n for ds in people.values()), "人") for n in range(1, 6)),
          *((label + "曜日", days[i]) for i, label in enumerate("月火水木金土日")),
          *((k, hours[k]) for k in ("午前", "午後", "18時以降", "時刻未定")))
    ids = {v["visit_id"] for v in rows}
    changes = 0
    for vid, before, after in db.execute(
            "SELECT entity_id,before_json,after_json FROM audit_events "
            "WHERE kind='visit.update' AND at>=? AND at<?", (r.lo, r.hi)):
        if vid in ids:
            old, new = json.loads(before), json.loads(after)
            changes += any(old.get(k) != new.get(k) for k in ("visit_date", "start_time", "staff_id"))
    patient_days = Counter((v["patient_id"], v["visit_date"]) for v in planned)
    r.add("予定の変更", ("期間内の訪問で日時・担当を期間内に変更", changes, "回"),
          ("同じ患者に同日の予定が2件以上ある日", sum(n > 1 for n in patient_days.values()), "件"))
    return {v["visit_id"]: v["visit_date"] for v in done if v["kind"].startswith("pharmacy.")
            and v["kind"] != "pharmacy.delivery"}


def documents(r, db, done):
    cohort, cohort_args = _visit_where(r)
    base_where = (
        " WHERE v.visit_date BETWEEN ? AND ? AND v.status='done'"
        " AND v.kind LIKE 'pharmacy.%' AND v.kind!='pharmacy.delivery'" + cohort
    )
    base_args = [r.start.isoformat(), r.end.isoformat(), *cohort_args]
    records = {}
    leftover = 0
    for rid, vid, state, at, lo_text, lo_none in db.execute(
            "SELECT pr.record_id,pr.visit_id,pr.status,pr.confirmed_at,pr.leftover,pr.leftover_none "
            "FROM pharmacy_visit_records pr JOIN visits v ON v.visit_id=pr.visit_id" + base_where,
            base_args):
        if vid in done:
            records[rid] = (done[vid], state, at)
            if (lo_text or "").strip() != "" and not lo_none:
                leftover += 1
    delays = [(day_at(at) - date.fromisoformat(day)).days for day, state, at in records.values()
              if state == "confirmed" and at and str(day_at(at)) >= day]
    drafts = sum(state == "draft" for _, state, _ in records.values())
    revised_ids = [
        rid for rid, in db.execute(
            "SELECT rev.record_id FROM pharmacy_visit_record_revisions rev "
            "JOIN pharmacy_visit_records pr ON pr.record_id=rev.record_id "
            "JOIN visits v ON v.visit_id=pr.visit_id" + base_where,
            base_args)
        if rid in records
    ]
    revision_rows = len(revised_ids)
    revisions = len(set(revised_ids))
    r.trend("訪問記録あり", (day for day, _, _ in records.values()))
    r.add("薬局の訪問記録・配薬のみを除く", ("実施済み・記録なし", len(done) - len(records)),
          ("記録下書き", drafts), ("残薬欄に記載あり", leftover),
          ("記録確定までの平均日数", average(delays), "日"),
          ("記録確定までの中央値", middle(delays), "日"),
          ("実施当日の記録確定率", ratio(delays.count(0), len(done)), "%"),
          ("確定後の訂正版", revision_rows, "版"), ("訂正のある記録", revisions, "件"))
    reported, provided, lags = set(), Counter(), []
    drafts = pending = report_total = 0
    for rid, recipient, state, day in db.execute(
            "SELECT rep.record_id,rep.recipient_kind,rep.status,rep.provided_on "
            "FROM pharmacy_reports rep "
            "JOIN pharmacy_visit_records pr ON pr.record_id=rep.record_id "
            "JOIN visits v ON v.visit_id=pr.visit_id" + base_where,
            base_args):
        if rid not in records:
            continue
        report_total += 1
        reported.add(rid)
        drafts += state == "draft"
        pending += state == "confirmed" and not day
        if day and state == "confirmed":
            provided[recipient] += 1
            if day >= records[rid][0]:
                lags.append((date.fromisoformat(day) - date.fromisoformat(records[rid][0])).days)
    r.add("報告書・訪問日基準", ("確定記録で報告書なし", sum(
              state == "confirmed" and rid not in reported for rid, (_, state, _) in records.items())),
          ("報告書あり（訪問記録数）", len(reported)), ("報告書合計（通数）", report_total, "通"),
          ("下書き", drafts), ("確定・提供記録なし", pending),
          ("医師へ提供", provided["physician"]), ("ケアマネへ提供", provided["caremanager"]),
          ("提供までの平均日数", average(lags), "日"), ("提供までの中央値", middle(lags), "日"))


def current_documents(r, db):
    """The backlog visible now, independent of the selected report period."""
    cohort, args = _visit_where(r)
    rows = db.execute(
        """SELECT v.visit_id,v.visit_date,v.status,
                  (SELECT r.status FROM pharmacy_visit_records r WHERE r.visit_id=v.visit_id) AS record_state
           FROM visits v WHERE v.status='done' AND v.kind LIKE 'pharmacy.%'
           AND v.kind!='pharmacy.delivery' AND v.visit_date<=?""" + cohort,
        [str(r.start), *args]).fetchall()
    no_record = sum(row["record_state"] is None for row in rows)
    drafts = sum(row["record_state"] == "draft" for row in rows)
    report_rows = db.execute(
        """SELECT r.status,r.provided_on FROM pharmacy_reports r
           JOIN pharmacy_visit_records vr USING(record_id)
           JOIN visits v ON v.visit_id=vr.visit_id
           WHERE v.status='done' AND v.kind LIKE 'pharmacy.%' AND v.kind!='pharmacy.delivery'
           AND v.visit_date<=?""" + cohort, [str(r.start), *args]).fetchall()
    r.add("記録・報告書の残り・現在", ("実施済み・記録なし", no_record), ("記録下書き", drafts),
          ("報告書下書き", sum(row["status"] == "draft" for row in report_rows)),
          ("報告書確定・提供記録なし", sum(row["status"] == "confirmed" and not row["provided_on"]
                                      for row in report_rows)))


def forecast(r, db, today):
    tomorrow = today + timedelta(days=1)
    next_month = (today.replace(day=28) + timedelta(days=4)).replace(day=1)
    last = (next_month.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    # 予測の抽出は翌月末と30日先の遅い方まで。月末直後は30日の窓が翌月末をはみ出すため。
    query_end = max(last, today + timedelta(days=30))
    rows = [(date.fromisoformat(day), patient, staff, start, vid, round_id)
            for day, patient, staff, start, vid, round_id in db.execute(
                "SELECT visit_date,patient_id,staff_id,start_time,visit_id,round_id FROM visits "
                "WHERE status='planned' AND visit_date>=? AND visit_date<=?", (str(today), str(query_end)))
            if r.kind != "staff" or staff == r.value]
    # 翌月末までを読む指標は、30日の窓用に延長した抽出から該当の日までに絞る
    slots = Counter((day, staff, start) for day, _, staff, start, _, _ in rows if staff and start and day <= last)
    load_units = defaultdict(set)
    for day, _, staff, _, vid, round_id in rows:
        if staff and day <= last:
            load_units[(day, staff)].add(("r", round_id) if round_id is not None else ("v", vid))
    loads = {key: len(units) for key, units in load_units.items()}
    targets = {staff: (days.split(","), target) for staff, days, target in db.execute(
        "SELECT staff_id,weekdays,daily_target FROM staff_availability")}
    daily = Counter(day for day, _, _, _, _, _ in rows if next_month <= day <= last)
    patient_days = Counter((patient, day) for day, patient, _, _, _, _ in rows if day <= last)
    r.trend("翌月の予定", daily.elements())
    over_target = sum(n > targets[staff][1] for (day, staff), n in loads.items()
                      if staff in targets and str(day.weekday()) in targets[staff][0])
    measured_days = sum(1 for (day, staff), _ in loads.items()
                        if staff in targets and str(day.weekday()) in targets[staff][0])
    r.add("訪問予定・今日を除く", *((f"今後{n}日間", sum(tomorrow <= day <= today + timedelta(days=n) for day, *_ in rows))
          for n in (1, 7, 14, 30)), ("翌月の最多訪問日・件数", max(daily.values(), default=0)),
          ("翌月の担当未定", sum(next_month <= day <= last and staff is None for day, _, staff, _, _, _ in rows)),
          ("今日から翌月末まで・同一職員の同時刻開始", sum(n > 1 for n in slots.values()), "枠"),
          ("同じ患者に同日の予定が2件以上ある日", sum(n > 1 for n in patient_days.values()), "件"),
          ("勤務曜日の目標超過", over_target, "人日"), ("目標超過の割合・計測できた人日", ratio(over_target, measured_days), "%"))
    if r.kind not in ("", "staff"):
        return
    # 次回訪問の有無は翌月末までの予測とは別に、上限なく調べる（月またぎの先の予定を「なし」と誤らない）
    staff_where = "AND staff_id=?" if r.kind == "staff" else ""
    upcoming = {patient: date.fromisoformat(day) for patient, day in db.execute(
        "SELECT patient_id,MIN(visit_date) FROM visits WHERE status='planned' AND visit_date>=? "
        + staff_where + " GROUP BY patient_id", (str(today), *([r.value] if r.kind == "staff" else [])))}
    all_active = {p for p, in db.execute("SELECT patient_id FROM patients WHERE status='active'")}
    if r.kind == "staff":
        assigned = {p for p, in db.execute(
            "SELECT DISTINCT ct.patient_id FROM care_team ct "
            "WHERE ct.staff_id=? AND ct.ended_at IS NULL", (r.value,))}
        active = (assigned | set(upcoming)) & all_active
    else:
        active = all_active
    ends = {}
    for patient in active:
        expected = pharmacy_expected.expected_next(db, patient)
        if expected:
            ends[patient] = date.fromisoformat(expected) - timedelta(days=1)
    r.add("最新処方の服用終了見込み", *((f"今日から{n}日間", sum(today <= day < today + timedelta(days=n)
          for day in ends.values()), "人") for n in (7, 14, 30)),
          ("30日以内に終了・次回訪問が終了後または未定", sum(today <= day < today + timedelta(days=30)
           and (p not in upcoming or upcoming[p] > day) for p, day in ends.items()), "人"),
          ("次回訪問予定がない利用中", len(active - set(upcoming)), "人"))


def cooperation(r, db):
    active, registered, ready = db.execute(
        """SELECT count(*),count(e.patient_id),
        count(*) FILTER(WHERE contracted AND patient_explained AND professions_explained AND initial_document_delivered)
        FROM patients p LEFT JOIN pharmacy_cooperation_enrollments e ON e.patient_id=p.patient_id AND e.status='active'
        WHERE p.status='active'""").fetchone()
    r.add("協力薬局・現在", ("利用患者の登録率", ratio(registered, active), "%"),
          ("契約・説明・文書が揃う登録", ready, "人"), ("登録のうち手続き完了率", ratio(ready, registered), "%"))
    raw_rows = [dict(row) for row in db.execute(
        "SELECT * FROM pharmacy_cooperation_cases WHERE substr(requested_at,1,10) BETWEEN ? AND ?",
        (str(r.start), str(r.end)))]
    rows = [x for x in raw_rows if (req := _text_day(x.get("requested_at"))) is not None and r.start <= req <= r.end]
    accepted = [x for x in rows if x["status"] in ("accepted", "reported", "settled")]
    reports = [x for x in accepted if x["reported_at"]]
    delays = []
    for x in reports:
        req_day = _text_day(x.get("requested_at"))
        rep_day = _text_day(x.get("reported_at"))
        if req_day is not None and rep_day is not None and rep_day >= req_day:
            delays.append((rep_day - req_day).days)
    r.trend("協力依頼", (x["requested_at"][:10] for x in rows if _text_day(x["requested_at"])))
    r.add("協力薬局・依頼日基準", ("依頼", len(rows)), ("受諾以降", len(accepted)),
          ("登録患者あたりの依頼", round(len(rows) / registered, 2) if registered else None, "件"),
          ("受諾率", ratio(len(accepted), len(rows)), "%"),
          ("辞退率", ratio(sum(x["status"] == "declined" for x in rows), len(rows)), "%"),
          ("報告までの平均日数", average(delays), "日"), ("報告までの中央値", middle(delays), "日"),
          ("当日報告率・報告済みのうち", ratio(delays.count(0), len(delays)), "%"),
          *((label, sum(x.get("time_band") == key for x in rows))
            for key, label in (("night", "夜間"), ("holiday", "休日"), ("midnight", "深夜"))),
          ("緊急", sum(x["urgency"] == "high" for x in rows)),
          ("処方箋受付", sum(bool(x["prescription_accepted"]) for x in rows)),
          ("医師報告が必要", sum(bool(x["doctor_report_needed"]) for x in rows)))
    case_created = {x["case_id"]: x["created_at"] for x in rows}
    acceptance = []
    if case_created:
        marks = ",".join("?" for _ in case_created)
        for case_id, at, before, after in db.execute(
                "SELECT entity_id,at,before_json,after_json FROM audit_events "
                f"WHERE kind='pharmacy.cooperation.case.update' AND entity_id IN ({marks}) ORDER BY event_id",
                tuple(case_created)):
            old, new = json.loads(before), json.loads(after)
            if old.get("status") == "requested" and new.get("status") in ("accepted", "reported", "settled") \
                    and case_created[case_id] <= at:
                acceptance.append((at - case_created[case_id]) / 3600)
                case_created.pop(case_id, None)
    r.add("協力薬局・受諾までの時間", ("登録から受諾の記録まで・中央値", middle(acceptance), "時間"),
          ("同・90パーセンタイル", None if not acceptance else sorted(acceptance)[int((len(acceptance) - 1) * .9)], "時間"),
          ("時間を計測できた受諾", len(acceptance), "件"))
    try:
        import pharmacy_cooperation
        _settlement_fn = pharmacy_cooperation.settlement_amount
    except ImportError:
        _settlement_fn = None

    def amount(x):
        if x.get("base_amount") is None:
            return None
        normalized = {
            "base_amount": x["base_amount"],
            "rate_percent": 150 if x.get("rate_percent") is None else x["rate_percent"],
            "transport_amount": x.get("transport_amount") or 0,
        }
        if _settlement_fn is not None:
            return _settlement_fn(normalized)
        return normalized["base_amount"] * normalized["rate_percent"] // 100 + normalized["transport_amount"]
    r.add("協力薬局・依頼分の精算", *((label, sum(amount(x) or 0 for x in reports if x["settlement_status"] == key), "円")
          for key, label in (("unconfirmed", "未確認"), ("confirmed", "確認済み"), ("invoiced", "請求済み"), ("paid", "支払済み"))),
          ("金額未確定", sum(amount(x) is None for x in reports)),
          ("交通費の記録額", sum(x["transport_amount"] or 0 for x in reports), "円"))
    if _table_exists(db, "pharmacy_cooperation_incidents"):
        incidents = Counter()
        total = 0
        for kind, occurred in db.execute(
                "SELECT incident_kind,occurred_at FROM pharmacy_cooperation_incidents "
                "WHERE substr(occurred_at,1,10) BETWEEN ? AND ?",
                (str(r.start), str(r.end))):
            day = _text_day(occurred)
            if day is not None and r.start <= day <= r.end:
                incidents[kind] += 1
                total += 1
        r.add("協力薬局・インシデント", ("記録", total),
              *((label, incidents[key]) for key, label in (("accident", "事故"), ("near_miss", "ヒヤリハット"),
                                                          ("complaint", "苦情"), ("privacy", "個人情報"))))


def collaboration(r, db, today, now_hhmm=None):
    """Aggregate internal collaboration (tenant_tasks and tenant_messages) without personal names."""
    if now_hhmm is None:
        import homecare_visits
        now_hhmm = homecare_visits.site_now().strftime("%H:%M")
    has_tasks = _table_exists(db, "tenant_tasks")
    has_messages = _table_exists(db, "tenant_messages")
    if not has_tasks and not has_messages:
        return
    period_rows = []
    if has_tasks:
        t_where, t_args = "", []
        if r.kind == "staff":
            t_where, t_args = " AND assignee_staff_id=?", [r.value]
        elif r.kind == "patient":
            t_where, t_args = " AND patient_id=?", [r.value]
        created = db.execute(
            "SELECT COUNT(*) FROM tenant_tasks WHERE created_at>=? AND created_at<?" + t_where,
            [r.lo, r.hi, *t_args]).fetchone()[0]
        completed = db.execute(
            "SELECT COUNT(*) FROM tenant_tasks WHERE status='done' AND completed_at>=? AND completed_at<?" + t_where,
            [r.lo, r.hi, *t_args]).fetchone()[0]
        period_rows.extend([("タスク作成", created), ("タスク完了", completed)])
    if has_messages:
        m_where, m_args = "", []
        if r.kind == "staff":
            m_where, m_args = " AND author_staff_id=?", [r.value]
        elif r.kind == "patient":
            m_where, m_args = " AND patient_id=?", [r.value]
        posted, need_res, resolved = db.execute(
            "SELECT COUNT(*), COALESCE(SUM(needs_resolution=1), 0), "
            "COALESCE(SUM(needs_resolution=1 AND resolved_at IS NOT NULL), 0) "
            "FROM tenant_messages WHERE archived_at IS NULL AND created_at>=? AND created_at<?" + m_where,
            [r.lo, r.hi, *m_args]).fetchone()
        period_rows.extend([("事業所内連絡の投稿", posted), ("要解決の連絡", need_res), ("うち解決済み", resolved)])
    if period_rows:
        r.add("事業所内連絡・タスク", *period_rows)
    if r.kind:
        return
    day = str(today)
    now_rows = []
    if has_tasks:
        # The same judgment as the task list, with the date and time of one observation:
        # a task whose today's due time has passed counts as overdue here too.
        import homecare_tasks
        open_c, prog_c, done_c, overdue_c = db.execute(
            "SELECT COALESCE(SUM(status='open'), 0), COALESCE(SUM(status='in_progress'), 0), "
            "COALESCE(SUM(status='done'), 0), "
            f"COALESCE(SUM(status IN ('open','in_progress') AND t.due_date IS NOT NULL AND {homecare_tasks.OVERDUE_SQL}), 0) "
            "FROM tenant_tasks t", (day, day, now_hhmm)).fetchone()
        now_rows.extend([
            ("タスク・未着手", open_c), ("タスク・進行中", prog_c), ("タスク・完了", done_c),
            ("タスク・期限超過", overdue_c),
            ("タスク完了率", ratio(done_c, open_c + prog_c + done_c), "%"),
        ])
    if has_messages:
        unresolved = db.execute(
            "SELECT COUNT(*) FROM tenant_messages WHERE archived_at IS NULL AND needs_resolution=1 AND resolved_at IS NULL"
        ).fetchone()[0]
        unconfirmed = UNREAD
        if _table_exists(db, "tenant_message_mentions") and _table_exists(db, "tenant_message_acks"):
            unconfirmed = db.execute(
                "SELECT COUNT(DISTINCT m.message_id) FROM tenant_messages m "
                "JOIN tenant_message_mentions mm ON mm.message_id=m.message_id "
                "LEFT JOIN tenant_message_acks a ON a.message_id=m.message_id AND a.staff_id=mm.staff_id "
                "WHERE m.archived_at IS NULL AND a.staff_id IS NULL"
            ).fetchone()[0]
        now_rows.extend([("連絡・メンション未確認", unconfirmed), ("連絡・未解決", unresolved)])
    if now_rows:
        r.add("事業所内連絡・タスク・現在", *now_rows)


def staff_period_load(r, db):
    """Per-staff period comparison metrics keyed by staff_id (no personal names in report payload)."""
    cohort, cohort_args = _visit_where(r)
    args = [r.start.isoformat(), r.end.isoformat(), *cohort_args]
    visit_units = defaultdict(set)
    emergency = Counter()
    staff_ids = set()
    for vid, sid, kind, round_id in db.execute(
            "SELECT v.visit_id,v.staff_id,v.kind,v.round_id FROM visits v "
            "WHERE v.status='done' AND v.visit_date BETWEEN ? AND ?" + cohort,
            args):
        staff_ids.add(sid)
        visit_units[sid].add(("r", round_id) if round_id is not None else ("v", vid))
        if "emergency" in (kind or ""):
            emergency[sid] += 1
    has_records = _table_exists(db, "pharmacy_visit_records")
    records_confirmed = Counter()
    if has_records:
        for sid, cnt in db.execute(
                "SELECT v.staff_id, COUNT(*) FROM pharmacy_visit_records pr "
                "JOIN visits v ON v.visit_id=pr.visit_id "
                "WHERE pr.status='confirmed' AND v.status='done' "
                "AND v.visit_date BETWEEN ? AND ?" + cohort + " GROUP BY v.staff_id",
                args):
            staff_ids.add(sid)
            records_confirmed[sid] = cnt
    has_tasks = _table_exists(db, "tenant_tasks")
    tasks_done = Counter()
    if has_tasks and r.kind != "facility":
        t_where = " AND COALESCE(completed_by, assignee_staff_id)=?" if r.kind == "staff" else ""
        t_args = [r.lo, r.hi, *([r.value] if r.kind == "staff" else [])]
        for sid, cnt in db.execute(
                "SELECT COALESCE(completed_by, assignee_staff_id) AS sid, COUNT(*) FROM tenant_tasks "
                "WHERE status='done' AND completed_at>=? AND completed_at<?" + t_where + " GROUP BY sid",
                t_args):
            staff_ids.add(sid)
            tasks_done[sid] = cnt
    rows = []
    for sid in sorted(staff_ids, key=lambda x: (x is None, x or 0)):
        rows.append({
            "staff_id": sid,
            "visits": len(visit_units[sid]),
            "emergency": emergency[sid],
            "records_confirmed": records_confirmed[sid] if has_records else None,
            "tasks_done": tasks_done[sid] if (has_tasks and r.kind != "facility") else None,
        })
    r.add_table("staff_load", rows)


def prescriptions(r, db):
    patients = defaultdict(set)
    sources = set()
    lines = prn = 0
    prescription_ids = set()
    for patient, name, kind, source, prescription_id in db.execute(
            """SELECT patient_id,drug_name,line_kind,institution,prescription_id
        FROM pharmacy_prescriptions JOIN pharmacy_prescription_lines USING(prescription_id)
        WHERE voided_at IS NULL AND issued_on BETWEEN ? AND ?""", (str(r.start), str(r.end))):
        if r.kind == "patient" and patient != r.value:
            continue
        prescription_ids.add(prescription_id)
        patients[patient].add(name)
        if source:
            sources.add(source)
        lines += 1
        prn += kind == "prn"
    r.add("処方箋・発行日基準", ("処方箋", len(prescription_ids)), ("明細", lines),
          ("対象患者", len(patients), "人"), ("処方元の名称数", len(sources), "種類"), ("頓服の明細", prn),
          ("患者あたりの異なる薬品名", average([len(v) for v in patients.values()]), "種類"))
