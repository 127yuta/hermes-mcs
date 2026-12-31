"""残薬調整の入力、照会後の処方、交付案、自局の調剤記録、明示した交付実績を分けて読む。"""
from contextlib import nullcontext

from homecare_records import InvalidFields, require_actor, require_same_version
from homecare_store import read_snapshot
from mcs_util import payload_hash, positive
import pharmacy_dispensing_comparison as comparison
import pharmacy_dispensing_sources as sources
import pharmacy_dosage as dosage
import pharmacy_prescriptions as prescriptions
import pharmacy_read_matches as matching
import pharmacy_residual_adjustments as adjustments


def _values(name, rows, targets):
    """Bind only supplied values to the selected edition, never to a displayed ordinal or drug name."""
    if not isinstance(rows, (list, tuple)):
        raise InvalidFields([name])
    by_key = {row["line_key"]: row for row in targets.values()}
    result = {}
    for row in rows:
        if not isinstance(row, dict) or row.keys() - {"line_key", "position", "days", "times", "amount", "unit"}:
            raise InvalidFields([name])
        key, pos = row.get("line_key"), row.get("position")
        if "position" in row and not positive(pos) or "line_key" in row and not isinstance(key, str):
            raise InvalidFields([name])
        target = by_key.get(key) if key is not None else targets.get(pos)
        if not target or pos is not None and target["position"] != pos or target["position"] in result:
            raise InvalidFields([name])
        if (row.keys().isdisjoint(("days", "times", "amount"))
                or any(k in row and (not positive(row[k]) or row[k] > 999) for k in ("days", "times"))
                or ("amount" in row or "unit" in row)
                and not (dosage._number(row.get("amount")) and dosage._unit(row.get("unit")))):
            raise InvalidFields([name])
        result[target["position"]] = {**row, "line_key": target["line_key"], "position": target["position"]}
    return [result[pos] for pos in sorted(result)]


def _plan(line):
    """An entered edit and a recorded delivery cannot change the effective RP or its duration."""
    return {"line_key": line["line_key"], "position": line["position"], "rp_no": line["rp_no"],
            "days": None if line["conflict"] else line["days"], "recheck_required": line["conflict"],
            "split_original_rp": line["split_from_original_rp"] is not None}


def _original_days(targets, effective, inquiries, sent_days, version):
    """反映範囲が不明なら、別の照会で送信時の日数を確かめた行だけを比べる。"""
    unresolved = any((i["status"] == "sent" and i["sent_prescription_version"] != version)
                     or (i["status"] in ("partial", "reflected") and i["resolution"] not in ("applied", "conflict"))
                     for i in inquiries)
    result = {}
    for line in effective["lines"]:
        key = line["line_key"]
        days = sent_days.get(key, None if unresolved else line.get("original_days"))
        unique = key not in result and targets.get(line["position"], {}).get("line_key") == key
        result[key] = days if unique and not line["conflict"] and positive(days) else None
    return result


def same_daily_record(line, record, version):
    """リンクした調剤資料の1日量を照合する。錠数などは同じ単位の個数だけを比較する。"""
    source = record["source"]
    if (not source or source["unknown_reasons"] or record["state"] != "linked" or record["recheck_required"]
            or record["prescription_version"] != version or record["linked_version"] != record["version"]
            or source["amount_basis"] != "daily" or source["form"] != "1" or source["usage"] != line["usage"]):
        return False
    products, _, _ = matching._facts([source], include_schedule=False)
    if products[0] != (line["code_system"], line["drug_code"]):
        return False
    fields = record["fields"]
    if any(fields[key]["status"] != "same" for key in ("unit", "amount_basis")):
        return False
    amount = fields["amount"]
    if amount["status"] == "same":
        return True
    # No potency flag is recorded in the notebook. Never infer equivalent weights or volumes.
    return (amount["reason"] == "unknown_potency" and source["unit"] in dosage.COUNTED_UNITS
            and fields["potency"]["prescription"] is False and source["potency"] is None
            and dosage._number(amount["prescription"]) == dosage._number(amount["source"]) != "")


def _records(db, patient, pid, targets):
    documents = sources._reviewed_for_prescription(db, patient, pid)
    records, stale_unmatched = [], []
    if not documents:
        return records, stale_unmatched
    rx = prescriptions.prescription(db, pid, for_review=True)
    if rx.get("unreadable_targets"):
        raise InvalidFields(rx["unreadable_targets"])
    for doc in documents:
        originals = {row["position"]: comparison._original(row) for row in doc["lines"]}
        _, prescribed, dispensed = comparison.comparison_lines(rx, targets, list(originals.values()))
        header = {k: doc[k] for k in ("read_source_id", "dispensed_on", "version", "state",
                                      "linked_version", "prescription_version")}
        stale = doc["state"] == "stale"
        for pair in doc["pairs"]:
            pos, src = pair["prescription_position"], pair["source_position"]
            target, original = targets.get(pos), originals.get(src)
            reason = pair["unmatched_reason"]
            item = {**header, "source_position": src, "unmatched_reason": reason,
                    "source": original, "days": dispensed[src]["days"] if original else None,
                    "recheck_required": stale, "not_dispensed": False, "discontinued": False,
                    "receipt_confirmed": False, "intake_confirmed": False, "fields": {}}
            if pos is not None and (not target or pair["prescription_line_digest"] != target["line_digest"]):
                stale_unmatched.append({**item, "reviewed_position": pos, "recheck_required": True})
                continue
            item.update(position=pos, line_key=target["line_key"] if target else None)
            if target and original:
                item["fields"] = comparison.recorded_dose_fields(prescribed[pos], dispensed[src], original)
            elif target and reason == "missing" and not stale:
                item["not_dispensed"] = True
            records.append(item)
    return records, stale_unmatched


def read_basis(db, patient_id, prescription_id, *, actor, allowed, expected_version=None,
               entered_values=(), explicit_deliveries=(), paper_source=None, techo_parsed=None, techo_drafts=None):
    """Read one scoped snapshot. Any submitted row must refer to the displayed prescription version."""
    return read_with_courses(db, patient_id, prescription_id, actor=actor, allowed=allowed, expected_version=expected_version,
                             entered_values=entered_values, explicit_deliveries=explicit_deliveries, paper_source=paper_source,
                             techo_parsed=techo_parsed, techo_drafts=techo_drafts)[0]


def read_with_courses(db, patient_id, prescription_id, *, actor, allowed, expected_version=None,
                      entered_values=(), explicit_deliveries=(), paper_source=None, techo_parsed=None, techo_drafts=None):
    """Pass the evaluated courses separately to the residual use checker in the same snapshot."""
    with nullcontext() if db.in_transaction else read_snapshot(db):
        require_actor(db, actor)
        basis, courses, sent_days = adjustments.read_with_courses(
            db, patient_id, prescription_id, allowed=allowed,
            paper_source=paper_source, techo_parsed=techo_parsed, techo_drafts=techo_drafts)
        original = basis["original_prescription"]
        if original["voided"]:
            raise ValueError("not_found")
        if expected_version is not None or entered_values or explicit_deliveries:
            require_same_version(original, expected_version)
        targets = {row["position"]: row for row in original["lines"]}
        entered = _values("entered_values", entered_values, targets)
        deliveries = _values("explicit_deliveries", explicit_deliveries, targets)
        effective = basis.pop("effective_prescription")
        plan = [_plan(line) for line in effective["lines"]]
        original_days = _original_days(targets, effective, basis["inquiries"]["items"], sent_days, original["version"])
        for delivery in deliveries:
            delivery["split_original_rp"] = False
            delivery["days_comparison"] = comparison._field(original_days.get(delivery["line_key"]), delivery.get("days"))
        records, unmatched = _records(db, basis["patient_id"], basis["prescription_id"], targets)
        basis["inquiry_revision"] = basis.pop("revision")
        basis.update(entered_values=entered, effective_after_inquiry=effective,
                     dispensing_plan=plan, dispensing_records=records, stale_unmatched=unmatched,
                     explicit_deliveries=deliveries, receipt_confirmed=False, intake_confirmed=False,
                     split_original_rp=any(row["split_original_rp"] for row in plan))
        basis["revision"] = payload_hash(basis)
        return basis, courses
