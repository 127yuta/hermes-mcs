"""指図の薬剤師用の差分に、原指示と指図作成後に更新された根拠を添える。"""

from homecare_records import calendar_date
from mcs_util import payload_hash, positive
import pharmacy_change_impact as impact
import pharmacy_evidence_snapshot as snapshots
import pharmacy_prescriptions as prescriptions
import pharmacy_regular_history as history
import pharmacy_sources as sources
from pharmacy_staff import PHARMACIST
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
    return valid


def _origin_sources(targets, periods):
    """今回の表示順と、採用した前回版の表示順を軸ごとに対応させる。"""
    for target in targets:
        number = target["line_no"]
        if previous := (target.get("packaging_origin") or {}).get("previous"):
            yield number, "packaging", previous["prescription_id"], previous["version"], previous["position"]
        period = periods[number - 1] if periods else None
        if period and period["origin"] in ("auto", "batch_reference"):
            basis = period["basis"]
            yield number, "dates", basis["previous_prescription_id"], basis["previous_version"], basis["previous_position"]


def _editions(db, patient, series, links):
    """指定された患者の採用元だけを、保存時点と現在の両方で読む。"""
    wanted = {}
    for _, _, pid, version, _ in links:
        wanted[pid] = max(version, wanted.get(pid, 0))
    ids = [h["prescription_id"] for h in prescriptions.history_headers(db, patient)
           if h["prescription_id"] in wanted
           and history.series_key(h["source_key"], h["institution"], h["department"]) == series]
    prior = impact.audit_batch(db, patient, {pid: wanted[pid] for pid in ids})
    current = prescriptions.for_ids(db, ids)
    earlier = {(pid, version): snapshots._edition({"instructions": [], **row})
               for pid, versions in prior.items() for version, row in versions.items()
               if not row.get("voided_at") and not row.get("unreadable_targets")}
    latest = {pid: snapshots._edition({"instructions": [], **row}) for pid, row in current.items()
              if not row.get("voided_at") and not row.get("unreadable_targets")}
    return earlier, latest


def recheck_origins(db, rx, targets, periods, *, actor):
    """両版を閲覧中の薬剤師の範囲で再構成する。登録者が使ったセッションの確認値は参照しない。"""
    for n, target in enumerate(targets):
        period = periods[n] if periods else None
        manual = period and period["origin"] in ("manual", "manual_retype_auto", "cleared")
        target["evidence_recheck"] = dict(packaging="not_recorded", dates="manual" if manual else "not_recorded")
    links = list(_origin_sources(targets, periods))
    for number, axis, *_ in links:
        targets[number - 1]["evidence_recheck"][axis] = "unavailable"
    complete = bool(periods and all(periods))
    if not links:
        return complete
    patient, pid = rx["patient_id"], rx["prescription_id"]
    series = history.series_key(sources.key_of(db, rx), rx["institution"], rx["department"])
    earlier, latest = _editions(db, patient, series, links)
    left, right = [], []
    for number, axis, source, version, position in links:
        old, current = earlier.get((source, version)), latest.get(source)
        target = targets[number - 1]
        if (not old or not current or current[0]["version"] < version
                or position > len(old[1]) or position > len(current[1])):
            complete = False
            target["recheck_points"].append(axis + "_source_unavailable")
            if axis == "packaging":
                target["packaging_origin"] = None
            else:
                target.update(date_origin="unknown_draft", basis_recorded=False)
            continue
        for edition, dest in ((old, left), (current, right)):
            content = snapshots._source_row(edition, position)[axis]
            header = edition[0]
            # 前回の別の薬を訂正して確定が解除されると、日付が同じ薬も自動採用の条件を失う。
            if axis == "dates":
                content = [content, header.get("period_confirmed_at"), header.get("period_confirmed_by")]
            digest = payload_hash([content, header.get("institution"), header.get("department")])
            dest.append(dict(change_id=f"{number}:{axis}", target_ids=[number], axes=[axis], digest=digest))
    # ここでは採用した薬と軸の差だけを照合する。現物や服用時点は個別の読取りで判定する。
    bound = [dict(target_id=n, adopted_sources=["changes"]) for n in range(1, len(targets) + 1)]
    common = dict(patient_id=patient, prescription_id=pid, version=rx["version"], authorized=True,
                  source_in_scope=True, source_key=payload_hash(series), registered=True, fetch_status="ok",
                  staff_id=actor, staff_role=PHARMACIST, targets=bound)
    result = snapshots.compare(dict(common, changes=left), dict(common, changes=right))
    if not result["comparable"]:
        return False
    for change in left:
        number, axis = change["target_ids"][0], change["axes"][0]
        target = targets[number - 1]
        changed = axis in result["targets"][number]["invalidated_axes"]
        target["evidence_recheck"][axis] = "changed" if changed else "unchanged"
        if changed:
            target["recheck_points"].append(axis + "_source_changed")
    return complete
