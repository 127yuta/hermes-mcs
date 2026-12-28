"""施設の1枚へ載せる処方の変更点（#1184）。決まった比較だけで作り、推論は使わない。

比較相手は処方の詳細・訪問前の1枚と同じ規則（同じ処方元、統合をたどる、臨時は比べない）で決める。
追加指示は処方行の変更点と分け、変更があった種類と前回と比べられない種類を示す。
入居者の数で問い合わせを増やさないため、見出しと処方の本体はまとめて読む。
比べられない処方は「変わりはありません」とせず、確かめるよう書く。
"""
from __future__ import annotations

import pharmacy_copy as copying
import pharmacy_instruction_diff as instruction_diff
import pharmacy_prescriptions as prescriptions

CHECK = "確かめてください。"


def _item(label, value, basis, *, started_on=None, caution=""):
    return {"label": label, "value": value, "started_on": started_on, "caution": caution,
            "basis": [{"kind": "pharmacy.prescription", "id": key} for key in basis]}


def _readable(course):
    return bool(course["lines"]) and all(map(copying.comparable, course["lines"]))


def _changes(rx, previous, generics):
    """Keep the marked differences in order, followed by the separate instruction comparison."""
    label = f"処方の変更点（処方日 {rx['issued_on']}）"
    basis = [rx["prescription_id"], previous["prescription_id"]]
    if rx.get("unreadable_targets") or previous.get("unreadable_targets"):
        prior = f"前回（{previous['issued_on']}）"
        which, other = ("今回", prior) if rx.get("unreadable_targets") else (prior, "今回")
        return [_item(label, f"{which}の処方で指示の対象の薬を特定できず、{other}と比べられません。",
                      basis, caution="原本を確認してください。")]
    if not (_readable(rx) and _readable(previous)):
        return [_item(label, f"読めない行があり、前回（{previous['issued_on']}）の処方と比べられません。", basis,
                      caution=CHECK)]
    comparison = copying.course_details(previous, rx, generics=generics)
    marks = comparison["marks"]
    fewer = copying._comparison_caution(previous, rx)
    items = []
    # The comparison writes one text per mark, in this order.
    for bucket, mark, text in zip(
            [name for name in ("lines", "missing", "groups", "mixes") for _ in marks[name]],
            marks["lines"] + marks["missing"] + marks["groups"] + marks["mixes"],
            comparison["differences"], strict=True):
        started_on, caution = None, ""
        if mark["state"] == "uncertain":
            caution = f"前回の処方との対応を決められません。{CHECK}"
        elif bucket == "missing":
            caution = fewer
        if bucket == "lines":
            started_on = rx["lines"][mark["position"] - 1]["started_on"] or None
            if started_on is None:
                caution += f"開始日の記録がありません。{CHECK if not caution else ''}"
        items.append(_item(label, text, basis, started_on=started_on, caution=caution))
    for notice, uncertain in instruction_diff.prior_notices(comparison):
        items.append(_item(label, notice, basis, caution=CHECK if uncertain else ""))
    return items or [_item(label, f"前回（{previous['issued_on']}）の処方から変わりはありません。", basis)]


def _patient_items(plan, courses, generics):
    current, key, prior, other, temporary = plan
    items = []
    if current is None and not temporary:
        return [_item("処方の変更点", "この日までの処方の登録がありません。", [])]
    if current is not None:
        rx = courses[current["prescription_id"]]
        if prior is not None:
            items = _changes(rx, courses[prior], generics())
        else:
            selection = copying._selection_result(key, None, other)
            caution = "指示の対象の薬を特定できません。原本を確認してください。" if rx.get("unreadable_targets") else CHECK
            items = [_item(f"処方の変更点（処方日 {rx['issued_on']}）", "".join(copying.diff_lines(rx, selection)[1:]),
                           [rx["prescription_id"]], caution=caution)]
    if temporary:
        items.append(_item(f"臨時の処方（処方日 {temporary[-1]['issued_on']}）",
                           f"臨時の処方が{len(temporary)}件あります。前回の処方とは比べていません。",
                           [row["prescription_id"] for row in temporary], caution=CHECK))
    return items


def items(db, patient_ids, day):
    """``{patient_id: [item]}``: what the newest regular prescription issued by ``day`` changed for each patient."""
    plans, wanted = {}, set()
    for patient_id, rows in prescriptions.headers_by_patient(db, patient_ids).items():
        rows = [row for row in rows if row["issued_on"] <= day]
        regular = [row for row in rows if row["prescription_kind"] != "temporary"]
        current = regular[-1] if regular else None
        key = prior = other = None
        if current is not None:
            key, prior, other = prescriptions.comparison_partners(
                rows, {current["prescription_id"]})[current["prescription_id"]]
            wanted.update({current["prescription_id"], prior} - {None})
        temporary = [row for row in rows if row["prescription_kind"] == "temporary"
                     and (current is None or row["issued_on"] >= current["issued_on"])]
        plans[patient_id] = (current, key, prior, other, temporary)
    courses = prescriptions.courses_by_id(db, wanted)
    resolver = []

    def generics():
        # The approved dictionary is opened once, and only when some patient has two prescriptions to compare.
        if not resolver:
            resolver.append(copying.generic_resolver())
        return resolver[0]

    return {patient_id: _patient_items(plan, courses, generics) for patient_id, plan in plans.items()}
