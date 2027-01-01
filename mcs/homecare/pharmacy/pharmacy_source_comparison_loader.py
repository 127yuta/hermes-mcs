"""登録済みの処方と同じ版の照合根拠を、原文を含まない薬ごとの比較に変換する。"""
from contextlib import nullcontext

from homecare_records import record_id
from homecare_store import Conflict, read_snapshot
from mcs_util import payload_hash, positive
import pharmacy_copy as copying
import pharmacy_prescriptions as prescriptions
import pharmacy_regular_history as history
import pharmacy_residual_reconciliation as reconciliation
import pharmacy_source_comparison_view as comparison
import pharmacy_sources as sources
import pharmacy_zero_dispense_review as zero_review


def _reference(rx, source):
    return dict(patient_id=rx["patient_id"], prescription_id=rx["prescription_id"],
                prescription_version=rx["version"], issued_on=rx["issued_on"], source_key=source)


def _values(row, role, ref, values, *, confirmed=True):
    # 日数と回数は異なる指示。紙と保存版の片方にしかない項目も比較に残す。
    for field, unit in (("days", "日分"), ("times", "回"), ("amount", values.get("unit"))):
        if field not in values or values[field] is None and (field != "days" or values.get("times") is not None):
            continue
        row["entries"].append(dict(ref, line_no=row["line_no"], role=role,
                                   field="quantity" if field == "amount" else field,
                                   value=values.get(field), unit=unit, confirmed=confirmed))


def _history(db, rx, source, rows):
    """直前の定期・臨時と選択した複製元に限り、既存の一意な薬の対応を使う。"""
    patient, pid = rx["patient_id"], rx["prescription_id"]
    candidates = {}
    if source is not None:
        for kind in ("regular", "temporary"):
            found = db.execute("""
                SELECT p.prescription_id FROM pharmacy_prescriptions p
                LEFT JOIN pharmacy_rx_sources s USING(source_id)
                WHERE p.patient_id=? AND p.voided_at IS NULL AND p.prescription_kind=?
                  AND COALESCE(s.merged_into,p.source_id)=?
                  AND (p.issued_on,p.prescription_id)<(?,?)
                ORDER BY p.issued_on DESC,p.prescription_id DESC LIMIT 1""",
                               (patient, kind, source, rx["issued_on"], pid)).fetchone()
            if found:
                candidates["previous_" + kind] = found[0]
    origin = rx.get("copy_origin")
    if origin and db.execute("""
            SELECT 1 FROM pharmacy_prescriptions WHERE patient_id=? AND prescription_id=?
            AND version=? AND voided_at IS NULL""",
                             (patient, rx["copied_from"], origin["source_version"])).fetchone():
        candidates["do_source"] = rx["copied_from"]
    if not candidates or copying.comparison_problem(rx):
        return
    current = copying.registered_lines(rx)
    for role, ident in candidates.items():
        previous = prescriptions.prescription(db, ident, for_review=True)
        if copying.comparison_problem(previous):
            continue
        before = copying.registered_lines(previous)
        if role == "do_source":
            editions = history.current_editions(db, rx)
            if not editions:
                continue
            links = history._copied_positions(editions, before, rx, current)
        else:
            links = [pos for pos, _ in history._pairs(before, current)]
        ref = _reference(previous, sources.key_of(db, previous))
        for row, pos in zip(rows, links, strict=True):
            if pos:
                _values(row, role, ref, before[pos - 1])


def _inquiry_ref(db, ref, pid):
    if pid == ref["prescription_id"]:
        return ref
    header = db.execute("""
        SELECT patient_id,prescription_id,version,issued_on,source_id FROM pharmacy_prescriptions
        WHERE patient_id=? AND prescription_id=? AND voided_at IS NULL""", (ref["patient_id"], pid)).fetchone()
    if not header:
        raise Conflict("version_conflict")
    return _reference(header, sources.key_of(db, header))


def _rows(db, rx, source, result):
    basis = result["basis"]
    ref = _reference(rx, source)
    effective = {line["line_key"]: line for line in basis["effective_after_inquiry"]["lines"]}
    plans = {line["line_key"]: line for line in basis["dispensing_plan"]}
    pending = {line["line_key"] for line in result["lines"] if "residual_item_unconfirmed" in line["reasons"]}
    by_key = {}
    # 照会後は剤順が変わり得る。保存位置を持つ元の処方順で組み立てる。
    for line in basis["original_prescription"]["lines"]:
        key = line["line_key"]
        row = dict(line_no=line["position"], drug_name=line["drug_name"], entries=[])
        by_key[key] = row
        paper, eff = line["paper_origin_line"], effective[key]
        if paper:
            _values(row, "paper_qr", ref, paper)
            _values(row, "original", ref, paper)
        elif eff["applied_inquiry_id"]:
            original = _inquiry_ref(db, ref, eff["source_prescription_id"])
            _values(row, "original", original, {k: eff["original_" + k] for k in ("days", "times", "amount", "unit")})
        if eff["applied_inquiry_id"] or eff["conflict"]:
            after = _inquiry_ref(db, ref, eff["effective_prescription_id"])
            _values(row, "effective", after, {"days": None} if eff["conflict"] else eff, confirmed=not eff["conflict"])
            if (eff["applied_inquiry_id"] and not eff["regimen_changed"] and not eff["regimen_unconfirmed"]
                    and positive(eff["original_days"]) and positive(eff["days"]) and eff["days"] < eff["original_days"]):
                _values(row, "supply_reduction", after, {"days": eff["original_days"] - eff["days"]})
        _values(row, "saved", ref, line)
        if paper or eff["applied_inquiry_id"] or eff["conflict"]:
            _values(row, "proposal", ref, plans[key], confirmed=key not in pending and not plans[key]["recheck_required"])
    for book in basis["dispensing_records"]:
        if book["line_key"] in by_key and book["source"] and not book["recheck_required"]:
            _values(by_key[book["line_key"]], "notebook_actual", dict(ref, issued_on=book["dispensed_on"]),
                    {"days": book["days"], "times": book["fields"]["times"]["source"]})
    for use in result["uses"]:
        key = use.get("resolved_line_key") or use["line_key"]
        confirmed = use["state"] == "active" or "resolved_line_key" in use
        if confirmed or (use["state"] == "recheck" and "name_only" in use["reasons"] and key in by_key):
            _values(by_key[key], "residual_applied", ref,
                    {"amount": use["used_quantity"], "unit": use["unit"]}, confirmed=confirmed)
    rows = list(by_key.values())
    _history(db, rx, source, rows)
    return rows


def read(db, params, ctx):
    """本人のセッションで現行版を再読し、表示中に根拠が変わったら比較を閉じる。"""
    session = ctx.actor_context or {}
    actor = session.get("staff_id")
    if session.get("auth_method") != "session" or not positive(actor) or session.get("active", True) is not True:
        raise ValueError("actor_required")
    if (params.get("part") != "source-comparison"
            or params.keys() - {"part", "patient", "id", "version", "revision", "actor"}
            or "actor" in params and record_id(params["actor"]) != actor
            or "revision" in params and not isinstance(params["revision"], str)):
        raise ValueError("bad_request")
    patient, pid, version = (record_id(params.get(k)) for k in ("patient", "id", "version"))
    with nullcontext() if db.in_transaction else read_snapshot(db):
        # 残薬照合で在職、患者範囲、処方の所属・取消・版を検査する。
        result = reconciliation.read(db, patient, pid, actor=actor, allowed=ctx.allowed, expected_version=version)
        rx = prescriptions.prescription(db, pid, for_review=True)
        source = sources.key_of(db, rx)
        rows = _rows(db, rx, source, result)
        followups = zero_review.read(db, patient, pid, version=version, allowed=ctx.allowed)
        revision = payload_hash([result["revision"], rx.get("paper_origin"), source, rows, followups])
        if "revision" in params and params["revision"] != revision:
            raise Conflict("version_conflict")
        ids = dict(patient_id=patient, prescription_id=pid, version=version)
        reflected = result["basis"]["effective_after_inquiry"]["applied_inquiry_ids"]
        context = dict(ids, allowed=True, issued_on=rx["issued_on"], source_key=source,
                       inquiry_status="reflected" if reflected else None)
        view = comparison.build(context, ids, rows, followups=followups)
        if view["unlisted_status"] == "ok":
            view["unlisted_confirmed"] = len(followups["confirmed"])
            view["unlisted_holds"] = followups["unresolved"]
        elif followups["status"] in ("failed", "expired"):
            view["unlisted_status"] = followups["status"]
        return dict(view, **ids, positions=[row["line_no"] for row in rows], revision=revision)
