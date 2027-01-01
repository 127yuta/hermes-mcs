"""薬局の予定チェックの規則: 週の回数・訪問の間隔（#646 のモジュール側）。

数の根拠は一次資料で確かめるまでの「目安」として出す。間隔の規則は保険の別で分け、
事業所の設定「全員に6日以上あける」が入っているときは保険に関わらず先に当てる（#679 の決定）。
回数の例外の印がある患者は週2回までで見る。
医療保険の週（週1回・例外の週2回）と職員の週40回は日曜〜土曜で数える（モジュールの week_first_day）。介護保険の週の
区切りは未確認なので（#1347）、医療保険と分からない例外の患者の週2回は従来の月曜〜日曜のまま数える（#1342）。
保険の別が必要なときに未登録なら、その旨を出す。"""
import datetime

import homecare_records as records
import homecare_settings
import pharmacy_visit_limits as limits
import pharmacy_module

_UNCONFIRMED_WEEK = 0  # 月曜始まり


def _spacing(rows, six_for_all):
    """Apply today's criterion to the preceding visit or the week containing it."""
    missing, violations, weeks = [], {}, {}
    previous = None
    for row in rows:
        day = datetime.date.fromisoformat(row["visit_date"])
        coverage = row["coverage_kind"]
        exception = bool(row["has_exception"])
        first_day = pharmacy_module.MODULE.week_first_day if coverage == "medical" else _UNCONFIRMED_WEEK
        # Keep both calendars so that a coverage change does not erase earlier visits.
        for start in {pharmacy_module.MODULE.week_first_day, _UNCONFIRMED_WEEK}:
            week = records.week_start(day, start)
            weeks.setdefault((start, week), []).append(row["visit_id"])
        scope = "" if exception else "office" if six_for_all else coverage
        if scope is None:
            missing.append(row)
        else:
            rule = limits.applicable("spacing", row["visit_date"], coverage=scope, exception=exception)
            if rule.unit == "gap":
                if previous and (day - previous[0]).days < rule.value:
                    violations.setdefault(rule, []).append((previous[1], row["visit_id"]))
            else:
                week = records.week_start(day, first_day)
                ids = weeks[first_day, week]
                if len(ids) > rule.value:
                    # Count the same week only once, retaining all visits through the last breach.
                    violations.setdefault(rule, {})[week] = tuple(ids)
        previous = day, row["visit_id"]
    return missing, violations


def _coverage_options(missing):
    """Keep both possibilities together, grouped by the rule pair on the affected visits."""
    options = []
    previous = None
    for day in dict.fromkeys(row["visit_date"] for row in missing):
        pair = (limits.applicable("spacing", day, coverage="medical"),
                limits.applicable("spacing", day, coverage="care"))
        if pair != previous:
            options.append({"first": day, "medical": pair[0].evidence(), "care": pair[1].evidence()})
            previous = pair
        options[-1]["last"] = day
    return options


def run(db, registry, start, end):
    """start〜end の薬局の訪問（予定と実施）を週の回数・訪問の間隔で確かめる。戻り値は findings の一覧。

    いずれも目安で、書込みを止めない。core が予定の変更と確認記録を照合したうえで、他の結果とまとめて返す。"""
    findings = []
    visits = [dict(row) for row in db.execute(
        f"SELECT v.visit_id,v.patient_id,v.visit_date,v.kind,v.staff_id,{limits.VISIT_FACTS} FROM visits v "
        "WHERE visit_date>=? AND visit_date<=? AND status IN ('planned','done') "
        "AND kind LIKE 'pharmacy.%' ORDER BY visit_date,start_time", (start, end))]
    counting_kinds = set()
    for members in (pharmacy_module.MODULE.visit_counting or {}).values():
        counting_kinds.update(members)

    # 職員ごとの週の回数（週40回の目安）。対象種類は職員規則が指す集まりだけで、患者の間隔の集まりと混ぜない。
    staff_counting_kinds = set()
    for group in {rule.group for rule in limits.RULES if rule.unit == "staff" and not rule.coverage and not rule.exception}:
        staff_counting_kinds.update(pharmacy_module.MODULE.visit_counting.get(group, ()))
    by_staff_week = {}
    for row in visits:
        if row["kind"] in staff_counting_kinds and row.get("staff_id") is not None:
            day = datetime.date.fromisoformat(row["visit_date"])
            week = records.week_start(day, pharmacy_module.MODULE.week_first_day)
            by_staff_week.setdefault((row["staff_id"], week), []).append(row)
    for (staff_id, week), rows in sorted(by_staff_week.items()):
        threshold = None
        for i, row in enumerate(rows, 1):
            rule = limits.applicable("staff", row["visit_date"])
            if i > rule.value:
                threshold = rule
                break
        if threshold:
            # v1.5 までは月曜の日付で確認済みを残した。同じ訪問の並びなら、その確認を引き継ぐ。
            # 日曜だけの並びは前の月曜の週だったので、数えた最初の訪問の日から求める
            monday = records.week_start(datetime.date.fromisoformat(rows[0]["visit_date"]))
            findings.append({"rule": "pharmacy_weekly_limit", "target_key": f"week:{staff_id}:{week}",
                             "legacy_key": f"week:{staff_id}:{monday}",
                             "visits": [row["visit_id"] for row in rows],
                             "detail": {"staff_id": staff_id, "week": week, "count": len(rows), "limit": threshold.value,
                                        "criterion": threshold.evidence(),
                                        "note": "目安"}})

    # 患者ごとの訪問の間隔: 保険の別で規則を分ける
    six_for_all = bool(homecare_settings.value(db, registry, "pharmacy.spacing.six_days_for_all")) \
        if registry else False
    by_patient = {}
    for row in visits:
        if row["kind"] in counting_kinds:
            by_patient.setdefault(row["patient_id"], []).append(row)
    for patient_id, rows in sorted(by_patient.items()):
        if len(rows) < 2:
            continue
        missing, violations = _spacing(rows, six_for_all)
        if missing:
            findings.append({"rule": "pharmacy_no_coverage", "target_key": f"coverage:{patient_id}",
                             "visits": [row["visit_id"] for row in missing],
                             "detail": {"patient_id": patient_id, "note": "保険の別が未登録",
                                        "coverage_options": _coverage_options(missing)}})
        for rule, bad in violations.items():
            groups = bad.values() if rule.unit == "week" else bad
            involved = sorted({visit for group in groups for visit in group})
            revision = f":{rule.since}" if rule.since else ""
            findings.append({"rule": f"pharmacy_spacing_{rule.name}",
                             "target_key": f"spacing:{patient_id}:{rule.name}{revision}",
                             "visits": involved,
                             "detail": {"patient_id": patient_id, "occurrences": len(bad),
                                        "criterion": rule.evidence(), "note": "目安"}})
    return findings
