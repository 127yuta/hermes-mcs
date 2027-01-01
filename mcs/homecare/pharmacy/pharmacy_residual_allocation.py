"""残薬の計数・使用・取消を元の明細版に結び、未保存の内訳は別に検査する。"""
from collections import defaultdict
from decimal import Decimal
from fractions import Fraction
import sys

from homecare_records import InvalidFields, require_same_version
from homecare_store import Conflict
from mcs_util import payload_hash, positive
import pharmacy_dispensing as dispensing
import pharmacy_residual_adjustments as adjustments
import pharmacy_residual_regimen as regimen
import pharmacy_residual_reservations as reservations
import pharmacy_residuals as residuals


def _uncertain(amount):
    """SQLite REAL does not guarantee a round trip beyond its decimal precision."""
    return not residuals.quantity(amount) or len(Decimal(str(amount)).as_tuple().digits) > sys.float_info.dig


def _checked_balance(row):
    """Use the same exact balance check for an evidence page and a standalone reconciliation."""
    active = [u for u in row["uses"] if u["cancelled_at"] is None]
    amounts = [row["quantity"], row["taken_quantity"] or 0, *(u["used_quantity"] for u in active)]
    balance = row["remaining"]
    if any(_uncertain(v) for v in amounts) or _uncertain(balance):
        return None
    # Even a quantity with few significant digits can disappear when subtracted
    # from a much larger balance. Check the identity without rounding the sum.
    if Fraction(str(row["quantity"])) != sum(Fraction(str(v)) for v in (*amounts[1:], balance)):
        return None
    return balance


def related_items(db, patient, prescription):
    """Never expose an uncertain balance to a standalone preview or to the evidence reader."""
    rows = residuals.related_items(db, patient, prescription)
    for row in rows:
        row["remaining"] = _checked_balance(row)
    return rows


def _origins(db, rx):
    # A cancellation has a second balance event with the same use_id. Only the first
    # event identifies the measured edition, including its unit before any later edit.
    rows = db.execute("""
        SELECT u.use_id, u.prescription_digest, a.event_id,
               json_extract(a.before_json,'$.version') AS item_version,
               json_extract(a.before_json,'$.unit') AS unit
        FROM pharmacy_residual_uses u LEFT JOIN audit_events a ON a.event_id=(
            SELECT min(e.event_id) FROM audit_events e
            WHERE e.kind='pharmacy.residual.balance' AND e.entity_id=u.item_key
              AND CASE WHEN json_valid(e.before_json) AND json_valid(e.after_json) THEN
                  json_extract(e.before_json,'$.patient_id')=u.patient_id
                  AND json_extract(e.before_json,'$.item_key')=u.item_key
                  AND json_extract(e.after_json,'$.use_id')=u.use_id END
              AND (u.cancelled_at IS NULL OR e.event_id<(
                  SELECT min(c.event_id) FROM audit_events c
                  WHERE c.entity_id=u.use_id AND c.kind='pharmacy.residual.cancel-use')))
        WHERE u.patient_id=? AND u.prescription_id=?""", (rx["patient_id"], rx["prescription_id"]))
    return {row["use_id"]: row for row in rows}


def _same_unit(row, target):
    """A name-only legacy match does not establish the prescription unit."""
    return bool(target and target["unit"] and target["unit"] == row["unit"])


def _historical_dose(line, dose):
    """外用薬では201の量が総量なので、臨床上の用量としては比べない。"""
    form = (line.get("direction") or {}).get("form")
    total_only = form not in ("1", "2") if form else line.get("line_kind") in ("topical", "other", "injection")
    if dose and dose[0] in ("dosage", "legacy") and total_only:
        return (dose[0], None, *dose[2:])
    return dose


def _verified_rows(edition):
    """監査記録から薬を一意に区別でき、用法と量を比較できる行だけを返す。"""
    if not edition or edition.get("voided_at") is not None or not adjustments._audited_digest(edition):
        return {}
    rows, _, details = adjustments._rx_rows({"instructions": [], **edition}, positions=False)
    result = {}
    for row in rows:
        product = row["code_system"], row["drug_code"]
        detail = details[row["line_key"]]
        line = detail["raw_line"]
        if product in result or not all(product) or line.get("unreadable_targets") or line.get("unreadable_direction"):
            result[product] = None
        else:
            total = adjustments._total_quantity(line)
            row = dict(row, supply_total=Decimal(total) if total else None)
            result[product] = row, _historical_dose(line, detail["dose"]), regimen.signature(detail, row)
    return result


def historical_targets(db, rx, original, origins, candidates):
    """使用時と照会送信時の両方から現行行までを、処方ごとに一度だけたどる。"""
    from pharmacy_change_impact import audited_prescriptions

    if not candidates or original["voided"]:
        return {}
    editions = audited_prescriptions(db, rx, rx["version"])
    if adjustments._audited_digest(editions.get(rx["version"])) != original["content_digest"]:
        return {}
    # 訂正前の内容が欠けた版をまたがない。後の版から照合できる別の薬は保留しない。
    starts = {min(use["prescription_version"], sent) for use, sent, _ in candidates.values()}
    for earliest in sorted(starts):
        failure, _ = adjustments._edition_history(db, editions.get(earliest), rx, rx["version"])
        if not failure:
            break
    else:
        return {}

    current = _verified_rows(rx)
    resolved = {}
    pending = dict(candidates)
    for version in range(rx["version"] - 1, earliest - 1, -1):
        if not pending:
            break
        edition = editions.get(version)
        previous = _verified_rows(edition)
        for key, (use, sent, total) in list(pending.items()):
            product = use["drug_system"], use["drug_key"]
            earlier, target = previous.get(product), current.get(product)
            if not earlier or not target or earlier[1:] != target[1:]:
                del pending[key]
                continue
            before, line = earlier[0], target[0]
            used_at = use["prescription_version"]
            if (original["lines"][line["ordinal"] - 1]["line_key"] != key
                    or not adjustments._same_drug(before, line) or adjustments._comparison_error(before, line)
                    or (version <= max(used_at, sent) and before["supply_total"] != total)
                    or (version == used_at and not _use_at_origin(use, origins, before, edition))):
                del pending[key]
            elif version == min(used_at, sent):
                resolved[key] = use
                del pending[key]
    return resolved


def _use_at_origin(use, origins, row, edition):
    """使用を記録した版の行順と剤番号を確認する。訂正後の行順では照合しない。"""
    return (row["ordinal"] == use["line_no"] and row["rp_no"] == use["rp_no"]
            and row["unit"] == use["unit"]
            and origins[use["use_id"]]["prescription_digest"] == adjustments._audited_digest(edition))


def _local_uses(db, rx, original, items):
    """Keep an unresolved or cancelled use in history without assigning it to a corrected line."""
    origins = _origins(db, rx)
    targets = {line["ordinal"]: line for line in original["lines"]}
    retained = {rx["version"]: True}
    products = defaultdict(list)
    for line in original["lines"]:
        products[line["code_system"], line["drug_code"]].append(line)
    result = []
    for row in items:
        for use in row["uses"]:
            if use["prescription_id"] != rx["prescription_id"]:
                continue
            origin = origins[use["use_id"]]
            target = targets.get(use["line_no"])
            # Confirming a course can advance the edition without replacing a single line.
            # Reuse the same ordinal check as the inquiry reader when the digest is unchanged.
            version = use["prescription_version"]
            if version not in retained and version < rx["version"] and not use["content_changed"]:
                retained[version] = not adjustments._has_line_update_between(
                    db, rx["patient_id"], rx["prescription_id"], version, rx["version"])
            current = (target and retained.get(version)
                       and origin["prescription_digest"] == original["content_digest"]
                       and use["drug_system"] == target["code_system"]
                       and use["drug_key"] == (target["drug_code"] or target["drug_name"]))
            reasons = []
            if not current:
                reasons.append("target_changed")
            if use["cancelled_at"] is None and not row["drug_code"]:
                reasons.append("name_only")
            if not origin["item_version"]:
                reasons.append("item_version_unknown")
            elif use["cancelled_at"] is None:
                matches = products[use["drug_system"], use["drug_key"]]
                unit_target = target if current else (matches[0] if len(matches) == 1 else None)
                if origin["unit"] != row["unit"] or (unit_target is not None and not _same_unit(row, unit_target)):
                    reasons.append("check_unit")
                if row["remaining"] is None:
                    reasons.append("check_balance")
            state = "cancelled" if use["cancelled_at"] is not None else "recheck" if reasons else "active"
            fields = {key: use[key] for key in (
                "use_id", "version", "prescription_id", "prescription_version", "current_version", "line_no",
                "rp_no", "drug_system", "drug_key", "used_quantity", "suggested_days", "created_by", "created_at",
                "cancelled_by", "cancelled_at", "reason")}
            result.append(dict(fields, item_key=row["item_key"], item_version=origin["item_version"],
                               current_item_version=row["version"], unit=origin["unit"], balance_event_id=origin["event_id"],
                               line_key=target["line_key"] if current else None, state=state, reasons=reasons))
    return result, origins


def _linked_uses(db, rx, courses, items):
    """元と反映先のどちらからも、使用を記録した処方と版を保ったまま一度だけ読む。"""
    by_prescription = defaultdict(list)
    for number, course in enumerate(courses, 1):
        for other, ordinal, inquiry in course.effective.get("residual_links", ()):
            by_prescription[other].append((number, ordinal, inquiry))
    if not by_prescription:
        return
    present = {u["prescription_id"] for item in items for u in item["uses"]}
    for pid, links in by_prescription.items():
        if pid not in present:
            continue
        partner = adjustments._current(db, pid)
        if partner["patient_id"] != rx["patient_id"] or partner["void_kind"] == "wrong_patient":
            continue
        lines, clean, _ = adjustments._rx_rows(partner, positions=True)
        original = dict(lines=lines, content_digest=dispensing.content_digest(clean))
        uses, _ = _local_uses(db, partner, original, items)
        for use in uses:
            matches = []
            for number, ordinal, inquiry in links:
                line = rx["lines"][number - 1]
                if (use["drug_system"], use["drug_key"]) not in (
                        (line["code_system"] or "", line["drug_code"] or line["drug_name"]), ("", line["drug_name"])):
                    continue
                if ordinal and use["line_key"] and ordinal != use["line_no"]:
                    continue
                matches.append((number, ordinal, inquiry))
            if not matches:
                continue
            numbers = {n for n, _, _ in matches}
            if len(matches) != 1 or not matches[0][1] or not use["line_key"] or not use["drug_system"]:
                use["line_key"] = None
                if use["state"] != "cancelled":
                    use["state"] = "recheck"
                    use["reasons"].append("residual_allocation_unconfirmed")
            else:
                number, _, inquiry = matches[0]
                use.update(line_key=courses[number - 1].effective["line_key"], inquiry_id=inquiry)
            yield use, numbers


def _limit(course, item):
    """選択した手持ち分を優先し、日数に換算できない記録は確認できる総量だけで比べる。"""
    if (reserved := reservations.required(course)) is not None:
        return reserved
    effective = course.effective
    line = course.lines[-1]
    if (not item["drug_code"] or not item["unit"] or line.get("unreadable_direction")
            or item["unit"] != (line.get("quantity_unit") or line.get("total_unit"))
            or effective.get("conflict") or effective.get("regimen_unconfirmed")):
        return None
    total = adjustments._total_quantity(line)
    if not total:
        return None
    amount = Decimal(total)
    # 減数の反映だけでは服用期間の短縮は確定しない。同じ用法の送信時総量までを比較可能とする。
    original = effective.get("original_total_quantity")
    if (original and not effective.get("regimen_changed") and effective.get("supply_inquiry_id")
            and not (course.course_decision and course.course_decision["action"] == "shorten")):
        amount = max(amount, Decimal(original))
    return amount


def validate_use(db, rx, row, number, amount, *, courses):
    """下書き・試算・登録で同じ照会行、必要量、他の処方の未使用分を検査する。"""
    course = courses[number - 1]
    value = Decimal(str(amount))
    limit = _limit(course, row)
    linked = []
    unconfirmed_origin = False
    if course.effective.get("residual_links"):
        items = related_items(db, rx["patient_id"], rx["prescription_id"])
        same = {row["item_key"], *row.get("related_item_keys", ())}
        for use, targets in _linked_uses(db, rx, courses, items):
            if number not in targets or use["state"] == "cancelled":
                continue
            linked.append((use["use_id"], use["version"], use["current_version"], use["state"], use["used_quantity"]))
            if use["item_key"] in same:
                raise Conflict("residual_duplicate")
            if limit is not None and use["state"] == "active":
                limit -= Decimal(str(use["used_quantity"]))
            if (use["state"] == "recheck" and use["line_key"] == course.effective["line_key"]
                    and "item_version_unknown" in use["reasons"]):
                # 同じ照会行に元の残数監査が不明な使用がある。別の現物でも既使用量を確かめられない。
                unconfirmed_origin = True
    if unconfirmed_origin:
        raise InvalidFields(["used_quantity", f"lines.{number}.residual_allocation_unconfirmed"])
    if limit is not None and value > limit:
        raise InvalidFields(["used_quantity", f"lines.{number}.residual_overallocated"])
    # 実測残量と差引後の小数精度は、呼出元の _plan が全入力経路で確認する。
    available, reserved, revision = reservations.availability(db, rx, row)
    if available is None or value > available:
        reason = "residual_reserved" if reserved else "residual_allocation_unconfirmed"
        raise InvalidFields(["used_quantity", f"lines.{number}.{reason}"])
    basis = [rx["prescription_id"], rx["version"], number, row["item_key"], course.course_decision,
             course.effective.get("residual_links"), sorted(linked), str(limit), revision, str(available)]
    return dict(allocation_revision=payload_hash(basis), available_for_prescription=float(available),
                quantity_limit=None if limit is None else float(limit))


def _review_use(use, reason):
    use["state"] = "recheck"
    if reason not in use["reasons"]:
        use["reasons"].append(reason)


def registered(db, rx, original, items, *, courses):
    """履歴を消さず、両側の同じ現物の使用や既存の超過を自動引継ぎから外す。"""
    registered, origins = _local_uses(db, rx, original, items)
    by_key = {item["item_key"]: item for item in items}
    by_line = defaultdict(list)
    for use in registered:
        if use["state"] != "cancelled" and use["line_key"]:
            by_line[use["line_key"]].append(use)
    for use, numbers in _linked_uses(db, rx, courses, items):
        registered.append(use)
        if use["state"] == "cancelled":
            continue
        for number in numbers:
            by_line[original["lines"][number - 1]["line_key"]].append(use)
    for number, (course, line) in enumerate(zip(courses, original["lines"], strict=True), 1):
        uses = by_line[line["line_key"]]
        reasons = set()
        for use in uses:
            item = by_key[use["item_key"]]
            limit = _limit(course, item)
            same = {item["item_key"], *item.get("related_item_keys", ())}
            if any(u is not use and u["item_key"] in same for u in uses):
                _review_use(use, "residual_duplicate")
                reasons.add("residual_duplicate")
            if limit is not None and Decimal(str(use["used_quantity"])) > limit:
                _review_use(use, "residual_overallocated")
                reasons.add("residual_overallocated")
            if "residual_allocation_unconfirmed" in use["reasons"]:
                reasons.add("residual_allocation_unconfirmed")
        if len(uses) > 1 and "residual_duplicate" not in reasons:
            # 別の現物は同じ使用にまとめず、一行の代表としてどちらかを勝手に選ばない。
            for use in uses:
                _review_use(use, "residual_allocation_unconfirmed")
            reasons.add("residual_allocation_unconfirmed")
        if course.course_decision:
            item = by_key.get(course.course_decision["item_key"])
            assessment = reservations.assessment(db, rx, number, course, item)
            if assessment:
                course.effective["residual_allocation"] = assessment
                if assessment["reason"]:
                    reasons.add(assessment["reason"])
        course.reasons.extend(sorted(reasons))
    return registered, origins


def drafts(db, rx, original, items, requests, *, courses):
    """Validate against registered uses via #436 and check duplicates within this unsaved batch."""
    by_item = {row["item_key"]: row for row in items}
    seen, products = set(), []
    result = []
    for req in requests:
        if (not isinstance(req, dict) or req.keys() - {"item_key", "item_version", "line_no", "days", "used_quantity"}
                or not positive(req.get("item_key")) or req["item_key"] not in by_item
                or ("days" in req) == ("used_quantity" in req)):
            raise InvalidFields(["draft_uses"])
        row = by_item[req["item_key"]]
        require_same_version(row, req.get("item_version"))
        plan = residuals._plan(db, row, rx, req, row["uses"], courses=courses)
        target = original["lines"][plan["line_no"] - 1]
        if row["item_key"] in seen or any(_same_product(target, other) for other in products):
            raise Conflict("residual_duplicate")
        seen.add(row["item_key"])
        products.append(target)
        reasons = [] if row["drug_code"] else ["name_only"]
        if not _same_unit(row, target):
            reasons.append("check_unit")
        result.append({"item_key": row["item_key"], "item_version": row["version"], "line_key": target["line_key"],
                       "line_no": plan["line_no"], "prescription_version": rx["version"], "unit": row["unit"],
                       "state": "recheck" if reasons else "draft", "reasons": reasons,
                       "used_quantity": plan["used_quantity"], "days": req.get("days")})
    return result


def _same_product(left, right):
    if not left["drug_code"] or not right["drug_code"]:
        return left["drug_name"] == right["drug_name"]
    return (left["code_system"], left["drug_code"]) == (right["code_system"], right["drug_code"])
