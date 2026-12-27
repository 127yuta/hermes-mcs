"""Quiesce and restore only the updater-owned services within lifecycle budgets."""
from __future__ import annotations
import glob
import os
import re
import subprocess
import time
from pathlib import Path
from contextlib import contextmanager, suppress
import service_contract  # noqa: E402
import ledger  # noqa: E402
import mcs_util  # noqa: E402
import update_journal as journal_store  # noqa: E402
import update_discovery  # noqa: E402
import notify_flush  # noqa: E402,F401 - restore text quarantine
import notify_digest  # noqa: E402,F401 - restored digest card reissue
import notify_urgent  # noqa: E402,F401 - restored alert settlement
import alert_view  # noqa: E402,F401 - restored alert card reissue
import extraction_progress  # noqa: E402,F401 - restored card presentation
import present_discord  # noqa: E402,F401 - restored card presentation
import present_slack  # noqa: E402,F401 - restored card presentation
import present_lineworks  # noqa: E402,F401 - restored card presentation
import local_llm  # noqa: E402,F401 - postcheck model/admission diagnostics
import llm_admission  # noqa: E402,F401 - postcheck admission diagnostics
import mcs_restore  # noqa: E402,F401 - existing backup-adoption marker gate
import restore_evidence  # noqa: E402
import cloud_inference  # noqa: E402,F401 - rollback cloud-contract validation
from mcs_util import REPO
from service_management import launchd_bootstrap

from update_lifecycle_context import (
    AGENTS_DIR,
    DATA,
    GIT_LOCK_MIN_AGE_S,
    LEDGER,
    MARKER_PATH,
    RESTART_BUDGET_S,
    T_LAUNCHCTL,
    UpdateError,
    _STRAY_RE,
    _enqueue_notice,
    _last_report,
    _remove_marker,
    _report,
    _request_gateway_restart,
    _run_with_lifetime,
    _standalone_restart,
    _write_marker,
)

def _uid() -> int:
    return os.getuid()


def _run(argv: list, timeout: int = T_LAUNCHCTL
         ) -> subprocess.CompletedProcess:
    """subprocess.run that never raises — lifecycle_io.run_bounded contract,
    kept local so a rolled-back tree never mixes generations. A hung
    command yields returncode 124 (as timeout(1)), one that cannot start
    127: every launchctl caller records a per-label problem and moves on,
    so one wedged label never aborts a restart loop mid-way (H4)."""
    try:
        return _run_with_lifetime(argv, capture_output=True, text=True,
                              timeout=timeout)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(argv, 124, "",
                                           f"timed out after {timeout}s")
    except OSError as e:
        return subprocess.CompletedProcess(argv, 127, "", type(e).__name__)


def _agent_pid(label: str, unknown: int | None = None) -> int | None:
    """Running pid, or None when the label is not running. A launchctl
    that hung or could not start answers `unknown` — quiesce passes a
    non-None value so an unverifiable stop is never taken as stopped."""
    r = _run(["launchctl", "print", f"gui/{_uid()}/{label}"])
    if r.returncode != 0:
        return None if r.returncode == 113 else unknown
    m = re.search(r"^\s*pid\s*=\s*(\d+)", r.stdout, re.M)
    return int(m.group(1)) if m else None


def _wait_stopped(label: str, until: float) -> bool:
    """Wait out temporary launchctl print failures; only a confirmed stop
    counts (113, or rc 0 without a pid line). An unknown answer at the
    deadline fails closed."""
    while time.monotonic() < until:
        if _agent_pid(label, unknown=-1) is None:
            break
        time.sleep(0.5)
    return _agent_pid(label, unknown=-1) is None


def _stray_drainer_pids() -> list[int] | None:
    """Same-uid python processes running the drainer scripts — the
    pattern requires an interpreter argv0 so editors, test runners and
    unrelated commands containing the filename never match (H7).
    None = unverifiable (pgrep hung, missing, or exit >1 — 1 is "no
    match"): quiesce must never read that as "no strays"."""
    r = _run(["pgrep", "-u", str(_uid()), "-f", _STRAY_RE], timeout=update_discovery.LOCAL_TIMEOUT_S)
    if r.returncode not in (0, 1):
        return None
    return [int(p) for p in r.stdout.split()
            if p.isdigit() and int(p) != os.getpid()]


# How long the standalone host may take to confirm the update marker, and how long its
# running jobs may then take to end (the restart drain, mcs_standalone.runtime.DRAIN_CAP_S).
STANDALONE_ACK_S = 20
STANDALONE_DRAIN_S = 600


def _standalone_status():
    """Fresh private heartbeat plus a live host PID; stale files prove nothing."""
    try:
        from mcs_standalone.service import status
        value = status(str(Path(DATA).parent))
        return value if all(isinstance(row, dict) for row in value["children"].values()) else None
    except (OSError, ValueError, TypeError, OverflowError, RecursionError):
        return None


def pending_restart(state, sha, rollback_tag=None):
    state["stages"] = []
    if _standalone_restart is not None and _restart_runtime_mode() == "standalone":
        _standalone_restart.pending(state, sha, rollback_tag, _standalone_status, MARKER_PATH)


def acknowledge_restart(state, path, requested, *, require_save=False, publish=None):
    """Only the last request remained. A failed cleanup must never undo a completed apply."""
    if requested is False and "standalone_restart" not in state:
        # The host can disappear between postcheck and the terminal save.
        # Without a verified generation there is no safe automatic retry.
        _report("restart_request_failed", "standalone restart request not saved")
        return 1
    if "standalone_restart" in state:
        if requested is not True:
            _standalone_restart.report(state, False, _report, {})
            return 1
        cleaned = {k: v for k, v in state.items() if k != "standalone_restart"}
        if publish is not None:
            if not publish(state, cleaned):
                return 2
        elif require_save:
            # The parent still owns a durable hold. Keep it on any uncertain publication.
            journal_store.save_state(path, cleaned)
            state.pop("standalone_restart")
        else:
            with suppress(OSError):
                journal_store.save_state(path, cleaned)
    return 0


def resume_restart(state, head, path, *, locks):
    if not hasattr(_standalone_restart, "save_verified"):
        _report("restart_request_failed", "standalone restart helper unavailable")
        return 1
    success = (_restart_runtime_mode() == "standalone"
               and _standalone_restart.resume(
                   state, MARKER_PATH, head, _standalone_status, lambda done: journal_store.save_state(path, done),
                   locks=locks, load=lambda: journal_store.load_state(path)))
    _standalone_restart.report(state, success, _report, _last_report())
    return 0 if success else 1


def _standalone_drainer_problems():
    status = _standalone_status()
    if status is None:
        return ["standalone_host_unverifiable"]
    problems = []
    for job in ("extract-0", "extract-2", "extract-night"):
        row = status["children"].get(job) or {}
        pid = row.get("pid")
        try:
            if type(pid) is not int or pid <= 0 or row.get("kind") != "background":
                raise ValueError("invalid child")
            os.kill(pid, 0)
        except (OSError, ValueError, OverflowError):
            problems.append("drainer_not_running:" + job)
    return problems


def quiesce() -> list[str]:
    """Stop resident drainers + stray helpers; returns old pids' labels
    for restart verification. Marker first — helper launchers (cron
    catchup) must see it before any process is stopped (S8)."""
    _write_marker()
    mode = "standalone" if mcs_util.load_config().get("runtime_mode") == "standalone" else "hermes"
    stopped = _quiesce_for_mode(mode)
    stop_care_board()                   # last: it is what people are using
    return stopped


# The care board finishes the requests it is answering before it exits.
CARE_BOARD_STOP_S = 30


def _care_board_plist() -> str | None:
    path = os.path.join(AGENTS_DIR, service_contract.REMOTE_ACCESS_LABEL + ".plist")
    return path if os.path.exists(path) else None


def stop_care_board() -> None:
    """Stop the resident care board, the only process beside the held jobs that writes the home-care
    ledger. One a person started from a terminal is theirs to stop."""
    if _care_board_plist() is None:
        return
    label = service_contract.REMOTE_ACCESS_LABEL
    _run(["launchctl", "bootout", f"gui/{_uid()}/{label}"])
    if not _wait_stopped(label, time.monotonic() + CARE_BOARD_STOP_S):
        raise UpdateError(f"care_board_stop_failed: {label}")


def start_care_board() -> list[str]:
    """Start the resident care board unless it is loaded already or an unfinished update holds it."""
    plist = _care_board_plist()
    if plist is None or os.environ.get(service_contract.CARE_BOARD_HOLD_ENV):
        return []
    label = service_contract.REMOTE_ACCESS_LABEL
    if _run(["launchctl", "print", f"gui/{_uid()}/{label}"]).returncode == 0 or _bootstrap_agent(label, plist):
        return []
    return [f"bootstrap_failed:{label}"]


@contextmanager
def care_board_held():
    """Keep every start of the care board, here and in the ``services`` child, for after this block."""
    previous = os.environ.get(service_contract.CARE_BOARD_HOLD_ENV)
    os.environ[service_contract.CARE_BOARD_HOLD_ENV] = "1"
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(service_contract.CARE_BOARD_HOLD_ENV, None)
        else:
            os.environ[service_contract.CARE_BOARD_HOLD_ENV] = previous


def _drain_standalone() -> list[str]:
    """Wait for the host's jobs to end; it starts none and stops the drainers under the marker.

    A core job in flight (an attachment page can take minutes) is never killed: it leaves
    after its current item, whose result is redone later, so it gets the drain a host
    restart gives it. A host that does not confirm the marker, or stops confirming it,
    fails within STANDALONE_ACK_S."""
    start = time.monotonic()
    confirm_by, told = start + STANDALONE_ACK_S, False
    while True:
        status = _standalone_status()
        now = time.monotonic()
        if status is not None and status.get("update_in_progress") is True:
            running = sorted(job for job in status["children"] if job != "update")
            if not running:
                return ["extract-0", "extract-2", "extract-night"]
            if now >= start + STANDALONE_DRAIN_S:
                raise UpdateError("standalone_drain_timeout: " + ",".join(running))
            confirm_by = now + STANDALONE_ACK_S
            if not told and now >= start + STANDALONE_ACK_S:
                told = True
                with suppress(OSError, ValueError):
                    print("実行中の処理が終わるのを待っています（最大10分）: " + ", ".join(running), flush=True)
        elif now >= confirm_by:
            raise UpdateError("standalone_quiesce_unverifiable")
        time.sleep(0.2)


def _quiesce_for_mode(mode: str) -> list[str]:
    """Stop the proven runtime after the launcher hold has been established."""
    if mode not in ("hermes", "standalone"):
        raise UpdateError("runtime_mode_unverifiable")
    if mode == "standalone":
        return _drain_standalone()
    for label in service_contract.LEGACY_LABELS:
        if os.path.exists(os.path.join(AGENTS_DIR, label + ".plist")):
            _run(["launchctl", "bootout", f"gui/{_uid()}/{label}"])
    stopped = []
    for label in service_contract.RESIDENT_LABELS:
        _run(["launchctl", "bootout", f"gui/{_uid()}/{label}"])
        deadline = time.monotonic() + 15
        if not _wait_stopped(label, deadline):
            raise UpdateError(f"drainer_stop_failed: {label}")
        stopped.append(label)
    # stray sweep: helpers may have spawned drainers outside launchd
    for i in range(4):
        pids = _stray_drainer_pids()
        if not pids:                   # [] swept, None decided below
            break
        sig = 15 if i < 3 else 9       # TERM, then KILL on the last pass
        for pid in pids:
            with suppress(OSError):
                os.kill(pid, sig)
        time.sleep(1)
    else:
        pids = _stray_drainer_pids()
    if pids is None:
        # fail closed like drainer_stop_failed: callers restart what
        # was stopped and never merge beside an unseen live drainer
        raise UpdateError("stray_drainer_unverifiable")
    if pids:
        raise UpdateError("stray_drainer_survived")
    return stopped


def _bootstrap_agent(label: str, plist: str) -> bool:
    """Verified bootstrap (service_management.launchd_bootstrap — imported at
    process start, so a rolled-back tree never mixes generations)."""
    return launchd_bootstrap(label, plist, _run) is None


def _restart_runtime_mode():
    """Keep an absent config's legacy default distinct from an unreadable config."""
    path = Path(DATA).parent / "config.json"
    try:
        cfg = journal_store.read_control_json(path)
    except FileNotFoundError:
        return None if os.path.lexists(path) else "hermes"
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(cfg, dict):
        return None
    mode = cfg.get("runtime_mode", "hermes")
    return mode if mode in ("hermes", "standalone") else None


def _enable_log_rotation() -> None:
    """Certify mcs.log rotation once services run under this code — every
    writer is then a cooperative append() caller, so rename-rotation strands
    no held descriptor. Fail-soft by design: a refused rotation already
    surfaces every run as a log_rotate error token, and a failed enable must
    not roll back an otherwise verified update."""
    try:
        import run_log
        run_log.enable_rotation(DATA, legacy_writers_closed=True)
    except Exception:
        pass


def restart_agents(bounce: bool = True) -> list[str]:
    """Stop resident drainers before releasing the hold, then verify startup; watchers are
    verified loaded only (R20). Returns list of verify failures. Labels
    not yet started when RESTART_BUDGET_S runs out are reported as
    restart_deadline:<label> (see the T_LAUNCHCTL budget).

    bounce=False is the idempotent ensure-running pass (a repeated
    escalation of the same condition — H4 only needs drainers UP): a
    without an update marker, a running drainer is never touched; one not running,
    not loaded or unverifiable (hung print — fail closed) is started:
    bootstrap unless loaded, then `kickstart` without -k, which starts
    a stopped job and never kills a running one. The care board quiesce()
    stopped comes back in the same call, also when a drainer did not."""
    return _restart_drainers(bounce) + start_care_board()


CARE_BOARD_DOWN = "\nまちそいを起動できませんでした。Macの端末で mcs setup services を実行してください。"


def take_care_board_failure(problems: list[str]) -> str:
    """Remove a care board that did not start from ``problems``; what to add to the notice, or "".

    The program and its records are where they should be, so people are told and nothing is failed for it:
    an unfinished journal would refuse every later update and rollback."""
    failure = f"bootstrap_failed:{service_contract.REMOTE_ACCESS_LABEL}"
    if failure not in problems:
        return ""
    problems.remove(failure)
    return CARE_BOARD_DOWN


def _restart_drainers(bounce: bool) -> list[str]:
    mode = _restart_runtime_mode()
    if mode is None:
        return ["runtime_mode_unverifiable"]
    if mode == "standalone":
        _remove_marker()
        if os.path.lexists(MARKER_PATH):
            return ["update_marker_unverifiable"]
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if not _standalone_drainer_problems():
                return []
            time.sleep(0.2)
        return _standalone_drainer_problems()
    problems = []
    deadline = time.monotonic() + RESTART_BUDGET_S
    # A worker that imported under the marker cannot resume after its removal.
    bounce = bounce or os.path.lexists(MARKER_PATH)
    if bounce:
        for label in service_contract.RESIDENT_LABELS:
            _run(["launchctl", "bootout", f"gui/{_uid()}/{label}"])
            until = min(deadline, time.monotonic() + 15)
            if not _wait_stopped(label, until):
                problems.append(f"drainer_stop_failed:{label}")
        if problems:
            return problems
    _remove_marker()
    if os.path.lexists(MARKER_PATH):
        return ["update_marker_unverifiable"]
    for label in service_contract.RESIDENT_LABELS:
        if time.monotonic() >= deadline:
            problems.append(f"restart_deadline:{label}")
            continue
        plist = os.path.join(AGENTS_DIR, label + ".plist")
        target = f"gui/{_uid()}/{label}"
        if not bounce and _agent_pid(label):
            continue                   # running — never bounce it
        if (bounce or _run(["launchctl", "print", target]).returncode != 0) \
                and not _bootstrap_agent(label, plist):
            problems.append(f"bootstrap_failed:{label}")
            continue
        if not bounce:
            _run(["launchctl", "kickstart", target])
        until = time.monotonic() + 15  # never shadow the budget deadline
        pid = None
        while time.monotonic() < until:
            pid = _agent_pid(label)
            if pid:
                break
            time.sleep(0.5)
        if not pid:
            problems.append(f"drainer_not_running:{label}")
    for label in service_contract.LEGACY_LABELS:
        # still installed = the tree was never moved past the old layout
        # (bail before merge, or a rollback): bring it back as quiesce
        # found it. New services retire it, so after an apply it is gone.
        plist = os.path.join(AGENTS_DIR, label + ".plist")
        if os.path.exists(plist) and not _bootstrap_agent(label, plist):
            problems.append(f"bootstrap_failed:{label}")
    for label in service_contract.WATCHER_LABELS:
        if time.monotonic() >= deadline:
            problems.append(f"restart_deadline:{label}")
            continue
        r = _run(["launchctl", "print", f"gui/{_uid()}/{label}"])
        if r.returncode != 0 and not _bootstrap_agent(
                label, os.path.join(AGENTS_DIR, label + ".plist")):
            problems.append(f"watcher_not_loaded:{label}")
    return problems


UPDATE_NOTICE_HANDOFF_BUDGET_S = 60


def _deliver_update_notices_before_restart(cfg: dict) -> None:
    """Send queued update notices while the pre-restart gateway is still up.

    The caller must hold run.lock (the updater does for its whole pipeline):
    the periodic flush takes the same lock, so no collection tick can take
    one of these notices concurrently. Callers without the lock — a restart
    after a settings save — must not opt in: racing the periodic flush would
    double-send, and they need no handoff anyway since the unchanged tree
    comes back healthy and the post-restart tick sends what is queued. The
    update marker is NOT the discriminator here: it tracks frozen resident
    processes and is already removed mid-post-merge, before the completion
    notice is even enqueued. A notice aimed at the independent LINE WORKS
    adapter never travels the gateway, so the gateway restart does not
    threaten it either. Delivery failures keep the existing outbox
    retry/unknown-hold receipts; restart must still proceed."""
    import notify_sender
    if notify_sender.hermes_free(cfg, notify_sender.target(cfg, "update_notice")):
        return             # the independent sender does not go down with the gateway
    stored = restore_evidence.database_version(LEDGER)
    loaded = getattr(ledger, "SCHEMA_VERSION", None)
    if stored is None or loaded is None or stored != loaded:
        return             # unknown or schema-crossing: the post-restart tick owns the notice
    db = ledger.Ledger(LEDGER)
    try:
        notify_flush.flush(db, limit=20,
                           deadline=time.monotonic() + UPDATE_NOTICE_HANDOFF_BUDGET_S,
                           kinds=frozenset({"update_notice"}))
    finally:
        db.db.close()


def restart_gateway(cfg: dict, *, notice_handoff: bool = False) -> bool | None:
    """Fire-and-forget — a cron-spawned updater is a gateway descendant;
    a synchronous `gateway restart` would wait on ourselves (S12)."""
    if cfg.get("runtime_mode") == "standalone":
        try:
            from mcs_standalone.service import request_restart
            request_restart(str(Path(DATA).parent))
        except (OSError, ValueError):
            _enqueue_notice("[MCS] 独立プロセスの再起動要求を確認できません。更新状態を確認し、常駐プロセスを再起動してください。", notice_code="standalone_restart_failed")
            return False
        return True
    if notice_handoff:
        try:
            _deliver_update_notices_before_restart(cfg)
        except Exception:
            pass
    if _request_gateway_restart is None \
            or not _request_gateway_restart(DATA, AGENTS_DIR, _uid()):
        _enqueue_notice("[MCS] gatewayの再起動要求を保存・起動できません。更新記録と稼働プロセスを確認してください。", notice_code="gateway_restart_failed")


def restart_lineworks(cfg: dict) -> None:
    """Fire-and-forget kickstart of the independent LINE WORKS adapter
    (ai.mcs.lineworks) after the tree changed: a still-running old
    adapter rejects spec keys the new renderer writes and holds every
    new card. A standalone host restarts it as its own child."""
    ntf = cfg.get("notify")
    if cfg.get("runtime_mode", "hermes") != "hermes" or not isinstance(ntf, dict) \
            or ntf.get("interactive") != "lineworks":
        return             # standalone host / unknown runtime: nothing to kick
    try:
        subprocess.Popen(
            ["launchctl", "kickstart", "-k",
             f"gui/{_uid()}/ai.mcs.lineworks"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL, close_fds=True,
            start_new_session=True)
    except OSError:
        # the request was never issued — the same human boundary as a
        # lost gateway restart request (completion is never awaited)
        _enqueue_notice("[MCS] LINE WORKSアダプターの再起動要求を起動できません。"
                        "更新記録と稼働プロセスを確認し、アダプターを再起動してください。", notice_code="lineworks_restart_failed")


def restart_services(cfg: dict, plugin_changed, *, notice_handoff: bool = False) -> bool | None:
    """Every post-apply/rollback restart, after durable bookkeeping.

    notice_handoff is the caller's assertion that it holds run.lock: only then
    may queued update notices be delivered before the gateway restart."""
    requested = None
    if cfg.get("runtime_mode") == "standalone" or plugin_changed:
        requested = restart_gateway(cfg, notice_handoff=notice_handoff)
    restart_lineworks(cfg)
    return requested


def _clean_stale_git_locks() -> list[str]:
    """Stage-0 of every recovery: .git/*.lock leftovers block even
    `reset --hard`. Only locks OLDER than GIT_LOCK_MIN_AGE_S are
    removed — a fresh lock may belong to an unrelated live `git`
    process the user started themselves (H3). update.lock being free
    already proves no updater is alive (S10)."""
    removed = []
    cutoff = time.time() - GIT_LOCK_MIN_AGE_S
    for path in glob.glob(os.path.join(REPO, ".git", "**", "*.lock"),
                          recursive=True):
        with suppress(OSError):
            if os.path.getmtime(path) >= cutoff:
                continue
            os.unlink(path)
            removed.append(path)
    return removed


def _gateway_restart_if_needed(state: dict) -> bool | None:
    applying = state.get("applying") or {}
    applied = (state.get("applied") or [{}])[-1]
    return restart_services(mcs_util.load_config(), applying.get("plugin_changed")
                            or applied.get("plugin_changed"), notice_handoff=True)
