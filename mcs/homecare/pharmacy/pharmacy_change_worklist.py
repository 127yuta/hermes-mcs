"""選択日の訪問・返事待ち・調剤・文書・再評価を正本から読み、患者ごとの戻り先を返す。"""
from collections import defaultdict
import json
import sqlite3

import homecare_carryovers as carryovers
import homecare_contacts as contacts
import homecare_document_delivery as delivery
from homecare_document_context import ContextError
import homecare_links as links
import homecare_records as records
import homecare_scope
from homecare_visits import CARE_VISITS
import pharmacy_change_documents
import pharmacy_change_impact
import pharmacy_outcomes
from pharmacy_staff import require_pharmacist
import pharmacy_visit_report

PAGE = 25


def _visits(db, patients, day, requested):
    clause, args = links.patients_clause(patients, "patient_id")
    if requested is not None:
        clause += " AND visit_id IN (SELECT value FROM json_each(?))"
        args = (*args, json.dumps(requested))
    return {row["visit_id"]: dict(row) for row in db.execute(
        f"SELECT visit_id,visit_date,patient_id,staff_id,version,start_time,status,actual_start_time,"
        f"actual_end_time,actual_end_next_day FROM {CARE_VISITS} WHERE visit_date=? AND status='planned'" + clause
        + " ORDER BY start_time,visit_id", (day, *args))}


def _handover(db, by_patient, patients):
    for row, visit in carryovers.pending_for_visits(db, by_patient):
        yield _item(row, "handover", row["carryover_id"], f'{row["from_visit_version"]}.{row["latest"]}',
                    "申し送りを確認", visit["staff_id"], visit_id=visit["visit_id"], visit_date=visit["visit_date"],
                    from_visit_id=row["from_visit_id"], start=visit["start_time"] or "")
    # No visit today and none planned ahead: the note would vanish until a visit exists again (#1951).
    # The row leads back to the source record. No deadline is invented and no visit is fabricated.
    for row in carryovers.without_next_visit(db, patients if patients is None else list(patients),
                                             exclude=set(by_patient)):
        yield _item(row, "handover", row["carryover_id"], f'{row["from_visit_version"]}.{row["latest"]}',
                    "次回未定の申し送りを見直す", None, from_visit_id=row["from_visit_id"],
                    from_visit_date=row["from_visit_date"], no_next_visit=True)


def _item(row, kind, key, version, label, staff=None, due=None, *, time="", **extra):
    return dict(patient_id=row["patient_id"], kind=kind, id=key, version=version, label=label,
                staff_id=staff, due=due or "", time=time or "", **extra)


def _calls(db, patients, registry, day, by_patient):
    rows, about, sizes = contacts.followup_rows(db, registry, day, patients)
    for row in rows:
        linked = about.get(row["contact_id"])
        if not (row["patient_id"] in by_patient or row["due_date"] and row["due_date"] <= day):
            continue
        purpose = registry.known_contact_purposes.get(row["purpose"])
        yield _item(row, "contact", row["thread_id"], row["contact_id"],
                    "折返し" if row["result"] == "callback" else "返事待ち",
                    row["next_staff_id"], row["due_date"], time=row["due_time"],
                    recipient=row["recipient_name"], purpose=purpose.label if purpose else "連絡",
                    visit_id=row["visit_id"], round_day=linked["visit_date"] if linked and sizes[linked["call_id"]] > 1 else "")


def _documents(db, patients, gaps):
    # A correction may have fixed all source references but only an old edition reached this recipient.
    clause, args = links.patients_clause(patients, "d.patient_id")
    previous = db.execute(f"""
        SELECT d.patient_id,d.document_id,d.version,d.confirmed_version,d.visit_id,NULL AS provided_on,
               {delivery.PROVISION_EVENTS.format(document='d.document_id', edition='d.confirmed_version')}
        FROM documents d WHERE d.kind=? AND d.status='confirmed' AND d.confirmed_version>1""" + clause + """
        AND EXISTS (SELECT 1 FROM document_provisions p WHERE p.document_id=d.document_id
           AND p.confirmed_version<d.confirmed_version AND p.reverses IS NULL AND NOT EXISTS
           (SELECT 1 FROM document_provisions x WHERE x.reverses=p.provision_id))
        AND NOT EXISTS (SELECT 1 FROM document_provisions p WHERE p.document_id=d.document_id
           AND p.confirmed_version=d.confirmed_version AND p.reverses IS NULL AND NOT EXISTS
           (SELECT 1 FROM document_provisions x WHERE x.reverses=p.provision_id))""", (pharmacy_visit_report.KIND, *args))
    reasons = {row["document_id"]: (row, "訂正後の提供先を再確認") for row in previous}
    for row in pharmacy_change_documents.stale_documents(db, patients, gaps=gaps):
        reasons[row["document_id"]] = (row, "提供先の再確認" if row["provided_on"] else "文書の処方を再確認")
    for key, (row, reason) in reasons.items():
        yield _item(row, "document", key, row["version"], reason, edition=row["confirmed_version"], visit_id=row["visit_id"],
                    provided_on=row["provided_on"], provision_events=row["provision_events"])


def _decorate(db, page):
    names = dict(db.execute("SELECT patient_id,name FROM patients WHERE patient_id IN (SELECT value FROM json_each(?))",
                            (json.dumps(list({r["patient_id"] for r in page})),)))
    staff = dict(db.execute("SELECT staff_id,name FROM staff WHERE staff_id IN (SELECT value FROM json_each(?))",
                            (json.dumps(list({r["staff_id"] for r in page if r["staff_id"]})),)))
    docs = {r["document_id"]: r for r in db.execute("""
        SELECT d.document_id,d.patient_id,d.kind,d.recipient_organization_id,d.recipient_contact_id,
               d.recipient_relation,o.name AS office,c.name AS person FROM documents d
        LEFT JOIN organizations o ON o.organization_id=d.recipient_organization_id
        LEFT JOIN organization_contacts c ON c.organization_id=o.organization_id AND c.contact_id=d.recipient_contact_id
        WHERE d.document_id IN (SELECT value FROM json_each(?))""",
        (json.dumps([r["id"] for r in page if r["kind"] == "document"]),))}
    for item in page:
        item.update(patient=names[item["patient_id"]], staff=staff.get(item["staff_id"], ""))
        if item["kind"] == "document":
            row = docs[item["id"]]
            item.update(recipient="　".join(filter(None, [row["office"], row["person"]])),
                        document_kind=row["kind"], organization=row["recipient_organization_id"],
                        contact=row["recipient_contact_id"], relation=row["recipient_relation"])


def _orders(db, patients):
    for row in pharmacy_change_impact.stale_orders(db, patients):
        yield _item(row, "order", row["order_id"], row["version"], "取消済みの処方で準備" if row["voided"] else "旧版で準備",
                    row["assignee"], row["due_on"], visit_id=row["visit_id"],
                    prescription=row["prescription_id"], current_version=row["current_version"])


def _assessments(db, patients):
    for row in pharmacy_outcomes.pending_reviews(db, patients):
        if row.get("record_id") is not None and row.get("inquiry_id") is None:
            yield _item(row, "assessment", row["outcome_id"], row["version"], "訪問記録の介入再評価", due=row["review_on"],
                        record_id=row["record_id"], record_version=row["record_version"],
                        direct_use=bool(row["direct_use"]), observed_at=row["observed_at"],
                        prescription_id=row["prescription_id"], position=row["position"])
        else:
            yield _item(row, "assessment", row["outcome_id"], row["version"], "提案後の再評価", due=row["review_on"],
                        inquiry_id=row["inquiry_id"], inquiry_version=row["inquiry_version"],
                        direct_use=bool(row["direct_use"]), observed_at=row["observed_at"],
                        prescription_id=row["prescription_id"], position=row["position"])


def _all(db, patients, registry, day, by_patient, gaps):
    sections = {
        "contact": _calls(db, patients, registry, day, by_patient),
        "handover": _handover(db, by_patient, patients),
        "order": _orders(db, patients),
        "document": _documents(db, patients, gaps),
        "assessment": _assessments(db, patients),
    }
    for name, rows in sections.items():
        try:
            yield from rows
        except (sqlite3.DatabaseError, ContextError, json.JSONDecodeError):
            gaps.add(name)


def read(db, params, ctx):
    """Scope before selection. Schedule references use one bounded query for the visible day, never one per patient."""
    session = ctx.actor_context or {}
    if session.get("auth_method") != "session" or session.get("staff_id") != records.record_id(params.get("actor")):
        raise ValueError("auth_required")
    actor = session["staff_id"]
    require_pharmacist(db, actor, ctx.registry)
    day, owner = params.get("date"), params.get("owner", "all")
    unscheduled = params.get("unscheduled") in ("1", 1, True)
    if not records.calendar_date(day) or owner not in ("all", "mine", "unassigned"):
        raise ValueError("bad_request")
    offset = records.page_offset(params)
    selected = None
    if "visits" in params:
        raw = params["visits"]
        if not isinstance(raw, str) or len(raw.split(",")) > 500:
            raise ValueError("bad_request")
        selected = [records.record_id(key) for key in raw.split(",")]
    patients = links.compose_scope(links.in_scope_patient_ids(db, ctx.allowed),
                                   homecare_scope.visit_filter(db, params.get("scope", "all"), actor=actor, day=day))
    visits = _visits(db, patients, day, selected)
    by_patient = defaultdict(list)
    for visit in visits.values():
        by_patient[visit["patient_id"]].append(visit)
    if selected is not None:
        patients = set(by_patient)
    gaps = set()
    rows = [item for item in _all(db, patients, ctx.registry, day, by_patient, gaps)
            if (owner == "all" or item["staff_id"] == (actor if owner == "mine" else None))
            and (not unscheduled or item.get("no_next_visit"))]
    rows.sort(key=lambda r: (not r["due"], r["due"], r["time"] or "24:00", r["patient_id"],
                             r["kind"], r["id"], r.get("visit_id") or 0))
    if selected is not None:
        # The first eligible task in deadline order wins, whether it belongs to this visit or the patient.
        direct, general = {}, {}
        for index, item in enumerate(rows):
            if item.get("visit_id") in visits:
                direct.setdefault(item["visit_id"], index)
            elif not item.get("visit_id"):
                general.setdefault(item["patient_id"], index)
        page = []
        for key, visit in visits.items():
            index = min(direct.get(key, len(rows)), general.get(visit["patient_id"], len(rows)))
            if index < len(rows):
                page.append(dict(rows[index], for_visit=key))
    else:
        page = rows[offset:offset + PAGE]
    _decorate(db, page)
    return {"date": day, "items": page, "total": len(rows), "patients": len({r["patient_id"] for r in rows}),
            "visits": len(visits), "more": selected is None and offset + PAGE < len(rows),
            **({"gaps": sorted(gaps)} if gaps else {})}
