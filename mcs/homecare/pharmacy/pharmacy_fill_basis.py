"""同じ交付日の別紙と、分割調剤・リフィル・配達の根拠を分けて参照する。"""
from collections import defaultdict
import json

from homecare_records import InvalidFields
from mcs_util import payload_hash
import pharmacy_paper_lifecycle as paper
from pharmacy_rp import prn_times


def paper_terms(origin, lines=None):
    """The original quantity is not the current portion. A refill limit never identifies the current fill."""
    if not origin:
        return None
    split = origin.get("split")
    limit = origin.get("refill_count")
    divided = split is not None or origin.get("note_divided")
    kind = "split" if divided else "refill" if limit else "ordinary"
    portions = []
    if divided:
        grouped = {}
        trace = origin.get("trace")
        selected = set(trace["row_ids"]) if trace else None
        for line in origin["lines"]:
            pos = line["origin_position"]
            if selected is not None and pos not in selected:
                continue
            current, total = line.get("split_current"), line.get("split_total")
            unit = "日分" if line.get("days") else "回分" if line.get("times") else None
            if not split or not current or not total or current > total:
                current = total = None
            key = (line["rp_no"], current, total, unit)
            grouped.setdefault(key, []).append(pos)
        for (rp, current, total, unit), positions in grouped.items():
            portions.append({"rp_no": rp, "positions": positions, "current": current, "total": total, "unit": unit})
    result = {"kind": kind, "version": origin.get("version"), "basis": origin.get("basis"),
              "split": split, "portions": portions, "refill_count": limit, "current_fill": None,
              "procedure": origin.get("residual_instruction")}
    if divided and lines is not None:
        result["registered"] = [{"position": row["position"], "days": row["days"], "times": row["times"]}
                                for row in lines]
    return result


def registered_terms(db, ids):
    """Read the current paper and the amounts actually registered in the same snapshot."""
    origins = paper.load_paper_origins(db, ids)
    divided = [key for key, origin in origins.items() if origin.get("split") or origin.get("note_divided")]
    lines = defaultdict(list)
    if divided:
        for row in db.execute("""
                SELECT prescription_id,position,line_kind,days,times FROM pharmacy_prescription_lines
                WHERE prescription_id IN (SELECT value FROM json_each(?)) ORDER BY prescription_id,position""",
                              (json.dumps(divided),)):
            lines[row["prescription_id"]].append(prn_times(dict(row)))
    return {key: paper_terms(origin, lines[key]) for key, origin in origins.items()}


def _doses(origin, lines):
    """Map the accepted rows, not their original order, to the current registered quantity and daily dose."""
    try:
        targets = paper._paper_targets(origin, lines) if origin else [None] * len(lines)
    except InvalidFields:
        targets = [None] * len(lines)
    for line, target in zip(lines, targets, strict=True):
        yield {"position": line["position"], "original": target["origin_position"] if target else None,
               "days": line["days"], "times": line["times"], "daily_quantity": line["daily_quantity"],
               "unit": line["quantity_unit"]}


def _papers(db, patient, choices):
    """Return only live editions on the requested days. A re-read or a correction is not another course."""
    days = sorted({item["issued_on"] for item in choices})
    rows = db.execute("""
        SELECT p.prescription_id, p.version, p.issued_on, p.institution, p.department,
               coalesce(s.merged_into,p.source_id) AS effective_source_id, p.read_source_kind,
               r.read_source_id, r.version AS read_version, l.position, l.code_system, l.drug_code, l.drug_name,
               l.rp_no, l.usage, l.line_kind, l.days, l.times, l.daily_quantity, l.quantity_unit
        FROM pharmacy_prescriptions p LEFT JOIN pharmacy_rx_sources s USING(source_id)
        LEFT JOIN pharmacy_read_prescriptions b USING(prescription_id)
        LEFT JOIN pharmacy_read_sources r ON r.read_source_id=b.read_source_id AND r.patient_id=p.patient_id
          AND p.entry_method='read' AND r.released_at IS NULL AND r.read_key=p.read_key
          AND r.read_source_kind=p.read_source_kind AND r.read_source_version=p.read_source_version
        LEFT JOIN pharmacy_prescription_lines l ON p.prescription_id=l.prescription_id
        WHERE p.patient_id=? AND p.voided_at IS NULL AND p.issued_on IN (SELECT value FROM json_each(?))
        ORDER BY p.prescription_id,l.position""", (patient, json.dumps(days)))
    papers = {}
    for row in rows:
        key = row["prescription_id"]
        if key not in papers:
            papers[key] = {**dict(row), "products": {}, "lines": [], "decision": None, "replaces": []}
        if row["position"] is not None:
            papers[key]["products"][row["position"]] = (row["code_system"], row["drug_code"], row["drug_name"])
            papers[key]["lines"].append(prn_times(dict(row)))
    ids = json.dumps(list(papers))
    # A separate-registration decision names the new record, not a particular pair among the old records.
    for row in db.execute("""
            SELECT entity_id, json_extract(after_json,'$.reason') AS reason FROM audit_events
            WHERE kind='pharmacy.prescription.separate' AND entity_id IN (SELECT value FROM json_each(?))
              AND json_valid(after_json) ORDER BY event_id""", (ids,)):
        if row["reason"] in ("distinct", "other_department", "additional"):
            papers[row["entity_id"]]["decision"] = row["reason"]
    for row in db.execute("""
            SELECT prescription_id,version,superseded_by FROM pharmacy_prescriptions
            WHERE patient_id=? AND voided_at IS NOT NULL AND superseded_by IN (SELECT value FROM json_each(?))
            ORDER BY prescription_id""", (patient, ids)):
        papers[row["superseded_by"]]["replaces"].append({"prescription_id": row["prescription_id"],
                                                       "version": row["version"]})
    return papers


def _overlap(products, peer):
    """Only compare codes in the same system. A name can suggest a review, never an exact match."""
    codes = {(system, code) for system, code, _ in peer.values() if system and code}
    systems = defaultdict(set)
    for system, code, name in peer.values():
        if name:
            systems[name].add(system if code else None)
    overlap, uncertain = [], []
    for position, (system, code, name) in products.items():
        if code and (system, code) in codes:
            overlap.append(position)
        elif name in systems and (not system or not code or systems[name] != {system}):
            uncertain.append(position)
    return overlap, uncertain


def _activity(db, patient, ids):
    """A receipt is for the prescription paper. Delivery work belongs to an episode, never an extra fill."""
    activity = defaultdict(lambda: {"receipts": [], "orders": [], "delivery_work": []})
    params = patient, json.dumps(ids)
    for row in db.execute("""
            SELECT prescription_id,receipt_id,version,channel,reception_source,cancelled_at
            FROM pharmacy_rx_receipts WHERE patient_id=? AND prescription_id IN (SELECT value FROM json_each(?))
            ORDER BY receipt_id""", params):
        activity[row["prescription_id"]]["receipts"].append(dict(row))
    for row in db.execute("""
            SELECT prescription_id,order_id,version,content_version,kind,status,episode_id,due_on
            FROM pharmacy_dispensing_orders WHERE patient_id=? AND prescription_id IN (SELECT value FROM json_each(?))
            ORDER BY order_id""", params):
        activity[row["prescription_id"]]["orders"].append(dict(row))
    for row in db.execute("""
            SELECT DISTINCT o.prescription_id,w.episode_id,w.work_item_id,w.version,w.status
            FROM pharmacy_dispensing_orders o JOIN pharmacy_work_items w USING(patient_id,episode_id)
            WHERE o.patient_id=? AND o.prescription_id IN (SELECT value FROM json_each(?)) AND w.kind='delivery'
            ORDER BY o.prescription_id,w.work_item_id""", params):
        activity[row["prescription_id"]]["delivery_work"].append(dict(row))
    return activity


def attach_previous(db, patient, choices, group_key):
    """Keep one latest choice per source, with same-day alternatives and their precise overlap for review."""
    if not choices:
        return
    papers = _papers(db, patient, choices)
    origins = paper.load_paper_origins(db, list(papers))
    events = _activity(db, patient, [item["prescription_id"] for item in choices])
    by_day = defaultdict(list)
    for ident, row in papers.items():
        row["key"] = group_key(row["effective_source_id"], row["institution"], row["department"])
        row["paper"] = paper_terms(origins.get(ident), row["lines"])
        by_day[row["issued_on"]].append(row)
    for choice in choices:
        ident = choice["prescription_id"]
        source = papers[ident]
        others = []
        for peer in by_day[source["issued_on"]]:
            if peer is source:
                continue
            shared, uncertain = _overlap(source["products"], peer["products"])
            same = peer["key"] == source["key"]
            if not same and not shared and not uncertain:
                continue
            relation = "possible_duplicate" if shared else "unknown" if uncertain else "different_products"
            if (source["read_source_id"] and peer["read_source_id"]
                    and source["read_source_kind"] == peer["read_source_kind"] == "rx"):
                relation = "same_document" if source["read_source_id"] == peer["read_source_id"] else "different_papers"
            others.append({"prescription_id": peer["prescription_id"], "version": peer["version"],
                           "same_source": same, "overlap": shared, "uncertain": uncertain, "relation": relation,
                           "decision": peer["decision"], "paper": peer["paper"]})
        terms = source["paper"]
        review = bool(terms and terms["kind"] != "ordinary" or any(o["same_source"] for o in others))
        if terms or others or ident in events or source["replaces"] or source["decision"] or source["read_source_id"]:
            choice["fill_basis"] = {"paper": terms, "same_day": others, "review": review,
                                    "read_source_id": source["read_source_id"], "read_version": source["read_version"],
                                    "decision": source["decision"], "replaces": source["replaces"],
                                    "doses": list(_doses(origins.get(ident), source["lines"])), **events[ident]}
            choice["fill_basis"]["revision"] = payload_hash(choice["fill_basis"])
