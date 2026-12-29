"""処方の版と調剤グループに「今回だけ」の印を結び、次回に提案できる包装だけを判定する。"""
from copy import deepcopy

from homecare_records import calendar_date
from mcs_util import canonical, payload_hash, positive
import pharmacy_instructions as instructions
import pharmacy_rp as rp

_GUARDS = ("original_specified", "pharmacist_confirmation", "crush_restricted", "stopped")
_PRODUCT = ("code_system", "drug_code", "drug_name")
_LINE_FIELDS = {*_PRODUCT, "pack_exclusion", *rp.RP_SHARED} - {"kind_source", "days", "times", "started_on", "ended_on"}
_BAD_SHAPE = (KeyError, TypeError, AttributeError, IndexError)
_INVALID = (*_BAD_SHAPE, ValueError)


def _check(condition, reason="invalid_packaging"):
    if not condition:
        raise ValueError(reason)


def _effective(rx):
    return isinstance(rx, dict) and rx.get("voided_at") is None and rx.get("status") != "cancelled"


def _packaging(rx):
    """保存側と同じ群の検査を、印を付けてもよい作業用の行だけで行う。"""
    _check(_effective(rx) and "voided_at" in rx and rx.get("content_changed") is False)
    _check(rx.get("period_applicable") is False, "use_period")
    _check(all(rx.get(key) is False for key in _GUARDS), "protected")
    _check(positive(rx["patient_id"]) and positive(rx["source_key"]))
    _check(calendar_date(rx["issued_on"]) and isinstance(rx["instructions"], list))
    _check(type(rx["defaults_revision"]) is int and rx["defaults_revision"] >= 0)
    lines, bad = rx["lines"], []
    _check(isinstance(lines, list) and lines)
    for line in lines:
        _check(all(isinstance(line[k], str) and line[k].strip() for k in _PRODUCT))
        slots = rp.clean_timings(line["timings"], bad)
        _check(slots and len(slots) == len(line["timings"]) and positive(line["rp_no"]) and line["rp_no"] <= rp.MAX_RP)
        _check(line["pack_exclusion"] in ("", *rp.PACK_EXCLUSIONS))
        _check(line.get("one_pack") is None or type(line["one_pack"]) is bool)
    refs = [{key: line.get(key) for key in ("rp_no", "mix_no", "pack_exclusion")} for line in lines]
    groups, _ = rp.clean_prep(rx["prep_groups"], rx["mixes"], refs, bad)
    _check(not bad)
    occupied = set()
    for raw, group in zip(rx["prep_groups"], groups, strict=True):
        _check(len(raw["timings"]) == len(group["timings"]))
        for pos in group["positions"]:
            slots = lines[pos - 1]["timings"]
            _check(set(group["timings"]) <= set(slots))
            if group["kind"] != "crush":
                cells = {(pos, t) for t in group["timings"] or slots}
                _check(not occupied.intersection(cells) and not lines[pos - 1]["pack_exclusion"])
                occupied.update(cells)
    for line, ref in zip(lines, refs, strict=True):
        _check(bool(line.get("one_pack")) == bool(ref.get("one_pack")), "ambiguous_mark")
    return groups


def _targets(rx, groups, numbers):
    _check(isinstance(numbers, list) and numbers and all(positive(n) and n <= len(groups) for n in numbers))
    _check(len(set(numbers)) == len(numbers))
    selected = [groups[n - 1] for n in sorted(numbers)]
    _check(all(g["kind"] in ("one_pack", "separate") and g["timings"] for g in selected))
    cells = {(p, t) for g in selected for p in g["positions"] for t in g["timings"]}
    _protect(rx, groups, cells)
    return selected, cells


def _protect(rx, groups, cells, *, retained=()):
    kept = {(p, t, g["kind"]) for g in retained for p in g["positions"]
            for t in g["timings"] or rx["lines"][p - 1]["timings"]}
    covered = cells | {(p, t) for p, t, _ in kept}
    for p, _ in covered:
        line = rx["lines"][p - 1]
        _check(not line["pack_exclusion"] and not line.get("mix_no") and not line.get("mixing"), "protected")
    for order in rx["instructions"]:
        if order["kind"] not in ("packing", "processing", "mixing", "powder_liquid_mix", "topical_mix", "injection_mix"):
            continue
        # 一つの指示が複数の組を参照しても、薬とその組の時点は対にして照合する。
        for ref in order["targets"]:
            members = instructions.positions([ref], rx["lines"], groups)
            slots = groups[ref["number"] - 1]["timings"] if ref["scope"] == "group" else []
            overlap = {(p, t) for p, t in covered if p in members and (not slots or t in slots)
                       and (not order.get("timings") or t in order["timings"])}
            if overlap:
                _check(not (order.get("starts_on") or order.get("ends_on")), "use_period")
                _check(cells.isdisjoint(overlap) and order["kind"] == "packing" and order.get("status") == "confirmed"
                       and all((p, t, order["value"]["method"]) in kept for p, t in overlap), "protected")


def _reference(rx):
    _check(positive(rx.get("prescription_id")) and positive(rx.get("version")))
    lines = [{**line, "one_pack": True if line.get("one_pack") is True else None} for line in rx["lines"]]
    return {"prescription_id": rx["prescription_id"], "version": rx["version"],
            "digest": payload_hash([rx["patient_id"], rx["source_key"], rx["defaults_revision"], rx["issued_on"],
                                    lines, rx["prep_groups"], rx["mixes"], rx["instructions"]])}


def _schedules(rx, ids):
    """版ごとに追加指示の対象を解決し、写し元の行番号で服用条件を比較する。"""
    for order in rx["instructions"]:
        if order["kind"] != "schedule":
            continue
        refs, slots = order["targets"], set(order.get("timings", ()))
        positions = instructions.positions(refs, rx["lines"], rx["prep_groups"])
        rows = sorted(ids[p - 1] for p in positions if not slots or not slots.isdisjoint(rx["lines"][p - 1]["timings"]))
        if rows:
            _check(order["status"] in ("confirmed", "none", "not_applicable"))
            body = {k: v for k, v in order.items() if k not in ("origin", "targets")}
            yield canonical([refs[0]["scope"], rows, body])


def _mapping(source, dest):
    """前回Doの指定元と全行の一対一対応を照合する。番号だけでは対応を決めない。"""
    origin, ids = dest["copy_origin"], dest["copy_row_ids"]
    _check(origin["kind"] == "previous_do" and positive(origin["source_version"])
           and origin["source_version"] == source["version"] and positive(dest["copied_from"])
           and dest["copied_from"] == source["prescription_id"] != dest.get("prescription_id"))
    _check(source["issued_on"] <= dest["issued_on"])
    _check(all(source[k] == dest[k] for k in ("patient_id", "source_key", "defaults_revision")))
    lines = source["lines"]
    positions = range(1, len(lines) + 1)
    _check(isinstance(ids, list) and all(positive(i) for i in ids) and sorted(ids) == list(positions))
    _check(len({(line["code_system"], line["drug_code"]) for line in lines}) == len(lines))
    _check(len({line["drug_name"] for line in lines}) == len(lines))
    for old, line in zip(ids, dest["lines"], strict=True):
        _check(all(line.get(k) == lines[old - 1].get(k) for k in _LINE_FIELDS))
    _check(sorted(_schedules(source, positions)) == sorted(_schedules(dest, ids)))
    return {old: new for new, old in enumerate(ids, 1)}


def _marker(rx, selected, normal):
    targets = [{k: g[k] for k in ("group_no", "kind", "positions", "timings")} for g in selected]
    marker = {**_reference(rx), "targets": targets, "normal": deepcopy(normal)}
    marker["binding"] = payload_hash([marker, rx.get("copied_from"), rx.get("copy_origin"), rx.get("copy_row_ids")])
    return marker


def mark(rx, group_nos, *, normal=None, recovery=False):
    """印だけを作る。直前の通常版がなければ、次回は未設定にする。"""
    _check(recovery is False and isinstance(rx, dict) and rx.get("onetime") is None, "disabled")
    try:
        selected, _ = _targets(rx, _packaging(rx), group_nos)
    except _BAD_SHAPE:
        raise ValueError("invalid_packaging") from None
    try:
        _check(classify(normal) == "normal")
        _packaging(normal)
        _mapping(normal, rx)
        reference = {**_reference(normal), "positions": rx["copy_row_ids"]}
    except _INVALID:
        reference = None  # 追えない由来を残さず、今回の別包を通常扱いにもしない。
    return _marker(rx, selected, reference)


def _read(rx):
    if not _effective(rx) or rx.get("content_changed", False) is not False:
        return "expired", None
    saved = rx.get("onetime")
    if saved is None:
        return "normal", None
    try:
        groups = _packaging(rx)
        numbers = [g["group_no"] for g in saved["targets"]]
        selected, cells = _targets(rx, groups, numbers)
        _check(canonical(_marker(rx, selected, saved["normal"])) == canonical(saved))
        return "onetime", (groups, numbers, cells)
    except _INVALID:
        return "expired", None


def classify(rx):
    """印なし・今回限り・内容失効を区別する。読めない印を通常変更に戻さない。"""
    return _read(rx)[0]


def correction(rx, *, echoed=None, clear=False, supported=False):
    """対応画面が読み取った印の再提示を求め、明示解除でも今回の調剤内容は変更しない。"""
    saved = rx.get("onetime")
    _check((saved is None or supported is True) and canonical(saved) == canonical(echoed), "stale_client")
    _check(type(clear) is bool and (_effective(rx) if saved is None else classify(rx) == "onetime"), "expired")
    return None if clear else deepcopy(saved)


def _restore(groups, cells, mapping):
    """変更前の組から今回限りの時点を取り出す。組の一部の薬だけは戻せない。"""
    restored, covered = [], set()
    for group in groups:
        if group["kind"] == "crush":
            continue
        members = sorted(mapping[p] for p in group["positions"])
        timings = [t for t in group["timings"] if all((p, t) in cells for p in members)]
        if timings:
            covered.update((p, t) for p in members for t in timings)
            restored.append({**group, "positions": members, "timings": timings})
    _check(covered == cells)
    return restored


def carry_over(previous, current, *, normal=None, recovery=False, supported=False):
    """印なしは従来の前回Doへ渡す。今回限りなら包装の案だけを返し、競合時は未設定とする。"""
    state, selection = _read(previous)
    if state == "normal":
        return {"action": "carry"}
    unset = {"action": "unset"}
    if state == "expired" or recovery is not False or supported is not True or normal is None:
        return unset
    groups, numbers, cells = selection
    try:
        saved = previous["onetime"]
        _check(classify(normal) == "normal" and current.get("onetime") is None)
        _check(not _packaging(current) and current.get("prescription_id") != normal["prescription_id"])
        before = _packaging(normal)
        _check(canonical(saved["normal"]) == canonical({**_reference(normal), "positions": previous["copy_row_ids"]}))
        old, new = _mapping(normal, previous), _mapping(previous, current)
        _protect(normal, before, {(previous["copy_row_ids"][p - 1], t) for p, t in cells})
        restored = _restore(before, cells, old)
        retained = [g for g in groups if g["group_no"] not in numbers]
        index = numbers[0] - 1
        plan = retained[:index] + restored + retained[index:]
        _check(len(plan) <= rp.MAX_GROUPS)
        # 群の統合・分割で追加指示の参照先が変わるなら、一括反映できない。
        for order in previous["instructions"]:
            for ref in order["targets"]:
                if ref["scope"] == "group":
                    index = ref["number"] - 1
                    _check(0 <= index < len(plan) and plan[index] is groups[index])
        for index, group in enumerate(plan, 1):
            group.update(group_no=index, positions=sorted(new[p] for p in group["positions"]))
        _protect(current, plan, {(new[p], t) for p, t in cells}, retained=retained)
        packed = {p for g in plan if g["kind"] == "one_pack" for p in g["positions"]}
        return {"action": "restore", "prep_groups": plan,
                "one_pack": [True if n in packed else None for n in range(1, len(new) + 1)]}
    except _INVALID:
        return unset
