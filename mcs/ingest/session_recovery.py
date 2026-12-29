"""収集中にセッションが切れた段の一回限りの再ログインと再実行、運用通知の登録、収集停止の検出を扱う。"""
import re
import time

import collection_diagnostics
import health_report
import mcs_account
from mcs_contract import MCSError, SessionExpired, acquisition_code, describe_error
import mcs_util
from mcs_util import CHROME_BIN, CHROME_PROFILE
from stats_math import finite_number

ALERT_MIN_INTERVAL_S = 6 * 3600
# Each wrapped stage tries once; the same run result bounds all attempts.
RELOGIN_MAX_PER_RUN = 3
# A collection outage makes newly stored, already-read posts notify on catchup.
OUTAGE_CATCHUP_S = 1200
_REPLAYED_LISTS = ("errors", "incomplete", "coverage_gaps",
                   "coverage_stalled", "self_probe_fetched")
_ENTRY_PID = re.compile(r"(?:project|mark|backfill|probe) (\d+): ")


def queue_run_alert(ledger, kind: str, run_id: int, detail: str, *, stop=None) -> bool:
    """Enqueue a system alert — throttled so a persistent condition does
    not re-alert on every tick: one per kind per ALERT_MIN_INTERVAL_S
    keeps it visible without flooding the channel. The run row and
    health file still record every occurrence; only the notification
    is gated. Suppressed incidents never reached the channel, so they
    must not hold the throttle either — a healed blip followed by a new
    failure still alerts."""
    last = ledger.db.execute(
        "SELECT MAX(created_at) t FROM notify_outbox"
        " WHERE kind=? AND state NOT IN ('suppressed','withdrawn')",
        (kind,)).fetchone()["t"]
    if last is not None \
            and time.time() - float(last) < ALERT_MIN_INTERVAL_S:
        return False
    import alert_recovery
    payload = {"run_id": run_id, "detail": detail}
    if stop is not None:
        payload["stop"] = stop
    ledger.outbox_add(kind, None, payload, next_try=alert_recovery.next_try_for(kind))
    return True


def queue_session_expired(ledger, run_id: int, detail: str, *, stop=None) -> bool:
    """Enqueue the session_expired alert (throttled per kind)."""
    return queue_run_alert(ledger, "session_expired", run_id, detail, stop=stop)


def _alert_session_recovered(ledger, run_id: int, detail: str) -> None:
    """Enqueue the session_recovered notice — NOT throttled: it resolves
    a possibly-visible session_expired alert, so suppressing it would
    leave a stale 'manual re-login required' standing in the channel.
    Volume stays bounded in practice because a session that flaps past
    RELOGIN_MAX_PER_RUN aborts the run instead of recovering again."""
    ledger.outbox_add("session_recovered", None,
                      {"run_id": run_id, "detail": detail})


def _needs_initial_setup(cfg):
    """An installer can start the scheduler before saving the first account.

    Older installations may have only a login or only a numeric id. Keep
    conflicting ids on the existing mismatch path, never the first-login wait.
    """
    login = cfg.get("mcs_login_id")
    return (not (isinstance(login, str) and login.strip())
            and mcs_account.resolve_account(cfg)[1] == "unbound")


def check_tenant_session(adapter, cfg, result, *, root):
    """Remember only the proof status for this run; never persist the session."""
    try:
        state = mcs_account.tenant_session_check(
            adapter, cfg, root=root, was_required="tenant_session_verified" in result)
        if state == "legacy" and _needs_initial_setup(cfg):
            stamps = cfg.get("stamps", {})
            if isinstance(cfg, mcs_util.UnreadableConfig):
                result["errors"].append("config: config_unreadable")
            elif ("mcs_login_id" not in cfg and "mcs_account_user_id" not in cfg
                  and isinstance(stamps, dict) and "account_user_id" not in stamps):
                # Invalid account fields also stop collection, but cannot prove a first setup.
                result["_initial_account_wait"] = True
            state = "unverified"
    except Exception as error:
        result["tenant_session_verified"] = False
        result["collection_account_check"] = "unverified"
        collection_diagnostics.mark_stage(error, "account")
        raise
    if state != "legacy":
        result["tenant_session_verified"] = state == "matched"
        result["collection_account_check"] = state
        if state == "mismatch":
            result["account_mismatch"] = True
    return state


def _expire_verified_session(result):
    """Revoke only a live proof. Keep legacy behavior and evidence of an account mismatch."""
    if result.get("tenant_session_verified") is True:
        result["tenant_session_verified"] = False
        result["collection_account_check"] = "unverified"


def _relogin_config(result, attempt):
    """Read the current settings before opening Chrome and again before replay."""
    try:
        cfg = mcs_util.load_config_marked()
    except (OSError, ValueError, mcs_util.ProviderSettingsUnreadable):
        cfg = mcs_util.UnreadableConfig()
    if isinstance(cfg, mcs_util.UnreadableConfig):
        attempt.update(state="failed", detail="config_unreadable")
    elif _needs_initial_setup(cfg):
        attempt["state"] = "account_unverified"
    else:
        return cfg
    result.update(tenant_session_verified=False, collection_account_check="unverified")
    return None


def attempt_relogin(adapter, ledger, result, where: str,
                     err: "SessionExpired") -> str:
    """One bounded auto_login at the point a stage died on
    SessionExpired. This is the single entry point for every caller, so
    it owns the per-run budget: once RELOGIN_MAX_PER_RUN attempts are
    spent it returns 'budget_exhausted' without calling the adapter or
    journaling (relogin_attempts records real attempts only). Every real
    attempt is journaled in result['relogin_attempts'] for the run log;
    on success a session_recovered notice is queued so the channel sees
    the blip AND its resolution instead of silence or a false
    manual-login alert."""
    _expire_verified_session(result)
    attempts = result.setdefault("relogin_attempts", [])
    if len(attempts) >= RELOGIN_MAX_PER_RUN:
        return "budget_exhausted"
    attempt = {"stage": where, "error": describe_error(err)}
    if _relogin_config(result, attempt) is None:
        # Keep the diagnostic for a broken file. Waiting for initial setup
        # does not consume a login attempt or produce a recovery notice.
        if attempt["state"] == "failed":
            attempts.append(attempt)
        return attempt["state"]
    attempts.append(attempt)
    try:
        state = adapter.auto_login(profile_dir=CHROME_PROFILE,
                                   chrome_bin=CHROME_BIN)
    except Exception as exc:
        state = "failed"
        attempt["detail"] = type(exc).__name__
    attempt["state"] = state
    for key in ("healed_tabs", "chrome_restarted", "chrome_error",
                "chrome_singleton_lock", "keychain_locked"):
        if getattr(adapter, key, 0):
            attempt[key] = getattr(adapter, key)
    if state == "ok":
        # A relogin can land on a different MCS account than the configured
        # execution account. The recovery is only announced — and collection
        # only resumes — once the binding re-proves; a proven mismatch is a
        # distinct stop so the run reports auto_login=account_mismatch and
        # never emits a misleading recovery notice first.
        cfg = _relogin_config(result, attempt)
        if cfg is None:
            return attempt["state"]
        try:
            proof = check_tenant_session(adapter, cfg, result, root=mcs_util.HOME)
        except SessionExpired:
            proof = "unverified"  # no second login inside the same attempt
        except MCSError as error:
            attempt["state"] = "failed"
            attempt["detail"] = acquisition_code(error)
            raise
        if proof == "unverified":
            attempt["state"] = "account_unverified"
            return "account_unverified"
        if proof == "mismatch" or (proof == "legacy" and mcs_account.session_account_ok(adapter, cfg) is False):
            if "account_mismatch" not in result["errors"]:
                result["errors"].append("account_mismatch")
            result["account_mismatch"] = True
            attempt["state"] = "account_mismatch"
            return "account_mismatch"
        _alert_session_recovered(ledger, result.get("run_id"),
                                 f"{where}: {attempt['error']}")
    return state


def outage_since(now: float | None = None) -> float | None:
    """When unread collection last completed, if that is longer ago than
    OUTAGE_CATCHUP_S — else None. unread_at only advances on runs that
    collected unread, so every outage cause (and a run that recovered
    the session only at its boundary) keeps the gap open until a
    collecting run succeeds."""
    now = time.time() if now is None else now
    unread_at = health_report.prev_health().get("unread_at")
    if not finite_number(unread_at) or now - unread_at <= OUTAGE_CATCHUP_S:
        return None
    return unread_at


def _entry_pid(entry) -> int | None:
    """The patient a walk record names — a pid, a {'pid': …} entry or a
    '<stage> <pid>: …' error — or None for a run-wide record."""
    if isinstance(entry, dict):
        return entry.get("pid")
    if isinstance(entry, int):
        return entry
    m = _ENTRY_PID.match(entry) if isinstance(entry, str) else None
    return int(m.group(1)) if m else None


def _restore_unobserved(where: str, result, aborted: dict, counted: dict,
                        replay) -> None:
    """Re-add the aborted attempt's records that the replay cannot
    observe again. unread: a patient the replay no longer lists (the
    aborted attempt acknowledged it, or its mark landed before the
    response failed) keeps its errors, incomplete entry and message
    count. backfill: the aborted attempt's job_add revived the stalled
    history_head, so its coverage_stalled record stays unless the
    replay recorded that patient's stall itself."""
    if where == "unread":
        seen = {p.project_id for p in getattr(replay, "patients", ())}
        unseen = sum(n for pid, n in counted.items() if pid not in seen)
        if unseen:
            result["messages"] += unseen

        def keep(key, entry):
            pid = _entry_pid(entry)
            return pid is not None and pid not in seen
    elif where == "backfill":
        stalled = {g["pid"] for g in result.get("coverage_stalled", ())}

        def keep(key, entry):
            return (key == "coverage_stalled"
                    or ": coverage_stalled_" in str(entry)) \
                and _entry_pid(entry) not in stalled
    elif where == 'self_probe':
        def keep(key, entry):
            return False
    else:
        return
    for key, entries in aborted.items():
        for entry in entries:
            # A later listing of the patient cannot prove that a failed
            # write's original messages were fetched again.
            unstored = (key == 'errors' and isinstance(entry, str)
                        and ': semantic_intake_' in entry)
            if (keep(key, entry) or unstored) and entry not in result.get(key, ()):
                result.setdefault(key, []).append(entry)
    for entry in aborted.get('errors', ()):
        if isinstance(entry, str) and ': semantic_intake_' in entry:
            pid = _entry_pid(entry)
            if pid is not None and pid not in result.setdefault('incomplete', []):
                result['incomplete'].append(pid)


def with_relogin(adapter, ledger, result, where: str, fn, *args,
                  **kwargs):
    """Run one adapter-bound stage with session recovery; a failure keeps ``where`` as its stop point."""
    try:
        return _with_relogin(adapter, ledger, result, where, fn, *args, **kwargs)
    except BaseException as e:
        if isinstance(e, SessionExpired):
            # A stage-owned login or an expired replay exits without another attempt.
            _expire_verified_session(result)
        collection_diagnostics.mark_stage(e, where)
        raise


def _with_relogin(adapter, ledger, result, where: str, fn, *args,
                  **kwargs):
    """Run one adapter-bound stage with a single in-run session
    recovery. A mid-stage SessionExpired no longer abandons the whole
    tick: auto_login is tried once at the failure point, and on success
    the stage replays — every stage is idempotent (deduped saves,
    durable job cursors, snapshot-gated marks), so a replay cannot
    double-apply committed work. A stage that already ran its own
    auto_login (detail 'auto_login=…'), a run over the relogin budget,
    or a session that dies again right after recovery is not retried —
    it escalates to the run boundary."""
    # walk-derived lists the replay records again; save-derived counters
    # (new_messages, backfilled, realtime_ids) stay — the deduped saves
    # add nothing for rows the aborted attempt already stored
    sizes = {k: len(result[k]) for k in _REPLAYED_LISTS if k in result}
    msgs = result.get("messages")
    # A nested call for the same stage (stage_unread's list_unread) is
    # overwritten here, so its seconds are not counted twice.
    spent = result.get("collect_s", {}).get(where, 0)
    started = time.monotonic()
    try:
        return fn(*args, **kwargs)
    except SessionExpired as e:
        if getattr(ledger.db, "in_transaction", False):
            raise
        if "auto_login=" in (e.detail or ""):
            raise
        state = attempt_relogin(adapter, ledger, result, where, e)
        if state == "budget_exhausted":
            # cap spent — the raw failure escalates undecided; the run
            # boundary's own attempt is declined the same way and
            # reports 'auto_login=budget_exhausted'
            raise
        if state != "ok":
            failure = SessionExpired(f"auto_login={state}")
            if state in ("account_unverified", "account_mismatch"):
                collection_diagnostics.mark_stage(failure, "account")
            raise failure from e
        # these stages re-walk everything, so the replay re-records them;
        # drop the aborted attempt's walk records and messages, then put
        # back what the replay cannot observe again. Job drains are
        # excluded: a job failed or deferred by the aborted attempt is
        # not due on replay, so its recorded error must stay.
        aborted, counted = {}, result.pop("_unread_counted", {})
        if where in ("unread", "self_probe", "backfill"):
            for key in _REPLAYED_LISTS:
                if key in sizes:
                    aborted[key] = result[key][sizes[key]:]
                    del result[key][sizes[key]:]
                else:
                    aborted[key] = result.pop(key, [])
            if msgs is not None:
                result["messages"] = msgs
        try:
            replay = fn(*args, **kwargs)
        except BaseException as exc:
            # A failed replay cannot supersede observations from committed work.
            for key, entries in aborted.items():
                for entry in entries:
                    if entry not in result.get(key, ()):
                        result.setdefault(key, []).append(entry)
            if where == "unread" and msgs is not None:
                replay_counts = result.get("_unread_counted", {})
                result["messages"] += sum(max(0, n - replay_counts.get(pid, 0))
                                          for pid, n in counted.items())
            if isinstance(exc, SessionExpired):
                raise SessionExpired("auto_login=ok_then_expired") from exc
            raise
        _restore_unobserved(where, result, aborted, counted, replay)
        return replay
    finally:
        # stage_unread's per-patient tally is replay bookkeeping only
        result.pop("_unread_counted", None)
        result.setdefault("collect_s", {})[where] = round(
            spent + time.monotonic() - started, 3)
