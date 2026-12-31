"""指図の薬剤師用の差分に、原指示と指図作成後に更新された根拠を添える。"""

from homecare_records import calendar_date
from mcs_util import positive
import pharmacy_dispensing_diff_view as view
import pharmacy_medication_changes as medication
import pharmacy_paper_lifecycle as paper
import pharmacy_regular_continuation as continuation


def _paper_changes(db, rx, targets):
    """元行の照合は登録と同じ規則を使う。照合できない旧行は現在の行番号に割り当てない。"""
    if not rx.get("paper_origin") or rx.get("unreadable_targets"):
        return False
    original = paper.original_paper_origin(db, rx["prescription_id"])
    if (not original or original.get("version") != 1 or original.get("basis") != "rx_original"
            or not original.get("lines")):
        return False
    # recheck_targets の出力位置を表示順に統一する。欠番のある保存位置はここでは使わない。
    lines = [dict(line, position=n) for n, line in enumerate(rx["lines"], 1)]
    comparison = paper.recheck_targets(original, dict(rx, lines=lines))
    complete = True
    for row in comparison["line_changes"]:
        n = row["revised_position"]
        if not positive(n) or n > len(targets):
            complete = False
            continue
        if not row["affects_dispensing"]:
            continue
        target = targets[n - 1]
        # 追加・対応不明の行には、同じ位置にあった別の薬の値を表示しない。
        if row["status"] == "added":
            complete = False
            target["recheck_points"].append("original_line_unmatched")
            continue
        # 自由文、コード、元の値は載せず、正規化後の項目名だけを示す。
        target["original_diff"] = {"fields": [field["field"] for field in row["fields"]],
                                   "original_version": original["version"]}
    return complete and not any(item["affects_dispensing"] for item in comparison["header_changes"])


def _after(when, reference):
    return type(when) in (int, float) and type(reference) in (int, float) and when > reference > 0


def _verified_use(row, order, valid, size):
    n = row.get("line_no")
    if (valid and positive(n) and n <= size and not row.get("unavailable")
            and row.get("prescription_version") == order["current_version"]
            and order.get("current_digest") and row.get("prescription_digest") == order["current_digest"]):
        return row
    linked_no = row.get("linked_line_no")
    if (valid and positive(linked_no) and linked_no <= size and row.get("linked_verified") is True
            and positive(row.get("linked_inquiry_id")) and row.get("prescription_id") != order["prescription_id"]):
        return dict(row, line_no=linked_no)
    return dict(row, line_no=None, unavailable=True)


def _handoff_targets(rx, targets):
    """確認先の手掛かりをこの処方の指示だけから取る。変更のない行や未決の指示に日付を補わず、転院は変更にしない。"""
    changes = {}
    for number, item in enumerate(rx.get("medication_changes") or (), 1):
        if (item.get("confirmation") != "confirmed" or item.get("relation") in (None, "none", "unknown", medication.CARE_TRANSFER)
                or not calendar_date(item.get("starts_on"))):
            continue
        position = item.get("position")
        key = f"line:{position}" if positive(position) else f"change:{number}"
        changes.setdefault(key, set()).add(item["starts_on"])
    roles = continuation._roles(rx)
    unconfirmed = rx.get("prescription_kind") == "regular" and not (
        rx.get("period_confirmed_at") and rx.get("period_confirmed_by"))
    for target in targets:
        key, position = target["target_key"], target["line_no"]
        if len(dates := changes.get(key, ())) == 1:
            target["change_first"] = next(iter(dates))
        if (position and unconfirmed and roles.get(position) not in ("temporary", "bridge")
                and not continuation._non_regular_oral_reason(rx["lines"][position - 1])):
            target["period_unknown"] = True


def attach(db, order, rx, evidence):
    """組立て中の根拠だけを更新する。作業版の固定や、画面で採用した根拠の推定は行わない。"""
    # 中止・休薬の旧包だけを示す change: 行は今回薬に数えない。
    targets = [row for row in evidence["targets"] if row["line_no"] is not None]
    valid = (order.get("status") != "cancelled" and not order.get("stale") and not order.get("voided")
             and not rx.get("voided_at") and not rx.get("unreadable_targets") and not rx.get("superseded_by")
             and order.get("current_version") == rx["version"] and len(targets) == len(rx["lines"])
             and all(positive(row["line_no"]) and row["line_no"] == n and row["target_key"] == f"line:{n}"
                     for n, row in enumerate(targets, 1)))
    if valid:
        _handoff_targets(rx, evidence["targets"])
    if valid and _paper_changes(db, rx, targets):
        evidence["unavailable_sources"] = [k for k in evidence["unavailable_sources"] if k != "original_diff"]
    created = order.get("created_at")
    for row in evidence["inquiries"]:
        if (view._in_scope(row, order) and view.classify_inquiry_status(row) not in ("draft", "unknown")
                and _after(row.get("updated_at"), created)):
            evidence["late_evidence"] = True
    evidence["residual_uses"] = [_verified_use(row, order, valid, len(targets)) for row in evidence["residual_uses"]]
    for use in evidence["residual_uses"]:
        if not view._in_scope(use, order) or not _after(use.get("updated_at"), created):
            continue
        evidence["late_evidence"] = True
        cancelled = use.get("cancelled_at") is not None
        if cancelled:
            evidence["evidence_corrected"] = True
        n = use.get("line_no")
        if n is not None:
            point = "residual_use_cancelled" if cancelled else "residual_use_added"
            points = targets[n - 1]["recheck_points"]
            if point not in points:
                points.append(point)
