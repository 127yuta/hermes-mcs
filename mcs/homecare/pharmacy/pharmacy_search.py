"""Read displayable pharmacy records for the care-board search, within the supplied patient scope."""
from collections import defaultdict
from functools import partial
from itertools import batched, groupby
import json
import sqlite3
import time

import homecare_documents as documents
from mcs_util import fold_find, fold_map
import pharmacy_coverages
import pharmacy_episodes as episodes
import pharmacy_hearing_evidence as evidence
import pharmacy_hearing_origins as origins
import pharmacy_hearing_spans as spans
from snapshot_access import table_exists
import pharmacy_records_reports as reports
import pharmacy_visit_report as visit_report


def providers(search):
    """Bind only the record collections of an enabled pharmacy module."""
    sources = {name: partial(producer, search) for name, producer in (
        ("prescriptions", _prescriptions), ("records", _records), ("plans", _plans),
        ("reports", _reports), ("cooperation", _cooperation), ("work", _work), ("coverage", _coverage))}
    if not search.filtered:
        sources["adopted"] = partial(_adopted, search)
    return sources


def _adopted(search):
    import drug_catalog
    from mcs_util import config_read_state

    match = None
    query = search.results.query
    highlight = drug_catalog.amount_highlight(query.text)
    for row in search.rows("SELECT adopted_id,code_system,name,drug_code,adopted_at FROM pharmacy_adopted_drugs "
                           "WHERE removed_at IS NULL ORDER BY adopted_id"):
        if match is None:
            # No dictionary read for an empty list, a patient filter or a disabled module.
            cfg, _ = config_read_state()
            try:
                match, state = drug_catalog.listed_product_matcher(cfg, query.text)
            except ValueError as exc:
                if str(exc) == "drug_catalog_query":
                    return
                raise
            if state != "active":
                search.results.problem("adopted", "incomplete")
        product = match(row["code_system"], row["drug_code"], row["name"])
        if product is None:
            continue
        name = product["name"]
        text = "　".join(part for part in (product["generic_name"], product["unit"]) if part)
        score = query.match(name, text, ids=(row["drug_code"],)) or (55, "alias")
        status = {True: "current", False: "unlisted", None: "recorded"}[product["in_master"]]
        search.results.keep("adopted", score, title=name, text=text, at=row["adopted_at"],
                            highlight=highlight, adopted_id=row["adopted_id"], status=status)


def _coverage(search):
    for row in search.patient_rows("patient_coverages", "x.coverage_id,x.kind,x.care_level,x.started_on,x.ended_on,"
                                   "x.confirmed_on,x.cert_valid_until,x.confirmed_method,x.note"):
        search.patient_item("coverage", row, pharmacy_coverages.KINDS.get(row["kind"], "保険の記録"),
                            row["care_level"], row["started_on"], row["ended_on"], row["cert_valid_until"],
                            pharmacy_coverages.METHODS.get(row["confirmed_method"]), row["note"],
                            at=row["confirmed_on"] or row["started_on"], ended_on=row["ended_on"],
                            coverage_id=row["coverage_id"])


def _prescriptions(search):
    # A prescription is one result even when two drugs or multiple lines match. Never emit the
    # stored instructions or dosage JSON as a user-facing direction.
    import care_search
    import drug_catalog

    query = search.results.query
    highlight = None
    if drug_catalog.contains_strength(query.text):
        highlight = drug_catalog.amount_highlight(query.text)
        query = care_search.Query(query.text, prepare=drug_catalog.prescription_text, locate=drug_catalog.prescription_span)
    rows = search.patient_rows(
        "pharmacy_prescriptions", "x.prescription_id, x.issued_on, x.institution, x.department, x.prescriber, "
        "x.note, x.voided_at, l.drug_name, l.code_system, l.drug_code, l.usage, l.comment, l.started_on, l.ended_on",
        join="LEFT JOIN pharmacy_prescription_lines l USING(prescription_id)",
        order="x.prescription_id DESC,l.position")
    for key, lines in groupby(rows, key=lambda row: row["prescription_id"]):
        entries = list(lines)
        first = entries[0]
        parts = [first[k] for k in ("issued_on", "institution", "department", "prescriber", "note")]
        # A receipt code can identify a drug but must not appear in an excerpt or match a stray dose digit.
        codes = set()
        for line in entries:
            if line["code_system"] in ("yj", "general_name"):
                parts.append(line["drug_code"])
            elif line["drug_code"]:
                codes.add(line["drug_code"])
            parts.extend(line[k] for k in ("drug_name", "usage", "comment", "started_on", "ended_on"))
        title = "・".join(dict.fromkeys(row["drug_name"] for row in entries if row["drug_name"]))
        voided = first["voided_at"] is not None
        search.patient_item("prescriptions", first, (title[:78] + "…" if len(title) > 78 else title) or "処方",
                            *parts, ids=codes, matcher=query, highlight=highlight, at=first["issued_on"], prescription_id=key,
                            voided=voided)


# A correction can bind the same statement to a new source version. Keep
# the original adoption protected in either direction, even if offsets moved.
# UNION bounds traversal to distinct facts in this patient's visit.
_WISH_LINK = """EXISTS (
    WITH RECURSIVE history(id) AS (
        SELECT f.fact_id
        UNION
        SELECT n.fact_id FROM history h JOIN pharmacy_hearing_facts n ON n.supersedes=h.id
        WHERE n.patient_id=f.patient_id AND n.visit_id=f.visit_id
        UNION
        SELECT n.supersedes FROM history h JOIN pharmacy_hearing_facts n ON n.fact_id=h.id
        WHERE n.patient_id=f.patient_id AND n.visit_id=f.visit_id AND n.supersedes IS NOT NULL
    )
    SELECT 1 FROM history h JOIN pharmacy_wishes w ON w.fact_id=h.id AND w.patient_id=f.patient_id
)"""


def visit_memos(db, rows):
    """A wish permits specific uses, never a new excerpt. Keep unrelated memo text."""
    if not table_exists(db, "pharmacy_wishes"):
        yield from rows
        return
    for batch in batched(rows, 96):
        protected = defaultdict(list)
        visits = [r["visit_id"] for r in batch if r["body"]]
        if visits:
            for fact in db.execute(
                    "SELECT f.*,m.body AS archived FROM json_each(?) picked JOIN visits v ON v.visit_id=picked.value "
                    "JOIN pharmacy_hearing_facts f ON f.patient_id=v.patient_id AND f.visit_id=v.visit_id "
                    "LEFT JOIN visit_memos m ON m.memo_id=f.source_id AND m.patient_id=f.patient_id "
                    "AND m.visit_id=f.visit_id AND m.memo_id=f.source_version "
                    "WHERE f.source_kind='memo' "
                    f"AND {_WISH_LINK}",
                    (json.dumps(visits),)):
                protected[fact["patient_id"], fact["visit_id"]].append(fact)
        for row in batch:
            body = row["body"]
            quotes = []
            for fact in protected.get((row["patient_id"], row["visit_id"]), ()):
                original = fact["archived"]
                if not original or not origins.matches(fact, original) or fact["end"] > len(original):
                    body = ""
                    break
                quotes.extend(origins._quotes(fact, original))
            if quotes and body:
                hidden = sorted(origins._overlaps(fold_map(body), quotes))
                kept, end = [], 0
                for first, last in hidden:
                    kept.append(body[end:first])
                    end = max(end, last)
                body = " ".join([*kept, body[end:]])
            yield row if body == row["body"] else dict(row, body=body)


def _restricted_uses(db, ids, purposes):
    """Recheck each receipt against its correction history and overlapping original selections."""
    if not ids:
        return ()
    return db.execute(
        "SELECT u.* FROM pharmacy_hearing_uses u "
        "LEFT JOIN pharmacy_hearing_facts f ON f.fact_id=u.fact_id AND f.patient_id=u.patient_id "
        "AND f.visit_id=u.visit_id AND f.version=u.fact_version "
        "WHERE u.purpose IN (SELECT value FROM json_each(?)) AND u.status='saved' "
        "AND u.target_id IN (SELECT value FROM json_each(?)) "
        f"AND (u.wish_id<>0 OR f.fact_id IS NULL OR {_WISH_LINK} OR EXISTS "
        # Independent selections can also cover the same words.
        "(SELECT 1 FROM pharmacy_hearing_facts o JOIN pharmacy_wishes w "
        "ON w.patient_id=o.patient_id AND w.fact_id=o.fact_id "
        "WHERE o.patient_id=f.patient_id AND o.visit_id=f.visit_id AND o.source_kind=f.source_kind "
        "AND o.source_id=f.source_id AND o.source_version=f.source_version AND o.field=f.field "
        "AND o.source_digest=f.source_digest AND o.start<f.start+u.end AND o.end>f.start+u.start))",
        (json.dumps(purposes), json.dumps(ids)))


def _report_positions(db, receipts):
    """Replay a scoped batch once. Isolate a malformed history to its document."""
    try:
        return {u["use_id"]: u for u in spans.current(db, receipts, document=True)}
    except (TypeError, ValueError, RecursionError, sqlite3.OperationalError) as exc:
        if isinstance(exc, sqlite3.OperationalError) and str(exc) != "malformed JSON":
            raise
    targets = sorted({r["target_id"] for r in receipts})
    if len(targets) < 2:
        return {}
    middle = targets[len(targets) // 2]
    return (_report_positions(db, [r for r in receipts if r["target_id"] < middle])
            | _report_positions(db, [r for r in receipts if r["target_id"] >= middle]))


def _searchable_report(values, receipts, positions):
    # A save may move a quote, but must not replace the original receipt with a
    # different digest or remove the protection from an ambiguous copy.
    values = dict(values)
    verified = []
    for receipt in receipts:
        field = receipt["field"]
        text = values.get(field)
        use = positions.get(receipt["use_id"])
        if (use and isinstance(text, str) and use.get("removed", False) is False
                and type(use["offset"]) is int and type(use["length"]) is int
                and use["length"] == receipt["length"] and use["inserted_digest"] == receipt["inserted_digest"]
                and 0 <= use["offset"] < use["offset"] + use["length"] <= len(text)):
            start = use["offset"]
            end = start + spans.width(receipt)
            # Match just the quote, without any optional addition. Matching
            # ignores whitespace, but redaction uses the full signed span.
            if not start < end <= start + use["length"]:
                values.pop(field, None)
                continue
            match = fold_find(text, text[start:end], casefold=True)
            if match and start <= match[0] and match[1] <= end:
                verified.append(use)
                continue
        values.pop(field, None)
    return evidence._filtered(values, (), verified)


def _uses_by_target(receipts):
    hidden = defaultdict(list)
    for use in receipts:
        hidden[use["target_id"], use["patient_id"]].append(use)
    return hidden


def searchable_values(db, rows, key, purposes):
    """An approved destination is not permission to republish a wish in search.

    Verify the saved span and withhold its field if edits prevent verification.
    """
    if not table_exists(db, "pharmacy_hearing_uses"):
        yield from rows
        return
    for batch in batched(rows, 96):
        ids = [row[key] for row, _ in batch if row[key] is not None]
        hidden = _uses_by_target(_restricted_uses(db, ids, purposes))
        for row, values in batch:
            uses = hidden.get((row[key], row["patient_id"]))
            if uses:
                values = evidence._filtered(values, (), uses)
            yield row, values


def _wish_facts(db, keys):
    """The original record and both frozen report forms share the same sources."""
    facts = defaultdict(list)
    wishes = {r[0] for r in db.execute(
        "SELECT f.fact_id FROM pharmacy_visit_records r JOIN pharmacy_hearing_facts f "
        "ON f.patient_id=r.patient_id AND f.visit_id=r.visit_id "
        "WHERE r.record_id IN (SELECT value FROM json_each(?)) "
        f"AND {_WISH_LINK}",
        (json.dumps(keys),))}
    if wishes:
        for fact in origins.classified(db, keys):
            if fact["fact_id"] in wishes:
                facts[fact["record_id"]].append(fact)
    return facts


def searchable_records(db, rows):
    """Filter before matching, counting or returning details in either record search."""
    if not table_exists(db, "pharmacy_wishes"):
        yield from rows
        return
    receipts = table_exists(db, "pharmacy_hearing_uses")
    for batch in batched(rows, 96):
        keys = [r["record_id"] for r in batch]
        facts = _wish_facts(db, keys)
        uses = defaultdict(list)
        if receipts:
            for use in spans.current(db, _restricted_uses(db, keys, ("record",))):
                uses[use["target_id"]].append(use)
        if not facts and not uses:
            yield from batch
            continue
        for row in batch:
            key = row["record_id"]
            yield evidence._filtered(row, facts[key], uses[key])


def _records(search):
    # A read-only ledger may predate the two contact columns.
    available = {row["name"] for row in search.rows("PRAGMA table_info(pharmacy_visit_records)")}
    fields = [key for key in reports.TEXT_LIMITS if key in available]
    columns = ", ".join(f"x.{key}" for key in fields)
    rows = search.patient_rows("pharmacy_visit_records", "x.record_id,x.visit_id,x.status,v.visit_date," + columns,
                               join="JOIN visits v ON v.visit_id=x.visit_id AND v.patient_id=x.patient_id")
    for row in searchable_records(search.db, rows):
        search.patient_item("records", row, "訪問記録", row["visit_date"], *(row[k] for k in fields),
                            at=row["visit_date"], visit_id=row["visit_id"], record_id=row["record_id"],
                            status=row["status"])


def _report_protection_columns(db):
    """Check indexed patient-level flags in the scoped query, including on older ledgers."""
    present = {row[0] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('pharmacy_wishes','pharmacy_hearing_uses')")}

    def exists(table):
        return f"EXISTS (SELECT 1 FROM {table} h WHERE h.patient_id=x.patient_id)" if table in present else "0"

    return f"{exists('pharmacy_wishes')} AS has_wishes,{exists('pharmacy_hearing_uses')} AS has_receipts"


def _report_values(search, rows):
    # Keep the scoped order, including old reports and drafts. A bad version affects only its own result.
    for batch in batched(rows, 96):
        keys = [r["record_id"] for r in batch if r["has_wishes"]]
        facts = _wish_facts(search.db, keys) if keys else {}
        targets = [r["document_id"] for r in batch if r["has_receipts"] and r["document_id"] is not None]
        receipts = list(_restricted_uses(search.db, targets, tuple(evidence.RELATIONS.values())))
        hidden = _uses_by_target(receipts)
        positions = _report_positions(search.db, receipts)
        ids = {r["document_id"] for r in batch if r["document_id"] is not None and r["status"] == "confirmed"}
        read = documents.confirmed_values_reader(search.rows, ids)
        for row in batch:
            if time.monotonic() >= search.deadline:
                raise sqlite3.OperationalError("interrupted")
            try:
                if row["document_id"] in ids:
                    saved = read(row["document_id"], row["patient_id"])
                else:
                    saved = json.loads(row["snapshot_json"])
                if not isinstance(saved, dict):
                    raise ValueError
            except (TypeError, ValueError, RecursionError):
                search.results.problem("reports", "incomplete")
                continue
            if protected := facts.get(row["record_id"]):
                saved = evidence._filtered(saved, protected, ())
            if uses := hidden.get((row["document_id"], row["patient_id"])):
                saved = _searchable_report(saved, uses, positions)
            yield row, saved


def _reports(search):
    table = visit_report.report_rows(search.db, search=True)
    off_paper = {f.item for f in visit_report.SCHEMA.fields if f.paper == "none"}
    rows = search.patient_rows(table, "x.record_id,x.report_id,x.document_id,x.recipient_kind,x.recipient,"
                               "x.status,x.provided_note,x.snapshot_json,x.created_at,v.visit_date,"
                               + _report_protection_columns(search.db),
                               join="JOIN pharmacy_visit_records r ON r.record_id=x.record_id "
                                    "AND r.patient_id=x.patient_id "
                                    "JOIN visits v ON v.visit_id=r.visit_id AND v.patient_id=x.patient_id",
                               order="x.created_at DESC,x.report_id DESC,x.document_id DESC")
    for row, saved in _report_values(search, rows):
        if row["document_id"] is None:
            fields = [saved.get(k) for k in reports.REPORT_FIELDS]
            identity = {"report_id": row["report_id"]}
        else:
            fields = []
            for key in visit_report.SCHEMA.provided_items(row["recipient_kind"]) or ():
                if key in off_paper:  # 紙面に出さない操作の項目（載せない処方の番号）は検索にも出さない
                    continue
                value = saved.get(key)
                fields.extend(value if isinstance(value, list) else [value])
            identity = {"document_id": row["document_id"]}
        day = row["visit_date"]
        search.patient_item("reports", row, f"訪問結果の報告（{day}の訪問）", row["recipient"], row["provided_note"],
                            *fields, at=row["created_at"], date=day, status=row["status"], **identity)


def _plans(search):
    rows = search.patient_rows("pharmacy_care_plans", "x.plan_id,x.disease,x.policy,x.instructed_by,"
                               "x.instruction_note,x.consent_note,x.management,x.guidance,x.frequency,"
                               "x.valid_from,x.status,x.created_at")
    for row, values in searchable_values(search.db, ((r, r) for r in rows), "plan_id", ("plan",)):
        search.patient_item("plans", row, "薬学的管理指導計画", row["disease"], values["policy"], row["instructed_by"],
                            row["instruction_note"], row["consent_note"], values["management"], values["guidance"],
                            row["frequency"], at=row["valid_from"] or row["created_at"],
                            plan_id=row["plan_id"], status=row["status"])


def _work(search):
    for row in search.patient_rows("pharmacy_work_items", "x.work_item_id,x.title,x.blocked_reason,x.due_date,"
                                   "x.status,x.updated_at,e.visit_id,v.visit_date,s.name AS assignee",
                                   join=episodes.WORK_VISIT_JOIN + "LEFT JOIN staff s ON s.staff_id=x.assignee_staff_id"):
        search.patient_item("work", row, row["title"], row["blocked_reason"], row["due_date"],
                            row["assignee"], row["visit_date"], at=row["updated_at"], work_item_id=row["work_item_id"],
                            status=row["status"], visit_id=row["visit_id"], date=row["visit_date"])


def _cooperation(search):
    # Use the reviewed ledger entries, never raw imported bodies, pending matches or settlement details.
    for row in search.patient_rows("pharmacy_cooperation_patient_profiles", "x.primary_doctor_name,"
                                   "x.primary_doctor_institution,x.visit_frequency,x.plan_summary,"
                                   "x.medication_history_summary,x.medication_management_note,x.visit_caution,"
                                   "x.updated_at"):
        search.patient_item("cooperation", row, "連携先との共有事項", row["primary_doctor_name"],
                            row["primary_doctor_institution"], row["visit_frequency"], row["plan_summary"],
                            row["medication_history_summary"], row["medication_management_note"],
                            row["visit_caution"], at=row["updated_at"])
    for row in search.patient_rows("pharmacy_cooperation_cases", "x.case_id,x.status,x.reason,x.request_details,"
                                   "x.visitor_name,x.report_summary,x.note,x.requested_at,x.mcs_project_id"):
        project = row["mcs_project_id"]
        if project is not None and search.projects is not None and project not in search.projects:
            continue
        search.patient_item("cooperation", row, "連携依頼", row["reason"], row["request_details"], row["visitor_name"],
                            row["report_summary"], row["note"], at=row["requested_at"], case_id=row["case_id"],
                            project_id=project, status=row["status"])
    for row in search.patient_rows("pharmacy_cooperation_direct_contacts", "x.contact_id,x.subject,x.receiver_name,"
                                   "x.caller_detail,x.response_detail,x.note,x.received_at"):
        search.patient_item("cooperation", row, row["subject"] or "直接の連絡", row["receiver_name"],
                            row["caller_detail"], row["response_detail"], row["note"], at=row["received_at"],
                            contact_id=row["contact_id"])
    for row in search.patient_rows("pharmacy_cooperation_incidents", "x.incident_id,x.occurred_at,x.scene,x.summary,x.response,"
                                   "x.patient_impact,x.cause,x.prevention"):
        search.patient_item("cooperation", row, "インシデント", row["scene"], row["summary"], row["patient_impact"],
                            row["response"], row["cause"], row["prevention"], at=row["occurred_at"],
                            incident_id=row["incident_id"])
