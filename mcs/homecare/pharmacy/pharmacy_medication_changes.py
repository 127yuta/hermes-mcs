"""処方の版に属する薬ごとの扱い。入力時の参照、確認、訂正と撤回を同じ取引で検査する。"""
from __future__ import annotations

from collections import Counter

from homecare_auth import require_level
from homecare_records import InvalidFields, calendar_date, qualifications
from homecare_store import Conflict, in_values
from mcs_util import canonical, positive
import pharmacy_instructions as instructions
from pharmacy_paper_lifecycle import registered_codes, traced_lines
import pharmacy_staff

SLOTS = ("waking", "morning", "noon", "evening", "bedtime")
_ROLES = ("continue", "new", "temporary", "bridge", "unknown")
_STOP = ("stop", "hold")
_RELATIONS = ("none", "add", "total", "replace", "switch", *_STOP, "resume", "unknown")
_FIELDS = {"role", "relation", "position", "previous", "timings", "starts_on", "first_timing", "ends_on",
           "last_timing", "evidence", "reason_id", "reason_version", "confirmation", "pending_reason"}
INPUTS = ("medication_changes", "medication_withdrawals", "regular_copy")


def _clinical(values):
    items = values.get("medication_changes")
    return values.get("medication_withdrawals") or isinstance(items, list) and any(
        isinstance(item, dict) and (item.get("confirmation") == "confirmed" or item.get("reason_id"))
        for item in items)


def check_writer(db, values, ctx, *, preview=False):
    """登録と受領済みの再送で同じ権限を求める。未確定の入力は処方の入力権限で行える。"""
    if isinstance(values, dict) and _clinical(values):
        if (not positive(ctx.staff_id) or not preview and ctx.actor != ctx.staff_id
                or (ctx.actor_context or {}).get("auth_method") != "session"):
            raise ValueError("auth_required")
        pharmacy_staff.require_pharmacist(db, ctx.staff_id, ctx.registry)


def load_courses(db, patient, ids):
    """同じ患者の処方だけを照合する。患者を取り違えた処方は参照させない。"""
    import pharmacy_prescriptions as prescriptions

    if not ids:
        return {}
    marks, args = in_values(sorted(ids))
    keys = {row[0] for row in db.execute(
        f"SELECT prescription_id FROM pharmacy_prescriptions WHERE patient_id=? AND prescription_id IN ({marks}) "
        "AND void_kind IS NOT 'wrong_patient'", (patient, *args))}
    return prescriptions.courses_by_id(db, keys, positions=True)


def recheck_receipt(db, record, *, regular):
    """既に保存した回答でも、ほかの処方の訂正や根拠の撤回を見落とさない。"""
    items = record.get("medication_changes", ())
    previous = {(ref["prescription_id"], ref["version"]) for item in items
                if "prescription_id" in (ref := item.get("previous", {}))}
    if regular:
        previous.add((record["copied_from"], record["copy_origin"]["source_version"]))
    if previous:
        marks, args = in_values(sorted({key for key, _ in previous}))
        live = db.execute(f"SELECT prescription_id,version FROM pharmacy_prescriptions WHERE patient_id=? "
                          f"AND prescription_id IN ({marks}) AND voided_at IS NULL", (record["patient_id"], *args))
        if {tuple(row) for row in live} != previous:
            raise Conflict("version_conflict")
    if _stale_reason(db, record):
        raise Conflict("version_conflict")


def _stale_reason(db, record):
    """保存後に根拠が変わった薬の変更番号を返す。旧行だけの中止・休止も含む。"""
    from pharmacy_change_reasons import medication_evidence

    items = record.get("medication_changes", ())
    reasons = medication_evidence(db, record["patient_id"], {item["reason_id"] for item in items if "reason_id" in item})
    return next((n for n, item in enumerate(items, 1) if "reason_id" in item
                 and reasons.get(item["reason_id"], {}).get("version") != item["reason_version"]), None)


def source_editions(db, courses, references):
    """旧行の番号は指定された版の表示順。訂正で空いた番号を現行版の行で補わない。"""
    from pharmacy_change_impact import archived_prescriptions

    editions = {}
    for key, version in set(references):
        rx = courses.get(key)
        if not rx:
            continue
        if rx["version"] == version:
            editions[key, version] = rx
        elif version < rx["version"]:
            saved = archived_prescriptions(db, rx, version).get(version)
            if saved and saved.get("voided_at") is None:
                editions[key, version] = saved
    return editions


def product(line):
    """一致しても併用や置換は確定しない。重なりを確認するためのコードだけを返す。"""
    if line.get("code_system") and line.get("drug_code"):
        return line["code_system"], line["drug_code"]
    return None


def _shape(item, field):
    if not isinstance(item, dict) or item.keys() - _FIELDS:
        raise InvalidFields([field])
    relation, status = item.get("relation"), item.get("confirmation")
    if relation not in _RELATIONS or status not in ("confirmed", "pending", "conflict"):
        raise InvalidFields([field])
    previous = item.get("previous")
    if relation in _STOP:
        if "position" in item or "role" in item:
            raise InvalidFields([field])
    elif item.get("role") not in _ROLES or not positive(item.get("position")):
        raise InvalidFields([field])
    if previous is not None:
        if (not isinstance(previous, dict) or previous.keys() not in ({"position"}, {"prescription_id", "version", "position"})
                or not all(positive(value) for value in previous.values())
                or "prescription_id" not in previous and previous["position"] == item.get("position")):
            raise InvalidFields([field + ".previous"])
    elif relation not in ("none", "unknown") or "previous" in item:
        raise InvalidFields([field + ".previous"])
    if relation == "none" and previous and item.get("role") != "continue":
        raise InvalidFields([field + ".relation"])
    start, end = item.get("starts_on"), item.get("ends_on")
    first, last = item.get("first_timing"), item.get("last_timing")
    if (not calendar_date(start) and (status == "confirmed" or "starts_on" in item)
            or "ends_on" in item and (not start or not calendar_date(end) or end < start)
            or "first_timing" in item and (not start or first not in SLOTS)
            or "last_timing" in item and (not end or last not in SLOTS)
            or first and last and start == end and SLOTS.index(first) > SLOTS.index(last)
            or status == "confirmed" and relation == "replace" and not end
            or relation in ("stop", "switch") and end):
        raise InvalidFields([field + ".starts_on"])
    slots = item.get("timings", [])
    if (not isinstance(slots, list) or len(slots) > len(SLOTS)
            or any(slot not in SLOTS for slot in slots) or len(set(slots)) != len(slots)):
        raise InvalidFields([field + ".timings"])
    evidence = item.get("evidence")
    if evidence == "change_reason":
        if not positive(item.get("reason_id")) or not positive(item.get("reason_version")):
            raise InvalidFields([field + ".reason_id"])
    elif evidence not in ("prescription", "unknown") or "reason_id" in item or "reason_version" in item:
        raise InvalidFields([field + ".evidence"])
    if status == "confirmed":
        if "pending_reason" in item or "unknown" in (relation, item.get("role"), evidence):
            raise InvalidFields([field + ".confirmation"])
    elif item.get("pending_reason") not in ("relation", "evidence", "period", "timing", "target", "conflict"):
        raise InvalidFields([field + ".pending_reason"])
    return {**item, "timings": sorted(slots, key=SLOTS.index)}


def _withdrawals(raw, old):
    if not isinstance(raw, list) or len(raw) > len(old):
        raise InvalidFields(["medication_withdrawals"])
    numbers = set()
    for item in raw:
        if (not isinstance(item, dict) or item.keys() != {"number", "reason"} or not positive(item["number"])
                or item["number"] > len(old) or item["number"] in numbers
                or item["reason"] not in ("correction", "withdrawn", "wrong_target")):
            raise InvalidFields(["medication_withdrawals"])
        numbers.add(item["number"])
    return numbers


def _binding(item, keys):
    """行順だけが変わったら同じ明細へ結び直す。用量変更や区別できない行は撤回・再入力する。"""
    bound = dict(item)
    if "position" in item:
        bound["position"] = keys[item["position"] - 1]
    previous = item.get("previous")
    if previous and "prescription_id" not in previous:
        bound["previous"] = {"position": keys[previous["position"] - 1]}
    return canonical(bound)


def _retained(before, items, lines, withdrawals):
    old = before.get("medication_changes", []) if before else []
    removed = _withdrawals(withdrawals, old)
    if not old:
        return set()
    original = instructions.course_line_keys(before["lines"])
    revised = instructions.course_line_keys(lines)
    remaining = Counter(_binding(item, original) for i, item in enumerate(old, 1) if i not in removed)
    retained = set()
    for i, item in enumerate(items):
        binding = _binding(item, revised)
        if remaining[binding]:
            remaining[binding] -= 1
            retained.add(i)
    if any(remaining.values()):
        raise InvalidFields(["medication_withdrawals"])
    return retained


def _retained_rows(editions, before, lines, prep):
    """自処方の旧行が今回も残るかを、並べ替えやRpの振り直しに依存せず照合する。"""
    if not before:
        return {}

    def without_origin_positions(rows):
        return [{key: value for key, value in row.items() if key != "origin_position"} for row in rows]

    def without_portion_codes(rows):
        return [{key: value for key, value in row.items() if key != "portion_codes"} for row in rows]

    def with_registered_codes(rows, origin):
        codes = registered_codes({"lines": rows, "paper_origin": origin})
        return [{**row, "portion_codes": slots} if any(slots) and not row.get("portion_codes") else row
                for row, slots in zip(rows, codes, strict=True)]

    def untraced_paper(origin):
        return bool(origin and "trace" not in origin)

    retained = {}
    positions = {}
    for (key, version), rx in editions.items():
        if key != before["prescription_id"]:
            continue
        source = before if version == before["version"] else rx
        # 初めて変更を指定する場合も、各版に記録された原行で区別する。
        # 対応表のない版に、訂正直前の行番号や複製元の番号を補わない。
        origin = source.get("paper_origin")
        traced = bool(origin and "trace" in origin)
        immediate = version == before["version"]
        mode = "paper" if traced else "correction" if immediate else "untraced"
        if mode not in positions:
            if traced:
                revised = traced_lines(lines, prep.get("paper_origin"))
            elif immediate:
                revised = lines
            else:
                revised = without_origin_positions(lines)
            revised = with_registered_codes(revised, prep.get("paper_origin"))
            positions[mode] = {
                "rows": revised,
                "exact": {identity: pos for pos, identity in enumerate(instructions.course_line_keys(revised), 1)},
                "without_codes": {identity: pos for pos, identity in enumerate(
                    instructions.course_line_keys(without_portion_codes(revised)), 1)},
            }
        original = traced_lines(source["lines"], origin)
        if mode == "untraced":
            original = without_origin_positions(original)
        original = with_registered_codes(original, origin)
        keys = instructions.course_line_keys(original)
        uncoded_keys = instructions.course_line_keys(without_portion_codes(original))
        rows = list(enumerate(zip(original, keys, uncoded_keys, strict=True), 1))
        current = positions[mode]
        exact_matches = {}
        used = set()
        for pos, (_, identity, _) in rows:
            kept = current["exact"].get(identity)
            if kept is not None:
                exact_matches[pos] = kept
                used.add(kept)
        current_paper = untraced_paper(prep.get("paper_origin"))
        for pos, (row, identity, uncoded) in rows:
            kept = exact_matches.get(pos)
            if kept is None and mode == "untraced":
                candidate = current["without_codes"].get(uncoded)
                if candidate is not None and candidate not in used:
                    revised_row = current["rows"][candidate - 1]
                    missing_old = not any(row.get("portion_codes") or ())
                    missing_new = not any(revised_row.get("portion_codes") or ())
                    if ((missing_old or missing_new)
                            and (not missing_old or untraced_paper(origin))
                            and (not missing_new or current_paper)):
                        kept = candidate
                        used.add(candidate)
            if kept is not None:
                retained[key, version, pos] = kept
    return retained


def reference_conflict(field):
    """旧指示・根拠の変更を撮影条件や患者の失効と区別する。受領済みの再送には使わない。"""
    error = Conflict("version_conflict")
    error.fields = [field]
    return error


def _check_reason(item, reason, previous, prior, before, lines, db, field):
    """変更理由は既存の行対と版が一致するときだけ参照する。理由そのものは登録しない。"""
    if item["confirmation"] == "confirmed" and (
            reason["confirmation"] != "confirmed" or reason["reason_kind"] not in ("explicit", "assessment")
            or item["relation"] == "resume" and reason["reason_kind"] != "explicit"):
        raise reference_conflict(field)
    old = None
    if previous and "prescription_id" in previous:
        old = (previous["prescription_id"], previous["version"], prior.get("position", previous["position"]))
    target = (reason["prescription_id"], reason["prescription_version"], reason["position"])
    if item["relation"] in _STOP:
        if target != old or reason["change_kind"] != "stop":
            raise InvalidFields([field])
        return
    if (not before or target[:2] != (before["prescription_id"], before["version"])
            or reason["change_kind"] == "stop" or previous and not old):
        raise InvalidFields([field])
    positions = [row[0] for row in db.execute(
        "SELECT position FROM pharmacy_prescription_lines WHERE prescription_id=? ORDER BY position", (target[0],))]
    prior_key = ((reason["previous_id"], reason["previous_version"], reason["previous_position"])
                 if reason["previous_id"] else None)
    if (old != prior_key or target[2] not in positions or
            instructions.course_line_keys(before["lines"])[positions.index(target[2])]
            != instructions.course_line_keys(lines)[item["position"] - 1]):
        raise InvalidFields([field])


def timings_match(item, targets):
    """対象を絞る時点は各行に共通、絞らない場合の初回・最終はどちらかの行の時点とする。"""
    slots = set(item["timings"])
    boundaries = {item[key] for key in ("first_timing", "last_timing") if key in item}
    if slots:
        return boundaries <= slots and all(slots.issubset(times or ()) for times in targets)
    return not boundaries or boundaries <= set().union(*(times or () for times in targets))


def _check_targets(item, prior, current, field):
    from pharmacy_expected import line_timings

    relation = item["relation"]
    if (relation in ("add", "total", "resume") or relation == "none" and prior) and (
            not product(current) or product(current) != product(prior)):
        raise InvalidFields([field + ".previous"])
    targets = [line for line in (prior, current) if line]
    if any(line.get("unreadable_direction") for line in targets) and item["confirmation"] == "confirmed":
        raise InvalidFields([field + ".previous"])
    if not timings_match(item, (line_timings(line) for line in targets)):
        raise InvalidFields([field + ".timings"])


def bind(db, values, patient, lines, prep, *, actor, before=None, copied=None):
    """プレビューと保存で同じ検査を行い、確認の対象を処方の digest に含める。"""
    if "medication_changes" not in values:
        if "medication_withdrawals" in values:
            raise InvalidFields(["medication_changes"])
        if before and before.get("medication_changes") and (
                any(k in values for k in ("lines", "instructions", "paper_origin"))
                or any(k in values and values[k] != before[k] for k in ("issued_on", "prescription_kind"))):
            raise ValueError("stale_client")
        return
    from pharmacy_change_reasons import medication_evidence

    if actor is not None and _clinical(values):
        require_level("clinical_confirm")
        if pharmacy_staff.PHARMACIST not in qualifications(db, actor):
            raise ValueError("pharmacist_required")
    raw = values["medication_changes"]
    if not isinstance(raw, list) or len(raw) > instructions.MAX_INSTRUCTIONS:
        raise InvalidFields(["medication_changes"])
    items = [_shape(item, f"medication_changes.{i}") for i, item in enumerate(raw, 1)]
    if len(set(map(canonical, items))) != len(items):
        raise InvalidFields(["medication_changes"])
    if copied:
        for item in items:
            if any({**item, "position": None} == {**prior, "position": None}
                   for prior in copied.get("medication_changes", ())):
                raise InvalidFields(["medication_changes"])
    refs = set()
    for item in items:
        previous = item.get("previous", {})
        if "prescription_id" in previous:
            refs.add((previous["prescription_id"], previous["version"]))
        elif previous.get("position", 0) > len(lines):
            raise InvalidFields(["medication_changes.previous"])
        if item.get("position", 0) > len(lines):
            raise InvalidFields(["medication_changes.position"])
    withdrawals = values.get("medication_withdrawals", [])
    retained = _retained(before, items, lines, withdrawals)
    courses = load_courses(db, patient, {key for key, _ in refs})
    editions = source_editions(db, courses, refs)
    retained_rows = _retained_rows(editions, before, lines, prep)
    reasons = medication_evidence(db, patient, {item["reason_id"] for item in items if "reason_id" in item})
    for i, item in enumerate(items):
        field = f"medication_changes.{i + 1}"
        previous = item.get("previous")
        prior = None
        if previous:
            source = lines
            if "prescription_id" in previous:
                key, version = previous["prescription_id"], previous["version"]
                rx = editions.get((key, version))
                if (not rx or courses[key]["voided_at"] is not None or i not in retained
                        and key != (before or {}).get("prescription_id") and courses[key]["version"] != version):
                    raise reference_conflict(field + ".previous")
                # 今回の行自体の訂正は旧版を参照できる。別に残す旧行は今回の表示順で指定する。
                kept = retained_rows.get((key, version, previous["position"]))
                if kept and kept != item.get("position"):
                    raise InvalidFields([field + ".previous"])
                source = rx["lines"]
            if previous["position"] > len(source):
                raise InvalidFields([field + ".previous"])
            prior = source[previous["position"] - 1]
        current = lines[item["position"] - 1] if "position" in item else None
        _check_targets(item, prior, current, field)
        if "reason_id" in item:
            reason = reasons.get(item["reason_id"])
            if not reason or reason["version"] != item["reason_version"]:
                raise reference_conflict(field + ".reason_id")
            if i not in retained:
                _check_reason(item, reason, previous, prior, before, lines, db, field + ".reason_id")
    if items or withdrawals:
        prep["medication_changes"] = items
        if withdrawals:
            prep["medication_withdrawals"] = withdrawals
        if refs:
            prep["medication_versions"] = sorted((key, course["version"]) for key, course in courses.items())
