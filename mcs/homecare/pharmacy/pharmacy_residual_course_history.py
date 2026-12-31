"""照会後に同じ処方を訂正した薬だけ、薬剤師が選んだ服用全体と今回分を監査記録から読み直す。"""
from mcs_util import positive
import pharmacy_prescriptions as prescriptions
import pharmacy_residual_proposal as proposals
import pharmacy_residual_regimen as regimen


def _review(inquiry, reason, position=None):
    return dict(status="review", reason=reason, action=None, inquiry_id=inquiry["inquiry_id"],
                inquiry_version=inquiry["version"], original_position=position,
                item_key=None, item_version=None, course=None, supply=None)


def _one(entries, key, number):
    if not isinstance(entries, list):
        return None
    hits = [r for r in entries if isinstance(r, dict) and positive(r.get(key)) and r[key] == number]
    return hits[0] if len(hits) == 1 else None


def _signature(line):
    return (prescriptions._period_product(line), regimen.dosing_course(line), prescriptions._period_dose(line),
            line.get("daily_quantity"), line.get("quantity_unit"), line.get("interval_days"),
            line.get("portion_codes"), line.get("route"), line.get("administration"))


def _period(line):
    return {key: line.get(key) for key in ("started_on", "ended_on", "days")}


def _retained(history, rx, first, position, number):
    """行の並び・剤番号を根拠にしない。途中で消えた行や同じ薬の重複も元の選択に結び付けない。"""
    source = history[first]["lines"][position - 1]
    key = prescriptions._period_product(source)
    supply = _period(source)
    signature = _signature(source)
    for version in range(first, rx["version"] + 1):
        record = history.get(version)
        if not record or record.get("voided_at") or record.get("unreadable_targets"):
            return False
        hits = [(n, line) for n, line in enumerate(record["lines"], 1) if prescriptions._period_product(line) == key]
        if len(hits) != 1:
            return False
        pos, line = hits[0]
        if _signature(line) != signature or _period(line) != supply:
            return False
        if version == rx["version"]:
            current = rx["lines"][number - 1]
            return pos == number and _signature(current) == signature and _period(current) == supply
    return False


def _selected(inquiry, choice, version):
    return dict(status="selected", reason=None, inquiry_id=inquiry["inquiry_id"], inquiry_version=version,
                **{key: choice.get(key) for key in ("original_position", "action", "item_key", "item_version",
                                                    "course", "supply")})


def _verified(inquiry, original, saved, split, position, choice, effective):
    version = split.get("expected_version")
    entry = _one(split.get("days_by_line"), "position", position)
    action = choice.get("action")
    if (not entry or entry.get("course_action") != action or action not in ("shorten", "residual_first")
            or not positive(version) or not positive(entry.get("days")) or entry["days"] != saved.get("days")
            or _signature(original) != _signature(saved) or split.get("prescription_version") != inquiry["sent_prescription_version"]):
        return False
    periods = proposals.periods(original.get("started_on"), original.get("ended_on"),
                                original.get("days"), entry["days"]).get(action)
    if not periods or _period(saved) != periods["supply"] or any(choice.get(k) != v for k, v in periods.items()):
        return False
    if action == "residual_first" and (not choice.get("item_key") or not positive(choice.get("item_version"))
                                       or choice.get("on_hand_days") != original["days"] - entry["days"]):
        return False
    if effective.get("conflict") or effective.get("effective_prescription_id") != inquiry["prescription_id"]:
        return False
    if inquiry["status"] == "sent":
        return inquiry["version"] == version and effective.get("applied_inquiry_id") is None
    return (inquiry["status"] in ("partial", "reflected") and inquiry["version"] == version + 1
            and inquiry["reflected_prescription_id"] == inquiry["prescription_id"]
            and effective.get("applied_inquiry_id") == inquiry["inquiry_id"])


def decisions(rx, inquiry, history, courses, reduced):
    """照会の反映と訂正時の期間選択は別の操作。どちらも他の行や別の処方には引き継がない。"""
    first = inquiry["sent_prescription_version"] + 1
    original = history.get(first - 1, {}).get("lines", [])
    saved = history.get(first, {})
    split = saved.get("rp_split")
    matching = isinstance(split, dict) and split.get("inquiry_id") == inquiry["inquiry_id"]
    results = {}
    if matching and isinstance(split.get("course_decisions"), list):
        for choice in split["course_decisions"]:
            pos = choice.get("original_position") if isinstance(choice, dict) else None
            if not positive(pos) or pos > len(original):
                continue
            source = original[pos - 1]
            trace = _one(split.get("trace"), "old_line", pos)
            dest = trace and trace.get("line_no")
            for number, current in enumerate(rx["lines"], 1):
                if prescriptions._period_product(current) != prescriptions._period_product(source):
                    continue
                results[number] = _review(inquiry, "course_changed", pos)
                if (not positive(dest) or dest > len(saved["lines"])
                        or _one(split["trace"], "line_no", dest) != trace
                        or _one(split["course_decisions"], "original_position", pos) != choice
                        or not _retained(history, rx, first, dest, number)):
                    continue
                effective = courses[number - 1].effective
                if _verified(inquiry, source, saved["lines"][dest - 1], split, pos, choice, effective):
                    results[number] = _selected(inquiry, choice, split["expected_version"])
                else:
                    results[number] = _review(inquiry, "answer_changed", pos)
    if matching or inquiry["status"] in ("sent", "partial", "reflected"):
        for number in reduced:
            results.setdefault(number, _review(inquiry, "course_unselected"))
    for number, decision in results.items():
        course = courses[number - 1]
        course.course_decision = decision if course.course_decision is None else _review(inquiry, "inquiry_conflict")
