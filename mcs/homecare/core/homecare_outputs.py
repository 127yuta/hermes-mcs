"""Registered home-care reports, their output audit, the rows the screen prints and CSV rendering."""
from __future__ import annotations

import csv
from dataclasses import asdict, dataclass
from datetime import date
import hashlib
import io
import json
import re
import time

import homecare_document_review as document_review
import homecare_facilities
import homecare_keypersons
import homecare_links
import homecare_output_chain
import homecare_precheck as precheck
import homecare_records as records
from homecare_report_contract import Report
import homecare_scope
import homecare_states
import homecare_store
import homecare_visits
from mcs_util import canonical, fold_map, positive

_HEX64 = re.compile(r"[a-f0-9]{64}")
_WEEK = "月火水木金土日"

FIELDSETS = {
    "standard": ("時刻", "患者", "種類", "状態", "担当", "施設・部屋"),
    "address": ("時刻", "患者", "種類", "状態", "担当", "施設・部屋", "住所"),
    "contact": ("時刻", "患者", "種類", "状態", "担当", "施設・部屋", "電話", "優先連絡先", "優先連絡先の電話", "キーパーソン"),
}
CONTACTS = {"patient": "本人", "keyperson": "キーパーソン", "facility": "施設", "other": "その他"}
# A phone number may start with + (+81-3-…); only this exact shape skips the spreadsheet-formula guard.
_PHONE = re.compile(r"\+[0-9][0-9 ()\-]*")
STATUSES = homecare_states.VISIT_LABELS


@dataclass(frozen=True)
class OutputPayload:
    data: bytes
    mime: str
    headers: tuple[tuple[str, str], ...] = ()


def _expected_visits(body):
    """A missing list is a legacy request. An empty list explicitly expects an empty day."""
    if "expected_visits" not in body:
        return None
    items = body["expected_visits"]
    if not isinstance(items, list):
        raise records.InvalidFields(["expected_visits"])
    versions = {}
    for item in items:
        if (not isinstance(item, dict) or item.keys() != {"visit_id", "version"}
                or not positive(item["visit_id"]) or not positive(item["version"])
                or item["visit_id"] in versions):
            raise records.InvalidFields(["expected_visits"])
        versions[item["visit_id"]] = item["version"]
    return versions


def day_scope(scope):
    """The checked scope of a report over one day, as the day screen sends it: ``date``, ``staff_id`` and
    ``patient_scope`` (resolved by ``scoped_patients``). A module's report on a day uses it as its ``clean_scope``."""
    bad = ["scope"] if records.unknown_fields(scope, ("date", "staff_id", "patient_scope")) else []
    day = scope.get("date")
    if day in (None, ""):
        day = homecare_visits.site_today()
    if not records.calendar_date(day):
        bad.append("scope")
    staff_id = scope.get("staff_id")
    if staff_id in (None, ""):
        staff_id = None
    else:
        try:
            staff_id = records.record_id(staff_id)
        except ValueError:
            bad.append("scope")
    if bad:
        raise records.InvalidFields(bad)
    selected = {"date": day, "staff_id": staff_id}
    if scope.get("patient_scope", "all") != "all":
        selected["patient_scope"] = scope["patient_scope"]
    return selected


def _clean(reports, body):
    if not isinstance(body, dict):
        raise records.InvalidFields(["values"])
    report = body.get("report")
    spec = reports.get(report) if isinstance(report, str) else None
    if spec is None:
        raise ValueError("output_unknown")
    fields = ("report", "format", "fieldset", "scope", "encoding", "actor", "expected_check", "checked", "preview")
    bad = records.unknown_fields(body, (*fields, "expected_visits") if spec.expects_visits else fields)
    fmt = body.get("format")
    if fmt not in spec.formats:
        bad.append("format")
    fieldset = body.get("fieldset")
    if fieldset in (None, ""):
        fieldset = next(iter(spec.fieldsets))
    if fieldset not in tuple(spec.fieldsets):
        bad.append("fieldset")
    scope = body.get("scope")
    if not isinstance(scope, dict):
        bad.append("scope")
    else:
        try:
            scope = spec.clean_scope(scope)
        except records.InvalidFields as exc:
            bad.extend(exc.fields)
        else:
            # The date names the CSV file and heads the printed list.
            if not records.calendar_date(scope.get("date")):
                bad.append("scope")
    encoding = body.get("encoding")
    if encoding in (None, ""):
        encoding = "utf-8-sig"
    if encoding not in ("utf-8-sig", "cp932"):
        bad.append("encoding")
    expected_check = body.get("expected_check")
    if expected_check is not None and (not isinstance(expected_check, str) or not _HEX64.fullmatch(expected_check)):
        bad.append("expected_check")
    checked = body.get("checked")
    if checked is not None and not isinstance(checked, dict):
        bad.append("checked")
    preview = body.get("preview", False)
    if type(preview) is not bool:
        bad.append("preview")
    if bad:
        raise records.InvalidFields(bad)
    return report, spec, fmt, fieldset, scope, encoding, _expected_visits(body), expected_check, checked, preview


def scoped_patients(db, scope, *, actor, allowed):
    """The patients a report on ``scope["date"]`` may show: the launch scope and the chosen ``patient_scope``
    as of that day together; None means all."""
    return homecare_links.compose_scope(homecare_links.in_scope_patient_ids(db, allowed),
                                        homecare_scope.visit_filter(db, scope.get("patient_scope", "all"), actor=actor,
                                                                    day=scope["date"]))


def _daily_found(db, scope, *, actor, expected_visits=None, allowed=None):
    # A restricted launch prints only the patients inside its scope, as its day list shows them (#1206).
    patients = scoped_patients(db, scope, actor=actor, allowed=allowed)
    params = [scope["date"]]
    staff = ""
    if scope["staff_id"] is not None:
        # One person's day, as their list on the screen: the visits they make and those they go along on.
        staff = ("AND (v.staff_id=? OR EXISTS(SELECT 1 FROM visit_staff c "
                 "WHERE c.visit_id=v.visit_id AND c.staff_id=?))")
        params += [scope["staff_id"]] * 2
    found = [homecare_visits.visit_row(row) for row in db.execute(
            "SELECT v.*, p.name AS patient_name, p.address, p.residence, p.phone, p.preferred_contact, p.contact_phone, "
            "s.name AS staff_name FROM visits v JOIN patients p USING(patient_id) "
            "LEFT JOIN staff s ON v.staff_id=s.staff_id "
            "WHERE v.visit_date=? " + staff +
            " ORDER BY v.start_time IS NULL,v.start_time,p.kana,p.name,v.visit_id", params)
             if patients is None or row["patient_id"] in patients]
    # Compare the filtered rows we will actually print, including completed and cancelled visits.
    if expected_visits is not None and expected_visits != {row["visit_id"]: row["version"] for row in found}:
        raise homecare_store.Conflict("version_conflict")
    return found


def _daily_review(scope, found):
    """その日の訪問一覧の出力種別宣言に沿って日付・同姓同名・件数を照合し、確認digestを結ぶ。"""
    spec = precheck.declaration("daily-visits")
    texts = []
    issues = []
    for index, row in enumerate(found):
        day = row.get("visit_date") or ""
        if records.calendar_date(day):
            weekday = _WEEK[date.fromisoformat(day).weekday()]
            texts.append(precheck.Text(f"visit.{row['visit_id']}", f"{index + 1}行目",
                                       f"訪問 {day}（{weekday}）", spec.kinds))
        else:
            issues.append(precheck.Issue("date", f"visit.{row['visit_id']}", 0, len(day), day,
                                         f"対象日 {scope['date']} を確かめる"))
    result = precheck.compare_output("daily-visits", texts,
                                     precheck.Material(dates=(("訪問日", scope["date"]),)))
    issues.extend(result.issues)
    by_name = {}
    for row in found:
        key = fold_map(row["patient_name"])[0]
        by_name.setdefault(key, {}).setdefault(row["patient_id"], row["patient_name"])
    for people in by_name.values():
        if len(people) > 1:
            name = next(iter(people.values()))
            issues.append(precheck.Issue(
                "party", "patient", 0, len(name), name,
                "同じ氏名の患者が複数います（印刷・CSVに患者IDは入りません）",
            ))
    notices = list(result.notices)
    cancelled = sum(1 for row in found if row.get("status") == "cancelled")
    if cancelled:
        notices.append(f"中止の訪問 {cancelled}件を含みます。")
    untimed = sum(1 for row in found if row.get("status") != "cancelled" and not row.get("start_time"))
    if untimed:
        notices.append(f"時刻未定の訪問 {untimed}件を含みます。")
    issue_dicts = [asdict(issue) for issue in issues]
    bound = [(row["visit_id"], row["version"], row["patient_id"], row["visit_date"],
              row["start_time"], row["status"], row["staff_id"]) for row in found]
    digest = hashlib.sha256(canonical((
        document_review.VERSION, "daily-visits", scope, bound, issue_dicts, notices, result.unread_dates,
    ))).hexdigest()
    return {"output_kind": "daily-visits", "issues": issue_dicts, "unread_dates": result.unread_dates,
            "notices": notices, "table": 0, "v": document_review.VERSION, "digest": digest}


def _build_daily_rows(db, registry, scope, found):
    known = [row["patient_id"] for row in found if row["kind"] not in registry.manual_destinations]
    residencies = homecare_facilities.residencies_on(db, known, scope["date"])
    keypersons = homecare_keypersons.first_of(db, known)
    companions = homecare_visits.companions_of(db, [row["visit_id"] for row in found])
    rows = []
    for row in found:
        going = "・".join(entry["name"] for entry in companions.get(row["visit_id"], ()))
        manual = row["kind"] in registry.manual_destinations
        place = "訪問先を個別確認" if manual else (residencies.get(row["patient_id"]) or {}).get("label") or row["residence"]
        base = [row["start_time"] or "時刻未定", row["patient_name"], registry.visit_kind_label(row["kind"]),
                STATUSES[row["status"]], f"{row['staff_name'] or '未定'}{f'（同行 {going}）' if going else ''}", place]
        if manual:
            rows.append({"standard": base, "address": [*base, ""], "contact": [*base, "", "", "", ""]})
            continue
        keyperson = keypersons.get(row["patient_id"], {})
        rows.append({"standard": base, "address": [*base, row["address"]],
                     "contact": [*base, row["phone"], CONTACTS.get(row["preferred_contact"], row["preferred_contact"]),
                                 row["contact_phone"], " ".join(part for part in (keyperson.get("name", ""), keyperson.get("phone", "")) if part)]})
    return rows


def _daily_rows(db, registry, scope, *, actor, expected_visits=None, allowed=None):
    found = _daily_found(db, scope, actor=actor, expected_visits=expected_visits, allowed=allowed)
    return _build_daily_rows(db, registry, scope, found)


def _period(scope, kind):
    """The Monday–Sunday week or the calendar month containing ``scope["date"]``."""
    day = date.fromisoformat(scope["date"])
    if kind == "week":
        start = day.fromordinal(day.toordinal() - day.weekday())
        return start, date.fromordinal(start.toordinal() + 6)
    start = day.replace(day=1)
    following = date(start.year + 1, 1, 1) if start.month == 12 else date(start.year, start.month + 1, 1)
    return start, date.fromordinal(following.toordinal() - 1)


def _period_found(db, scope, kind, *, actor, allowed=None):
    patients = scoped_patients(db, scope, actor=actor, allowed=allowed)
    start, end = _period(scope, kind)
    params = [start.isoformat(), end.isoformat()]
    staff = ""
    if scope["staff_id"] is not None:
        staff = ("AND (v.staff_id=? OR EXISTS(SELECT 1 FROM visit_staff c "
                 "WHERE c.visit_id=v.visit_id AND c.staff_id=?))")
        params += [scope["staff_id"]] * 2
    order = "v.visit_date,v.start_time IS NULL,v.start_time,p.kana,p.name,v.visit_id"
    if kind == "month":
        # 曜日ごと: Mondays of the month first, each in date order; untimed visits close their day.
        order = ("strftime('%w',v.visit_date) IS NULL, (CAST(strftime('%w',v.visit_date) AS INTEGER)+6)%7,"
                 "v.visit_date,v.start_time IS NULL,v.start_time,p.kana,p.name,v.visit_id")
    found = [homecare_visits.visit_row(row) for row in db.execute(
            "SELECT v.*, p.name AS patient_name, p.address, p.residence, p.phone, p.preferred_contact, p.contact_phone, "
            "s.name AS staff_name FROM visits v JOIN patients p USING(patient_id) "
            "LEFT JOIN staff s ON v.staff_id=s.staff_id "
            "WHERE v.visit_date BETWEEN ? AND ? " + staff + " ORDER BY " + order, params)
             if patients is None or row["patient_id"] in patients]
    return found, start, end


def _period_rows(db, registry, scope, kind, *, actor, allowed=None):
    found, start, end = _period_found(db, scope, kind, actor=actor, allowed=allowed)
    rows = []
    # Residencies are read on each visit's own day, so a mid-period move prints the room of that day.
    for row in found:
        built = _build_daily_rows(db, registry, {**scope, "date": row["visit_date"]}, [row])[0]
        weekday = _WEEK[date.fromisoformat(row["visit_date"]).weekday()]
        rows.append({name: [row["visit_date"], weekday, *cells] for name, cells in built.items()})
    return rows


def _weekly_rows(db, registry, scope, *, actor, allowed=None):
    return _period_rows(db, registry, scope, "week", actor=actor, allowed=allowed)


def _monthly_rows(db, registry, scope, *, actor, allowed=None):
    return _period_rows(db, registry, scope, "month", actor=actor, allowed=allowed)


PERIOD_FIELDSETS = {name: ("日付", "曜日", *columns) for name, columns in FIELDSETS.items()}

REPORTS = {"daily-visits": Report("その日の訪問の一覧", ("print", "csv"), FIELDSETS, day_scope, _daily_rows,
                                  expects_visits=True),
           "weekly-visits": Report("週の訪問の一覧", ("print", "csv"), PERIOD_FIELDSETS, day_scope, _weekly_rows),
           "monthly-visits": Report("月の訪問の一覧", ("print", "csv"), PERIOD_FIELDSETS, day_scope, _monthly_rows)}


def _safe(value):
    """A CSV cell that a spreadsheet will not run as a formula; a plain +-prefixed phone number stays as entered."""
    text = "" if value is None else str(value)
    if _PHONE.fullmatch(text):
        return text
    return "'" + text if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text


def _csv(rows, columns, fieldset, encoding):
    text = io.StringIO(newline="")
    writer = csv.writer(text, lineterminator="\r\n")
    writer.writerow(columns)
    for row in rows:
        writer.writerow([_safe(value) for value in row[fieldset]])
    data = text.getvalue()
    try:
        return data.encode(encoding, errors="strict")
    except UnicodeEncodeError as exc:
        raise ValueError("output_unencodable") from exc


def record_output(db, actor, report, scope, fmt, fieldset, row_count, *, reissue=False):
    """One append-only output event inside a caller's transaction, returning its ``output_id``; modules use this
    for their own outputs."""
    if not db.in_transaction:
        raise RuntimeError("output record outside transaction")
    records.require_actor(db, actor)
    homecare_states.require_record_action("core.output", "issued" if reissue else "new", "output")
    output_id = db.execute("INSERT INTO output_events(at,actor_staff_id,report,scope_json,format,fieldset,row_count) "
                      "VALUES(?,?,?,?,?,?,?)",
                      (time.time(), actor, report, json.dumps(scope, ensure_ascii=False, separators=(",", ":")),
                       fmt, fieldset, row_count)).lastrowid
    homecare_output_chain.append(db, output_id)
    return output_id


def _report_review(db, registry, report, spec, scope, *, actor, expected_visits=None, allowed=None):
    if report == "daily-visits":
        found = _daily_found(db, scope, actor=actor, expected_visits=expected_visits, allowed=allowed)
        return _daily_review(scope, found), len(found)
    expected = {"expected_visits": expected_visits} if spec.expects_visits else {}
    rows = spec.rows(db, registry, scope, actor=actor, allowed=allowed, **expected)
    digest = hashlib.sha256(canonical((document_review.VERSION, report, scope, len(rows)))).hexdigest()
    return {"output_kind": report, "issues": [], "unread_dates": 0, "notices": [],
            "table": 0, "v": document_review.VERSION, "digest": digest}, len(rows)


def precheck_output(db, registry, body, *, actor, allowed=None):
    """出力前照合だけを読み取り専用で実行し、確認digestと指摘一覧を返す。出力記録は作らない。"""
    report, spec, _fmt, _fieldset, scope, _encoding, expected_visits, _check, _checked, _preview = _clean(
        {**REPORTS, **registry.reports}, body)
    records.require_actor(db, actor)
    review, count = _report_review(db, registry, report, spec, scope, actor=actor,
                                   expected_visits=expected_visits, allowed=allowed)
    return {"report": report, "date": scope["date"], "count": count, "review": review}


def output(db, registry, body, *, actor, allowed=None):
    """One registered report, the core's or an enabled module's, after writing its output record: CSV bytes, or the
    rows the screen prints.

    ``allowed`` is the launch scope; a restricted launch outputs only its own patients' rows."""
    report, spec, fmt, fieldset, scope, encoding, expected_visits, expected_check, checked, preview = _clean(
        {**REPORTS, **registry.reports}, body)
    if preview:
        return precheck_output(db, registry, body, actor=actor, allowed=allowed)
    columns = spec.fieldsets[fieldset]
    expected = {"expected_visits": expected_visits} if spec.expects_visits else {}
    with homecare_store.transaction(db):
        records.require_actor(db, actor)
        if report == "daily-visits":
            found = _daily_found(db, scope, actor=actor, expected_visits=expected_visits, allowed=allowed)
            review = _daily_review(scope, found)
            receipt = document_review.receipt(review, expected_check, checked)
            rows = _build_daily_rows(db, registry, scope, found)
        else:
            rows = spec.rows(db, registry, scope, actor=actor, allowed=allowed, **expected)
            digest = hashlib.sha256(canonical((document_review.VERSION, report, scope, len(rows)))).hexdigest()
            review = {"output_kind": report, "issues": [], "unread_dates": 0, "notices": [],
                      "table": 0, "v": document_review.VERSION, "digest": digest}
            receipt = document_review.receipt(review, expected_check, checked)
        if any(len(row[fieldset]) != len(columns) for row in rows):
            raise RuntimeError(f"{report} returned a row that does not match its columns")
        if fmt == "csv":
            data = _csv(rows, columns, fieldset, encoding)
            mime = "text/csv; charset=" + ("utf-8" if encoding == "utf-8-sig" else "shift_jis")
            answer = OutputPayload(data, mime, (("Content-Disposition", f"attachment; filename=\"{report}-{scope['date']}.csv\""),))
        else:
            answer = {"title": spec.label, "date": scope["date"], "columns": list(columns),
                      "rows": [["" if value is None else str(value) for value in row[fieldset]] for row in rows],
                      "count": len(rows), "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
        audit_scope = {**scope, **({"review": receipt} if expected_check is not None or receipt["n"] else {})}
        record_output(db, actor, report, audit_scope, fmt, fieldset, len(rows))
    return answer
