"""#1782 一時的な試算の照合。行を置き換えた場合も以前の選択は引き継がない。"""
import re

from homecare_records import InvalidFields
from mcs_util import payload_hash
import pharmacy_instructions as instructions
from pharmacy_prescriptions import MAX_LINES
from pharmacy_schedule_preview import SNAPSHOT_CATEGORIES


def _digest(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value) is not None


def _row_stamps(before, after, result):
    """薬ごとの根拠に、全行に関係する処方の版と発行日を含める。"""
    left, right = before["lines"], after["lines"]
    details = [list(entries) for entries in before["inquiry_revisions"]]
    for item in before["instructions"]:
        for n in instructions.positions(item["targets"], left, before["groups"]):
            details[n - 1].append(item)
    for item in before["medication_changes"]:
        if position := item.get("position"):
            details[position - 1].append(item)
        previous = item.get("previous") or {}
        if not previous.get("prescription_id") and previous.get("position"):
            details[previous["position"] - 1].append(item)
    for item in before["groups"]:
        for n in item["positions"]:
            details[n - 1].append(item)
    mixes = {item["mix_no"]: item for item in before["mixes"]}
    for line, items in zip(left, details, strict=True):
        if mix := mixes.get(line.get("mix_no")):
            items.append(mix)
    # 共有する剤の一部を別の剤に移した場合、残った行も元の一括操作から外す。
    members = {}
    for line in left:
        if number := line.get("rp_no"):
            members.setdefault(number, []).append(line["position"])
    operation = result["operation"]
    days = {line.get("days") for line, row in zip(left, result["lines"], strict=True) if row["targeted"]}
    match_days = operation["kind"] == "days" and len(days) == 1
    stamps = []
    for old, new, items, row in zip(left, right, details, result["lines"], strict=True):
        # 同じ行に薬を入れ替えた場合と、同じ薬の条件だけを編集した場合を区別する。
        course = payload_hash([before["prescription_version"], before["issued_on"], old, new, items,
                               members.get(row["rp_no"]), row["input"], row["before"], row["after"], row["reasons"]])
        # 日数を揃えた群の場合、新たに同じ日数になった行も未選択のまま案内する。
        candidate = (operation["kind"] != "line" and operation["days_input"] == "prescription_days"
                     and not row["reasons"] and (not match_days or old.get("days") in days))
        stamps.append([row["drug_key_before"], course, row["targeted"], candidate])
    return stamps


def _stamp(draft, ctx, before, after, result):
    session = ctx.actor_context or {}
    scope = None if ctx.allowed is None else sorted(ctx.allowed)
    binding = [draft["patient_id"], draft.get("prescription_id"), draft.get("copied_from"),
               ctx.staff_id, session.get("session_tag"), session.get("resident"), session.get("auth_method"), scope]
    snapshot = result["snapshot"]
    axes = {name: payload_hash([snapshot["before"][name], snapshot["after"][name]])
            for name in SNAPSHOT_CATEGORIES}
    axes["versions"] = payload_hash([axes["versions"], before["inquiry_revisions"]])
    control = payload_hash([draft.get("digest"), before["revision"], after["revision"], result["revision"]])
    return {"context": payload_hash(binding), "draft": control,
            "operation": snapshot["operation"], "axes": axes, "rows": _row_stamps(before, after, result)}


def _valid(stamp, expected):
    # 照合の材料は権限にも保存の根拠にも使わない。任意の入れ子や自由記載は受け取らない。
    if not isinstance(stamp, dict) or stamp.keys() != {"context", "draft", "operation", "axes", "rows"}:
        return False
    axes, rows = stamp["axes"], stamp["rows"]
    return (all(_digest(stamp[k]) for k in ("context", "draft", "operation"))
            and isinstance(axes, dict) and axes.keys() == set(SNAPSHOT_CATEGORIES)
            and all(map(_digest, axes.values()))
            and isinstance(rows, list) and 0 < len(rows) <= MAX_LINES
            and all(isinstance(row, list) and len(row) == 4 and all(map(_digest, row[:2]))
                    and all(type(flag) is bool for flag in row[2:]) for row in rows)
            and payload_hash(stamp) == expected)


def _explain(previous, current, result):
    """再確認する剤を示す。別の患者・職員の選択や照合できない対象を残さない。"""
    if not previous or previous["context"] != current["context"]:
        stale = {"scope_mismatch" if previous else "revision_changed"}
        old = []
    else:
        stale = {k + "_mismatch" for k, value in current["axes"].items() if previous["axes"][k] != value}
        if previous["operation"] != current["operation"]:
            stale.add("operation_mismatch")
        old = previous["rows"]
    new, reasons, newly = current["rows"], {}, []
    for n, row in enumerate(result["lines"]):
        prior = old[n] if n < len(old) else None
        drug, course, selected, eligible = new[n]
        if not selected:
            if old and eligible and (not prior or not prior[2] and (not prior[3] or prior[0] != drug)):
                newly.append({**{k: row[k] for k in ("line_key", "position", "rp_no", "row_uid")}, "drug_key": drug})
            continue
        if not prior or not prior[2]:
            reason = "scope_mismatch"
        elif prior[0] != drug:
            reason = "drug_changed"
        elif prior[1] != course:
            reason = "basis_changed"
        else:
            continue
        reasons[n + 1] = reason
        stale.add(reason)

    continued, dropped = [], []
    missing = [i + 1 for i, prior in enumerate(old) if prior[2] and (i >= len(new) or not new[i][2])]
    if missing:
        stale.add("scope_mismatch")
    result["removed_target_positions"] = missing
    for group in result["target_groups"]:
        invalid = {reasons[n] for n in group["positions"] if n in reasons}
        if group["status"] == "eligible" and not invalid:
            continued.append({k: group[k] for k in ("target_key", "rp_no", "positions", "line_keys")})
        else:
            dropped.append(dict(group, status="hold" if invalid else group["status"],
                                reasons=sorted(set(group["reasons"]) | invalid)))
    result.update(continued_targets=continued, dropped_targets=dropped, newly_eligible_lines=newly)
    result["summary"].update(continued_target_count=len(continued), dropped_target_count=len(dropped),
                             newly_eligible_count=len(newly))
    return sorted(stale or {"revision_changed"})


def recheck(draft, ctx, before, after, result, request):
    """現在の判定は必ず作り直す。前の照合値は表示する差を絞るときだけ使う。"""
    previous = request.get("expected_recheck")
    expected = request.get("expected_revision")
    if "expected_recheck" in request and not _valid(previous, expected):
        raise InvalidFields(["schedule_preview"])
    stamp = _stamp(draft, ctx, before, after, result)
    current = payload_hash(stamp)
    result["recheck"] = stamp
    if expected is not None and expected != current:
        return current, _explain(previous, stamp, result)
    return current, []
