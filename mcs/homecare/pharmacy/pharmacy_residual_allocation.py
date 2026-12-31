"""残薬の計数・使用・取消を元の明細版に結び、未保存の内訳は別に検査する。"""
from collections import defaultdict
from decimal import Decimal
from fractions import Fraction
import json
import sqlite3
import sys

from homecare_records import InvalidFields, require_same_version
from homecare_store import Conflict
from mcs_util import positive
import pharmacy_residual_adjustments as adjustments
import pharmacy_residual_regimen as regimen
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


def _origins(db, rx, items):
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
        WHERE u.patient_id=? AND u.item_key IN (SELECT value FROM json_each(?))""",
        (rx["patient_id"], json.dumps([row["item_key"] for row in items])))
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


def inquiry_links(original, courses):
    """適用済み照会が結ぶ元行と反映先行を、現在の読取り行キーへ対応づける。"""
    links = {}
    for line, course in zip(original["lines"], courses or (), strict=True):
        eff = course.effective
        inquiry = eff.get("applied_inquiry_id")
        endpoints = {
            (eff.get("source_prescription_id"), eff.get("source_ordinal")),
            (eff.get("effective_prescription_id"), eff.get("effective_ordinal")),
        }
        endpoints = {row for row in endpoints if positive(row[0]) and positive(row[1])}
        if not positive(inquiry) or len(endpoints) < 2:
            continue
        links[line["line_key"]] = {"inquiry_id": inquiry, "endpoints": endpoints, "line": line}
    return links


def _archived_inquiry_evaluation(db, patient, row):
    """反映版の監査記録が一意な照会だけを、後の訂正前の行対応として再生する。"""
    if not positive(row.get("reflected_version")) or not positive(row.get("reflected_prescription_id")):
        return None
    from pharmacy_change_impact import audited_prescriptions

    pid = row["reflected_prescription_id"]
    ref = {"patient_id": patient, "prescription_id": pid}
    try:
        record = audited_prescriptions(db, ref, row["reflected_version"], version=row["reflected_version"]).get(row["reflected_version"])
        if not adjustments._audited_digest(record):
            return None
        edition = {"instructions": [], "void_kind": None, "voided_at": None, **record}
        checked = adjustments._evaluate(db, patient, edition, row, {pid: edition}, archived=True)
    except (sqlite3.Error, AttributeError, IndexError, KeyError, TypeError, ValueError, RuntimeError):
        return None
    return checked if checked.get("resolution") == "candidate" else None


def _unchanged_current_line(rx, original, row, rows, meta):
    """訂正前の行と内容が一致する現行行だけを返す。行が変わっていれば推測でたどらない。"""
    if rx.get("unreadable_targets"):
        return None
    try:
        current, _, current_meta = adjustments._rx_rows(rx, positions=False)
        paired, err = adjustments._pair_after(row, rows, current, meta, current_meta)
    except (sqlite3.Error, AttributeError, IndexError, KeyError, TypeError, ValueError, RuntimeError):
        return None
    if err or paired is None:
        return None
    try:
        before_raw = meta[row["line_key"]]["raw_line"]
        current_raw = current_meta[paired["line_key"]]["raw_line"]
    except (KeyError, TypeError):
        return None
    before_content = {k: v for k, v in before_raw.items() if k not in ("position", "unreadable_targets")}
    current_content = {k: v for k, v in current_raw.items() if k not in ("position", "unreadable_targets")}
    if before_content != current_content:
        return None
    return original["lines"][paired["ordinal"] - 1] if paired["ordinal"] <= len(original["lines"]) else None


def _related_inquiry_rows(db, patient, pid):
    direct = adjustments._inquiry_rows(db, patient, pid)
    shared = sorted({pid for row in direct for pid in (row.get("prescription_id"), row.get("reflected_prescription_id")) if positive(pid)})
    if not shared:
        return direct
    marks = ",".join("?" for _ in shared)
    rows = db.execute(
        f"{adjustments._INQ_SELECT}WHERE i.patient_id=? AND i.status IN ('reflected','partial') "
        f"AND (i.prescription_id IN ({marks}) OR i.reflected_prescription_id IN ({marks})) ORDER BY i.inquiry_id ASC",
        (patient, *shared, *shared)).fetchall()
    return [dict(row) for row in rows]


def _add_historical_inquiry_links(db, rx, original, links):
    """適用後の訂正で外れた照会も、監査上確定した行対応に限って履歴へ残す。"""
    existing = {link["inquiry_id"] for link in links.values()}
    try:
        rows = _related_inquiry_rows(db, rx["patient_id"], rx["prescription_id"])
    except sqlite3.Error:
        return links
    evaluated = {}
    for row in rows:
        if row.get("status") not in ("reflected", "partial"):
            continue
        checked = _archived_inquiry_evaluation(db, rx["patient_id"], row)
        if checked is not None and checked.get("updates"):
            evaluated[row.get("inquiry_id")] = row, checked
    claims = defaultdict(set)
    for inquiry, (_, checked) in evaluated.items():
        for update in checked["updates"]:
            for side in ("source_key", "reflected_key"):
                claims[side, update[side]].add(inquiry)
    conflicted = {inquiry for inquiry, (_, checked) in evaluated.items()
                  if any(len(claims[side, update[side]]) > 1
                         for update in checked["updates"] for side in ("source_key", "reflected_key"))}
    for row in rows:
        inquiry = row.get("inquiry_id")
        source_id, reflected_id = row.get("prescription_id"), row.get("reflected_prescription_id")
        if (inquiry in existing or inquiry in conflicted or inquiry not in evaluated
                or rx["prescription_id"] not in (source_id, reflected_id)):
            continue
        checked = evaluated[inquiry][1]
        for update in checked.get("updates", ()):
            before, after = update.get("before"), update.get("after")
            if not before or not after:
                continue
            endpoints = {(source_id, before["ordinal"]), (reflected_id, after["ordinal"])}
            endpoints = {endpoint for endpoint in endpoints if positive(endpoint[0]) and positive(endpoint[1])}
            if len(endpoints) < 2:
                continue
            if rx["prescription_id"] == reflected_id:
                archived, archived_rows, archived_meta = after, update["after_rows"], update["after_meta"]
            else:
                archived, archived_rows, archived_meta = before, update["before_rows"], update["before_meta"]
            target = _unchanged_current_line(rx, original, archived, archived_rows, archived_meta)
            key = target["line_key"] if target else f"inquiry-history:{inquiry}:{before['ordinal']}:{after['ordinal']}"
            if key in links:
                if links[key]["inquiry_id"] == inquiry:
                    continue
                key = f"{key}:inquiry:{inquiry}"
            links[key] = {"inquiry_id": inquiry, "endpoints": endpoints, "line": target,
                          "historical": target is None}
        existing.add(inquiry)
    return links


def attach_inquiry_items(db, patient, prescription, links):
    """照会に明示された残薬だけを対象にする。品目未指定の照会は行対応だけを使う。"""
    rows = {row["inquiry_id"]: row for row in adjustments._inquiry_rows(db, patient, prescription)}
    for link in links.values():
        row = rows.get(link["inquiry_id"])
        link["residual_item_key"] = row and row.get("residual_item_key")
    return links


def linked_inquiry_map(db, rx, original, courses):
    """現在適用中の照会と、後の訂正で外れた確定済み照会の行対応を返す。"""
    links = inquiry_links(original, courses)
    _add_historical_inquiry_links(db, rx, original, links)
    return attach_inquiry_items(db, rx["patient_id"], rx["prescription_id"], links)


def inquiry_item_matches(use, link):
    return not link.get("residual_item_key") or link["residual_item_key"] == use["item_key"]


def _inquiry_link(use, links):
    matches = [(key, link) for key, link in links.items()
               if (use["prescription_id"], use["line_no"]) in link["endpoints"]]
    return matches[0] if len(matches) == 1 else (None, None)


def registered(db, rx, original, items, *, courses=()):
    """Keep an unresolved or cancelled use in history without assigning it to a corrected line."""
    origins = _origins(db, rx, items)
    targets = {line["ordinal"]: line for line in original["lines"]}
    target_keys = {line["line_key"]: line for line in original["lines"]}
    links = linked_inquiry_map(db, rx, original, courses)
    retained = {rx["version"]: True}
    products = defaultdict(list)
    for line in original["lines"]:
        products[line["code_system"], line["drug_code"]].append(line)
    result = []
    for row in items:
        for use in row["uses"]:
            direct = use["prescription_id"] == rx["prescription_id"]
            linked_key, linked = _inquiry_link(use, links)
            if linked and not inquiry_item_matches(use, linked):
                if not direct:
                    continue
                linked_key, linked = None, None
            if not direct and linked is None:
                continue
            origin = origins[use["use_id"]]
            target = targets.get(use["line_no"]) if direct else (target_keys.get(linked_key) if linked else None)
            # Confirming a course can advance the edition without replacing a single line.
            # Reuse the same ordinal check as the inquiry reader when the digest is unchanged.
            version = use["prescription_version"]
            if direct and version not in retained and version < rx["version"] and not use["content_changed"]:
                retained[version] = not adjustments._has_line_update_between(
                    db, rx["patient_id"], rx["prescription_id"], version, rx["version"])
            product_match = bool(target and use["drug_system"] == target["code_system"]
                                 and use["drug_key"] == (target["drug_code"] or target["drug_name"]))
            if direct:
                current = (target and retained.get(version)
                           and origin["prescription_digest"] == original["content_digest"] and product_match)
            else:
                # 別処方に記録された使用は、その処方の内容が変わっていないことだけを確認する。
                # 変更済みなら行を推測でたどらず、事実の使用だけを要確認の履歴へ残す。
                current = bool(target and not use["content_changed"] and product_match)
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
                "use_id", "version", "prescription_id", "prescription_version", "current_version",
                "line_no", "rp_no", "drug_system", "drug_key", "used_quantity", "suggested_days", "started_on",
                "suggested_end", "created_by", "created_at", "updated_at", "cancelled_by", "cancelled_at", "reason",
                "content_changed")}
            result.append(dict(fields, item_key=row["item_key"], item_version=origin["item_version"], removed=row.get("removed"),
                               prescription_digest=origin["prescription_digest"],
                               current_item_version=row["version"], unit=origin["unit"], balance_event_id=origin["event_id"],
                               line_key=target["line_key"] if current else None, state=state, reasons=reasons,
                               **({"linked_inquiry_id": linked["inquiry_id"], "linked_line_key": linked_key,
                                   "linked_line_no": target["ordinal"] if target else None,
                                   "linked_prescription_ids": sorted({pid for pid, _ in linked["endpoints"]})} if linked else {})))
    # 既に複数の有効な使用があるときは、どちらかを自動採用しない。履歴は残し、
    # その照会に結び付く行では確認理由だけを返す。
    linked_uses = defaultdict(list)
    for use in result:
        if use["cancelled_at"] is None and use.get("linked_inquiry_id") and use.get("linked_line_key"):
            linked_uses[use["linked_line_key"], use["linked_inquiry_id"], use["item_key"]].append(use)
    for uses in linked_uses.values():
        if len({use["use_id"] for use in uses}) < 2:
            continue
        for use in uses:
            use["state"] = "recheck"
            if "linked_use_conflict" not in use["reasons"]:
                use["reasons"].append("linked_use_conflict")
    return result, origins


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
        recount_review = False
        try:
            plan = residuals._plan(db, row, rx, req, row["uses"], courses=courses)
        except Conflict as error:
            if str(error) == "residual_amount_exceeds":
                # 紙へ写した数量の事実を読み飛ばさない。保存・試算の上限は残しつつ、照合中の下書きは事実として比較へ残す。
                plan = {"line_no": error.line_no, "used_quantity": error.used_quantity}
            elif str(error) == "residual_recounted":
                # 新旧不明の記録は保存させないが、編集中の数量と既存履歴を混ぜないために行だけは照合へ残す。
                lines = residuals.matching_lines(row, rx)
                number = req.get("line_no", next(iter(lines)) if len(lines) == 1 else None)
                if type(number) is not int or number not in lines:
                    raise InvalidFields(["line_no"])
                if "used_quantity" in req:
                    amount = req["used_quantity"]
                else:
                    daily = lines[number].get("daily_quantity")
                    amount = daily * req["days"] if daily and type(req.get("days")) is int else None
                if not residuals.quantity(amount):
                    raise InvalidFields(["used_quantity"])
                plan = {"line_no": number, "used_quantity": amount}
                recount_review = True
            else:
                raise
        balance = row["remaining"]
        if balance is None or _uncertain(plan["used_quantity"]):
            raise InvalidFields(["used_quantity"])
        remaining = Fraction(str(balance)) - Fraction(str(plan["used_quantity"]))
        if _uncertain(float(remaining)) or Fraction(str(float(remaining))) != remaining:
            raise InvalidFields(["used_quantity"])
        target = original["lines"][plan["line_no"] - 1]
        if row["item_key"] in seen or any(_same_product(target, other) for other in products):
            raise Conflict("residual_duplicate")
        seen.add(row["item_key"])
        products.append(target)
        reasons = [] if row["drug_code"] else ["name_only"]
        if recount_review:
            reasons.append("recounted")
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
