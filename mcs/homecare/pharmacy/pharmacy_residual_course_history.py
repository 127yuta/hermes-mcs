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


def _verified(inquiry, original, saved, split, position, choice, effective, reflected):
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
            and (effective.get("applied_inquiry_id") == inquiry["inquiry_id"]
                 or effective.get("applied_inquiry_id") is None and position in reflected))


def closure_version(rx, history, inquiry, event_id, saved):
    """撤回・却下の時点で有効だった処方の版を、同時刻でも監査の記録順から特定する。"""
    fields = ("patient_id", "inquiry_id", "version", "status", "prescription_id", "sent_prescription_version",
              "answered_at", "answer", "answer_source", "target_drug")
    if any(saved.get(key) != inquiry[key] for key in fields):
        return None
    previous, closed_at = 0, None
    for version in range(inquiry["sent_prescription_version"], rx["version"] + 1):
        current = history.get(version, {}).get("_event_id")
        if not current or current <= previous:
            return None
        if current > event_id:
            break
        previous, closed_at = current, version
    return closed_at


def _restored(history, closed_at, original):
    """終了時に元のままだった薬や、その後に元に戻した薬は次の選択を妨げない。"""
    if closed_at is None:
        return False
    key = prescriptions._period_product(original)
    for version, record in history.items():
        if version < closed_at or record.get("voided_at") or record.get("unreadable_targets"):
            continue
        lines = [line for line in record["lines"] if prescriptions._period_product(line) == key]
        if len(lines) == 1 and _period(lines[0]) == _period(original) and _signature(lines[0]) == _signature(original):
            return True
    return False


def _selection(rx, inquiry, history, first, split, pos, number, effective, reflected):
    """送信時の行と分離先を結べなければ、日付を引き継がずに対象薬だけを保留する。"""
    trace = _one(split.get("trace"), "old_line", pos)
    dest = trace and trace.get("line_no")
    before = history.get(first - 1, {}).get("lines", [])
    after = history[first]["lines"]
    if (pos > len(before) or not positive(dest) or dest > len(after)
            or _one(split["trace"], "line_no", dest) != trace):
        return _review(inquiry, "course_changed", pos)
    choice = _one(split.get("course_decisions"), "original_position", pos)
    if not choice:
        return _review(inquiry, "course_unselected", pos)
    if not _retained(history, rx, first, dest, number):
        return _review(inquiry, "course_changed", pos)
    if not _verified(inquiry, before[pos - 1], after[dest - 1], split, pos, choice, effective, reflected):
        return _review(inquiry, "answer_changed", pos)
    # 現行行は今回分。手持ちを使う日まで遡って、試算・保存と同じ連日条件を再確認する。
    if not proposals.daily_course(rx, number, choice["course"]):
        return _review(inquiry, "course_changed", pos)
    return _selected(inquiry, choice, split["expected_version"])


def _split_rows(rx, history, first, split, closed_at):
    """自由文の照会でも、訂正で明示した元行を後の別の薬の訂正まで広げない。"""
    before = history.get(first - 1, {}).get("lines", [])
    after = history[first]["lines"]
    for entry in split["days_by_line"]:
        pos = entry.get("position") if isinstance(entry, dict) else None
        if not positive(pos):
            continue
        if pos <= len(before):
            source = before[pos - 1]
            if _restored(history, closed_at, source):
                continue
        else:
            # 送信版の欠落時には訂正時の行で保留先だけを特定する。
            trace = _one(split.get("trace"), "old_line", pos)
            dest = trace and trace.get("line_no")
            if not positive(dest) or dest > len(after):
                continue
            source = after[dest - 1]
        for number, line in enumerate(rx["lines"], 1):
            if prescriptions._period_product(line) == prescriptions._period_product(source):
                yield number, pos


def _unrestored(rx, history, first, reduced, closed_at):
    """通常の訂正や訂正版を読めない場合でも、短くなった薬を撤回と同時に再控除しない。"""
    candidates = history.get(first - 1, {}).get("lines", ())
    for number in reduced:
        key = prescriptions._period_product(rx["lines"][number - 1])
        originals = [line for line in candidates if prescriptions._period_product(line) == key]
        if len(originals) != 1 or not _restored(history, closed_at, originals[0]):
            yield number


def decisions(rx, inquiry, history, courses, reduced, *, reflected=(), closed_at=None):
    """照会の反映と訂正時の期間選択は別の操作。どちらも他の行や別の処方には引き継がない。"""
    first = inquiry["sent_prescription_version"] + 1
    split = history.get(first, {}).get("rp_split")
    closed = inquiry["status"] in ("withdrawn", "rejected")
    if (isinstance(split, dict) and split.get("inquiry_id") == inquiry["inquiry_id"]
            and isinstance(split.get("days_by_line"), list) and split["days_by_line"]):
        results = {n: _selection(rx, inquiry, history, first, split, pos, n, courses[n - 1].effective, reflected)
                   for n, pos in _split_rows(rx, history, first, split, closed_at)}
    elif closed:
        results = {n: _review(inquiry, "answer_changed") for n in _unrestored(rx, history, first, reduced, closed_at)}
    else:
        results = {n: _review(inquiry, "course_unselected") for n in reduced}
    for number, decision in results.items():
        course = courses[number - 1]
        course.course_decision = decision if course.course_decision is None else _review(inquiry, "inquiry_conflict")
