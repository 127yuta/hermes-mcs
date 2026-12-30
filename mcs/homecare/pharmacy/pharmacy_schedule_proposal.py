"""#1782 処方入力の試算。受付済みの下書きと同じ患者・処方・行順で日程だけを比較する。"""
import re

from homecare_records import InvalidFields, calendar_date
from mcs_util import payload_hash, positive
import pharmacy_dispensing_sources as sources
import pharmacy_regular_continuation as continuation
import pharmacy_residual_dispensing as dispensing
import pharmacy_residual_reconciliation as reconciliation
import pharmacy_rp as rp
import pharmacy_schedule_preview as schedules
import pharmacy_staff


_SUPPLY = {"on_hand_days", "dispensing_plan_days"}
_PERIOD = {"days", "started_on", "ended_on", "timings"}


def _require(valid):
    if not valid:
        raise InvalidFields(["schedule_preview"])


def _changes(request, count):
    """行の変更は明示選択と一対一にする。根拠・担当者・承認フラグを入力値から受け取らない。"""
    _require(isinstance(request, dict) and not request.keys() - {"operation", "changes", "expected_revision", "protected_positions"})
    if "expected_revision" in request:
        revision = request["expected_revision"]
        _require(isinstance(revision, str) and re.fullmatch("[0-9a-f]{64}", revision))
    operation, changes = request.get("operation"), request.get("changes")
    _require(isinstance(operation, dict) and not operation.keys() - {"kind", "targets", "days_input", "value"})
    kind = operation.get("kind")
    _require(kind in ("line", "days", "started_on"))
    scope = operation.get("targets")
    _require(isinstance(scope, dict) and scope.keys() == {"positions"})
    selected = scope["positions"]
    _require(isinstance(selected, list) and 0 < len(selected) <= count
             and all(positive(n) and n <= count for n in selected) and len(set(selected)) == len(selected))
    _require(isinstance(changes, list) and len(changes) == len(selected))
    protected = request.get("protected_positions", [])
    _require(isinstance(protected, list) and len(protected) <= count and all(positive(n) and n <= count for n in protected)
             and len(set(protected)) == len(protected))
    mode = operation.get("days_input", "prescription_days")
    _require(mode in ("prescription_days", "on_hand_days", "dispensing_plan_days", "effective_days"))
    _require(kind != "started_on" or mode == "prescription_days")
    fields = {"line": _PERIOD, "days": {"days"}, "started_on": {"started_on"}}[kind]
    if mode != "prescription_days":
        fields = _SUPPLY if mode in _SUPPLY else {"effective_days"}
    result = {}
    for item in changes:
        _require(isinstance(item, dict) and len(item) >= 2 and not item.keys() - fields - {"position"})
        n = item.get("position")
        _require(positive(n) and n in selected and n not in result)
        row = result[n] = {k: v for k, v in item.items() if k != "position"}
        if mode != "prescription_days":
            _require(mode in row)
        for field, value in row.items():
            if field == "timings":
                errors = []
                row[field] = rp.clean_timings(value, errors)
                _require(not errors and len(value) == len(row[field]))
            elif field in ("started_on", "ended_on"):
                _require(value is None or calendar_date(value))
            else:
                _require(type(value) is int and (0 if field in _SUPPLY else 1) <= value <= 999)
        if "value" in operation:
            v = operation["value"]
            _require((type(v) is int or isinstance(v, str)) and len(row) == 1 and v == next(iter(row.values())))
    return operation, result, set(protected)


def _verified_days(db, draft, ctx, changes, *, supply):
    """反映済み照会と使用記録は別の根拠。同じ処方・版・薬に対応する日数だけを確認する。"""
    key, version = draft.get("prescription_id"), draft.get("current_version")
    if not key or not positive(version):
        return None, set()
    session = ctx.actor_context or {}
    if (session.get("auth_method") != "session" or session.get("resident") is not True
            or not positive(ctx.staff_id) or ctx.staff_id != session.get("staff_id")):
        raise ValueError("auth_required")
    pharmacy_staff.require_pharmacist(db, ctx.staff_id, ctx.registry)
    options = dict(actor=ctx.staff_id, allowed=ctx.allowed, expected_version=version)
    if supply:
        result = reconciliation.read(db, draft["patient_id"], key, **options)
        basis, rows, revision = result["basis"], result["lines"], result["revision"]
    else:
        basis = dispensing.read_basis(db, draft["patient_id"], key, **options)
        rows, revision = basis["effective_after_inquiry"]["lines"], basis["inquiry_revision"]
    saved = basis["original_prescription"]["lines"]
    by_key = {row["line_key"]: row for row in rows}
    confirmed = set()
    for n, change in changes.items():
        if n > len(saved):
            continue
        line = saved[n - 1]
        if line["ordinal"] != n or line["line_digest"] != sources.line_digest(draft["lines"][n - 1]):
            continue
        row = by_key[line["line_key"]]
        if supply:
            if positive(row["active_days"]) and row["active_days"] == change.get("on_hand_days"):
                confirmed.add(n)
        elif (positive(row["applied_inquiry_id"]) and not row["conflict"] and not row["regimen_unconfirmed"]
              and row["regimen_changed"] is False and row["days"] == change["effective_days"]):
            confirmed.add(n)
    return revision, confirmed


def _snapshot(db, draft, ctx, lines, *, revision, protected):
    """同じ読取りで全行の変更・旧期間・入退院を照合する。包装の保留と服用期間は分ける。"""
    roles = continuation._roles(draft)
    plan = continuation.read(db, dict(draft, lines=lines), ctx)
    rows = []
    for n, (line, facts) in enumerate(zip(lines, plan["lines"], strict=True), 1):
        _require(facts["position"] == n)
        basis = dict(facts["basis"])
        if {"period_unconfirmed", "period_version_mismatch", "previous_voided", "previous_version_mismatch",
                "explicit_end_mismatch", "previous_days_invalid"}.intersection(facts["reasons"]):
            basis.pop("previous_ended_on", None)
        ext = {"fixed_end": line.get("ended_on"), "findings": facts["extension"]["findings"]}
        rows.append(dict(line, position=n, rp_no=draft["rp_numbers"][n - 1], role=roles.get(n),
                         basis=basis, extension=ext, manual_override=n in protected))
    return dict(patient_id=draft["patient_id"], prescription_id=draft.get("prescription_id"),
                prescription_version=draft.get("current_version"), issued_on=draft["issued_on"],
                revision=payload_hash([revision, plan["revision"]]), lines=rows,
                instructions=draft.get("instructions") or [], groups=draft["prep_groups"], mixes=draft["mixes"],
                medication_changes=draft.get("medication_changes") or [])


def _inquiry_revision(db, draft):
    """前回に対応する行がない訂正も、試算後の照会更新を見落とさない。"""
    pid = draft.get("prescription_id")
    if not pid:
        return None
    rows = db.execute(
        "SELECT inquiry_id,version FROM pharmacy_inquiries WHERE patient_id=? AND "
        "(prescription_id=? OR reflected_prescription_id=?) AND status!='draft' ORDER BY inquiry_id",
        (draft["patient_id"], pid, pid))
    return payload_hash([tuple(row) for row in rows])


def preview(db, draft, request, ctx):
    """適用前も一から試算する。前の案は保存せず、表示した版との一致が必要な場合だけ照合する。"""
    operation, changes, protected = _changes(request, len(draft["lines"]))
    supply = {n for n, row in changes.items() if "on_hand_days" in row}
    if supply or operation.get("days_input") == "effective_days":
        revision, confirmed = _verified_days(db, draft, ctx, changes, supply=bool(supply))
    else:
        revision, confirmed = _inquiry_revision(db, draft), set()
    before = _snapshot(db, draft, ctx, draft["lines"], revision=revision, protected=protected)
    proposed = []
    for n, line in enumerate(draft["lines"], 1):
        row = dict(line, **changes.get(n, {}))
        if n in confirmed and not supply:
            row["effective_days_confirmed"] = True
        proposed.append(row)
    after = _snapshot(db, draft, ctx, proposed, revision=revision, protected=protected)
    result = schedules.build_schedule_preview(before, after, operation=operation)
    # 内部の照合用スナップショットをクライアントに渡さず、同じ読取りの版だけで旧案を失効させる。
    current = payload_hash([draft.get("digest"), ctx.staff_id, before["revision"], after["revision"],
                            sorted(protected), result["revision"]])
    stale = request.get("expected_revision", current) != current
    eligible = {row["position"] for row in result["lines"] if row["decision"] == "eligible"}
    unverified = sorted(supply - confirmed)
    applicable = not stale and not unverified and result["auto_applicable"] and changes.keys() <= eligible
    validation = {"current_revision": current, "stale": stale, "stale_reasons": ["revision_changed"] if stale else [],
                  "applicable": applicable, "partial_allowed": False, "unverified_supply_positions": unverified}
    return {**{k: v for k, v in result.items() if k != "snapshot"}, "revision": current,
            "auto_applicable": applicable, "requires_review": bool(unverified) or stale or result["requires_review"], "validation": validation}
