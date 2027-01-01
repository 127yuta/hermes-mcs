"""#1803 の旧包投影を、調剤指図の現在版にある変更だけへ絞る。"""
from collections import defaultdict

from mcs_util import positive
import pharmacy_packet_evidence as packets


def _key(line):
    key = packets._try_line_key(line)
    if key is None:
        raise ValueError("invalid_packet_target")
    return key


def _index(projection, names):
    """実包と未確認を旧行・日・時点で引く。日付不明は確定した各日に割り振らない。"""
    candidates, missing = defaultdict(list), defaultdict(list)
    for place in projection["places"]:
        for row in place["candidates"]:
            candidate = dict(row, place_kind=place["place_kind"], place=place["place"],
                             copacked_lines=[names.get(_key(line), line) for line in row["copacked_lines"]])
            for line in row["matched_targets"]:
                candidates[_key(line), row["day"], row["timing"]].append(candidate)
    for row in projection["unconfirmed"]:
        for line in row["target_lines"]:
            missing[_key(line), row["day"], row["timing"]].append(row)
    return candidates, missing


def _target_key(rx, positions, change):
    """変更番号は処方内の通し番号。保存位置・表示順・薬名がそろった行だけに結ぶ。"""
    number = change["number"]
    items = rx.get("medication_changes")
    if not positive(number) or not isinstance(items, list) or number > len(items):
        return None
    item = items[number - 1]
    if not isinstance(item, dict) or item.get("relation") != change.get("relation") or item.get("confirmation") != "confirmed":
        return None
    if item["relation"] in ("stop", "hold"):
        if change.get("current_position") is None and change.get("current_drug_name") is None and "position" not in item:
            return f"change:{number}"
        return None
    position = item.get("position")
    lines = rx.get("lines") if isinstance(rx.get("lines"), list) else []
    if (positive(position) and position <= len(positions) and position <= len(lines)
            and positions[position - 1] == change.get("current_position")
            and lines[position - 1].get("drug_name") == change.get("current_drug_name")):
        return f"line:{position}"
    return None


def _companion_names(rows):
    if not isinstance(rows, list):
        return None
    names = {}
    for row in rows:
        key = packets._try_line_key({k: v for k, v in row.items() if k != "drug_name"}) if isinstance(row, dict) else None
        if key is None or key in names or not isinstance(row.get("drug_name"), str) or not row["drug_name"]:
            return None
        names[key] = row
    return names


def _line_scopes(projection, rx, positions):
    """同じ薬名の別行や別版へ移さず、中止・休止には現在の薬品行を割り当てない。"""
    lines = rx.get("lines") if isinstance(rx, dict) else None
    if (not isinstance(projection, dict) or not isinstance(rx, dict) or not isinstance(lines, list)
            or not isinstance(positions, list)
            or projection.get("patient_id") != rx.get("patient_id")
            or len(positions) != len(lines)
            or not all(map(positive, positions)) or positions != sorted(set(positions))
            or type(projection.get("incomplete_history")) is not bool
            or any(not isinstance(projection.get(name), list)
                   for name in ("places", "unconfirmed", "pending", "slots", "companion_names"))):
        return {}, True
    names = _companion_names(projection["companion_names"])
    if names is None:
        return {}, True
    candidates, missing = _index(projection, names)
    stock = defaultdict(list)
    for row in projection.get("linked_stock", ()):
        stock[_key(row["target"]), row["day"], row["timing"]].append(row)
    scopes = {}
    incomplete = projection["incomplete_history"]
    current = rx["prescription_id"], rx["version"]
    pending = defaultdict(list)
    for row in projection["pending"]:
        source = row.get("change") if isinstance(row, dict) else None
        if not isinstance(source, dict):
            incomplete = True
            continue
        if (source.get("prescription_id"), source.get("version")) != current:
            continue
        key = packets._try_line_key(row.get("target"))
        number = source.get("number")
        if key is None or not positive(number):
            incomplete = True
            continue
        pending[key, number].append(row)
    unattached_pending = set(pending)

    # #1803 は服用日・服用時点順に並べ、同一時点の複数の変更を束ねて返す。
    seen = set()
    for slot in projection["slots"]:
        day, timing = slot["day"], slot["timing"]
        for item in slot["changes"]:
            change = item["change"]
            if change["prescription_id"] != rx["prescription_id"]:
                continue
            if change["version"] != rx["version"] or not (target := _target_key(rx, positions, change)):
                incomplete = True
                continue
            key = _key(item["target"])
            scope = scopes.setdefault(target, dict(
                origin="packet_impact", prescription_id=current[0], prescription_version=current[1],
                incomplete_history=projection["incomplete_history"], slots=[], indefinite_unconfirmed=[], pending=[]))
            binding = (key, change["number"])
            if binding in unattached_pending:
                scope["pending"].extend(pending[binding])
                unattached_pending.remove(binding)
            for when in (None, timing):
                if (target, key, when) not in seen:
                    seen.add((target, key, when))
                    scope["indefinite_unconfirmed"].extend(missing[key, None, when])
            found, absent = candidates[key, day, timing], missing[key, day, timing]
            state = "unconfirmed" if absent else "confirmed" if found else "unknown"
            evidence = dict(state=state, candidates=found, unconfirmed=absent)
            refs = {(r["observation_id"], r["version"]) for r in found}
            refs.update((r["observation_id"], r["version"]) for u in absent if u["reason"] == "stale_observation"
                        for r in u.get("observations", ()))
            linked = [r for r in stock.get((key, day, timing), ())
                      if (r["observation_id"], r["observation_version"]) in refs]
            if linked:
                evidence["linked_stock"] = linked
            scope["slots"].append(dict(
                day=day, timing=timing, change=dict(number=change["number"], relation=change["relation"]),
                target=item["target"], drug_name=item["drug_name"],
                planned_companions=[names.get(_key(line), line) for line in item["planned_companions"]],
                evidence=evidence))
    if unattached_pending:
        incomplete = True
    for scope in scopes.values():
        scope["complete"] = (not incomplete and not scope["pending"] and not scope["indefinite_unconfirmed"]
                             and all(row["evidence"]["state"] == "confirmed" for row in scope["slots"]))
    return scopes, incomplete


def line_scopes(projection, rx, positions):
    """投影の形が読めないときも、部分的な根拠を確定済みと見なさず未取得へ戻す。"""
    try:
        return _line_scopes(projection, rx, positions)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        return {}, True
