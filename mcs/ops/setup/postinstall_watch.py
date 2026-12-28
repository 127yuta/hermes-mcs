"""初期設定後の動作確認を繰り返し、失敗時のAIエージェント向け修正依頼を保存する。"""
from __future__ import annotations

from contextlib import ExitStack, suppress
import fcntl
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
from typing import Callable

import safe_io

REPOSITORY_URL = "https://github.com/127yuta/hermes-mcs"
COMMAND_TIMEOUT = 90


def _default_runner(argv: list[str], timeout: float) -> dict:
    try:
        doctor = argv[2] == "doctor"
        done = subprocess.run(argv, stdout=subprocess.PIPE if doctor else subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=timeout)
        if doctor and done.returncode == 0:
            return _doctor_result(done.stdout)
        return {"rc": done.returncode}
    except (OSError, subprocess.TimeoutExpired):
        return {"rc": 2}


# Error categories of the first runs' own backlog: a run cut short by its time
# limit, or work deferred to the next pass. Both resume by themselves.
_BACKLOG_CATEGORIES = frozenset({"deadline", "deferred"})


def _backlog_buckets() -> frozenset:
    """The shared report's error buckets that hold nothing but backlog categories.

    The shared report carries only the legacy buckets, so a bucket that also
    holds a category needing a person (the 'incomplete' bucket holds
    window_stalled) can never prove a first-run backlog."""
    from collection_diagnostics import CATEGORIES
    buckets = {row[1] for row in CATEGORIES.values()}
    return frozenset(bucket for bucket in buckets
                     if all(category in _BACKLOG_CATEGORIES
                            for category, row in CATEGORIES.items() if row[1] == bucket))


def _warning_within(collection, buckets: frozenset) -> bool:
    """Whether a collection warning has fully known errors, all in ``buckets``."""
    errors = collection.get("errors") if isinstance(collection, dict) else None
    reasons = errors.get("reasons") if isinstance(errors, dict) else None
    return (isinstance(reasons, dict) and collection.get("status") == "warning"
            and errors.get("state") == "known"
            and all(type(n) is int and (n == 0 or key in buckets) for key, n in reasons.items()))


def _collection_settling(collection) -> bool:
    """Whether a collection warning names only the self-healing first-run backlog.

    A new install imports every patient's history, so its first runs leave
    patients incomplete and hit their time limit. Any other error bucket, or
    error counts that are not fully known, still fails the check."""
    return _warning_within(collection, _backlog_buckets())


def _collection_converging(collection) -> bool:
    """Whether a failing collection warning may still be the first import converging.

    Every incomplete patient also records its fetch reason (unread_capped,
    thread_incomplete, ...) in the shared 'incomplete' bucket, which a first
    import fills. That bucket also holds stops that need a person, so this
    never passes the check: it only waits for the next cycle or the deadline.
    A rate limit also needs another observation, never a healthy verdict."""
    from collection_diagnostics import CATEGORIES
    waiting = {CATEGORIES["incomplete"][1], CATEGORIES["rate_limit"][1]}
    return _warning_within(collection, _backlog_buckets() | waiting)


def _sign_in_buckets():
    from collection_diagnostics import CATEGORIES
    return {CATEGORIES["login"][1], CATEGORIES["browser"][1]}


def _collection_login_only(collection) -> bool:
    """Whether a collection warning names authentication or the browser besides the first-import backlog.

    The services can run before the shared account is registered or signed in.
    The shared authentication and connection buckets also hold
    failures no sign-in clears; the caller waits only while no collection has
    ever succeeded and the record's own codes rule those out."""
    from collection_diagnostics import CATEGORIES
    signed_out = _sign_in_buckets()
    errors = collection.get("errors") if isinstance(collection, dict) else None
    reasons = errors.get("reasons") if isinstance(errors, dict) else None
    return (isinstance(reasons, dict)
            and any(type(reasons.get(key)) is int and reasons[key] > 0 for key in signed_out)
            and _warning_within(collection, _backlog_buckets() | {CATEGORIES["incomplete"][1]} | signed_out))


def _collection_attention(collection) -> list[str]:
    """The fixed attention codes a collection warning reports with a count above zero.

    These sit in the shared 'incomplete' bucket but later runs do not settle
    them, so a first import must not wait on them. A report without the
    attention block (written before it existed) names none."""
    from collection_diagnostics import ATTENTION_CODES
    errors = collection.get("errors") if isinstance(collection, dict) else None
    counts = errors.get("attention") if isinstance(errors, dict) else None
    if not isinstance(counts, dict):
        return []
    return [code for code in ATTENTION_CODES if type(counts.get(code)) is int and counts[code] > 0]


def _doctor_result(raw: bytes) -> dict:
    from support_diagnostics import SCHEMA_VERSION
    try:
        report = json.loads(raw)
        if report["schema_version"] != SCHEMA_VERSION:
            raise ValueError
        mode = report["software"]["mode"]
        if mode not in ("standalone", "hermes"):
            raise ValueError
        checks = report["checks"]
        # Under Hermes a services warning names an optional or advisory finding
        # (no local AI agent, a recovery watchdog pointing at another checkout);
        # errors make it 'blocked' and an unverified domain leaves it 'not_checked'.
        # A standalone host runs every scheduled job itself, and its warnings
        # include a host that is not installed, down or crash-looping, so there
        # only 'healthy' passes.
        # Scopes a first collection can leave pending (restore hold, collection)
        # come last, so waiting for them never hides a failure that needs a fix.
        accepted = {"card_worker": ("healthy",)}
        if mode == "standalone":
            accepted["services"] = ("healthy",)
        elif sys.platform == "darwin":
            accepted["services"] = ("healthy", "warning")
        accepted["restore_delivery"] = ("healthy",)
        for name, statuses in accepted.items():
            if checks[name]["status"] not in statuses:
                return {"rc": 1, "reason": name}
        collection = report["collection"]
        if collection["status"] == "healthy":
            return {"rc": 0, "collection_healthy": True}
        if not _collection_settling(collection):
            attention = _collection_attention(collection)
            if attention:
                return {"rc": 1, "reason": "collection", "attention": attention}
            if _collection_converging(collection):
                return {"rc": 1, "reason": "collection", "waiting": True}
            if _collection_login_only(collection):
                return {"rc": 1, "reason": "collection", "login_only": True}
            return {"rc": 1, "reason": "collection"}
    except (KeyError, TypeError, ValueError, RecursionError):
        return {"rc": 1, "reason": "diagnosis_unverified"}
    return {"rc": 0}


# Failures that only wait for the first collection: never success, no repair
# brief until the deadline.
_WAITING_REASONS = frozenset({"first_collection_pending", "first_collection_converging"})


def _first_collection_pending(home: str, probe: dict) -> bool:
    """Whether a doctor failure only reflects a first collection that has not written yet.

    A new install has no health record and no ledger until its first run ends,
    so collection reads 'unknown' and the restore hold cannot be read. The
    services can record account_unverified, session_expired or bootstrap_error
    with no unread fetch and no success before registration. That record waits too
    while the first collection after sign-in runs. Waiting is never success:
    the probe still fails and the deadline still applies."""
    if probe["name"] != "doctor" or probe["reason"] not in ("collection", "restore_delivery"):
        return False
    data = Path(home) / "data"
    absent = ("health.json",) if probe["reason"] == "collection" else (
        "health.json", "ledger.db", "restore_pending.json")
    if not any(os.path.lexists(data / name) for name in absent):
        return True
    if probe["reason"] == "collection" and probe.get("login_only") is True:
        from browser_setup import collection_never_succeeded
        return collection_never_succeeded(home) and _signed_out_only(data / "health.json")
    return False


def _healthy_without_collection(home: str, result: dict) -> bool:
    """Whether a healthy collection report only comes from runs that read history.

    The first unread fetch can fail and a history-only run follow it: that run
    reports no error while the record still holds no unread fetch and no
    success. Nothing was collected yet, so it waits like a missing record. The
    first import's own backlog is a warning and keeps passing."""
    if result.get("collection_healthy") is not True:
        return False
    from browser_setup import collection_never_succeeded
    return collection_never_succeeded(home)


def _signed_out_only(health: Path) -> bool:
    """Whether the health record's authentication and connection errors only mean nobody has signed in yet.

    An unregistered shared account can leave account_unverified. A different
    account, denied permission or network failure shares one of the same
    buckets but must not wait. Only fixed codes are compared."""
    from collection_diagnostics import CATEGORIES, classify, login_codes
    try:
        record = safe_io.read_json_nofollow(str(health), 1024 * 1024)
    except (OSError, ValueError, RecursionError):
        return False
    errors = record.get("errors") if isinstance(record, dict) else None
    codes = login_codes(errors)
    if codes is None or not isinstance(errors, list):
        return False
    buckets = _sign_in_buckets()
    categories = {category for category in map(classify, errors) if CATEGORIES[category][1] in buckets}
    return (bool(categories) and categories <= {"login", "browser"}
            and codes <= {"session_expired", "account_unverified"})


def _probe_commands(repo: Path) -> list[tuple[str, list[str]]]:
    setup = str(repo / "mcs" / "ops" / "mcs_setup.py")
    return [
        ("check", [sys.executable, setup, "check", "--require-accounts", "--offline"]),
        ("doctor", [sys.executable, setup, "doctor", "--probe", "services", "--probe", "data", "--share"]),
    ]


def _write_at(directory: int, name: str, text: str) -> None:
    tmp = ".postinstall-" + secrets.token_hex(12)
    fd = safe_io.create_exclusive(tmp, dir_fd=directory)
    try:
        with safe_io.fdopen_owned(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, name, src_dir_fd=directory, dst_dir_fd=directory)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(tmp, dir_fd=directory)


def _open_home(home: str, flags: int) -> int:
    """Open the install root; the installer permits one owned root alias."""
    if os.path.islink(home):
        if os.lstat(home).st_uid != os.getuid():
            raise PermissionError("unsafe root link")
        home = os.path.realpath(home)
    fd = os.open(home, flags)
    info = os.fstat(fd)
    if info.st_uid != os.getuid() or info.st_mode & 0o022:
        os.close(fd)
        raise PermissionError("unsafe root directory")
    return fd


def _publish(home: str, status: dict, brief: str | None) -> None:
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
    with ExitStack() as stack:
        directory = _open_home(home, flags)
        stack.callback(os.close, directory)
        for name in ("data", "postinstall-watch"):
            with suppress(FileExistsError):
                os.mkdir(name, 0o700, dir_fd=directory)
            directory = os.open(name, flags, dir_fd=directory)
            stack.callback(os.close, directory)
            info = os.fstat(directory)
            if info.st_uid != os.getuid() or info.st_mode & 0o022:
                raise PermissionError("unsafe directory")
        os.fchmod(directory, 0o700)
        fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if brief is None:
            with suppress(FileNotFoundError):
                os.unlink("agent-repair-brief.md", dir_fd=directory)
        else:
            _write_at(directory, "agent-repair-brief.md", brief)
        _write_at(directory, "status.json", json.dumps(status, ensure_ascii=False, indent=2) + "\n")
        os.fsync(directory)


# The probes discard their own output, so the brief names the command that shows
# each failure in full. Fixed text only: no output, value or path of this host.
_DETAIL_COMMANDS = {
    "check": "~/.local/bin/mcs setup check --require-accounts --offline",
    "doctor": "~/.local/bin/mcs doctor --probe services --probe data",
}
_PROBE_NOTES = {
    "check": "設定確認が「問題」を報告しています。固定URLを使う構成では、専用ChromeでのMCSログイン、固定URLの有効化、"
             "テナント管理者の登録が済むまで問題として数えます（`~/.local/bin/mcs setup accounts` は本人がターミナルで実行します）",
}
_REASON_NOTES = {
    "services": "常駐サービスの確認が正常ではありません。内容は `~/.local/bin/mcs setup check --offline` の「注意」「問題」の行に出ます。"
                "独立動作（standalone）では、注意が1件でも残る間は正常になりません",
    "card_worker": "通知カードの配送処理の状態を確認できません",
    "restore_delivery": "復元後の配信保留の状態を確認できません",
    "collection": "収集の状態が正常ではありません",
    "diagnosis_unverified": "診断結果を読み取れませんでした",
    "deadline": "確認時間内に、連続して正常になりませんでした",
    # Waiting reasons reach the brief only at the deadline: first check the sign-in, then give it time.
    "first_collection_pending": "初回の収集がまだ完了していません。`~/.local/bin/mcs setup browser` で"
                                "薬局の共有MCSアカウントへのログインと登録を確認し、時間を置いて再実行してください",
    "first_collection_converging": "初回の取込みが続いている可能性があります。時間を置いて再実行し、"
                                   "変わらなければ `~/.local/bin/mcs doctor` で収集の状態を確認してください",
}


def _agent_brief(cycle: int, probes: list[dict]) -> str:
    failed = [probe for probe in probes if probe["rc"] != 0]
    parts = [
        "# MCS 初期導入後の動作確認: 修正依頼",
        "",
        "このファイルは `~/.local/bin/mcs setup postinstall` が失敗を検出したときに更新します。",
        "AIエージェントはリポジトリのセッションを終了せず、以下の失敗を修正してから同じコマンドを再実行してください。",
        "",
        f"- リポジトリURL: {REPOSITORY_URL}",
        "- 実行手順: docs/guides/SETUP_AGENT.md",
        "- 確認コマンド: `~/.local/bin/mcs setup postinstall`",
        f"- 失敗した確認回: {cycle}",
        "",
        "## 失敗した確認",
    ]
    for probe in failed:
        parts.append(f"- {probe['name']} (exit {probe['rc']}): {probe['reason']}")
        note = _REASON_NOTES.get(probe["reason"]) or _PROBE_NOTES.get(probe["name"])
        if note:
            parts.append(f"  - {note}")
        command = _DETAIL_COMMANDS.get(probe["name"])
        if command:
            parts.append(f"  - 詳細を表示するコマンド: `{command}`")
        if probe.get("attention"):
            parts.append("  - 自動では解消しない取得未完了の理由: " + ", ".join(probe["attention"])
                         + "（`~/.local/bin/mcs doctor` で収集の状態を確認してから対処）")
    parts.extend([
        "",
        "## 修正の境界",
        "",
        "設定値・秘密値・患者データをこのファイルや会話へ貼らないでください。",
        "実データ・稼働サービス・外部送信を変える操作は、利用者の明示承認がある範囲だけで行ってください。",
        "修正後は `~/.local/bin/mcs setup postinstall` が終了コード0になるまで確認を続けてください。",
        "同じ失敗が続くときは修正を繰り返さず、docs/guides/SETUP_AGENT.md の「7-1」にある"
        "正常にならない条件（固定URLの見送り、復旧監視を省いた導入など）を確認し、利用者へ報告してください。",
    ])
    return "\n".join(parts) + "\n"


def run(*, home: str, repo: str, duration: float = 600.0, interval: float = 60.0,
        stable: int = 2, once: bool = False, runner: Callable | None = None,
        sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
        out: Callable[[str], None] = print) -> int:
    """Run bounded read-only checks until ``stable`` consecutive healthy cycles."""
    if not 0 < duration <= 3600 or not 0 < interval <= 300 or not 1 <= stable <= 5:
        out("確認時間・間隔・成功回数の指定を確認してください")
        return 2
    runner = runner or _default_runner
    root = Path(repo)
    state_dir = Path(home) / "data" / "postinstall-watch"
    brief_path = state_dir / "agent-repair-brief.md"
    start = clock()
    deadline = start + duration
    cycle = 0
    healthy_streak = 0
    while True:
        cycle += 1
        probes = []
        for name, argv in _probe_commands(root):
            remaining = deadline - clock()
            if remaining <= 0:
                probes.append({"name": name, "rc": 1, "reason": "deadline"})
                break
            result = runner(argv, min(COMMAND_TIMEOUT, remaining))
            if clock() >= deadline:
                probes.append({"name": name, "rc": 1, "reason": "deadline"})
                break
            probe = {"name": name, "rc": int(result["rc"]),
                     "reason": result.get("reason", "command_failed")}
            if result.get("attention"):
                probe["attention"] = list(result["attention"])
            if result.get("login_only") is True:
                probe["login_only"] = True
            if _healthy_without_collection(home, result):
                probe.update(rc=1, reason="first_collection_pending")
            elif probe["rc"] != 0 and result.get("waiting") is True:
                probe["reason"] = "first_collection_converging"
            elif probe["rc"] != 0 and _first_collection_pending(home, probe):
                probe["reason"] = "first_collection_pending"
            probes.append(probe)
        failed = [probe for probe in probes if probe["rc"] != 0]
        waiting = bool(failed) and all(p["reason"] in _WAITING_REASONS for p in failed)
        status = {"version": 1, "cycle": cycle, "healthy": not failed,
                  "healthy_streak": 0 if failed else healthy_streak + 1,
                  "checks": [{"name": p["name"], "rc": p["rc"]} for p in probes],
                  "updated_at": time.time()}
        try:
            _publish(home, status, _agent_brief(cycle, probes) if failed and not waiting else None)
        except OSError:
            out("確認結果の保存先を準備できませんでした。保存先の権限と空き容量を確認してください")
            return 1
        if waiting:
            healthy_streak = 0
            out(f"導入後の動作確認: 初回収集の完了待ち（{cycle}回目）")
        elif failed:
            healthy_streak = 0
            out(f"導入後の動作確認: 要修正（{cycle}回目）。AIエージェント向け修正依頼: {brief_path}")
        else:
            healthy_streak += 1
            out(f"導入後の動作確認: 正常（{healthy_streak}/{stable}回）")
            if once or healthy_streak >= stable:
                return 0
        if once:
            return 1
        now = clock()
        if now < deadline:
            sleep(min(interval, max(0.0, deadline - now)))
        if clock() >= deadline:
            expired = {"name": "deadline", "rc": 1, "reason": "deadline"}
            status = {"version": 1, "cycle": cycle, "healthy": False,
                      "healthy_streak": healthy_streak, "complete": False, "reason": "deadline",
                      "checks": [{"name": p["name"], "rc": p["rc"]} for p in probes],
                      "updated_at": time.time()}
            try:
                _publish(home, status, _agent_brief(cycle, [*probes, expired]))
            except OSError:
                out("確認結果の保存先を準備できませんでした。保存先の権限と空き容量を確認してください")
                return 1
            out("導入後の動作確認: 正常終了を確認できませんでした。修正後に `~/.local/bin/mcs setup postinstall` を再実行してください")
            return 1
