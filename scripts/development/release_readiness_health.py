"""更新・公開前後の集計値と復旧手順の記録を評価する。実機の参照や復元は行わない。"""

from release_readiness_git import SHA

# samples は各領域で確認した対象の数。まちそいは起動と操作、バックアップは検証までを1回とする。
HEALTH_METRICS = {
    "mcs_collection": ("last_success_at", "delay_seconds", "failures"),
    "ai_analysis": ("pending", "oldest_wait_seconds", "failures"),
    "patient_context": ("pending", "oldest_wait_seconds", "stalled", "updated"),
    "notifications": ("delivered", "unknown", "failed", "duplicates"),
    "local_llm": ("duration_ms", "memory_bytes", "failures"),
    "database": ("locks", "integrity_errors", "foreign_key_errors", "write_failures"),
    "scheduled_jobs": ("last_success_at", "missed", "failures"),
    "machisoi": ("startup_failures", "operation_errors", "duration_ms"),
    "backup": ("last_success_at", "failures", "verification_failures"),
    "disk": ("free_bytes", "growth_bytes"),
}
_OPTIONAL = {"ai_analysis", "patient_context", "notifications", "local_llm", "machisoi"}
# 分母が0でも、キューの状態は測定できる。空の分母で実機検証を代用しない。
_ZERO_METRICS = {
    "notifications": (), "local_llm": (),
    "ai_analysis": ("pending", "oldest_wait_seconds"),
    "patient_context": ("pending", "oldest_wait_seconds", "stalled"),
}
_RATES = {
    "failures": "failure_rate", "delivered": "delivery_success_rate",
    "failed": "failure_rate", "unknown": "unknown_rate", "updated": "update_success_rate",
    "missed": "missed_rate", "operation_errors": "operation_error_rate",
}
_HIGHER_IS_BETTER = {"delivered", "updated", "free_bytes"}
# 前から発生している場合も、差分がないことを安全の根拠にしない。
_UNSAFE = ("duplicates", "unknown", "integrity_errors", "foreign_key_errors",
           "write_failures", "startup_failures", "verification_failures")


def _integer(value, minimum=0):
    return type(value) is int and minimum <= value <= 2**63 - 1


def _fields(value):
    return value if isinstance(value, dict) else {}


def _observation(area, raw, end_at):
    """許可した計測値だけを返す。未観測、無効、機能対象外を0件から分ける。"""
    if raw is None:
        return {"status": "unmeasured"}
    row = _fields(raw)
    invalid = {"status": "invalid"}
    if row.get("applicable") is False:
        if area in _OPTIONAL and len(row) == 1:
            return {"status": "not_applicable"}
        return invalid
    n = row.get("samples")
    if set(row) - {"samples", *HEALTH_METRICS[area]}:
        return invalid
    if n is None:
        return {"status": "unmeasured"}
    if not _integer(n):
        return invalid
    if not n and area not in _ZERO_METRICS:
        return {"status": "unmeasured"}
    metrics = HEALTH_METRICS[area] if n else _ZERO_METRICS[area]
    if any(row.get(k) is None for k in metrics):
        return {"status": "unmeasured"}
    if any(not _integer(v, -(2**63) if k == "growth_bytes" else 0) for k, v in row.items()):
        return invalid
    if not n and any(row[k] for k in row.keys() - set(metrics)):
        return invalid
    if "last_success_at" in row and not 0 < row["last_success_at"] <= end_at:
        return invalid
    if row.get("pending") == 0 and row["oldest_wait_seconds"]:
        return invalid
    if n and area == "notifications" and row["delivered"] + row["unknown"] + row["failed"] != n:
        return invalid
    if any(row.get(k, 0) > n for k in (*_RATES, "startup_failures", "verification_failures")):
        return invalid
    result = {"status": "measured" if n else "no_observations", "samples": n}
    for key in metrics:
        result[key] = row[key]
        if key in _RATES:
            result[_RATES[key]] = row[key] / n
        if key == "last_success_at":
            result["last_success_age_seconds"] = end_at - row[key]
    return result


def _regressions(area, before, after):
    worse = []
    for key in HEALTH_METRICS[area]:
        if key not in before or key not in after:
            continue
        if key in _RATES:
            # 分母が異なる場合も件数や丸めた割合で比較しない。
            old, new = before[key] * after["samples"], after[key] * before["samples"]
            metric = _RATES[key]
        else:
            metric = "last_success_age_seconds" if key == "last_success_at" else key
            old, new = before[metric], after[metric]
        if key in _HIGHER_IS_BETTER:
            old, new = new, old
        if new > old:
            worse.append(metric)
    return worse


def _compare(area, before, after, decision, comparable):
    statuses = {before["status"], after["status"]}
    unsafe = [k for k in _UNSAFE if after.get(k)]
    regressions = _regressions(area, before, after) if comparable else []
    if "invalid" in statuses:
        status = "invalid"
    elif "unmeasured" in statuses:
        status = "unmeasured"
    elif "not_applicable" in statuses:
        status = "not_applicable" if len(statuses) == 1 else "scope_changed"
    elif not comparable:
        status = "incomparable"
    elif unsafe or regressions:
        status = "degraded"
    elif after["status"] == "no_observations":
        status = "no_observations"
    elif before["status"] == "no_observations":
        status = "no_baseline"
    else:
        status = "measured"
    blockers = []
    if status in ("invalid", "unmeasured", "scope_changed"):
        blockers.append(status)
    if unsafe:
        blockers.append("unsafe")
    # 以前から全件失敗している場合も、差がないことを正常とみなさない。
    failures = max((after.get(k, 0) for k in ("failures", "failed", "missed", "operation_errors")), default=0)
    if "updated" in after:
        failures = after["samples"] - after["updated"]
    if failures and failures == after["samples"]:
        blockers.append("all_failed")
    review = status == "degraded" or failures > 0
    if decision not in (None, "accept", "investigate", "hold"):
        blockers.append("invalid_decision")
        decision = None
    elif decision in ("investigate", "hold"):
        blockers.append(decision)
    elif review and decision is None:
        blockers.append("decision_required")
    return {"status": status, "before": before, "after": after, "regressions": regressions,
            "unsafe": unsafe, "decision": decision, "blockers": blockers}


def check_health(facts: dict) -> dict:
    """同じ長さ・条件の重ならない期間で比較する。時刻は Unix 秒。"""
    facts = _fields(facts)
    phase = facts.get("phase")
    blockers = []
    if phase not in ("after_update", "after_publish"):
        blockers.append("health_phase_invalid")
        phase = None
    decisions = _fields(facts.get("decisions"))
    cycle = facts.get("cycle_seconds")
    if (set(facts) - {"phase", "before", "after", "same_conditions", "decisions", "cycle_seconds"}
            or not isinstance(facts.get("decisions", {}), dict)
            or decisions.keys() - HEALTH_METRICS.keys()):
        blockers.append("health_fields_invalid")
    if facts.get("same_conditions") is not True:
        blockers.append("health_conditions_unconfirmed")

    windows = []
    for name in ("before", "after"):
        window = _fields(facts.get(name))
        end, length = window.get("end_at"), window.get("window_seconds")
        areas = _fields(window.get("areas"))
        if (set(window) != {"end_at", "window_seconds", "areas"}
                or not _integer(length, 1) or not _integer(end, length)
                or not isinstance(window.get("areas"), dict) or areas.keys() - HEALTH_METRICS.keys()):
            blockers.append(f"health_{name}_invalid")
            end = length = None
        windows.append({"end_at": end, "window_seconds": length, "areas": areas})
    old, new = windows
    # Use the installation's actual collection interval (configured in minutes).
    if (not _integer(cycle, 60) or (old["window_seconds"] or 0) < cycle
            or (new["window_seconds"] or 0) < cycle):
        blockers.append("health_incomplete_cycle")
    if old["end_at"] and new["end_at"] and (
            old["window_seconds"] != new["window_seconds"]
            or old["end_at"] > new["end_at"] - new["window_seconds"]):
        blockers.append("health_windows_incomparable")

    comparable = not blockers
    results = {}
    for area in HEALTH_METRICS:
        rows = [_observation(area, w["areas"].get(area), w["end_at"] or 0) for w in windows]
        result = _compare(area, *rows, decisions.get(area), comparable)
        results[area] = result
        blockers.extend(f"health_{area}_{code}" for code in result["blockers"])
    return {"ok": not blockers, "blockers": blockers, "phase": phase, "areas": results,
            "same_conditions": facts.get("same_conditions") is True,
            "before_end_at": old["end_at"], "after_end_at": new["end_at"],
            "cycle_seconds": cycle if _integer(cycle, 60) else None, "window_seconds": new["window_seconds"]}


_PROOFS = ("restorable", "foreign_keys_ok", "code_rollback_verified", "settings_rollback_verified",
           "duplicate_prevention", "inputs_preserved", "reintegration_verified", "approved")


def check_recovery(facts: dict, *, before=None, target=None, as_of=None) -> dict:
    """復旧方式の準備と復元時の保留条件を区別する。結果は復元の許可にはならない。"""
    facts = _fields(facts)
    phase = facts.get("phase", "after_update")
    method = facts.get("method")
    loss = facts.get("loss_scope")
    blockers = []
    if phase not in ("before_update", "after_update"):
        phase = None
        blockers.append("recovery_phase_invalid")
    if method not in ("A", "B", "C", "D", "E"):
        method = "E"
    if method == "E":
        blockers.append("recovery_method_unestablished")
    if loss not in ("none", "bounded"):
        loss = "unknown"
        blockers.append("recovery_loss_unknown")

    if (set(facts) - {"phase", "method", "loss_scope", "backup_at", "post_update_inputs",
                      "production_before_sha", "target_sha", "update_started_at", "max_rpo_seconds",
                      "external_sends", *_PROOFS}
            or any(type(facts[k]) is not bool for k in _PROOFS if facts.get(k) is not None)):
        blockers.append("recovery_fields_invalid")
    evidence = {k: facts[k] if type(facts.get(k)) is bool else None for k in _PROOFS}
    for key, expected in (("production_before_sha", before), ("target_sha", target)):
        value = facts.get(key)
        if not isinstance(value, str) or not SHA.fullmatch(value) or expected is not None and expected != value:
            blockers.append("recovery_" + key + "_unconfirmed")
            value = None
        evidence[key] = value
    if evidence["production_before_sha"] == evidence["target_sha"]:
        blockers.append("recovery_same_revision")
    for key in ("backup_at", "update_started_at", "max_rpo_seconds", "post_update_inputs", "external_sends"):
        value = facts.get(key)
        future_count = key in ("post_update_inputs", "external_sends")
        if not _integer(value, 0 if future_count else 1):
            if not future_count or phase != "before_update" or value is not None:
                blockers.append(f"recovery_{key}_unconfirmed")
            value = None
        evidence[key] = value
    stamp, start, limit = (evidence[k] for k in ("backup_at", "update_started_at", "max_rpo_seconds"))
    if (stamp and start and stamp < start) or (stamp and limit and as_of is not None
                                               and not 0 <= as_of - stamp <= limit):
        blockers.append("recovery_backup_not_fresh")

    required = ["restorable", "foreign_keys_ok"]
    if method in ("A", "B"):
        required.append("code_rollback_verified")
    if method == "B":
        required.append("settings_rollback_verified")
    inputs, sends = evidence["post_update_inputs"], evidence["external_sends"]
    if method == "C" and inputs:
        blockers.append("recovery_reintegration_required")
    if method == "D":
        required.extend(("inputs_preserved", "reintegration_verified"))
    if sends:
        required.append("duplicate_prevention")
    blockers.extend(f"recovery_{key}_unconfirmed" for key in required if evidence[key] is not True)

    restore_blockers = blockers.copy()
    if phase != "after_update" or method not in ("C", "D"):
        restore_blockers.append("restore_not_planned")
    if inputs is None or inputs > 0:
        restore_blockers.append("restore_inputs_unknown" if inputs is None else "restore_inputs_present")
    if evidence["approved"] is not True:
        restore_blockers.append("restore_approval_missing")
    return {"ok": not blockers, "blockers": blockers, "phase": phase, "method": method,
            "loss_scope": loss, **evidence, "restore_blockers": restore_blockers,
            "automatic_restore": False}
