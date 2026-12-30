"""処方の版と調剤グループに「今回だけ」の印を結び、次回に提案できる包装だけを判定する。"""
from copy import deepcopy

from homecare_records import calendar_date
from mcs_util import canonical, payload_hash, positive, valid_hash
import pharmacy_expected as expected
from pharmacy_instruction_fields import calendar_span
import pharmacy_instructions as instructions
import pharmacy_rp as rp
from pharmacy_usage_master import direction_masters

_GUARDS = ("original_specified", "pharmacist_confirmation", "crush_restricted", "stopped")
_PROCESSING = ("processing", "mixing", "powder_liquid_mix", "topical_mix", "injection_mix")
_PRODUCT = ("code_system", "drug_code", "drug_name")
_LINE_FIELDS = {*_PRODUCT, "pack_exclusion", *rp.RP_SHARED} - {"kind_source", "days", "times", "started_on", "ended_on"}
_BAD_SHAPE = (KeyError, TypeError, AttributeError, IndexError)
_INVALID = (*_BAD_SHAPE, ValueError)

def _check(condition, reason="invalid_packaging"):
    if not condition:
        raise ValueError(reason)

def _effective(rx):
    return isinstance(rx, dict) and rx.get("voided_at") is None and rx.get("status") != "cancelled"

def _instructions_readable(rx):
    """明示された読取状態を検査する。旧入力の状態欠落から完全性を推定しない。"""
    if not isinstance(rx, dict) or rx.get("unreadable_targets", []) != []:
        return False
    if "instruction_state" not in rx:
        return True
    state, items = rx["instruction_state"], rx.get("instructions", [])
    return isinstance(items, list) and ((state == "present" and bool(items))
                                       or (state in ("empty", "cleared") and not items))

def _packaging(rx):
    """保存側と同じ群の検査を、印を付けてもよい作業用の行だけで行う。"""
    _check(_effective(rx) and "voided_at" in rx and rx.get("content_changed") is False)
    _check(_instructions_readable(rx))
    _check(rx.get("period_applicable") is False, "use_period")
    _check(all(rx.get(key) is False for key in _GUARDS), "protected")
    _check(positive(rx["patient_id"]) and positive(rx["source_key"]) and calendar_date(rx["issued_on"]))
    _check(isinstance(rx["instructions"], list) and type(rx["defaults_revision"]) is int and rx["defaults_revision"] >= 0)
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
    _check([bool(r.get("one_pack")) for r in lines] == [bool(r.get("one_pack")) for r in refs], "ambiguous_mark")
    return groups

def _temporary_exclusion(order):
    """今回限りにできる包外指示。本人や家族の希望だけを、期間に依存しない確定指示と認める。"""
    value = order.get("value") if isinstance(order.get("value"), dict) else {}
    return (order.get("kind") == "packing" and order.get("status") == "confirmed"
            and order.get("origin", {}).get("kind") in ("manual", "corrected")
            and value.get("method") == "excluded" and value.get("exclusion_reason") == "preference"
            and not (order.get("starts_on") or order.get("ends_on")))


def _exclusion_entries(rx, groups, positions):
    """行番号の指定から、包外の根拠となった行または指示を一意に特定する。"""
    if positions is None:
        return []
    lines = rx["lines"]
    _check(isinstance(positions, list) and positions
           and all(positive(p) and p <= len(lines) for p in positions))
    _check(len(set(positions)) == len(positions))
    wanted = set(positions)
    entries_by_position = {p: [] for p in positions}
    for number, order in enumerate(rx["instructions"], 1):
        value = order.get("value") if isinstance(order.get("value"), dict) else {}
        if order.get("kind") != "packing" or value.get("method") != "excluded":
            continue
        members = instructions.positions(order["targets"], lines, groups)
        hit = members & wanted
        if not hit:
            continue
        # 同じ指示が外す薬を一部だけ今回限りにはできない。対象外の薬の包外まで解除しないためである。
        _check(members <= wanted and _temporary_exclusion(order), "protected")
        for position in hit:
            raw_slots = order.get("timings") or lines[position - 1]["timings"]
            bad = []
            slots = rp.clean_timings(raw_slots, bad)
            _check(not bad and len(slots) == len(raw_slots) and set(slots) <= set(lines[position - 1]["timings"]))
            entries_by_position[position].append({"position": position, "timings": slots, "reason": "preference",
                                                  "source": "instruction", "instruction": number})
    entries = []
    for position in positions:
        line = lines[position - 1]
        if line["pack_exclusion"]:
            _check(line["pack_exclusion"] == "preference", "protected")
            entries_by_position[position].append({"position": position, "timings": sorted(line["timings"]),
                                                  "reason": "preference", "source": "line", "instruction": None})
        found = entries_by_position[position]
        _check(len(found) == 1, "protected" if found else "invalid_packaging")
        entries.extend(found)
    return sorted(entries, key=lambda entry: entry["position"])


def _targets(rx, groups, numbers, exclusion_positions=None):
    numbers = [] if numbers is None else numbers
    _check(isinstance(numbers, list) and all(positive(n) and n <= len(groups) for n in numbers))
    _check(len(set(numbers)) == len(numbers))
    selected = [groups[n - 1] for n in sorted(numbers)]
    _check(all(g["kind"] in ("one_pack", "separate") and g["timings"] for g in selected))
    cells = {(p, t) for g in selected for p in g["positions"] for t in g["timings"]}
    exclusions = _exclusion_entries(rx, groups, exclusion_positions)
    excluded_cells = {(entry["position"], t) for entry in exclusions for t in entry["timings"]}
    _check(bool(selected or exclusions))
    _check(not any((p, t) in excluded_cells for g in groups for p in g["positions"]
                   for t in g["timings"] or rx["lines"][p - 1]["timings"]), "protected")
    _protect(rx, groups, cells | excluded_cells, temporary=exclusions)
    return selected, cells, exclusions, excluded_cells

def _protect(rx, groups, cells, *, retained=(), temporary=()):
    temporary_rows = {entry["position"] for entry in temporary if entry["source"] == "line"}
    temporary_orders = {entry["instruction"] for entry in temporary if entry["source"] == "instruction"}
    kept = {(p, t, g["kind"]) for g in retained for p in g["positions"]
            for t in g["timings"] or rx["lines"][p - 1]["timings"]}
    covered = cells | {(p, t) for p, t, _ in kept}
    for p, _ in covered:
        line = rx["lines"][p - 1]
        exclusion = line["pack_exclusion"]
        allowed = not exclusion or exclusion == "preference" and p in temporary_rows
        _check(allowed and not line.get("mix_no") and not line.get("mixing"), "protected")
    for number, order in enumerate(rx["instructions"], 1):
        if number in temporary_orders or order["kind"] not in ("packing", *_PROCESSING):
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
    for order in (o for o in rx["instructions"] if o["kind"] == "schedule"):
        refs, slots = order["targets"], set(order.get("timings", ()))
        positions = instructions.positions(refs, rx["lines"], rx["prep_groups"])
        rows = sorted(ids[p - 1] for p in positions if not slots or not slots.isdisjoint(rx["lines"][p - 1]["timings"]))
        if rows:
            _check(order["status"] in ("confirmed", "none", "not_applicable"))
            if order["status"] == "confirmed":
                value = order["value"]
                _check(all(k not in value or positive(value[k]) for k in ("calendar_days", "dose_days", "per_day")))
            body = {k: v for k, v in order.items() if k not in ("origin", "targets")}
            yield canonical([refs[0]["scope"], rows, body])

def _dosing(rx, position, slot):
    """同包する時点の服用日を確かめる。処方日や用法の自由記載からは推定しない。"""
    line = {"ended_on": None, **rx["lines"][position - 1]}
    _check(direction_masters([line]))
    _check(not any(s["kind"] in ("1", "3", "5") for s in line["direction"].get("supplements", ())))
    rules = [dict(r, timings=[]) for r in expected.line_schedules(rx["instructions"], position, line["rp_no"])
             if r["status"] == "confirmed" and (not r.get("timings") or slot in r["timings"])]
    _check(len(rules) <= 1 and slot in expected.line_timings(line) and positive(line["days"]))
    period = expected.line_period(dict(line, schedule_instructions=rules), rx["issued_on"])
    _check(period["mark"] == "period" and not period.get("start_substituted"))
    value = rules[0]["value"] if rules else {"pattern": "daily"}
    span = calendar_span(period["start"], period["end"].isoformat())
    step = {"daily": 1, "every_other_day": 2}.get(value["pattern"])
    _check(step and line["line_kind"] == "regular" and line.get("interval_days") in (None, step))
    doses = (span + step - 1) // step
    _check(span > 0 and value.get("calendar_days", span) == span and value.get("dose_days", doses) == doses)
    return period["start"], period["end"], line["days"], step

def _mapping(source, dest, groups, *, temporary_source=(), temporary_dest=()):
    """前回Doの指定元と全行の一対一対応を照合する。番号だけでは対応を決めない。"""
    origin, ids, lines = dest["copy_origin"], dest["copy_row_ids"], source["lines"]
    _check(origin["kind"] == "previous_do" and positive(origin["source_version"])
           and origin["source_version"] == source["version"] and positive(dest["copied_from"])
           and dest["copied_from"] == source["prescription_id"] != dest.get("prescription_id"))
    _check(source["issued_on"] <= dest["issued_on"])
    _check(all(source[k] == dest[k] for k in ("patient_id", "source_key", "defaults_revision")))
    positions = range(1, len(lines) + 1)
    _check(isinstance(ids, list) and all(positive(i) for i in ids) and sorted(ids) == list(positions))
    _check(len({(r["code_system"], r["drug_code"]) for r in lines}) == len(lines) == len({r["drug_name"] for r in lines}))
    compared = _LINE_FIELDS - {"pack_exclusion"}
    temporary_source, temporary_dest = set(temporary_source), set(temporary_dest)
    for new, (old, line) in enumerate(zip(ids, dest["lines"], strict=True), 1):
        prior = lines[old - 1]
        # 真偽値や1.0を整数の回数・間隔と同一視しない。既存の未入力は維持する。
        _check(all(row.get(k) is None or positive(row[k]) for row in (prior, line)
                   for k in ("days", "times", "per_day", "interval_days")))
        _check(all(line.get(k) == prior.get(k) for k in compared))
        before, after = prior.get("pack_exclusion"), line.get("pack_exclusion")
        if old in temporary_source or new in temporary_dest:
            # 印の対象行だけは、通常の包内と本人や家族の希望による包外の差を許す。
            _check(before in ("", "preference") and after in ("", "preference"))
        else:
            _check(after == before)
    _check(sorted(_schedules(source, positions)) == sorted(_schedules(dest, ids)))
    mapping = {old: new for new, old in enumerate(ids, 1)}
    for group in (g for g in groups if g["kind"] == "one_pack"):
        members = group["positions"]
        for slot in group["timings"] or {t for p in members for t in lines[p - 1]["timings"]}:
            _check(len({(_dosing(source, p, slot), _dosing(dest, mapping[p], slot)) for p in members}) == 1)
    return mapping

def _binding(marker, rx, ids):
    return payload_hash([marker, rx.get("copied_from"), rx.get("copy_origin"), ids])


def _check_reference(ref):
    _check(positive(ref["prescription_id"]) and positive(ref["version"]) and valid_hash(ref["digest"]))


def _check_saved_exclusions(exclusions, ids):
    _check(isinstance(exclusions, list) and exclusions)
    covered = set()
    for entry in exclusions:
        _check(set(entry) == {"position", "timings", "reason", "source", "instruction"})
        position, slots = entry["position"], entry["timings"]
        _check(positive(position) and (ids is None or position <= len(ids)) and entry["reason"] == "preference")
        _check(slots and rp.clean_timings(slots, []) == slots)
        if entry["source"] == "line":
            _check(entry["instruction"] is None)
        else:
            _check(entry["source"] == "instruction" and positive(entry["instruction"]))
        cells = {(position, t) for t in slots}
        _check(not covered.intersection(cells))
        covered.update(cells)


def source_binding(rx):
    """保存時の印と不変の複製元だけを照合する。現行の用量や群が変わっても印の破損とは限らない。"""
    try:
        marker = dict(rx["onetime"])
        binding = marker.pop("binding")
        required = {"prescription_id", "version", "digest", "targets", "normal"}
        _check(set(marker) in (required, required | {"exclusions"}))
        _check_reference(marker)
        _check(marker["prescription_id"] == rx["prescription_id"] and marker["version"] <= rx["version"])
        ids = None
        if (normal := marker["normal"]) is not None:
            _check(set(normal) == {"prescription_id", "version", "digest", "positions"})
            _check_reference(normal)
            _check(normal["prescription_id"] == rx["copied_from"] != rx["prescription_id"]
                   and rx["copy_origin"] == {"kind": "previous_do", "source_version": normal["version"]})
            ids = normal["positions"]
            _check(isinstance(ids, list) and ids and all(positive(p) for p in ids)
                   and sorted(ids) == list(range(1, len(ids) + 1)))
        targets = marker["targets"]
        exclusions = marker.get("exclusions", [])
        _check(isinstance(targets, list) and bool(targets or exclusions))
        if "exclusions" in marker:
            _check_saved_exclusions(exclusions, ids)
        last = 0
        for group in targets:
            _check(set(group) == {"group_no", "kind", "positions", "timings"})
            number, rows, slots = group["group_no"], group["positions"], group["timings"]
            _check(positive(number) and last < number <= rp.MAX_GROUPS and group["kind"] in ("one_pack", "separate"))
            _check(isinstance(rows, list) and rows and all(positive(p) for p in rows)
                   and rows == sorted(set(rows)) and (ids is None or rows[-1] <= len(ids)))
            _check(slots and rp.clean_timings(slots, []) == slots)
            last = number
        _check(binding == _binding(marker, rx, ids))
        return binding
    except _INVALID:
        raise ValueError("stale_client") from None


def _marker(rx, selected, normal, exclusions=()):
    targets = [{k: g[k] for k in ("group_no", "kind", "positions", "timings")} for g in selected]
    marker = {**_reference(rx), "targets": targets, "normal": deepcopy(normal)}
    if exclusions:
        marker["exclusions"] = deepcopy(exclusions)
    marker["binding"] = _binding(marker, rx, rx.get("copy_row_ids"))
    return marker

def mark(rx, group_nos=None, *, exclusion_positions=None, normal=None, recovery=False):
    """印だけを作る。直前の通常版がなければ、次回は未設定にする。"""
    _check(recovery is False and isinstance(rx, dict) and rx.get("onetime") is None, "disabled")
    try:
        selected, _, exclusions, _ = _targets(rx, _packaging(rx), group_nos, exclusion_positions)
    except _BAD_SHAPE:
        raise ValueError("invalid_packaging") from None
    try:
        _check(classify(normal) == "normal")
        line_rows = {entry["position"] for entry in exclusions if entry["source"] == "line"}
        _mapping(normal, rx, _packaging(normal), temporary_dest=line_rows)
        ids = rx["copy_row_ids"]
        # 通常版で既に包外だった行は、今回の変更として包内へ戻せない。
        _check(all(not normal["lines"][ids[p - 1] - 1].get("pack_exclusion") for p in line_rows))
        reference = {**_reference(normal), "positions": ids}
    except (*_INVALID, OSError):  # 通常版の照合中に用法マスタを読めない場合も復元しない。
        reference = None  # 追えない由来を残さず、今回の別包を通常扱いにもしない。
    return _marker(rx, selected, reference, exclusions)

def _read(rx):
    if not _effective(rx) or rx.get("content_changed", False) is not False or not _instructions_readable(rx):
        return "expired", None
    if (saved := rx.get("onetime")) is None:
        return "normal", None
    try:
        groups = _packaging(rx)
        numbers = [g["group_no"] for g in saved["targets"]]
        exclusion_positions = None
        if "exclusions" in saved:
            exclusion_positions = sorted({entry["position"] for entry in saved["exclusions"]})
        selected, cells, exclusions, excluded_cells = _targets(rx, groups, numbers, exclusion_positions)
        _check(canonical(_marker(rx, selected, saved["normal"], exclusions)) == canonical(saved))
        return "onetime", (groups, numbers, cells, exclusions, excluded_cells)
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

def _restore(groups, cells, mapping, retained, excluded):
    """元の組を時点ごとに照合する。包外の薬以外は、同じ組に残った全員を確認する。"""
    targets = cells | excluded
    restored, covered = [], set()
    for group in (g for g in groups if g["kind"] != "crush"):
        members = sorted(mapping[p] for p in group["positions"])
        timings = []
        for slot in group["timings"]:
            active = {(p, slot) for p in members}
            if active.isdisjoint(targets):
                continue
            has_exclusion = not active.isdisjoint(excluded)
            _check(not has_exclusion or group["kind"] == "one_pack")
            remaining = [p for p in members if (p, slot) not in targets]
            if remaining:
                _check(has_exclusion)
                _check(any(g["positions"] == remaining and slot in g["timings"]
                           and all(g[key] == group[key] for key in ("kind", "label", "note")) for g in retained))
            timings.append(slot)
            covered.update(active)
        if timings:
            restored.append({**group, "positions": members, "timings": timings})
    _check(targets <= covered)
    return restored, covered


def _combine(groups, numbers, restored, covered):
    """復元する時点だけを残存群から切り離し、最初の変更位置へ通常の組を差し込む。"""
    kept, index = [], None
    for group in groups:
        if group["group_no"] in numbers:
            if index is None:
                index = len(kept)
            continue
        slots = [t for t in group["timings"] if not any((p, t) in covered for p in group["positions"])]
        if slots == group["timings"]:
            kept.append(group)
        else:
            if index is None:
                index = len(kept)
            if slots:
                kept.append({**group, "timings": slots})
    if index is None:
        index = len(kept)
    return kept[:index] + restored + kept[index:], kept


def _group_slots(groups, mapping):
    """朝夕をまとめた群と時点ごとに分けた群を、今回の行番号で照合する。"""
    return sorted((g["kind"], sorted(mapping[p] for p in g["positions"]), slot, g["label"], g["note"])
                  for g in groups for slot in g["timings"] or [""])


def temporary_line(rx, line, changes):
    """処方全体の臨時と、明細ごとの臨時・つなぎを区別する。"""
    roles = ("temporary", "bridge")
    return (rx.get("prescription_kind") == "temporary" or line.get("role") in roles
            or line.get("temporary") is True or any(change.get("role") in roles for change in changes))


def _uncertain(change):
    return (change.get("confirmation") in ("pending", "conflict") or change.get("role") == "unknown"
            or change.get("relation") == "unknown")


def blocks_previous(change, *, restoring):
    """変更の参照先を保護する。印を付けるときと外すときには復元の条件を足さない。"""
    return (change.get("relation") in ("stop", "hold", "switch")
            or restoring and (change.get("relation") == "replace" or "previous" in change and _uncertain(change)))


def needs_change_review(change, *, normal=False):
    """通常版で既に確定していた切替先は、その後の包装を戻す妨げにならない。"""
    return (_uncertain(change) or change.get("relation") in ("hold", "replace")
            or change.get("relation") == "switch" and not (normal and change.get("confirmation") == "confirmed"))


def _check_members(rx, rows, *, normal=False):
    """印の指定とは別に、元の組に戻す薬だけを各版の行番号で確かめる。"""
    changes = rx.get("medication_changes") or ()
    for change in changes:
        previous = change.get("previous")
        if previous and "prescription_id" not in previous and previous["position"] in rows:
            _check(not blocks_previous(change, restoring=True))
    for p in rows:
        current = [change for change in changes if change.get("position") == p]
        _check(not temporary_line(rx, rx["lines"][p - 1], current))
        _check(rx["lines"][p - 1].get("role") != "unknown")
        _check(not any(needs_change_review(change, normal=normal) for change in current))


def carry_over(previous, current, *, normal=None, recovery=False, supported=False, draft=False):
    """印なしは従来の前回Doへ渡す。今回限りなら包装の案だけを返し、競合時は未設定とする。"""
    state, selection = _read(previous)
    if state == "normal":
        return {"action": "carry" if _instructions_readable(current) else "unset"}
    try:
        _check(state == "onetime" and recovery is False and supported is True and normal is not None)
        groups, numbers, cells, exclusions, excluded = selection
        line_rows = {e["position"] for e in exclusions if e["source"] == "line"}
        _check(classify(normal) == "normal" and current.get("onetime") is None)
        proposed = _packaging(current)
        _check((draft or not proposed) and current.get("prescription_id") != normal["prescription_id"])
        # 一括で返す案に粉砕や加工の判断を含めない。印の対象外の薬も確認する。
        for rx in (previous, current):
            _check(not rx["mixes"] and not any(g["kind"] == "crush" for g in rx["prep_groups"]))
            for order in rx["instructions"]:
                _check(order["kind"] not in _PROCESSING)
                if order["kind"] == "packing":
                    _check(all(order["value"].get(k) != "crushed_separate" for k in ("reason", "exclusion_reason")))
            for line in rx["lines"]:
                _check(not line.get("mixing") and not line.get("mix_no"))
                _check(not any(s["kind"] == "4" for s in (line.get("direction") or {}).get("supplements", ())))
        before, ids = _packaging(normal), previous["copy_row_ids"]
        _check(canonical(previous["onetime"]["normal"]) == canonical(dict(_reference(normal), positions=ids)))
        mapping = _mapping(normal, previous, before, temporary_dest=line_rows)
        unmarked = [g for g in groups if g["group_no"] not in numbers]
        restored, covered = _restore(before, cells, mapping, unmarked, excluded)
        members = {p for p, _ in covered}
        _check_members(previous, members)
        _check_members(normal, {ids[p - 1] for p in members}, normal=True)
        _protect(normal, before, {(ids[p - 1], t) for p, t in covered})
        _protect(previous, groups, covered, temporary=exclusions)
        plan, retained = _combine(groups, numbers, restored, covered)
        _check(len(plan) <= rp.MAX_GROUPS)
        # 群の統合・分割で追加指示の参照先が変わるなら、一括反映できない。
        for ref in (r for order in previous["instructions"] for r in order["targets"] if r["scope"] == "group"):
            index = ref["number"] - 1
            _check(0 <= index < len(plan) and plan[index] is groups[index])
        new = _mapping(previous, current, plan, temporary_source=line_rows)
        _check_members(current, {new[p] for p in members})
        if draft and not proposed:
            # 空の下書きでは、印のない薬の群を意図して外した可能性を排除できない。
            marked = {p for p, _ in cells | excluded}
            _check(all(set(g["positions"]) <= marked for g in unmarked))
        if proposed:
            identity = {p: p for p in new}
            _check(_group_slots(proposed, identity) in (_group_slots(groups, new), _group_slots(plan, new)))
            for ref in (r for order in current["instructions"] for r in order["targets"] if r["scope"] == "group"):
                index = ref["number"] - 1
                _check(0 <= index < len(plan) and _group_slots([proposed[index]], identity)
                       == _group_slots([plan[index]], new))
        for index, group in enumerate(plan, 1):
            group.update(group_no=index, positions=sorted(new[p] for p in group["positions"]))
        clear = sorted(new[p] for p in line_rows if current["lines"][new[p] - 1]["pack_exclusion"] == "preference")
        _protect(current, plan, {(new[p], t) for p, t in covered}, retained=retained,
                 temporary=[{"source": "line", "position": p} for p in clear])
        packed = {p for g in plan if g["kind"] == "one_pack" for p in g["positions"]}
        return {"action": "restore", "prep_groups": plan,
                **({"clear_exclusion_positions": clear} if exclusions else {}),
                "one_pack": [True if n in packed else None for n in range(1, len(new) + 1)]}
    except (*_INVALID, OSError):  # 通常版の照合中に用法マスタを読めない場合も復元しない。
        return {"action": "unset"}
