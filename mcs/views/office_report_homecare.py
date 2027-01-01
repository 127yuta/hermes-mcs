"""Home-care register aggregates for the dated office statistics report.

The occupation modules' parts come from their ``statistics.office_report`` hooks (#1025): whole sections
(``prescriptions``, ``documents``, ``current_documents``, ``cooperation``) and the parts of the shared sections
(``coverage_rows``, ``expectation_periods``, ``confirmed_records_by_staff``). Every shipped module is asked, enabled or
not, because each reads its own tables and the report has always followed which tables the ledger holds. Current
expectations are different: ``expectation_periods`` answers inclusive end dates by occupation, expectation kind, target,
base date and version, and the core groups only enabled occupations without first-module-wins overwriting or a
pharmacy-specific next-day conversion. The one exception is the pharmacy's ``coverage_rows``: it reads the core's
``patient_coverages``, so it answers without them.
"""
from collections import Counter, defaultdict
from datetime import date, timedelta
import json
import sqlite3

import homecare_catalog
from homecare_facilities import RESIDENT_ON_VISIT
from homecare_modules import read_hook
from office_report_values import UNREAD, average, day_at, middle, ratio
from homecare_visits import CARE_VISITS
from snapshot_access import table_exists


def _hook(module, name):
    return (getattr(module.statistics, "office_report", None) or {}).get(name)


def _hooks(name):
    """The shipped modules' office-report hooks of one name, in catalog order."""
    return [hook for module in homecare_catalog.AVAILABLE.values() if (hook := _hook(module, name)) is not None]


def _kinds(slot):
    """The visit kinds the shipped modules sort under one declaration (``regular_kinds``, ``urgent_kinds``)."""
    return {kind for module in homecare_catalog.AVAILABLE.values() for kind in getattr(module, slot)}


def _visit_where(r):
    """The optional home-care cohort filter; ``r.kind`` itself is whitelisted by office_report.options."""
    if r.kind in ("staff", "patient"):
        return " AND v." + r.kind + "_id=?", [r.value]
    if r.kind == "facility":
        return (f""" AND EXISTS(SELECT 1 FROM patient_residencies r WHERE r.patient_id=v.patient_id
                    AND r.facility_id=? AND {RESIDENT_ON_VISIT})""", [r.value])
    return "", []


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
    for rows in _hooks("coverage_rows"):
        for p, kind in rows(db, day):
            if p in active:
                coverage[kind].add(p)
    absence = defaultdict(set)
    for p, kind in db.execute(
            "SELECT DISTINCT patient_id,kind FROM patient_absences "
            "WHERE started_on<=? AND (ended_on IS NULL OR ended_on>=?)", (day, day)):
        if p in active:
            absence[kind].add(p)
    recent = {p for p, in db.execute(
        f"SELECT DISTINCT patient_id FROM {CARE_VISITS} WHERE status='done' AND visit_date BETWEEN date(?,'-29 days') AND ?",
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
    """Add the visit sections; returns the done visits each module expects a record of, as {module: {visit_id: day}}."""
    cohort, cohort_args = _visit_where(r)
    args = [r.start.isoformat(), r.end.isoformat(), *cohort_args]
    rows = [dict(row) for row in db.execute(
        f"""SELECT v.visit_id,v.patient_id,v.staff_id,v.visit_date,v.start_time,v.status,v.kind,v.created_at,
                  v.series_id,v.round_id FROM {CARE_VISITS} v WHERE v.visit_date BETWEEN ? AND ?""" + cohort +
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
    emergency = sum(kinds[kind] for kind in _kinds("urgent_kinds"))
    regular = sum(kinds[kind] for kind in _kinds("regular_kinds"))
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
    return {name: {v["visit_id"]: v["visit_date"] for v in done if v["kind"] in module.record_kinds}
            for name, module in homecare_catalog.AVAILABLE.items()}


def documents(r, db, done):
    cohort, cohort_args = _visit_where(r)
    for name, module in homecare_catalog.AVAILABLE.items():
        hook = _hook(module, "documents")
        if hook is not None:
            hook(r, db, done[name], cohort, cohort_args)


def current_documents(r, db):
    """The backlog visible now, independent of the selected report period."""
    cohort, args = _visit_where(r)
    for hook in _hooks("current_documents"):
        hook(r, db, cohort, args)


def _iso_day(value):
    """One ISO calendar day from a module's expectation entry; malformed entries fail the section."""
    if not isinstance(value, str):
        raise ValueError("bad expectation day")
    return date.fromisoformat(value)


def _expectation_entry(raw, *, current):
    """The validated identity and dates of one module-computed expectation document."""
    if not isinstance(raw, dict) or not {"patient_id", "target_id", "version", "base_date"} <= raw.keys():
        raise ValueError("bad expectation entry")
    target_id, version = raw["target_id"], raw["version"]
    patient_id = raw["patient_id"]
    if (type(patient_id) is not int or patient_id < 1
            or not isinstance(target_id, (int, str)) or isinstance(target_id, bool) or target_id == ""
            or type(target_id) is int and target_id < 1
            or not isinstance(version, (int, str)) or isinstance(version, bool) or version == ""
            or type(version) is int and version < 1):
        raise ValueError("bad expectation identity")
    entry = {"patient_id": patient_id, "target_id": target_id, "version": version,
             "base_date": _iso_day(raw["base_date"])}
    if current:
        if not {"end_date", "patient_end_date"} <= raw.keys():
            raise ValueError("bad expectation entry")
        entry["end_date"] = _iso_day(raw["end_date"])
        entry["patient_end_date"] = _iso_day(raw["patient_end_date"])
    return entry


def _received_order_groups(db, active, enabled):
    """The current periods of order receipts declared by enabled modules, grouped by occupation and kind."""
    if not table_exists(db, "received_documents"):
        return []
    import homecare_received_documents

    enabled_names = frozenset(homecare_catalog.AVAILABLE) if enabled is None else frozenset(enabled)
    declarations = []
    for module in sorted(homecare_catalog.AVAILABLE.values(), key=lambda item: item.name):
        if module.name not in enabled_names:
            continue
        for kind, declared in sorted(module.received_kinds.items()):
            if declared.order:
                declarations.append((module, kind, declared.label))
    rows = homecare_received_documents.current_order_periods(db, {kind for _, kind, _ in declarations}, active)
    by_kind = defaultdict(lambda: {"entries": [], "uncomputable": []})
    for row in rows:
        base = row["valid_from"] or row["issued_on"] or row["received_on"]
        item = {"patient_id": row["patient_id"], "target_id": row["receipt_id"], "version": 1, "base_date": base}
        if row["valid_until"]:
            by_kind[row["kind"]]["entries"].append({**item, "end_date": row["valid_until"],
                                                    "patient_end_date": row["valid_until"]})
        else:
            by_kind[row["kind"]]["uncomputable"].append(item)
    return [{"module": module, "kind": f"received_order.{kind}", "title": f"{label}の期限",
             "entries": [_expectation_entry(raw, current=True) for raw in by_kind[kind]["entries"]],
             "uncomputable": [_expectation_entry(raw, current=False) for raw in by_kind[kind]["uncomputable"]]}
            for module, kind, label in declarations]


def _expectation_groups(db, active, enabled_modules=None):
    """Every shipped module's current expectation kinds, independently of module registration order.

    ``None`` from a hook means the module was never introduced in this ledger. Otherwise even empty lists are a
    measured answer, so an introduced module with no ending documents is a measured zero rather than a missing section."""
    enabled = None if enabled_modules is None else frozenset(enabled_modules)
    groups = []
    for module in sorted(homecare_catalog.AVAILABLE.values(), key=lambda item: item.name):
        if enabled is not None and module.name not in enabled:
            continue
        hook = _hook(module, "expectation_periods")
        if hook is None:
            continue
        answer = read_hook(hook, db, active)
        if answer is None:
            continue
        if not isinstance(answer, dict) or not all(isinstance(kind, str) and kind for kind in answer):
            continue
        for kind in sorted(answer):
            part = answer[kind]
            if not isinstance(part, dict) or not isinstance(part.get("title"), str) or not part["title"]:
                continue
            entries, uncomputable = [], []
            entries_by_key, uncomputable_by_key = {}, {}
            try:
                for raw in part.get("entries", ()):
                    entry = _expectation_entry(raw, current=True)
                    key = (entry["patient_id"], entry["target_id"], entry["version"], entry["base_date"])
                    held = entries_by_key.get(key)
                    if held is not None:
                        if held != entry:
                            raise ValueError("conflicting expectation identity")
                        continue
                    entries_by_key[key] = entry
                    entries.append(entry)
                for raw in part.get("uncomputable", ()):
                    entry = _expectation_entry(raw, current=False)
                    key = (entry["patient_id"], entry["target_id"], entry["version"], entry["base_date"])
                    if key in entries_by_key:
                        raise ValueError("conflicting expectation identity")
                    held = uncomputable_by_key.get(key)
                    if held is not None:
                        if held != entry:
                            raise ValueError("conflicting expectation identity")
                        continue
                    uncomputable_by_key[key] = entry
                    uncomputable.append(entry)
            except (sqlite3.Error, ValueError, TypeError, OverflowError, OSError, KeyError, IndexError):
                continue
            groups.append({"module": module, "kind": kind, "title": part["title"],
                           "entries": entries, "uncomputable": uncomputable})
    groups.extend(_received_order_groups(db, active, enabled))
    groups.sort(key=lambda group: (group["module"].name, group["kind"]))
    titles = Counter(group["title"] for group in groups)
    for group in groups:
        if titles[group["title"]] > 1:
            group["title"] = f'{group["module"].label}の{group["title"]}'
    titles = Counter(group["title"] for group in groups)
    for group in groups:
        if titles[group["title"]] > 1:
            group["title"] = f'{group["title"]}（{group["kind"]}）'
    return groups


def _expectation_rows(group, active, today, upcoming):
    """Patient and document counts of one expectation kind, both with the same inclusive end dates."""
    entries = [entry for entry in group["entries"] if entry["patient_id"] in active]
    uncomputable = [entry for entry in group["uncomputable"] if entry["patient_id"] in active]
    patient_days = defaultdict(set)
    for entry in entries:
        patient_days[entry["patient_id"]].add(entry["patient_end_date"])

    rows = []
    for n in (7, 14, 30):
        until = today + timedelta(days=n)
        rows.extend(((f"今日から{n}日間",
                      sum(any(today <= day < until for day in days) for days in patient_days.values()), "人"),
                     (f"今日から{n}日間・文書",
                      sum(today <= entry["end_date"] < until for entry in entries), "件")))
    nearest = {patient: min(day for day in days if day >= today) for patient, days in patient_days.items()
               if any(day >= today for day in days)}
    rows.extend((("30日以内に終了・次回訪問が終了後または未定",
                  sum(today <= day < today + timedelta(days=30)
                      and (patient not in upcoming or upcoming[patient] > day)
                      for patient, day in nearest.items()), "人"),
                 ("計算不能の患者", len({entry["patient_id"] for entry in uncomputable}), "人"),
                 ("計算不能の文書", len(uncomputable), "件")))
    return rows


def forecast(r, db, today, enabled_modules=None):
    tomorrow = today + timedelta(days=1)
    next_month = (today.replace(day=28) + timedelta(days=4)).replace(day=1)
    last = (next_month.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    # 予測の抽出は翌月末と30日先の遅い方まで。月末直後は30日の窓が翌月末をはみ出すため。
    query_end = max(last, today + timedelta(days=30))
    rows = [(date.fromisoformat(day), patient, staff, start, vid, round_id)
            for day, patient, staff, start, vid, round_id in db.execute(
                f"SELECT visit_date,patient_id,staff_id,start_time,visit_id,round_id FROM {CARE_VISITS} "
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
        f"SELECT patient_id,MIN(visit_date) FROM {CARE_VISITS} WHERE status='planned' AND visit_date>=? "
        + staff_where + " GROUP BY patient_id", (str(today), *([r.value] if r.kind == "staff" else [])))}
    all_active = {p for p, in db.execute("SELECT patient_id FROM patients WHERE status='active'")}
    if r.kind == "staff":
        assigned = {p for p, in db.execute(
            "SELECT DISTINCT ct.patient_id FROM care_team ct "
            "WHERE ct.staff_id=? AND ct.ended_at IS NULL", (r.value,))}
        active = (assigned | set(upcoming)) & all_active
    else:
        active = all_active
    groups = _expectation_groups(db, active, enabled_modules)
    no_upcoming = ("次回訪問予定がない利用中", len(active - set(upcoming)), "人")
    for index, group in enumerate(groups):
        rows = _expectation_rows(group, active, today, upcoming)
        if index == 0:
            rows.append(no_upcoming)
        r.add(group["title"], *rows)
    if not groups:
        r.add("次回訪問予定", no_upcoming)


def cooperation(r, db):
    for hook in _hooks("cooperation"):
        hook(r, db)


def facility_standards(r, db):
    for hook in _hooks("facility_standards"):
        hook(r, db)


def collaboration(r, db, today, now_hhmm=None):
    """Aggregate internal collaboration (tenant_tasks and tenant_messages) without personal names."""
    if now_hhmm is None:
        import homecare_visits
        now_hhmm = homecare_visits.site_now().strftime("%H:%M")
    has_tasks = table_exists(db, "tenant_tasks")
    has_messages = table_exists(db, "tenant_messages")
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
        if table_exists(db, "tenant_message_mentions") and table_exists(db, "tenant_message_acks"):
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
    urgent = _kinds("urgent_kinds")
    emergency = Counter()
    staff_ids = set()
    for vid, sid, kind, round_id in db.execute(
            f"SELECT v.visit_id,v.staff_id,v.kind,v.round_id FROM {CARE_VISITS} v "
            "WHERE v.status='done' AND v.visit_date BETWEEN ? AND ?" + cohort,
            args):
        staff_ids.add(sid)
        visit_units[sid].add(("r", round_id) if round_id is not None else ("v", vid))
        if kind in urgent:
            emergency[sid] += 1
    records_confirmed = Counter()
    has_records = False
    for hook in _hooks("confirmed_records_by_staff"):
        found = hook(db, r, cohort, cohort_args)
        if found is not None:
            has_records = True
            for sid, cnt in found.items():
                staff_ids.add(sid)
                records_confirmed[sid] += cnt
    has_tasks = table_exists(db, "tenant_tasks")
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
    for hook in _hooks("prescriptions"):
        hook(r, db)
