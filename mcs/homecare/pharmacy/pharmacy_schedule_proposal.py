"""#1782 処方入力の試算。受付済みの下書きと同じ患者・処方・行順で日程だけを比較する。"""
from collections import defaultdict
import re

from homecare_records import InvalidFields, calendar_date
from mcs_util import payload_hash, positive
import pharmacy_dispensing_sources as sources
from pharmacy_medication_review import blocked_schedules
from pharmacy_paper_lifecycle import PAPER_SCHEDULE_UNTRANSCRIBED
import pharmacy_regular_continuation as continuation
from pharmacy_residuals import continuation_day_reasons
import pharmacy_residual_adjustments as adjustments
import pharmacy_residual_dispensing as dispensing
import pharmacy_residual_reconciliation as reconciliation
import pharmacy_rp as rp
import pharmacy_schedule_preview as schedules
from pharmacy_schedule_recheck import recheck
import pharmacy_staff


_SUPPLY = {"on_hand_days", "dispensing_plan_days"}
_USE_KEYS = {"use_id", "current_item_version"}
_PERIOD = {"days", "started_on", "ended_on", "timings"}


def _require(valid):
    if not valid:
        raise InvalidFields(["schedule_preview"])


def _changes(request, count):
    """行の変更は明示選択と一対一にする。根拠・担当者・承認フラグを入力値から受け取らない。"""
    fields = {"operation", "changes", "expected_revision", "expected_recheck", "protected_positions"}
    _require(isinstance(request, dict) and not request.keys() - fields)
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
        fields = _SUPPLY | _USE_KEYS if mode in _SUPPLY else {"effective_days"}
    result = {}
    for item in changes:
        _require(isinstance(item, dict) and len(item) >= 2 and not item.keys() - fields - {"position"})
        n = item.get("position")
        _require(positive(n) and n in selected and n not in result)
        row = result[n] = {k: v for k, v in item.items() if k != "position"}
        if mode != "prescription_days":
            _require(mode in row)
        _require(not row.keys() & _USE_KEYS or "on_hand_days" in row)
        for field, value in row.items():
            if field in _USE_KEYS:
                _require(positive(value))
            elif field == "timings":
                errors = []
                row[field] = rp.clean_timings(value, errors)
                _require(not errors and len(value) == len(row[field]))
            elif field in ("started_on", "ended_on"):
                _require(value is None or calendar_date(value))
            else:
                _require(type(value) is int and (0 if field in _SUPPLY else 1) <= value <= 999)
        if "value" in operation:
            v = operation["value"]
            values = [row[k] for k in row.keys() - _USE_KEYS]
            _require((type(v) is int or isinstance(v, str)) and values == [v])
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
        active = defaultdict(list)
        for use in result["uses"]:
            if use["state"] == "active":
                active[use["line_key"]].append(use)
    else:
        basis = dispensing.read_basis(db, draft["patient_id"], key, **options)
        rows, revision = basis["effective_after_inquiry"]["lines"], basis["inquiry_revision"]
    original = basis["original_prescription"]
    if (basis["patient_id"], basis["prescription_id"], original["version"]) != (draft["patient_id"], key, version):
        return revision, set()
    saved = original["lines"]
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
            uses = active[line["line_key"]]
            if len(uses) != 1 or not _USE_KEYS <= change.keys() or "residual_item_unconfirmed" in row["reasons"]:
                continue
            use = uses[0]
            if (use["prescription_id"] == key and use["current_version"] == version and use["line_no"] == n
                    and use["use_id"] == row["use_id"] == change["use_id"]
                    and use["current_item_version"] == change["current_item_version"]
                    and positive(row["active_days"]) and row["active_days"] == use["suggested_days"] == change["on_hand_days"]):
                confirmed.add(n)
        elif (positive(row["applied_inquiry_id"]) and not row["conflict"] and not row["regimen_unconfirmed"]
              and row["regimen_changed"] is False and row["days"] == change["effective_days"]):
            confirmed.add(n)
    return revision, confirmed


def _snapshot(db, draft, ctx, lines, *, revision, protected):
    """同じ読取りで全行の変更・旧期間・入退院を照合する。包装の保留と服用期間は分ける。"""
    roles = continuation._roles(draft)
    rows = [dict(line, position=n, rp_no=draft["rp_numbers"][n - 1], role=roles.get(n),
                 fixed_end=line.get("ended_on"), manual_override=n in protected)
            for n, line in enumerate(lines, 1)]
    # 前回の未転記は引継ぎだけを止める。今回の予定には今回の原本だけを照合する。
    if draft.get("paper_origin"):
        holds = continuation_day_reasons(dict(draft, lines=[schedules.schedule_line(line) for line in rows]))
        for line, reason in zip(rows, holds, strict=True):
            if reason == PAPER_SCHEDULE_UNTRANSCRIBED:
                line[PAPER_SCHEDULE_UNTRANSCRIBED] = True
    state = dict(patient_id=draft["patient_id"], prescription_id=draft.get("prescription_id"),
                 prescription_version=draft.get("current_version"), issued_on=draft["issued_on"], lines=rows,
                 instructions=draft.get("instructions") or [], groups=draft["prep_groups"], mixes=draft["mixes"],
                 medication_changes=draft.get("medication_changes") or [])
    expanded = schedules.expand_state(state)
    # 隔日などでは服用日数と暦日数が異なる。履歴の検索期間だけを広げ、入力済みの固定末は変えない。
    courses = [dict(row, started_on=plan["starts_on"], ended_on=plan["ends_on"])
               if plan["status"] == "resolved" else row
               for row, plan in zip(expanded.courses, expanded.plans, strict=True)]
    current = dict(draft, lines=courses)
    history = continuation.read(db, current, ctx, for_schedule=True)
    unchecked = any(status in ("failed", "unknown") for status in history["history"].values())
    for row, facts in zip(expanded.state["lines"], history["lines"], strict=True):
        _require(facts["position"] == row["position"])
        reasons = set(facts["reasons"])
        if unchecked:
            reasons.add("history_unchecked")
        row.update(basis=facts["basis"], reasons=sorted(reasons),
                   extension={"fixed_end": row["fixed_end"], "findings": facts["extension"]["findings"]})
    expanded.state["revision"] = payload_hash([revision, history["revision"]])
    expanded.blocked = blocked_schedules(db, current, expanded.state["lines"], expanded.plans,
                                         history["schedule_sources"])
    return expanded


def _inquiry_revisions(db, draft):
    """照会の回答で古い案を止める。対象を限定できないときは全剤を再検討する。"""
    pid = draft.get("prescription_id")
    by_line = [[] for _ in draft["lines"]]
    if not pid:
        return by_line
    rows = db.execute(
        "SELECT inquiry_id,version,prescription_id,sent_prescription_version,reflected_prescription_id,"
        "reflected_version,target_drug,reflected_scope,status FROM pharmacy_inquiries WHERE patient_id=? AND "
        "(prescription_id=? OR reflected_prescription_id=?) AND status!='draft' ORDER BY inquiry_id",
        (draft["patient_id"], pid, pid)).fetchall()
    if not rows:
        return by_line
    stored = [dict(row, line_key=row["position"], ordinal=i) for i, row in enumerate(db.execute(
        "SELECT position,drug_name,drug_code,code_system FROM pharmacy_prescription_lines "
        "WHERE prescription_id=? ORDER BY position", (pid,)))]
    for inquiry in rows:
        # 回答の本文や数量から対象を推測しない。照会の版だけを比較し、反映を確定しない。
        targets = range(len(by_line))
        if inquiry["prescription_id"] == pid and inquiry["sent_prescription_version"] == draft["current_version"]:
            scope, error = adjustments._resolve_scope(dict(inquiry), stored, has_stored_positions=True)
            if not error and scope and all(
                    row["ordinal"] < len(by_line) and all(row[k] == draft["lines"][row["ordinal"]].get(k)
                                                          for k in ("drug_name", "drug_code", "code_system"))
                    for row in scope):
                targets = [row["ordinal"] for row in scope]
        for index in targets:
            by_line[index].append((inquiry["inquiry_id"], inquiry["version"]))
    return by_line


def preview(db, draft, request, ctx):
    """適用前も一から試算する。前の案は保存せず、表示した版との一致が必要な場合だけ照合する。"""
    if "retained_medication_changes" in draft:
        draft = dict(draft, medication_changes=draft["retained_medication_changes"])
    operation, changes, protected = _changes(request, len(draft["lines"]))
    supply = {n for n, row in changes.items() if "on_hand_days" in row}
    if supply or operation.get("days_input") == "effective_days":
        revision, confirmed = _verified_days(db, draft, ctx, changes, supply=bool(supply))
    else:
        revision, confirmed = None, set()
    before = _snapshot(db, draft, ctx, draft["lines"], revision=revision, protected=protected)
    proposed = []
    for n, line in enumerate(draft["lines"], 1):
        row = dict(line, **changes.get(n, {}))
        if n in supply:
            row["unverified_supply"] = n not in confirmed
        elif n in confirmed:
            row["effective_days_confirmed"] = True
        proposed.append(row)
    after = _snapshot(db, draft, ctx, proposed, revision=revision, protected=protected)
    result = schedules.compare_expanded(before, after, operation=operation)
    before.state["inquiry_revisions"] = _inquiry_revisions(db, draft)
    current, reasons = recheck(draft, ctx, before.state, after.state, result, request)
    stale = bool(reasons)
    eligible = {row["position"] for row in result["lines"] if row["decision"] == "eligible"}
    unverified = sorted(supply - confirmed)
    applicable = not stale and not unverified and result["auto_applicable"] and changes.keys() <= eligible
    validation = {"current_revision": current, "stale": stale, "stale_reasons": reasons,
                  "applicable": applicable, "partial_allowed": False, "unverified_supply_positions": unverified}
    return {**{k: v for k, v in result.items() if k != "snapshot"}, "revision": current,
            "status": result["status"] if applicable else "hold", "auto_applicable": applicable,
            "requires_review": stale or result["requires_review"], "validation": validation}
