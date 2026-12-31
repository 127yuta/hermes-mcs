"""登録前に選別済みの比較を、調剤・服用の要約と変更理由の逆引きへつなぐ（#1805）。

DB・現在時刻・保存処理に依存しない純粋読取モジュール。調剤区分と前回のみ薬の重複排除は
`pharmacy_entry_summary.summarize_entry`、変更指示の束ねは `pharmacy_change_grouping` の結果を正本とし、
ここでは両者の参照だけを照合する。前回だけの薬を交付なし・中止と推測しない。
"""
from __future__ import annotations

from copy import deepcopy

from homecare_records import InvalidFields
from pharmacy_change_navigation import comparison_destinations
from mcs_util import canonical, positive
from pharmacy_change_grouping import _edition, _is_visible, group_change_records
from pharmacy_entry_summary import (
    _chk, _cmp_state, _line_pairs, _mark_meta, _rows, _timings, summarize_entry,
)
from pharmacy_medication_changes import SLOTS, dose_changes

_GROUPING_OPTION_KEYS = frozenset({
    "allowed_patients", "allowed_sources", "expected_seq", "expected_base_edition", "expected_origin_edition",
    "expected_current_edition", "expected_source_key", "comparison_status", "comparison_reason",
})
_DISPENSING = ("dispensing_same", "dispensing_changed", "new_only", "dispensing_uncomparable")
_PREVIOUS_ONLY = {"previous_only_omitted": "not_in_current", "previous_only_uncertain": "uncertain_match"}
_SLOT_ORDER = {slot: index for index, slot in enumerate(SLOTS)}
_PATIENT_KEYS = frozenset({"patient", "patient_id", "patient_name", "patientId", "patientName"})
_AXES = {
    "dose": {"dose", "daily", "portions", "potency", "conversion", "total", "amount"},
    "timing": {"timings", "timing", "per_day", "interval_days"},
    "date": {"days", "times", "period", "starts_on", "ends_on", "started_on", "ended_on"},
}
_FETCH_STATES = frozenset({"not_fetched", "loading", "failed"})
_UNIQUE_KEYS = (
    "position", "change_kind", "status", "relation", "role", "timings", "effective_period",
    "instruction_id", "instruction_version", "origin_kind", "confirmation", "differences",
    "before_ref", "after_ref", "drug_code", "comparison_item",
)


def _ident(value):
    return value if positive(value) else value.strip() if isinstance(value, str) and value.strip() else None


def _valid_pos(value):
    return type(value) is int and value > 0


def _strip_patient(value):
    """#1804 の出力形を保ちながら、患者の識別情報だけを再帰的に外す。"""
    if isinstance(value, dict):
        return {key: _strip_patient(item) for key, item in value.items() if key not in _PATIENT_KEYS}
    if isinstance(value, (list, tuple)):
        return [_strip_patient(item) for item in value]
    return deepcopy(value)


def _in_scope(value, patient_id):
    return _is_visible(value, patient_id, None, None, require_patient=False, require_source=False)


def _visible_nested(value, patient_id):
    """集計へ入る前に、入れ子の参照だけでなく権限と患者の印も同じ条件で止める。"""
    if isinstance(value, dict):
        return _in_scope(value, patient_id) and all(_visible_nested(item, patient_id) for item in value.values())
    if isinstance(value, (list, tuple)):
        return all(_visible_nested(item, patient_id) for item in value)
    return True


def _grouping_options(raw):
    if raw is None:
        return {}
    _chk(isinstance(raw, dict) and set(raw) <= _GROUPING_OPTION_KEYS, "grouping_options")
    return dict(raw)


def _validate_grouped(grouped, patient_id):
    if not isinstance(grouped, dict):
        raise InvalidFields(["grouped_changes"])
    if "patient_id" in grouped:
        pid = _ident(grouped.get("patient_id"))
        if pid is None or pid != patient_id:
            raise InvalidFields(["grouped_changes"])
    if (not isinstance(grouped.get("status"), str) or not isinstance(grouped.get("summary"), dict)
            or not isinstance(grouped.get("groups"), list) or not isinstance(grouped.get("uncomparable"), list)):
        raise InvalidFields(["grouped_changes"])
    summary = grouped["summary"]
    count_keys = ("instruction_count", "diff_count", "total_change_units", "affected_drug_count",
                  "uncomparable_count", "comparison_fetch_count")
    if (not all(type(summary.get(key)) is int and summary[key] >= 0 for key in count_keys)
            or not isinstance(summary.get("affected_drug_keys"), list)
            or not all(isinstance(key, str) for key in summary["affected_drug_keys"])
            or not isinstance(summary.get("uncomparable_reasons"), list)):
        raise InvalidFields(["grouped_changes"])
    for group in grouped["groups"]:
        if not isinstance(group, dict) or not isinstance(group.get("items"), list):
            raise InvalidFields(["grouped_changes"])
    if not all(isinstance(item, dict) for group in grouped["groups"] for item in group["items"]):
        raise InvalidFields(["grouped_changes"])
    if not all(isinstance(item, dict) for item in grouped["uncomparable"]):
        raise InvalidFields(["grouped_changes"])
    if not _visible_nested(grouped, patient_id):
        raise InvalidFields(["grouped_changes"])
    return grouped


def _positions(item, pairs):
    """削除された指示の対象は、一意に対応する今回行に限る。前回のみの薬は別集計。"""
    current = item.get("current_positions") or item.get("positions")
    if current:
        return current
    return [pairs[p] for p in item.get("previous_positions", ()) if p in pairs]


def _mark_timings(mark):
    """前回の指定と今回の指定を分ける。空の指定を行全体の時点に広げない。"""
    for field in mark.get("fields") or ():
        if isinstance(field, dict) and field.get("key") == "timings":
            return _timings(field.get("before")), _timings(field.get("after", field.get("value")))
    return [], _timings(mark.get("timings"))


def _change_rows(current, comparison, pairs):
    """比較の位置と項目だけを使う。原文や確認の内容から変更理由を推定しない。"""
    marks = comparison["marks"]
    for mark in marks["lines"]:
        state = mark["state"]
        if state == "same":
            continue
        fields, _ = _mark_meta(mark)
        before, timings = _mark_timings(mark)
        if state == "added":
            kind = "added"
        elif fields and fields <= _AXES["timing"]:
            kind = "timing"
        elif fields and fields <= _AXES["dose"]:
            kind = "dose"
        elif fields and fields <= _AXES["date"]:
            kind = "date"
        else:
            kind = state if state in ("changed", "uncertain") else "changed"
        yield (mark["position"], kind, fields, before, timings if "timings" in fields or timings else None,
               state == "uncertain", None)

    standalone = comparison.get("standalone_preparation_comparison") or {}
    unavailable = standalone.get("unavailable_collections", ())
    for key, collection in (("groups", "prep_groups"), ("mixes", "mixes")):
        if collection in unavailable:
            continue
        for index, mark in enumerate(marks.get(key, ()), 1):
            if mark["state"] == "same":
                continue
            fields, _ = _mark_meta(mark)
            before, timings = _mark_timings(mark)
            if mark["state"] == "missing":
                timings = before
            elif key == "groups" and mark.get("number"):
                for group in current.get(collection) or ():
                    if group["group_no"] == mark["number"]:
                        timings = _timings(group.get("timings"))
                        break
            for pos in _positions(mark, pairs):
                yield (pos, mark.get("kind") or key, fields, before, timings, mark["state"] == "uncertain", (key, index))

    for key in ("instruction_comparison", "standalone_preparation_comparison"):
        for index, item in enumerate((comparison.get(key) or {}).get("items", ()), 1):
            if item["status"] == "same":
                continue
            axes = set(item.get("changed_axes", ()))
            unknown = item["status"] != "different" or bool(item.get("uncomparable_axes"))
            before = _timings(item.get("before_timings"))
            timings = _timings(item.get("timings"))
            if not item.get("current_positions") and item.get("previous_positions"):
                timings = before
            for pos in _positions(item, pairs):
                yield (pos, item["kind"], axes, before, timings, unknown, (key, index))


def _axes(fields):
    keys = set(fields or ())
    return {axis: sorted(keys & values) for axis, values in _AXES.items() if keys & values}


def _row_ref_data(row):
    line = row["line"]
    return {
        "code_system": line.get("code_system"), "drug_code": line.get("drug_code"),
        "drug_name": line.get("drug_name"), "strength": line.get("strength"),
    }


def _after_ref(pos, row):
    # 指定があるのに該当行がない場合も番号は残す。前回の行から別の薬に結び直さない。
    if pos is None:
        return None
    ref = {"position": pos}
    if row is not None and row["position"] != pos:
        ref["stored_position"] = row["position"]
    return ref


def _draft_record(pid, current, row, pos, inverse, edition, kind, fields, timings):
    slots = _timings(row["line"].get("timings"))
    if timings is not None:
        slots = [slot for slot in slots if slot in timings]
    before = dict(edition, position=inverse[pos]) if pos in inverse else None
    after = _after_ref(pos, row)
    return {
        "patient_id": pid, "source_key": current.get("source_id"),
        "department": current.get("department"), "base_edition": edition, "before_ref": before, "after_ref": after,
        "position": pos, "rp_no": row["rp_no"], "change_kind": kind, "timings": slots,
        "differences": _axes(fields), **_row_ref_data(row),
    }


def _append_unique(records, record):
    key = canonical({k: record.get(k) for k in _UNIQUE_KEYS})
    records.setdefault(key, record)


def _medication_records(pid, current, rows, edition):
    """既存の薬ごとの判断を束ね入力へ写す。relation を change_kind の別名にしない。"""
    records = {}
    raw_items = current.get("medication_changes") or ()
    if not isinstance(raw_items, (list, tuple)):
        raise InvalidFields(["medication_changes"])
    # 転院の記録は次回の確認のためで、服用の変更には数えない。
    for item in dose_changes(raw_items):
        if not isinstance(item, dict):
            raise InvalidFields(["medication_changes"])
        if item.get("relation") == "none" and item.get("confirmation") == "confirmed":
            continue
        pos = item.get("position")
        _chk("position" not in item or _valid_pos(pos), "medication_changes")
        row = rows.get(pos)
        before = item.get("previous") if isinstance(item.get("previous"), dict) else {}
        before_ref = None
        if all(before.get(k) is not None for k in ("prescription_id", "version", "position")):
            before_ref = {k: before.get(k) for k in (
                "prescription_id", "version", "line_id", "origin_position", "stored_position", "position")
                if before.get(k) is not None}
        after_ref = _after_ref(pos, row)
        reason = item.get("evidence") == "change_reason" and positive(item.get("reason_id"))
        record = {
            "patient_id": pid, "source_key": current.get("source_id"),
            "department": current.get("department"), "base_edition": edition, "before_ref": before_ref,
            "after_ref": after_ref, "position": pos if row is not None else None,
            "rp_no": row["rp_no"] if row is not None else None,
            "change_kind": None, "relation": item.get("relation"), "role": item.get("role"),
            "timings": _timings(item.get("timings") or (row and row["line"].get("timings"))),
            "effective_period": {k: item.get(k) for k in ("starts_on", "first_timing", "ends_on", "last_timing")
                                 if item.get(k) is not None},
            "confirmation": item.get("confirmation"),
            "differences": {"input_required": [item["pending_reason"]]}
            if item.get("confirmation") != "confirmed" and isinstance(item.get("pending_reason"), str) else {},
            **(_row_ref_data(row) if row is not None else {}),
        }
        if reason:
            record.update(instruction_id=item["reason_id"], instruction_version=item.get("reason_version"),
                          origin_kind="change_reason")
        _append_unique(records, record)
    return records


def _instruction_period(current, change):
    """同じ薬と時点に複数の指示があるため、比較済みの今回の指示番号を使う。"""
    number = change.get("current_number")
    instructions = current.get("instructions") or ()
    if not positive(number) or number > len(instructions):
        return {}
    instruction = instructions[number - 1]
    if instruction.get("kind") != change["kind"]:
        return {}
    return {key: instruction[key] for key in ("starts_on", "ends_on") if instruction.get(key)}


def _draft_groups(pid, current, comparison, entry, rows, pairs):
    """未保存の今回版や指示IDは作らず、同じ比較明細の差だけをまとめる。"""
    previous = comparison.get("previous")
    edition = _edition(previous)
    state = _cmp_state(comparison)
    marks = comparison.get("marks") or {}
    if (not edition or entry["status"] != "ready" or state not in ("ok", "ready")
            or not isinstance(marks.get("lines"), (tuple, list))):
        return group_change_records(pid, [], comparison_status="unavailable",
                                    comparison_reason=state or entry["status"])
    inverse = {c: p for p, c in pairs.items()}
    records = _medication_records(pid, current, rows, edition)
    previous_slots = {}
    for pos, kind, fields, before, timings, unknown, item in _change_rows(current, comparison, pairs):
        if pos not in rows:
            continue
        record = _draft_record(pid, current, rows[pos], pos, inverse, edition, kind, fields, timings)
        if item:
            # 同じ薬・同じ時点でも、単独の印と追加指示は別の変更。今回の比較内だけで識別する。
            record["comparison_item"] = item
            collection, number = item
            if collection == "instruction_comparison" and not unknown:
                change = comparison[collection]["items"][number - 1]
                if period := _instruction_period(current, change):
                    record["effective_period"] = period
        if before and not unknown and pos in inverse:
            previous_slots[item, pos] = [slot for slot in before if slot in SLOTS]
        if unknown:
            record["status"] = "undecidable"
        _append_unique(records, record)
    # 欠落した比較結果や前回だけの薬を「変更なし」の根拠にしない。
    status = "ready"
    if not records and (entry["previous_only"]["total_count"] or comparison.get("differences")
                        or set(inverse) != set(rows)):
        status = "uncomparable"
    source = current.get("source_id")
    grouped = group_change_records(pid, list(records.values()), expected_base_edition=edition, comparison_status=status,
                                   expected_source_key=source if positive(source) else None, draft_comparison=True)
    # 前回の時点は照合できた明細にだけ付け、今回の集計や移動先には使わない。
    for group in grouped["groups"]:
        ref = group.get("comparison_item")
        key = (ref["collection"], ref["number"]) if ref else None
        if not key and not group.get("change_kind"):
            continue
        for detail in group["items"]:
            if slots := previous_slots.get((key, detail["after_ref"]["position"])):
                detail["before_timings"] = slots
    return grouped


def _coerce_grouped(pid, current, comparison, entry, rows, pairs, change_records, grouped_changes, grouping_options):
    if grouped_changes is not None:
        if change_records is not None or grouping_options is not None:
            raise InvalidFields(["change_records", "grouped_changes"])
        return _strip_patient(_validate_grouped(deepcopy(grouped_changes), pid))
    options = _grouping_options(grouping_options)
    selection = current.get("selection")
    if change_records is None and grouping_options is None and isinstance(selection, dict) and comparison is selection:
        return _strip_patient(_draft_groups(pid, current, comparison, entry, rows, pairs))
    if change_records is None:
        change_records = []
    _chk(isinstance(change_records, (list, tuple)), "change_records")
    if not change_records and "comparison_status" not in options:
        # 明細が来ないことは「変更なし」の根拠にならない。呼出漏れと無変更を分ける。
        options.update(comparison_status="unavailable", comparison_reason="missing_change_records")
    if edition := _edition((comparison or {}).get("previous")):
        options.setdefault("expected_base_edition", edition)
    return _strip_patient(group_change_records(pid, change_records, **options))


def _indexes(rows):
    by_position = {row["position"]: row for row in rows.values() if _valid_pos(row["position"])}
    by_line_id = {}
    for row in rows.values():
        ident = row["line"].get("line_id") or row["line"].get("row_key")
        if ident is None:
            continue
        if ident in by_line_id:
            by_line_id[ident] = None
        else:
            by_line_id[ident] = row
    return by_position, by_line_id


def _previous_source(ref, previous):
    """比較元と厳密に同じ処方・版だけを使う。欠けた版やIDを推測で補わない。"""
    if not isinstance(ref, dict) or not _valid_pos(ref.get("position")):
        return None, False
    rx_id, version = ref.get("prescription_id"), ref.get("version")
    if rx_id is None and version is None:
        return None, False
    if not isinstance(previous, dict):
        return None, True
    if rx_id != previous.get("prescription_id") or version != previous.get("version"):
        return None, True
    source = {"prescription_id": rx_id, "version": version, "position": ref["position"]}
    if _valid_pos(ref.get("stored_position")):
        source["stored_position"] = ref["stored_position"]
    return source, False


def _current_input_edition(current):
    if not isinstance(current, dict):
        return None
    direct = _edition(current.get("current_edition"))
    if direct is not None:
        return direct
    rx_id = current.get("current_prescription_id", current.get("prescription_id"))
    version = current.get("current_version", current.get("version"))
    return _edition({"prescription_id": rx_id, "version": version})


def _after_edition(after):
    if not isinstance(after, dict):
        return None, False
    if after.get("prescription_id") is None and after.get("version") is None:
        return None, False
    edition = _edition(after)
    return edition, edition is None


def _current_ref_mismatch(group, item, current_edition):
    after = item.get("after_ref") if isinstance(item.get("after_ref"), dict) else None
    after_edition, bad_after = _after_edition(after)
    group_edition, bad_group = None, False
    if group is not None and group.get("current_edition") is not None:
        group_edition = _edition(group.get("current_edition"))
        bad_group = group_edition is None
    editions = [edition for edition in (group_edition, after_edition) if edition is not None]
    incompatible = len(editions) == 2 and editions[0] != editions[1]
    wrong_input = (current_edition is not None
                   and any(edition != current_edition for edition in editions))
    return bad_after or bad_group or incompatible or wrong_input


def _match_current(item, rows, by_position, by_line_id, pairs, *, allow_before):
    after = item.get("after_ref") if isinstance(item.get("after_ref"), dict) else None
    candidates, conflict, has_locator = [], False, False
    if after:
        value = after.get("position")
        if value is not None:
            has_locator = True
            if not _valid_pos(value):
                conflict = True
            else:
                ordinal = rows.get(value)
                if ordinal is None:
                    conflict = True
                elif all(ordinal["idx"] != old["idx"] for old in candidates):
                    candidates.append(ordinal)
        value = after.get("stored_position")
        if value is not None:
            has_locator = True
            row = by_position.get(value) if _valid_pos(value) else None
            if row is None:
                conflict = True
            elif all(row["idx"] != old["idx"] for old in candidates):
                candidates.append(row)
        if after.get("line_id") is not None:
            has_locator = True
            ident = after["line_id"]
            if ident not in by_line_id:
                conflict = True
            else:
                row = by_line_id[ident]
                if row is None:
                    conflict = True
                elif all(row["idx"] != old["idx"] for old in candidates):
                    candidates.append(row)
    unique = {row["idx"]: row for row in candidates}
    if conflict or len(unique) > 1:
        return None, "conflicting"
    if unique:
        return next(iter(unique.values())), "current_line"
    if has_locator:
        return None, "unmatched"
    before = item.get("before_ref") if isinstance(item.get("before_ref"), dict) else None
    previous_position = before.get("position") if before else None
    if allow_before and _valid_pos(previous_position) and (ordinal := pairs.get(previous_position)) in rows:
        return rows[ordinal], "current_line"
    return None, "unmatched"


def _bucket_refs(entry):
    result = {}
    references = entry.get("references") if isinstance(entry.get("references"), dict) else {}
    for bucket in _DISPENSING:
        for ref in references.get(bucket) or ():
            if isinstance(ref, dict) and _valid_pos(ref.get("position")):
                result[ref["position"]] = ref
    return result


def _source_key(source):
    return canonical({"prescription_id": str(source["prescription_id"]),
                      "version": source["version"], "position": source["position"]})


def _previous_only_index(entry):
    result = {}
    references = entry.get("references") if isinstance(entry.get("references"), dict) else {}
    for bucket, state in _PREVIOUS_ONLY.items():
        for ref in references.get(bucket) or ():
            source = ref.get("source") if isinstance(ref, dict) else None
            if isinstance(source, dict) and all(key in source for key in ("prescription_id", "version", "position")):
                result[_source_key(source)] = {"source": deepcopy(source), "state": state, "reference": ref}
    return result


def _references(entry, grouped, rows, pairs, comparison, current_edition):
    previous = comparison.get("previous") if isinstance(comparison, dict) else None
    by_position, by_line_id = _indexes(rows)
    current_refs = _bucket_refs(entry)
    previous_only = _previous_only_index(entry)
    work = [(group, item) for group in grouped["groups"] for item in group["items"]]
    work.extend((None, item) for item in grouped["uncomparable"] if item.get("before_ref") or item.get("after_ref"))
    refs = []
    for number, (group, item) in enumerate(work, 1):
        before = item.get("before_ref") if isinstance(item.get("before_ref"), dict) else None
        previous_source, edition_mismatch = _previous_source(before, previous)
        current_mismatch = _current_ref_mismatch(group, item, current_edition)
        row, status = ((None, "conflicting") if edition_mismatch or current_mismatch else _match_current(
            item, rows, by_position, by_line_id, pairs, allow_before=previous_source is not None))
        previous_state = None
        old_ref = None
        if previous_source is not None:
            key = _source_key(previous_source)
            if key in previous_only:
                previous_state = previous_only[key]["state"]
                previous_source = deepcopy(previous_only[key]["source"])
                old_ref = previous_only[key]["reference"]
        if edition_mismatch:
            previous_source = None
        elif row is None and previous_state is not None:
            status = "previous_only"
        elif row is not None and previous_state is not None:
            status = "conflicting"
        current_ref = current_refs.get(row["position"]) if row else None
        bucket = (current_ref or {}).get("bucket") if row else (
            "previous_only_omitted" if previous_state == "not_in_current"
            else "previous_only_uncertain" if previous_state == "uncertain_match" else None)
        refs.append({
            "reference_id": f"cr-{number}", "group_key": group.get("group_key") if group else None,
            "unit_kind": group.get("unit_kind") if group else "uncomparable",
            **({k: _strip_patient(item.get(k)) for k in ("comparison_item", "change_kind")}
               if group is None and item.get("comparison_item") else {}),
            **{k: _strip_patient(item.get(k)) for k in (
                "stable_key", "drug_key", "rp_no", "instruction_ref", "before_ref", "after_ref")},
            **({"before_timings": _timings(item["before_timings"])} if item.get("before_timings") else {}),
            "timings": _timings(item.get("timings")), "diff_axes": sorted(item.get("diff_axes") or ()),
            "basis_kinds": list((current_ref or old_ref or {}).get("basis_kinds") or ()),
            "current_position": row["position"] if row else None,
            "current_comparison_position": row["idx"] if row else None,
            "previous_source": previous_source, "dispensing_bucket": bucket, "match_status": status,
        })
    return refs, previous_only


def _reverse_index(references, previous_only):
    current = {}
    previous = {key: {"source": deepcopy(value["source"]), "previous_only_state": value["state"], "reference_ids": []}
                for key, value in previous_only.items()}
    timings = {}
    for ref in references:
        ref_id = ref["reference_id"]
        if ref["current_position"] is not None:
            pos = (ref["current_comparison_position"], ref["current_position"])
            current.setdefault(pos, [])
            if ref_id not in current[pos]:
                current[pos].append(ref_id)
        if source := ref["previous_source"]:
            key = _source_key(source)
            slot = previous.setdefault(key, {"source": deepcopy(source), "previous_only_state": None,
                                             "reference_ids": []})
            if ref_id not in slot["reference_ids"]:
                slot["reference_ids"].append(ref_id)
        if ref["unit_kind"] != "uncomparable":
            for slot_name in ref["timings"]:
                timings.setdefault(slot_name, [])
                if ref_id not in timings[slot_name]:
                    timings[slot_name].append(ref_id)
    return {
        "current_lines": [dict(comparison_position=i, position=p, reference_ids=ids)
                          for (i, p), ids in sorted(current.items())],
        "previous_lines": [value for _, value in sorted(previous.items(), key=lambda item: item[0])],
        "timings": [dict(timing=t, reference_ids=timings[t]) for t in sorted(
            timings, key=lambda value: (_SLOT_ORDER.get(value, len(SLOTS)), value))],
    }


def _counts_consistent(entry, grouped, references):
    dispensing = entry.get("dispensing") or {}
    previous = entry.get("previous_only") or {}
    summary = grouped.get("summary") or {}
    bucket_count = sum(len((entry.get("references") or {}).get(key) or ()) for key in _DISPENSING)
    keys = summary.get("affected_drug_keys")
    ref_keys = {ref.get("drug_key") for ref in references if ref.get("unit_kind") != "uncomparable"}
    ref_keys.discard(None)
    groups = grouped.get("groups") or []
    counts = [summary.get(k) for k in ("instruction_count", "diff_count", "total_change_units")]
    fetch_count = summary.get("comparison_fetch_count")
    return all((
        bucket_count == dispensing.get("total_drugs"),
        previous.get("total_count") == (previous.get("omitted_count") or 0) + (previous.get("uncertain_count") or 0),
        isinstance(keys, list) and len(keys) == len(set(keys)) == summary.get("affected_drug_count"),
        set(keys or ()) == ref_keys,
        all(type(count) is int and count >= 0 for count in counts),
        summary["instruction_count"] + summary["diff_count"] == summary["total_change_units"],
        summary["total_change_units"] == len(groups),
        sum(1 for group in groups if group.get("unit_kind") == "instruction") == summary["instruction_count"],
        sum(1 for group in groups if group.get("unit_kind") == "diff") == summary["diff_count"],
        summary.get("uncomparable_count") == len(grouped.get("uncomparable") or ()),
        set(summary.get("uncomparable_reasons") or ())
        == {item.get("reason") for item in grouped.get("uncomparable") or ()},
        grouped.get("status") != "no_change" or grouped.get("no_change_confirmed") is True,
        type(fetch_count) is int and fetch_count >= 0,
    ))


def _counts(entry, grouped, references, reverse):
    dispensing = entry.get("dispensing") or {}
    previous = entry.get("previous_only") or {}
    summary = grouped.get("summary") or {}
    ready = entry.get("status") == "ready" and bool(dispensing)
    known = ready and grouped.get("status") in ("ready", "partial", "no_change")
    result = {k: dispensing.get(k) for k in (
        "total_drugs", "same_count", "changed_count", "new_only_count", "uncomparable_count")}
    result.update({f"previous_only_{k}_count": previous.get(f"{k}_count") if ready else None
                   for k in ("total", "omitted", "uncertain")})
    result.update({k: summary.get(k) if known else None for k in (
        "instruction_count", "diff_count", "total_change_units", "affected_drug_count")})
    result.update(
        affected_timing_count=len(reverse["timings"]) if known else None,
        comparison_fetch_count=summary.get("comparison_fetch_count") if known else None,
        counts_consistent=_counts_consistent(entry, grouped, references) if known else None,
    )
    return result


def _empty_counts():
    return {
        "total_drugs": None, "same_count": None, "changed_count": None, "new_only_count": None,
        "uncomparable_count": None, "previous_only_total_count": None, "previous_only_omitted_count": None,
        "previous_only_uncertain_count": None, "instruction_count": None, "diff_count": None,
        "total_change_units": None, "affected_drug_count": None, "affected_timing_count": None,
        "comparison_fetch_count": None, "counts_consistent": None,
    }


def summarize_change_comparison(current, *, patient_id, comparison=None, continuation=None, carryover=None,
                                missing_inputs=None, change_records=None, grouped_changes=None, grouping_options=None,
                                disabled=False):
    """同じ比較結果を使い、今回の行・前回の版と行・服用時点から理由を逆引きできるようにする。

    `before_ref.position`/`after_ref.position` は、それぞれ現行 comparison の前回側・今回側の配列順として
    解釈する。今回側の保存ID・版をここで作らず、証明できない変更は #1804 の独立差分のまま保持する。
    """
    pid = _ident(patient_id)
    _chk(pid is not None, "patient_id")
    _chk(type(disabled) is bool, "disabled")
    if not isinstance(current, dict) and not (disabled and current is None):
        raise InvalidFields(["current"])
    if isinstance(current, dict) and not _in_scope(current, pid):
        raise InvalidFields(["current"])
    if comparison is None:
        comparison = current.get("selection") if isinstance(current, dict) else None
    if isinstance(comparison, dict) and (
            not _in_scope(comparison, pid)
            or isinstance(comparison.get("previous"), dict) and not _in_scope(comparison["previous"], pid)):
        comparison = {"state": "not_fetched"}
    entry = summarize_entry(current, comparison=comparison, continuation=continuation, carryover=carryover,
                            missing_inputs=missing_inputs, disabled=disabled)
    if disabled:
        return dict(entry, grouped_changes=None, change_references=[], change_navigation=comparison_destinations([]),
                    reverse_index={"current_lines": [], "previous_lines": [], "timings": []},
                    change_summary=_empty_counts())
    rows = {i: row for i, row in _rows(current).items() if row["drug_name"] != ""}
    pairs, _ = _line_pairs(comparison or {}, rows)
    grouped = _coerce_grouped(pid, current, comparison or {}, entry, rows, pairs,
                              change_records, grouped_changes, grouping_options)
    comparison_state = _cmp_state(comparison or {})
    # 下書きの中止・休止は前回の行だけを指す。今回行への逆引きは明示の比較資料に限る。
    reference_rows = rows
    reference_pairs = pairs if change_records is not None or grouped_changes is not None else {}
    if comparison_state in _FETCH_STATES or entry.get("status") in _FETCH_STATES:
        reference_rows, reference_pairs = {}, {}
    refs, previous_only = _references(entry, grouped, reference_rows, reference_pairs, comparison or {},
                                      _current_input_edition(current))
    reverse = _reverse_index(refs, previous_only)
    return dict(entry, grouped_changes=grouped, change_references=refs, reverse_index=reverse,
                change_navigation=comparison_destinations(refs),
                change_summary=_counts(entry, grouped, refs, reverse))
