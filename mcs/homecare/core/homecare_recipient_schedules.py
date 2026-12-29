"""渡す相手ごとの予定表: 患者・家族、施設、関係する事業所向け（#660）。

載せる項目は相手ごとの組として固定し、薬の名前・病名・他の事業所の情報は入れない。出したときに
相手・期間・行の要約（訪問の ID・日・時間帯・取消の別のハッシュ。氏名は入れない）を台帳に残し、
最後に出した要約と今の予定が食い違う相手を「前に出した予定表と違う」として出す。
刷っただけでは渡したことにならないので、渡した事実の記録は #707 が扱う。"""
from dataclasses import asdict
from datetime import date
import hashlib
import time

import homecare_document_review as document_review
import homecare_links as links
from homecare_facilities import RESIDENT_ON_VISIT
import homecare_outputs as outputs
import homecare_precheck as precheck
import homecare_records as records
import homecare_scope
import homecare_settings
import homecare_visits as visits
from homecare_store import Conflict, in_values, transaction
from mcs_util import canonical, fold_map, payload_hash

_WEEK = "月火水木金土日"

FIELDS = {
    # 患者・家族向け: 日・時間帯・種類・来る職員（設定）。大きな字の出し方は画面の側。
    "patient": ("date", "time_band", "kind", "staff"),
    # 施設向け: 入居者・日・時間帯・種類。訪問の日にその施設に入居している入居者だけ。
    "facility": ("resident", "date", "time_band", "kind"),
    "organization": ("resident", "date", "time_band", "kind"),
}


def _band(start_time):
    if not start_time:
        return "時間未定"
    hour = int(start_time.split(":")[0])
    if hour < 12:
        return "午前"
    if hour < 18:
        return "午後"
    return "夕方以降"


def _rows_for_patient(db, registry, patient_id, year_month):
    start, end = records.month_bounds(year_month)
    show_staff = bool(homecare_settings.value(db, registry, "core.schedule.show_staff_names")) \
        if registry else True
    rows = []
    for row in db.execute(
            "SELECT v.visit_id,v.visit_date,v.start_time,v.kind,v.status,s.name AS staff_name FROM visits v "
            "LEFT JOIN staff s ON s.staff_id=v.staff_id WHERE v.patient_id=? AND v.visit_date>=? AND v.visit_date<=? "
            "ORDER BY v.visit_date,v.start_time IS NULL,v.start_time", (patient_id, start, end)):
        rows.append({"visit_id": row["visit_id"], "date": row["visit_date"],
                     "time_band": _band(row["start_time"]) if row["status"] != "cancelled" else "取消",
                     "kind": registry.visit_kind_label(row["kind"]),
                     "staff": row["staff_name"] or "未定" if show_staff else "",
                     "cancelled": row["status"] == "cancelled", "start_time": row["start_time"] or ""})
    return rows


# Facilities and other organizations see care visits only: collections, claim corrections and other errands are internal.
def _rows_for_facility(db, registry, facility_id, year_month, *, patients=None):
    start, end = records.month_bounds(year_month)
    rows = []
    clause, scope_values = links.patients_clause(patients, "v.patient_id")
    # 訪問の日にその施設に入居している入居者だけ（#562 の入居の読取り）。他の施設の入居者は載らない。
    for row in db.execute(
            "SELECT DISTINCT v.visit_id,v.visit_date,v.start_time,v.kind,v.status,p.name AS resident_name,p.patient_id "
            f"FROM {visits.CARE_VISITS} v JOIN patients p USING(patient_id) "
            "JOIN patient_residencies r ON r.patient_id=v.patient_id AND r.facility_id=? "
            f"AND {RESIDENT_ON_VISIT} "
            "WHERE v.visit_date>=? AND v.visit_date<=?" + clause + " "
            "ORDER BY p.name,v.visit_date,v.start_time IS NULL,v.start_time",
            (facility_id, start, end) + scope_values):
        rows.append({"visit_id": row["visit_id"], "resident": row["resident_name"], "date": row["visit_date"],
                     "time_band": _band(row["start_time"]) if row["status"] != "cancelled" else "取消",
                     "kind": registry.visit_kind_label(row["kind"]),
                     "cancelled": row["status"] == "cancelled", "start_time": row["start_time"] or ""})
    return rows


def _hash(rows):
    """A summary of the rows: visit id, day, time band, cancelled — never a name."""
    parts = sorted(f"{row['visit_id']}|{row['date']}|{row['time_band']}|{int(row['cancelled'])}" for row in rows)
    return hashlib.sha256(";;".join(parts).encode()).hexdigest()[:24]


def _rows_for_organization(db, registry, organization_id, year_month, *, patients=None):
    """The visits of patients with a current relation to the organization; ended relations are not listed."""
    start, end = records.month_bounds(year_month)
    rows = []
    clause, scope_values = links.patients_clause(patients, "v.patient_id")
    for row in db.execute(
            "SELECT v.visit_id,v.visit_date,v.start_time,v.kind,v.status,p.name AS patient_name "
            f"FROM {visits.CARE_VISITS} v JOIN patients p USING(patient_id) "
            "WHERE v.visit_date>=? AND v.visit_date<=? AND EXISTS ("
            "SELECT 1 FROM patient_organizations l JOIN organizations o USING(organization_id) "
            "WHERE l.patient_id=v.patient_id AND l.organization_id=? AND o.active=1 AND l.ended_on IS NULL "
            "AND l.started_on<=v.visit_date AND l.started_on<=?)" + clause + " "
            "ORDER BY p.name,v.visit_date,v.start_time IS NULL,v.start_time,v.visit_id",
            (start, end, organization_id, visits.site_today()) + scope_values):
        rows.append({"visit_id": row["visit_id"], "resident": row["patient_name"], "date": row["visit_date"],
                     "time_band": _band(row["start_time"]) if row["status"] != "cancelled" else "取消",
                     "kind": registry.visit_kind_label(row["kind"]),
                     "cancelled": row["status"] == "cancelled", "start_time": row["start_time"] or ""})
    return rows


def rows(db, registry, recipient_type, recipient_id, year_month, *, patients=None):
    """The recipient's schedule rows. ``patients`` limits the rows to those patients (None includes all,
    an empty scope none): the facility and organization modes list many patients' visits, and the filter
    runs inside the query so the row shape — which the staleness hash covers — does not change (#1206)."""
    if recipient_type == "patient":
        return _rows_for_patient(db, registry, recipient_id, year_month)
    if recipient_type == "facility":
        return _rows_for_facility(db, registry, recipient_id, year_month, patients=patients)
    if recipient_type == "organization":
        return _rows_for_organization(db, registry, recipient_id, year_month, patients=patients)
    raise ValueError("bad_request")


def recipient(db, recipient_type, recipient_id):
    """The named counterpart on screen, independent of whether any rows remain this month."""
    queries = {"patient": "SELECT name,status='active' AS active FROM patients WHERE patient_id=?",
               "facility": "SELECT name,active FROM facilities WHERE facility_id=?",
               "organization": "SELECT name,active FROM organizations WHERE organization_id=?"}
    if recipient_type not in queries:
        raise ValueError("bad_request")
    found = db.execute(queries[recipient_type], (recipient_id,)).fetchone()
    if found is None:
        raise ValueError("not_found")
    return dict(found)


def require_full_view(db, registry, recipient_type, recipient_id, month, allowed):
    """Refuse schedule-document operations a restricted launch cannot fully see (#1206).

    Issuing, recording a handover and confirming one cover every row and the printed document carries them all,
    so a partial view must not produce them — a read leak through a write-shaped path, checked beside the
    central write guard (which sees only a direct patient key). Patient recipients follow the same rule as the read."""
    if recipient_type not in tuple(FIELDS) or not records.calendar_month(month or ""):
        return  # malformed values are the write validator's own error, not the guard's
    recipient_id = records.record_id(recipient_id)
    if recipient_type == "patient":
        links.require_patient_scope(db, recipient_id, allowed)
        return
    inside = links.in_scope_patient_ids(db, allowed)
    if inside is None:
        return
    full = rows(db, registry, recipient_type, recipient_id, month)
    if len(full) != len(rows(db, registry, recipient_type, recipient_id, month, patients=inside)):
        raise ValueError("project_not_allowed")


def _review(db, recipient_type, recipient_id, year_month, target, built, *, issue_changed, handovers, revision,
            patients=None):
    """予定表の出力種別宣言に沿って日付・宛先・同姓同名・前回発行後の変更を照合し、確認digestを結ぶ。"""
    output_kind = f"schedule-{recipient_type}"
    spec = precheck.declaration(output_kind)
    valid_dates = []
    texts = []
    issues = []
    for index, row in enumerate(built):
        day = row.get("date") or ""
        if records.calendar_date(day):
            weekday = _WEEK[date.fromisoformat(day).weekday()]
            if day[:7] == year_month:
                valid_dates.append(("訪問日", day))
            texts.append(precheck.Text(
                f"row.{index}", f"{index + 1}行目",
                f"訪問 {day}（{weekday}）",
                spec.kinds,
            ))
        else:
            issues.append(precheck.Issue("date", f"row.{index}", 0, len(day), day,
                                         f"対象月 {year_month} の日付を確かめる"))
    own_names = (target["name"],) if recipient_type == "patient" and target.get("name") else ()
    recipient_names = (target["name"],) if target.get("name") else ()
    result = precheck.compare_output(
        output_kind, texts,
        precheck.Material(dates=tuple(dict.fromkeys(valid_dates)), own_names=own_names,
                          recipient_names=recipient_names),
    )
    issues.extend(result.issues)
    # 閲覧範囲内での同姓同名のみ検出する（閲覧範囲外の他者情報は返さない）。
    if recipient_type == "patient" and target.get("name"):
        start, end = records.month_bounds(year_month)
        clause, scope_values = links.patients_clause(patients, "v.patient_id")
        target_key = fold_map(target["name"])[0]
        others = db.execute(
            "SELECT DISTINCT p.patient_id,p.name FROM visits v JOIN patients p USING(patient_id) "
            "WHERE v.visit_date>=? AND v.visit_date<=? AND v.patient_id<>?" + clause,
            (start, end, recipient_id) + scope_values,
        ).fetchall()
        if any(fold_map(row["name"])[0] == target_key for row in others):
            issues.append(precheck.Issue(
                "party", "recipient.name", 0, len(target["name"]), target["name"],
                "同じ氏名の別の患者が同じ月に予定されています（患者IDを確かめる）",
            ))
    elif recipient_type in ("facility", "organization") and built:
        marks, args = in_values({row["visit_id"] for row in built})
        names = {}
        for row in db.execute(
            f"SELECT DISTINCT p.patient_id,p.name FROM visits v JOIN patients p USING(patient_id) "
            f"WHERE v.visit_id IN ({marks}) ORDER BY p.patient_id",
            args,
        ).fetchall():
            names.setdefault(fold_map(row["name"])[0], []).append((row["patient_id"], row["name"]))
        for group in names.values():
            if len(group) > 1:
                display = group[0][1]
                issues.append(precheck.Issue(
                    "party", "resident", 0, len(display), display,
                    "同じ氏名の入居者が複数います（予定表に患者IDは入りません）",
                ))
    handover_changed = any(not entry["reversed"] and not entry["same_schedule"] for entry in handovers)
    if issue_changed or handover_changed:
        issues.append(precheck.Issue(
            "source_changed", "", 0, 0,
            "前回発行または受け渡し後に予定が変わっています。変更後の日程を確かめてください。",
            "前回の予定表",
        ))
    notices = list(result.notices)
    cancelled = sum(1 for row in built if row.get("cancelled"))
    if cancelled:
        notices.append(f"中止の予定 {cancelled}件を含みます。")
    untimed = sum(1 for row in built if not row.get("cancelled") and row.get("time_band") == "時間未定")
    if untimed:
        notices.append(f"時間未定の予定 {untimed}件を含みます。")
    issue_dicts = [asdict(issue) for issue in issues]
    digest = hashlib.sha256(canonical((
        document_review.VERSION, output_kind, revision, recipient_type, recipient_id, year_month,
        target, len(built), issue_dicts, notices, result.unread_dates,
    ))).hexdigest()
    return {"output_kind": output_kind, "issues": issue_dicts, "unread_dates": result.unread_dates,
            "notices": notices, "table": 0, "v": document_review.VERSION, "digest": digest}


def preview(db, registry, recipient_type, recipient_id, year_month, *, expected=None, scope="all", actor=None,
            patients=None):
    """Bound the UI confirmation to the exact schedule, recipient and last issue/handover, without saving names."""
    if scope != "all" and (recipient_type != "patient" or
                           recipient_id not in homecare_scope.scope_patients(db, scope, actor=actor)):
        raise Conflict("version_conflict")
    target = recipient(db, recipient_type, recipient_id)
    built = rows(db, registry, recipient_type, recipient_id, year_month, patients=patients)
    # Issue and handover hashes cover every row, so compare like-for-like even when a restricted
    # launch sees only in-scope rows — otherwise an unchanged partial schedule always looks changed.
    comparison, partial = built, False
    if patients is not None and recipient_type != "patient":
        full = rows(db, registry, recipient_type, recipient_id, year_month)
        partial = len(built) != len(full)
        comparison = full
    key = (recipient_type, recipient_id, year_month)
    issued = db.execute("SELECT output_id,hash,at FROM schedule_output_summaries "
                        "WHERE recipient_type=? AND recipient_id=? AND month=?", key).fetchone()
    events = db.execute("SELECT handover_id,method,handed_on,created_at,reverses,hash "
                        "FROM schedule_handovers WHERE recipient_type=? AND recipient_id=? AND month=? "
                        "ORDER BY handover_id DESC", key).fetchall()
    digest = _hash(comparison)
    reversed_ids = {row["reverses"] for row in events if row["reverses"] is not None}
    history = [{"id": entry["handover_id"], "method": entry["method"], "date": entry["handed_on"],
                "at": entry["created_at"], "reversed": entry["handover_id"] in reversed_ids,
                "same_schedule": entry["hash"] == digest} for entry in events if entry["reverses"] is None]
    fields = FIELDS[recipient_type]
    revision = payload_hash([key, scope, target, fields, built, issued["output_id"] if issued else None, history])
    if expected is not None and revision != expected:
        raise Conflict("version_conflict")
    issue_changed = bool(issued and issued["hash"] != digest)
    review = _review(db, recipient_type, recipient_id, year_month, target, built,
                     issue_changed=issue_changed, handovers=history, revision=revision, patients=patients)
    answer = {"schedule": built, "fields": fields, "recipient": target, "revision": revision,
              "handovers": history, "issued_at": issued["at"] if issued else None,
              "issue_changed": issue_changed, "review": review}
    if partial:
        # A partially visible schedule is read-only: issuing and handovers confirm every row, and the
        # printed document itself carries them all. Office-wide answers stay byte-identical (#1206).
        # Of a handover only the day and its state are answered, as for its confirmations (#1185).
        answer["partial"] = True
        answer["handovers"] = [{name: value for name, value in entry.items() if name not in ("method", "at")}
                               for entry in history]
    return answer


def issue(db, registry, recipient_type, recipient_id, year_month, *, actor, expected=None, scope="all",
          expected_check=None, checked=None):
    """Build the rows and record the output with the row summary in one transaction."""
    with transaction(db):
        checked_preview = preview(db, registry, recipient_type, recipient_id, year_month,
                                  expected=expected, scope=scope, actor=actor)
        receipt = document_review.receipt(checked_preview["review"], expected_check, checked)
        built = checked_preview["schedule"]
        digest = _hash(built)
        output_scope = {"recipient": recipient_id, "month": year_month}
        if expected_check is not None or receipt["n"]:
            output_scope["review"] = receipt
        output_id = outputs.record_output(db, actor, f"schedule-{recipient_type}",
                                          output_scope, "print", recipient_type,
                                          len(built), reissue=checked_preview["issued_at"] is not None)
        db.execute(
            "INSERT INTO schedule_output_summaries(recipient_type,recipient_id,month,hash,output_id,at) VALUES(?,?,?,?,?,?) "
            "ON CONFLICT(recipient_type,recipient_id,month) DO UPDATE SET hash=excluded.hash,output_id=excluded.output_id,"
            "at=excluded.at",
            (recipient_type, recipient_id, year_month, digest, output_id, time.time()))
    return {"rows": built, "fields": FIELDS[recipient_type], "month": year_month, "hash": digest}


def stale(db, registry, year_month):
    """Recipients whose current schedule differs from the summary when it was last issued.

    Never says 'not notified': printing is not handing over, and the handover record is #707's."""
    out = []
    for row in db.execute("SELECT * FROM schedule_output_summaries WHERE month=?", (year_month,)):
        current = _hash(rows(db, registry, row["recipient_type"], row["recipient_id"], year_month))
        if current != row["hash"]:
            out.append({"recipient_type": row["recipient_type"], "recipient_id": row["recipient_id"],
                        "month": year_month})
    return out
