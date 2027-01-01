"""The pharmacy module's part of the statistics screens (#1025): counts and report sections read from its own tables.

The core calls these through ``Module.statistics``; each answers what the core's former direct reads answered,
including when a table is absent, so the numbers and keys on the screens do not change.
"""
from collections import Counter, defaultdict
from datetime import date
from functools import wraps
import json
import math

import homecare_coverages
from office_report_values import UNREAD, average, day_at, middle, ratio
import pharmacy_facility_standards as facility_standards_mod
import pharmacy_requirements as requirements
import pharmacy_round_summary
import pharmacy_visit_report as visit_report
from homecare_visits import CARE_VISITS
from snapshot_access import table_exists

_COOP_TABLES = ("pharmacy_cooperation_enrollments", "pharmacy_cooperation_cases")

# Section labels of the office counts. They travel in the response payload
# because profession-specific text may not be hardcoded in the shared screen script.
LABELS = {
    "enrollment": "在宅協力薬局の登録",
    "settlement": "協力薬局への依頼と精算",
    "unavailable": "協力薬局の台帳を参照できません。",
    "doc_missing": "協力薬局の初回文書の交付記録なし",
}


def _scalar(db, sql, params=()):
    row = db.execute(sql, params).fetchone()
    return row[0] if row else 0


def cooperation_counts(db):
    """Current enrollment and case states, independent of billing eligibility or payment amounts."""
    recorded, args = requirements.cooperation_contact_sql(db)
    counts = dict(db.execute(
        f"""SELECT count(*) AS coop_total,
                  count(*) FILTER (WHERE status='active') AS coop_active,
                  count(*) FILTER (WHERE status='preparing') AS coop_preparing,
                  count(*) FILTER (WHERE status='suspended') AS coop_suspended,
                  count(*) FILTER (WHERE status='ended') AS coop_ended,
                  count(*) FILTER (WHERE status IN ('active','preparing') AND contracted=0) AS coop_contract,
                  count(*) FILTER (WHERE status IN ('active','preparing') AND patient_explained=0) AS coop_patient,
                  count(*) FILTER (WHERE status IN ('active','preparing') AND professions_explained=0) AS coop_team,
                  count(*) FILTER (WHERE status IN ('active','preparing') AND NOT {recorded}) AS coop_doc
           FROM pharmacy_cooperation_enrollments e""", args).fetchone())
    counts.update(db.execute(
        """SELECT count(*) AS cases_total,
                  count(DISTINCT patient_id) AS cases_people,
                  count(*) FILTER (WHERE status='requested') AS cases_requested,
                  count(*) FILTER (WHERE status='accepted') AS cases_accepted,
                  count(*) FILTER (WHERE status='declined') AS cases_declined,
                  count(*) FILTER (WHERE status='reported') AS cases_reported,
                  count(*) FILTER (WHERE status='settled') AS cases_settled,
                  count(*) FILTER (WHERE status='cancelled') AS cases_cancelled,
                  count(*) FILTER (WHERE status IN ('requested','accepted') AND urgency='high') AS cases_urgent,
                  count(*) FILTER (WHERE status IN ('reported','settled') AND settlement_status='unconfirmed') AS cases_unconfirmed,
                  count(*) FILTER (WHERE status IN ('reported','settled') AND settlement_status='invoiced') AS cases_invoiced,
                  count(*) FILTER (WHERE status IN ('reported','settled') AND settlement_status='paid') AS cases_paid
           FROM pharmacy_cooperation_cases""").fetchone())
    return counts


def office_counts(db):
    """The office counts' cooperation part; nothing when the cooperation tables are absent (an older ledger)."""
    if not all(table_exists(db, name) for name in _COOP_TABLES):
        return {}
    return cooperation_counts(db)


def interventions(db, params, ctx):
    """Only a signed-in performer may request their own period, separately from the office overview."""
    return pharmacy_round_summary.read(db, params, ctx)


def facility_standards(db, *, end_date=None, start_date=None):
    """Ledger counts and the separate references in force at the end of the period (#1346)."""
    return facility_standards_mod.evaluate(db, end_date=end_date, start_date=start_date)


def legacy_facility_display(result):
    """旧画面の表だけに合わせる。集計元の items と ledger_rows は変更しない。"""
    groups = []
    notes = [result["note"]]
    for group in result["groups"]:
        # 旧画面は空の基準にも「回以上」を付ける。未適用の行は表から外して理由を示す。
        if group["reference_status"] != "verified":
            since = group["planned_effective_on"]
            reason = f"新基準の施行前です（{since}施行）。" if since else "この期間の基準は未確認です。"
            notes.append(f"{group['label']}は{reason}")
            continue
        rows = []
        for item in group["items"]:
            ratio = item["min_ratio_percent"]
            if ratio is not None:
                # 旧画面は割合にも必ず「以上」を付け、未確認の件数には単位を付ける。
                item = {**item, "label": f"{item['label']}（割合は{ratio}%超）",
                        "record_kind_label": item["reference_period"], "min_ratio_percent": None,
                        "ratio_operator": None, "status": "not_recorded"}
            rows.append(item)
        groups.append({**group, "items": rows})
    for row in result["ledger_rows"]:
        if row["counted"] is None:
            notes.append(f"{row['label']}は台帳に記録がありません。")
        else:
            notes.append(f"{row['label']}は{row['counted']}{row['unit']}。")
    return {**result, "groups": groups, "note": "".join(notes)}


def facility_standards_report(r, db):
    """Compare the same ledger observations across periods, even when the reference changes."""
    if r.kind:
        return
    result = facility_standards(db, end_date=r.end.isoformat())
    # The existing title is also the key for a shared favorite.
    r.add("体制基準に関わる年間実績（12か月目安）",
          *((row["label"], UNREAD if row["counted"] is None else row["counted"], row["unit"])
            for row in result["ledger_rows"]))


def overview(db, day, month_start, month_end):
    """The ledger overview's pharmacy items: patients without today's insurance, and drafts of its documents.

    ``no_coverage`` stays None while the insurance periods are not yet moved to the core's table: they are unread, not absent."""
    patients = {"no_coverage": None}
    if table_exists(db, "patient_coverages") and not homecare_coverages.migration_pending(db):
        patients["no_coverage"] = _scalar(
            db, "SELECT COUNT(*) FROM patients p WHERE p.status='active' AND NOT EXISTS (SELECT 1 FROM "
                "patient_coverages c WHERE c.patient_id=p.patient_id "
                "AND c.started_on<=? AND (c.ended_on IS NULL OR c.ended_on='' OR c.ended_on>=?))",
            (day, day))
    records = {}
    if table_exists(db, "pharmacy_visit_records"):
        records["rx_records_draft"] = _scalar(
            db, "SELECT COUNT(*) FROM pharmacy_visit_records WHERE status='draft'")
        records["rx_records_confirmed_month"] = _scalar(
            db, "SELECT COUNT(*) FROM pharmacy_visit_records r JOIN visits v USING(visit_id) "
                "WHERE r.status='confirmed' AND v.visit_date>=? AND v.visit_date<=?", (month_start, month_end))
    if table_exists(db, "pharmacy_reports"):
        records["rx_reports_draft"] = _scalar(
            db, f"SELECT COUNT(*) FROM {visit_report.report_rows(db)} WHERE status IN ('draft','correcting')")
    if table_exists(db, "pharmacy_care_plans"):
        records["care_plans_draft"] = _scalar(
            db, "SELECT COUNT(*) FROM pharmacy_care_plans WHERE status='draft'")
    return {"patients": patients, "records": records}


# --- the dated office report (office_report_homecare calls these through the hooks below) ------------------------

def _text_day(value):
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def coverage_rows(db, day):
    """``(patient_id, kind)`` of the insurance periods covering ``day``; an absent table, or periods not yet moved to it,
    raises as the report expects."""
    if homecare_coverages.migration_pending(db):
        raise ValueError("coverage_migration_pending")
    return db.execute(
        "SELECT patient_id,kind FROM patient_coverages "
        "WHERE started_on<=? AND (ended_on='' OR ended_on>=?)", (day, day)).fetchall()


def expectation_periods(db, patient_ids):
    """Current end-of-dosing expectations in the office report's shared shape.

    The dates are inclusive last dosing days. The report no longer applies the pharmacy-specific
    next-day conversion shared by other occupations, and patients without a current effective target are
    measured zeros rather than a failure to calculate."""
    import pharmacy_expected
    periods = pharmacy_expected.expectation_periods_many(db, patient_ids)
    return {"medication_end": {"title": "最新処方の服用終了見込み", **periods}}


def confirmed_records_by_staff(db, r, cohort, cohort_args):
    """Confirmed visit records per staff member in the period, or None when the ledger has no visit records."""
    if not table_exists(db, "pharmacy_visit_records"):
        return None
    return Counter(dict(db.execute(
        "SELECT v.staff_id, COUNT(*) FROM pharmacy_visit_records pr "
        f"JOIN {CARE_VISITS} v ON v.visit_id=pr.visit_id "
        "WHERE pr.status='confirmed' AND v.status='done' "
        "AND v.visit_date BETWEEN ? AND ?" + cohort + " GROUP BY v.staff_id",
        [r.start.isoformat(), r.end.isoformat(), *cohort_args]).fetchall()))


def documents(r, db, done, cohort, cohort_args):
    base_where = (
        " WHERE v.visit_date BETWEEN ? AND ? AND v.status='done'"
        " AND v.kind LIKE 'pharmacy.%' AND v.kind!='pharmacy.delivery'" + cohort
    )
    base_args = [r.start.isoformat(), r.end.isoformat(), *cohort_args]
    records = {}
    leftover = 0
    for rid, vid, state, at, lo_text, lo_none in db.execute(
            "SELECT pr.record_id,pr.visit_id,pr.status,pr.confirmed_at,pr.leftover,pr.leftover_none "
            f"FROM pharmacy_visit_records pr JOIN {CARE_VISITS} v ON v.visit_id=pr.visit_id" + base_where,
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
            f"JOIN {CARE_VISITS} v ON v.visit_id=pr.visit_id" + base_where,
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
            f"FROM {visit_report.report_rows(db)} rep "
            "JOIN pharmacy_visit_records pr ON pr.record_id=rep.record_id "
            f"JOIN {CARE_VISITS} v ON v.visit_id=pr.visit_id" + base_where,
            base_args):
        if rid not in records:
            continue
        report_total += 1
        reported.add(rid)
        drafts += state in ("draft", "correcting")
        pending += state == "confirmed" and not day
        if day and state in ("confirmed", "correcting"):
            provided[recipient] += 1
            if day >= records[rid][0]:
                lags.append((date.fromisoformat(day) - date.fromisoformat(records[rid][0])).days)
    r.add("報告書・訪問日基準", ("確定記録で報告書なし", sum(
              state == "confirmed" and rid not in reported for rid, (_, state, _) in records.items())),
          ("報告書あり（訪問記録数）", len(reported)), ("報告書合計（通数）", report_total, "通"),
          ("下書き", drafts), ("確定・提供記録なし", pending),
          ("医師へ提供", provided["physician"]), ("ケアマネへ提供", provided["caremanager"]),
          ("提供までの平均日数", average(lags), "日"), ("提供までの中央値", middle(lags), "日"))


def current_documents(r, db, cohort, args):
    """The backlog visible now, independent of the selected report period."""
    rows = db.execute(
        f"""SELECT v.visit_id,v.visit_date,v.status,
                  (SELECT r.status FROM pharmacy_visit_records r WHERE r.visit_id=v.visit_id) AS record_state
           FROM {CARE_VISITS} v WHERE v.status='done' AND v.kind LIKE 'pharmacy.%'
           AND v.kind!='pharmacy.delivery' AND v.visit_date<=?""" + cohort,
        [str(r.start), *args]).fetchall()
    no_record = sum(row["record_state"] is None for row in rows)
    drafts = sum(row["record_state"] == "draft" for row in rows)
    report_rows = db.execute(
        f"""SELECT r.status,r.provided_on FROM {visit_report.report_rows(db)} r
           JOIN pharmacy_visit_records vr USING(record_id)
           JOIN {CARE_VISITS} v ON v.visit_id=vr.visit_id
           WHERE v.status='done' AND v.kind LIKE 'pharmacy.%' AND v.kind!='pharmacy.delivery'
           AND v.visit_date<=?""" + cohort, [str(r.start), *args]).fetchall()
    r.add("記録・報告書の残り・現在", ("実施済み・記録なし", no_record), ("記録下書き", drafts),
          ("報告書下書き", sum(row["status"] in ("draft", "correcting") for row in report_rows)),
          ("報告書確定・提供記録なし", sum(row["status"] == "confirmed" and not row["provided_on"]
                                      for row in report_rows)))


def cooperation(r, db):
    recorded, args = requirements.cooperation_contact_sql(db)
    active, registered, ready = db.execute(
        f"""SELECT count(*),count(e.patient_id),
        count(*) FILTER(WHERE contracted AND patient_explained AND professions_explained AND {recorded})
        FROM patients p LEFT JOIN pharmacy_cooperation_enrollments e ON e.patient_id=p.patient_id AND e.status='active'
        WHERE p.status='active'""", args).fetchone()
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
            if not isinstance(old, dict):
                raise ValueError("invalid_cooperation_history")
            if old.get("status") != "requested":
                continue
            if not isinstance(new, dict):
                raise ValueError("invalid_cooperation_history")
            if new.get("status") not in ("accepted", "reported", "settled"):
                continue
            if not math.isfinite(at):
                raise ValueError("invalid_cooperation_history")
            # Count the first eligible update in audit order, even if the case is later reopened.
            if case_id not in case_created or at < case_created[case_id]:
                continue
            seconds = at - case_created[case_id]
            if not math.isfinite(seconds):
                raise ValueError("invalid_cooperation_history")
            acceptance.append(seconds / 3600)
            del case_created[case_id]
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
    if table_exists(db, "pharmacy_cooperation_incidents"):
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


def _with_tables(hook, db_at=1):
    """``hook``, answering None (no section, no days) on a ledger where the pharmacy has never been enabled.

    Only the absence of every pharmacy table means that. A ledger missing some of them still raises, so a damaged
    or unreadable ledger is reported as unread and never as having nothing."""
    @wraps(hook)
    def answer(*args):
        held = args[db_at].execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name GLOB 'pharmacy_*' LIMIT 1")
        return hook(*args) if held.fetchone() is not None else None
    return answer


# The dated office report's hooks (office_report_homecare): whole sections and the parts of shared sections.
# ``coverage_rows`` reads the core's table and must answer without the pharmacy's; ``confirmed_records_by_staff``
# tells an absent table by itself.
office_report = {"prescriptions": _with_tables(prescriptions), "documents": _with_tables(documents),
                 "current_documents": _with_tables(current_documents), "cooperation": _with_tables(cooperation),
                 "facility_standards": _with_tables(facility_standards_report),
                 "coverage_rows": coverage_rows, "expectation_periods": _with_tables(expectation_periods, db_at=0),
                 "confirmed_records_by_staff": confirmed_records_by_staff}
