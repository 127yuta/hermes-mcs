"""残薬調整の入力、照会後の処方、交付案、自局の調剤記録、明示した交付実績を分けて読む。"""
from contextlib import nullcontext
from decimal import Decimal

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
            or source["amount_basis"] != "daily" or source["form"] != "1" or source["usage"] != line.get("usage")):
        return False
    products, _, _ = matching._facts([source], include_schedule=False)
    if products[0] != (line.get("code_system"), line.get("drug_code")):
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
        header = {k: doc[k] for k in ("read_source_id", "read_at", "dispensed_on", "version", "state",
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
                item["same_daily_dose"] = same_daily_record(rx["lines"][target["ordinal"] - 1], item, rx["version"])
            # 対応行の欠落は資料の状態に限る。非交付・中止の明示記録にはしない。
            records.append(item)
    return records, stale_unmatched


def _reported_quantity(delivery, eff, unit, reasons):
    """交付日数と回数は有効な指示の1日量・1回量でだけ数量へ直す。"""
    if "amount" in delivery and dosage._unit(delivery["unit"]) != unit:
        reasons.add("delivery_unit_mismatch")
        return None
    quantities = set()
    if "amount" in delivery:
        quantities.add(Decimal(dosage._number(delivery["amount"]) or "0"))
    for field in ("days", "times"):
        if field not in delivery:
            continue
        if delivery[field] == 0:
            quantities.add(Decimal(0))
        elif positive(eff[field]) and eff["total_quantity"]:
            quantities.add(Decimal(eff["total_quantity"]) * delivery[field] / eff[field])
        else:
            reasons.add("delivery_incomparable")
    if len(quantities) > 1:
        reasons.add("delivery_inconsistent")
    elif quantities:
        return quantities.pop()
    return None


def _book_quantity(books, unit, reasons):
    """同日・同一内容の再読は足さない。別日の資料や分割の対象範囲が不明なら合算しない。"""
    quantities, dates, documents, written = set(), set(), set(), set()
    for book in books:
        if book["recheck_required"]:
            reasons.add("delivery_stale")
            continue
        if not (source := book["source"]):
            reason = book.get("unmatched_reason")
            reasons.add({"missing": "delivery_missing", "partial": "delivery_incomplete"}.get(reason, "delivery_incomparable"))
            continue
        dates.add(book.get("dispensed_on"))
        if book.get("read_source_id") in documents or len(dates) > 1:
            reasons.add("delivery_incomplete")
        documents.add(book.get("read_source_id"))
        amount = dosage._number(source.get("amount"))
        if positive(book.get("days")):
            written.add((book["days"], amount, dosage._unit(source.get("unit"))))
        if source.get("unit") and dosage._unit(source["unit"]) != unit:
            reasons.add("delivery_unit_mismatch")
        elif amount and book.get("same_daily_dose") and positive(book.get("days")):
            quantities.add(Decimal(amount) * book["days"])
        else:
            reasons.add("delivery_incomparable")
    if "delivery_incomplete" in reasons:
        return None
    if len(written) > 1 or len(quantities) > 1:
        reasons.add("delivery_inconsistent")
    elif quantities:
        return quantities.pop()
    return None


def delivery_balance(eff, use, delivery, books, *, required, unit, full, explicit_zero, comparable):
    """手持ちの充当、明示した交付、資料の記録を照合する。未保存の値を資料に加えない。"""
    reasons = set()
    reported = _reported_quantity(delivery, eff, unit, reasons)
    recorded = _book_quantity(books, unit, reasons)
    has_record = any(b["source"] and not b["recheck_required"] for b in books)
    supplied = bool(delivery and not explicit_zero or has_record)
    if explicit_zero and has_record:
        reasons.add("zero_and_delivery")
    elif full and supplied:
        reasons.add("full_stock_and_delivery")
    elif (reported is not None and recorded is not None and reported != recorded
          or positive(delivery.get("days")) and any(b.get("days") and b["days"] != delivery["days"]
              for b in books if not b["recheck_required"]) and "delivery_incomplete" not in reasons):
        reasons.add("delivery_inconsistent")
    # 明示した0も充当量との合計に含める。使用量の記録と交付量の両方がそろわないときは補わない。
    elif ((supplied or explicit_zero and use) and comparable and required is not None
          and "delivery_incomplete" not in reasons):
        quantity = reported if reported is not None else recorded
        if quantity is not None:
            balance = quantity + (Decimal(str(use["used_quantity"])) if use else 0) - required
            if balance:
                reasons.add("delivery_excess" if balance > 0 else "delivery_shortage")
    conflict = bool(reasons.intersection({"zero_and_delivery", "full_stock_and_delivery", "delivery_inconsistent",
                                          "delivery_excess", "delivery_shortage"}))
    if has_record:
        state = "recorded"
    elif "delivery_missing" in reasons:
        state = "missing"
    elif books:
        state = "unverified"
    else:
        state = "unlinked"
    return {"delivery_state": state, "delivery_conflict": conflict, "delivery_reasons": sorted(reasons),
            "delivery_preview": bool(delivery or use and use["state"] == "draft"),
            "recorded_quantity": str(recorded) if recorded is not None else None,
            "reported_quantity": str(reported) if reported is not None else None,
            "delivery_unit": unit, "full_stock": full}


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
