"""調剤指図の旧包を、確認済みの現物または未確認の服用日・時点に結ぶ。"""
from homecare_records import calendar_date
from mcs_util import positive
import pharmacy_dispensing_order_review as order_review
from pharmacy_medication_changes import SLOTS
import pharmacy_packet_evidence as packets


def _same_id(value, expected):
    return positive(value) and type(expected) is int and value == expected


def _bound_slot(slot, key, changes, proofs, current_prescription):
    """対象時点と旧行の保存キー、今回の確定変更と移動先をそれぞれ照合する。"""
    if (not isinstance(slot, dict) or not calendar_date(slot.get("day"))
            or slot.get("timing") not in SLOTS):
        return False
    old = packets._try_line_key(slot.get("target"))
    change, evidence = slot.get("change"), slot.get("evidence")
    if not old or not isinstance(change, dict) or not isinstance(evidence, dict):
        return False
    number = change.get("number")
    if not positive(number) or number > len(changes):
        return False
    item = changes[number - 1]
    if not isinstance(item, dict) or item.get("confirmation") != "confirmed":
        return False
    relation, previous = item.get("relation"), item.get("previous")
    if (relation in (None, "none", "unknown") or relation != change.get("relation")
            or not isinstance(previous, dict) or not order_review._change_previous_shape(previous)):
        return False
    if not isinstance(proofs, (set, frozenset)):
        return False
    if "prescription_id" in previous:
        # 版が違う参照は、旧包投影が同じ指示と確かめた版の組がある場合だけ通す。
        if not _same_id(previous.get("prescription_id"), old[0]) or not (
                _same_id(previous.get("version"), old[1])
                or ("same_instruction", old[0], previous.get("version"), old[1]) in proofs):
            return False
    elif old[0] != current_prescription:
        return False
    if (key, number, relation, order_review._change_previous_key(previous), old, slot["day"], slot["timing"]) not in proofs:
        return False
    if relation in ("stop", "hold"):
        if "position" in item or key != f"change:{number}":
            return False
    elif not positive(item.get("position")) or key != f"line:{item['position']}":
        return False
    return True


def _separate_pending(row, slot, scope):
    """同じ変更で、保留の日・時点が実際に観察した時点と別だと確認する。"""
    if not isinstance(row, dict) or not calendar_date(row.get("day")):
        return False
    change = row.get("change")
    return (isinstance(change, dict)
            and _same_id(change.get("prescription_id"), scope["prescription_id"])
            and _same_id(change.get("version"), scope["prescription_version"])
            and _same_id(change.get("number"), slot["change"]["number"])
            and packets._try_line_key(row.get("target")) == packets._try_line_key(slot["target"])
            and (row["day"] != slot["day"] or row.get("timing") in SLOTS and row["timing"] != slot["timing"]))


def _observations(slot):
    evidence = slot["evidence"]
    candidates, absent = evidence.get("candidates"), evidence.get("unconfirmed")
    if not isinstance(candidates, list) or not isinstance(absent, list):
        return
    if not candidates:
        if evidence.get("state") not in ("unknown", "unconfirmed"):
            return
        if any(not isinstance(row, dict) or not isinstance(row.get("target_lines"), list)
               or row["target_lines"].count(slot["target"]) != 1 for row in absent):
            return
        yield {"state": "unconfirmed"}
        return
    if absent or evidence.get("state") != "confirmed":
        return
    seen, found = set(), []
    for row in candidates:
        if (not isinstance(row, dict) or row.get("day") != slot["day"] or row.get("timing") != slot["timing"]
                or not all(positive(row.get(field)) for field in ("packets", "observation_id", "version"))
                or not isinstance(row.get("matched_targets"), list)
                or not isinstance(row.get("place_kind"), str) or not row["place_kind"]
                or not packets._place_key(row) or row["observation_id"] in seen):
            return
        matched = list(map(packets._try_line_key, row["matched_targets"]))
        if None in matched or matched.count(packets._try_line_key(slot["target"])) != 1:
            return
        seen.add(row["observation_id"])
        found.append(dict(state="confirmed", observation_id=row["observation_id"], observation_version=row["version"],
                          place=row["place"], place_kind=row["place_kind"]))
    yield from found


def references(scope, key, order, current_version, changes, proofs):
    """別日の保留は残す。同じ日でも服用時点・場所・現物記録ごとに別の確認先とする。"""
    if (not isinstance(scope, dict) or scope.get("origin") != "packet_impact"
            or not _same_id(scope.get("prescription_id"), order["prescription_id"])
            or not _same_id(scope.get("prescription_version"), current_version)
            or type(scope.get("complete")) is not bool or scope.get("incomplete_history") is not False
            or scope.get("indefinite_unconfirmed") != [] or not isinstance(scope.get("pending"), list)
            or not isinstance(scope.get("slots"), list) or not isinstance(changes, list)):
        return []
    result = []
    for slot in scope["slots"]:
        if (not _bound_slot(slot, key, changes, proofs, order["prescription_id"])
                or not all(_separate_pending(row, slot, scope) for row in scope["pending"])):
            continue
        for observation in _observations(slot):
            result.append(dict(number=slot["change"]["number"], day=slot["day"], timing=slot["timing"],
                               target=slot["target"], **observation))
    return result
