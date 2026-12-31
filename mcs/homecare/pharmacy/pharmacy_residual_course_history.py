"""照会後に同じ処方を訂正した薬だけ、薬剤師が選んだ服用全体と今回分を監査記録から読み直す。"""
from mcs_util import positive
import pharmacy_paper_lifecycle as paper_lifecycle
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


def _replaced(selected, number, closed_at, days):
    """撤回・却下以後、元の日数から選び直した場合だけ、古い回答による保留を外す。"""
    if closed_at is None or number not in selected or not positive(days):
        return False
    version, original_days = selected[number]
    return version >= closed_at and original_days == days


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


def _split_rows(rx, history, first, split, reduced, closed_at, selected):
    """自由文の照会でも、訂正で明示した元行を後の別の薬の訂正まで広げない。"""
    before = history.get(first - 1, {}).get("lines", [])
    after = history[first]["lines"]
    for entry in split["days_by_line"]:
        pos = entry.get("position") if isinstance(entry, dict) else None
        if not positive(pos):
            continue
        if pos <= len(before):
            source = before[pos - 1]
        else:
            # 送信版の欠落時には訂正時の行で保留先だけを特定する。
            trace = _one(split.get("trace"), "old_line", pos)
            dest = trace and trace.get("line_no")
            if not positive(dest) or dest > len(after):
                continue
            source = after[dest - 1]
        key = prescriptions._period_product(source)
        # 薬名やコードを直した行も保留の対象にする。選択の引継ぎは _retained で別に確かめる。
        days = source.get("days") if pos <= len(before) and closed_at is not None else None
        for number, line in enumerate(rx["lines"], 1):
            if prescriptions._period_product(line) != key and pos not in reduced.get(number, {}):
                # 当時の行を分離先でしか確認できない場合も、同じ製品の屋号変更で保留を外さない。
                if pos <= len(before):
                    continue
                relation = paper_lifecycle._product_code_relation(line, source)
                if relation is False or relation is None and prescriptions._period_name(line) != prescriptions._period_name(source):
                    continue
            # 元の日数に戻した行だけ保留を外す。再度短くした行は新しい選択が必要。
            if positive(days) and (line.get("days") == days or _replaced(selected, number, closed_at, days)):
                continue
            yield number, pos


def split_for(inquiry, history):
    """送信時の処方の次の版で、この照会を基に日数を訂正した記録だけを返す。"""
    split = history.get(inquiry["sent_prescription_version"] + 1, {}).get("rp_split")
    if (isinstance(split, dict) and split.get("inquiry_id") == inquiry["inquiry_id"]
            and isinstance(split.get("days_by_line"), list) and split["days_by_line"]):
        return split
    return None


def decisions(rx, inquiry, history, courses, reduced, selected, *, split, reflected=(), closed_at=None):
    """照会の反映と訂正時の期間選択は別の操作。どちらも他の行や別の処方には引き継がない。"""
    first = inquiry["sent_prescription_version"] + 1
    closed = inquiry["status"] in ("withdrawn", "rejected")
    results = {}
    if split:
        results = {n: _selection(rx, inquiry, history, first, split, pos, n, courses[n - 1].effective, reflected)
                   for n, pos in _split_rows(rx, history, first, split, reduced, closed_at, selected)}
    if closed:
        # 分離で指定しなかった薬を後で通常訂正した場合も、同じ手持ちを二度引かない。
        for n, sources in reduced.items():
            original_days = next(iter(sources.values())) if len(sources) == 1 else None
            if n not in results and not _replaced(selected, n, closed_at, original_days):
                results[n] = _review(inquiry, "answer_changed")
    elif not split:
        results = {n: _review(inquiry, "course_unselected") for n in reduced}
    for number, decision in results.items():
        course = courses[number - 1]
        course.course_decision = decision if course.course_decision is None else _review(inquiry, "inquiry_conflict")
        if course.course_decision["status"] == "selected":
            original = history[first - 1]["lines"][decision["original_position"] - 1]
            selected[number] = first - 1, original["days"]
