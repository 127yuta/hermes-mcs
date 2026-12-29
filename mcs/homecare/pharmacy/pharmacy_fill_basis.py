"""同じ交付日の別紙と、分割調剤・リフィル・配達の根拠を分けて参照する。"""
from collections import defaultdict
import json

from homecare_records import InvalidFields
from mcs_util import payload_hash, positive
import pharmacy_paper_lifecycle as paper
from pharmacy_rp import prn_times, read_stored_timings
from pharmacy_rx_products import product_key


def needs_review(origin, *, corrected):
    """紙の今回分を照合する。見出しに分割指示がない旧版でも、原行の分割量を見落とさない。"""
    return (corrected or origin.get("split") is not None or bool(origin.get("note_divided") or origin.get("refill_count"))
            or any(line.get("split_current") or line.get("split_total") for line in origin.get("lines", ())))


def paper_terms(origin, lines=None, *, original=None):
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
            days, times = line.get("days"), line.get("times")
            unit = "日分" if positive(days) and times is None else "回分" if positive(times) and days is None else None
            if not split or not positive(current) or not positive(total) or current > total:
                current = total = None
            key = (line["rp_no"], current, total, unit)
            grouped.setdefault(key, []).append(pos)
        for (rp, current, total, unit), positions in grouped.items():
            portions.append({"rp_no": rp, "positions": positions, "current": current, "total": total, "unit": unit})
    result = {"kind": kind, "version": origin.get("version"), "basis": origin.get("basis"),
              "split": split, "portions": portions, "refill_count": limit, "current_fill": None,
              "procedure": origin.get("residual_instruction")}
    if original and original["basis"] == "rx_original":
        first = paper_terms(original)
        if any(first[key] != result[key] for key in ("kind", "split", "portions", "refill_count")):
            result["original"] = first
    if lines is not None and (divided or result.get("original", {}).get("kind") == "split"):
        result["registered"] = [{"position": row["position"], "days": row["days"], "times": row["times"]}
                                for row in lines]
    return result


def _originals(db, origins):
    """Only an actual source edition can supply pre-correction amounts."""
    corrected = [key for key, row in origins.items() if row["basis"] == "corrected" and row["version"] > 1]
    return paper.load_paper_origins(db, corrected, first=True)


def registered_terms(db, ids):
    """Read the current paper and the amounts actually registered in the same snapshot."""
    origins = paper.load_paper_origins(db, ids)
    originals = _originals(db, origins)
    divided = {key for rows in (origins, originals) for key, origin in rows.items()
               if origin.get("split") or origin.get("note_divided")}
    lines = defaultdict(list)
    if divided:
        for row in db.execute("""
                SELECT prescription_id,position,line_kind,days,times FROM pharmacy_prescription_lines
                WHERE prescription_id IN (SELECT value FROM json_each(?)) ORDER BY prescription_id,position""",
                              (json.dumps(sorted(divided)),)):
            lines[row["prescription_id"]].append(prn_times(dict(row)))
    return {key: paper_terms(origin, lines[key], original=originals.get(key)) for key, origin in origins.items()}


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


# Keep patient and date (or prescription) paired when several patients share the same issue day.
_PAIRS = "SELECT json_extract(value,'$[0]'),json_extract(value,'$[1]') FROM json_each(?)"


def _papers(db, days):
    """Return only live editions on the requested days. A re-read or a correction is not another course."""
    import pharmacy_prescriptions as prescriptions

    rows = db.execute(f"""
        SELECT p.patient_id, p.prescription_id, p.version, p.issued_on, p.institution, p.department,
               coalesce(s.merged_into,p.source_id) AS effective_source_id, p.read_source_kind,
               r.read_source_id, r.version AS read_version, l.position, l.code_system, l.drug_code, l.drug_name,
               l.rp_no, l.usage, l.line_kind, l.days, l.times, l.daily_quantity, l.quantity_unit,
               l.direction, l.dosage, l.per_day, l.timings, l.one_pack, l.mixing, l.route
        FROM pharmacy_prescriptions p LEFT JOIN pharmacy_rx_sources s USING(source_id)
        LEFT JOIN pharmacy_read_prescriptions b USING(prescription_id)
        LEFT JOIN pharmacy_read_sources r ON r.read_source_id=b.read_source_id AND r.patient_id=p.patient_id
          AND p.entry_method='read' AND r.released_at IS NULL AND r.read_key=p.read_key
          AND r.read_source_kind=p.read_source_kind AND r.read_source_version=p.read_source_version
        LEFT JOIN pharmacy_prescription_lines l ON p.prescription_id=l.prescription_id
        WHERE p.voided_at IS NULL AND (p.patient_id,p.issued_on) IN ({_PAIRS})
        ORDER BY p.prescription_id,l.position""", (json.dumps(days),))
    papers = {}
    for row in rows:
        key = row["prescription_id"]
        if key not in papers:
            papers[key] = {**dict(row), "products": {}, "lines": [], "decision": None, "replaces": []}
        if row["position"] is not None:
            papers[key]["products"][row["position"]] = (row["code_system"], row["drug_code"], row["drug_name"])
            if papers[key]["lines"] is not None:
                try:
                    line = prescriptions._line(row)
                except (ValueError, RecursionError):
                    # 読めない明細があれば処方の一部だけを写さない。同日交付の製品照合は残す。
                    papers[key]["lines"] = None
                else:
                    papers[key]["lines"].append(line)
    ids = json.dumps(list(papers))
    # 調剤の時点も処方単位で確認する。同日交付の製品照合には読める薬品情報を残す。
    for row in db.execute("""
            SELECT prescription_id,timings FROM pharmacy_prescription_prep_groups
            WHERE prescription_id IN (SELECT value FROM json_each(?))""", (ids,)):
        if read_stored_timings(row["timings"]) is None:
            papers[row["prescription_id"]]["lines"] = None
    # A separate-registration decision names the new record, not a particular pair among the old records.
    for row in db.execute("""
            SELECT entity_id, json_extract(after_json,'$.reason') AS reason FROM audit_events
            WHERE kind='pharmacy.prescription.separate' AND entity_id IN (SELECT value FROM json_each(?))
              AND json_valid(after_json) ORDER BY event_id""", (ids,)):
        if row["reason"] in ("distinct", "other_department", "additional"):
            papers[row["entity_id"]]["decision"] = row["reason"]
    for row in db.execute(f"""
            SELECT prescription_id,version,superseded_by FROM pharmacy_prescriptions
            WHERE voided_at IS NOT NULL AND (patient_id,superseded_by) IN ({_PAIRS})
            ORDER BY prescription_id""", (json.dumps([(row["patient_id"], key) for key, row in papers.items()]),)):
        papers[row["superseded_by"]]["replaces"].append({"prescription_id": row["prescription_id"],
                                                       "version": row["version"]})
    return papers


def _overlap(products, peer):
    """Only compare codes in the same system. A name can suggest a review, never an exact match."""
    from pharmacy_read_draft import drug_name_conflict

    codes = set()
    names = defaultdict(set)
    for system, code, name in peer.values():
        key = product_key(system, code)
        if key:
            codes.add(key)
        if isinstance(name, str) and name.strip():
            names[system if key else None].add(name)
    overlap, uncertain = [], []
    for position, (system, code, name) in products.items():
        key = product_key(system, code)
        if key in codes:
            overlap.append(position)
        elif isinstance(name, str) and name.strip() and any(
                drug_name_conflict(name, other) is None
                for kind, candidates in names.items() if not key or kind != system
                for other in candidates):
            uncertain.append(position)
    return overlap, uncertain


def same_day_candidates(lines, peers):
    """別紙の服用期間を照合するため、同名の確認候補も別紙の行ごとに残す。"""
    def fields(line):
        return line.get("code_system"), line.get("drug_code"), line.get("drug_name")

    products = {pos: fields(line) for pos, line in lines.items()}
    for n, peer in enumerate(peers, 1):
        shared, uncertain = _overlap(products, {n: fields(peer)})
        if shared or uncertain:
            yield n, shared + uncertain


def _comparable(products, peer):
    """Only comparable, valid codes can establish that the two prescriptions have no product in common."""
    systems = {system if product_key(system, code) else None
               for rows in (products, peer) for system, code, _ in rows.values()}
    return bool(products and peer) and len(systems) == 1 and None not in systems


def _activity(db, ids):
    """A receipt is for the prescription paper. Delivery work belongs to an episode, never an extra fill."""
    activity = defaultdict(lambda: {"receipts": [], "orders": [], "delivery_work": []})
    params = (json.dumps(ids),)
    for row in db.execute(f"""
            SELECT prescription_id,receipt_id,version,channel,reception_source,cancelled_at
            FROM pharmacy_rx_receipts WHERE (patient_id,prescription_id) IN ({_PAIRS})
            ORDER BY receipt_id""", params):
        activity[row["prescription_id"]]["receipts"].append(dict(row))
    for row in db.execute(f"""
            SELECT prescription_id,order_id,version,content_version,kind,status,episode_id,due_on
            FROM pharmacy_dispensing_orders WHERE (patient_id,prescription_id) IN ({_PAIRS})
            ORDER BY order_id""", params):
        activity[row["prescription_id"]]["orders"].append(dict(row))
    for row in db.execute(f"""
            SELECT DISTINCT o.prescription_id,w.episode_id,w.work_item_id,w.version,w.status
            FROM pharmacy_dispensing_orders o JOIN pharmacy_work_items w USING(patient_id,episode_id)
            WHERE (o.patient_id,o.prescription_id) IN ({_PAIRS}) AND w.kind='delivery'
            ORDER BY o.prescription_id,w.work_item_id""", params):
        activity[row["prescription_id"]]["delivery_work"].append(dict(row))
    return activity


def _attach_basis(db, targets, group_key, *, reception):
    """Use one snapshot and one set of queries for either the chart or the scoped reception list."""
    omitted = set()
    if not targets:
        return omitted
    papers = _papers(db, sorted({(patient, row["issued_on"]) for patient, row in targets}))
    origins = paper.load_paper_origins(db, list(papers))
    originals = _originals(db, origins)
    events = _activity(db, [(patient, row["prescription_id"]) for patient, row in targets])
    by_day = defaultdict(list)
    for ident, row in papers.items():
        row["key"] = group_key(row["effective_source_id"], row["institution"], row["department"])
        row["paper"] = paper_terms(origins.get(ident), row["lines"], original=originals.get(ident))
        by_day[row["patient_id"], row["issued_on"]].append(row)
    for patient, choice in targets:
        ident = choice["prescription_id"]
        source = papers.get(ident)
        if (not source or source["patient_id"] != patient or source["version"] != choice["version"]
                or source["issued_on"] != choice["issued_on"]):
            raise InvalidFields(["prescription_id"])
        if source["lines"] is None:
            omitted.add(ident)
            continue
        others = []
        for peer in by_day[patient, source["issued_on"]]:
            if peer is source:
                continue
            shared, uncertain = _overlap(source["products"], peer["products"])
            same = peer["key"] == source["key"]
            if not same and not shared and not uncertain:
                continue
            relation = "possible_duplicate" if shared else "unknown"
            if not shared and _comparable(source["products"], peer["products"]):
                relation = "different_products"
            if (source["read_source_id"] and peer["read_source_id"]
                    and source["read_source_kind"] == peer["read_source_kind"] == "rx"):
                relation = "same_document" if source["read_source_id"] == peer["read_source_id"] else "different_papers"
            others.append({"prescription_id": peer["prescription_id"], "version": peer["version"],
                           "same_source": same, "overlap": shared, "uncertain": uncertain, "relation": relation,
                           "decision": peer["decision"], "paper": peer["paper"]})
        terms = source["paper"]
        # 手入力の初版にも corrected が付く。前回Doでは、分割量などに差がなくても訂正した版を選び直す。
        review = (needs_review(origins.get(ident, {}), corrected=ident in originals)
                  or any(o["same_source"] for o in others))
        if terms or others or ident in events or source["replaces"] or source["decision"] or source["read_source_id"]:
            basis = {"paper": terms, "same_day": others, "review": review,
                     "read_source_id": source["read_source_id"], "read_version": source["read_version"],
                     "decision": source["decision"], "replaces": source["replaces"],
                     "doses": list(_doses(origins.get(ident), source["lines"])), **events[ident]}
            basis["revision"] = payload_hash(basis)
            if reception:
                basis = {"revision": basis["revision"], "same_day_count": len(others),
                         "paper": terms if review else None}
            choice["fill_basis"] = basis
    return omitted


def attach_previous(db, patient, choices, group_key):
    """Keep one latest choice per source, with same-day alternatives and their precise overlap for review."""
    omitted = _attach_basis(db, [(patient, item) for item in choices], group_key, reception=False)
    if omitted:
        choices[:] = [item for item in choices if item["prescription_id"] not in omitted]


def attach_reception(db, rows, group_key):
    """見込み日一覧では患者・版と選択時の表示だけを渡し、受付や配達の詳細を載せない。"""
    from pharmacy_prescriptions import headers_by_patient

    # 見込み日の根拠は最長の服用期間や薬剤師の補正で決まる。前回Doは同じ処方元の
    # 最後の有効な処方。交付日・処方ID順の見出しを一括で読み、写せるかは前回Doで再照合する。
    headers = headers_by_patient(db, {row["patient_id"] for row in rows})
    latest = {(patient, group_key(item["source_key"], item["institution"], item["department"])): item
              for patient, items in headers.items() for item in items}
    targets = []
    for row in rows:
        source = row["source"]
        patient = row["patient_id"]
        targets.append((patient, source))
        key = group_key(source["effective_source_id"], source["institution"], source["department"])
        previous = latest.get((patient, key))
        if not previous:
            raise InvalidFields(["prescription_id"])
        if previous["prescription_id"] != source["prescription_id"]:
            choice = {name: previous[name] for name in ("patient_id", "prescription_id", "version", "issued_on",
                                                        "institution", "department", "prescription_kind")}
            choice["effective_source_id"] = previous["source_key"]
            row["previous"] = choice
            targets.append((patient, choice))
    omitted = _attach_basis(db, targets, group_key, reception=True)
    for row in rows:
        source = row["source"]
        if row.get("previous", source)["prescription_id"] in omitted:
            # 見込み日と根拠は残す。古い処方を代わりに開かないよう、転記用の患者IDを付けない。
            row.pop("previous", None)
            row["previous_omitted"] = "latest"
        else:
            source["patient_id"] = row["patient_id"]
