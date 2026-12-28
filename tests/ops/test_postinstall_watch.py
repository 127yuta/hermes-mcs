"""Post-install verification is bounded, read-only and leaves an agent repair brief."""
import json
from pathlib import Path

import pytest

import mcs_cli
import mcs_setup
import postinstall_watch


def _runner(results):
    calls = []

    def run(argv, timeout):
        calls.append((list(argv), timeout))
        rc, output = results[len(calls) - 1]
        return {"rc": rc, "output": output}

    return run, calls


def test_once_success_writes_bounded_status(tmp_path):
    runner, calls = _runner([(0, "設定確認: 正常"), (0, "動作診断: 正常")])
    messages = []
    rc = postinstall_watch.run(home=str(tmp_path), repo="/synthetic/repo", once=True,
                               runner=runner, sleep=lambda _: None, out=messages.append)
    assert rc == 0
    assert [call[0][2] for call in calls] == ["check", "doctor"]
    assert "--probe" in calls[1][0] and "services" in calls[1][0] and "data" in calls[1][0]
    status = json.loads((tmp_path / "data/postinstall-watch/status.json").read_text())
    assert status["healthy"] is True and status["healthy_streak"] == 1
    assert "正常" in messages[-1]
    assert not (tmp_path / "data/postinstall-watch/agent-repair-brief.md").exists()


def test_failure_brief_excludes_raw_output_and_is_retired_on_recovery(tmp_path):
    runner, _calls = _runner([(1, "check failed synthetic"), (0, "doctor ok")])
    rc = postinstall_watch.run(home=str(tmp_path), repo="/synthetic/repo", once=True,
                               runner=runner, sleep=lambda _: None, out=lambda _: None)
    assert rc == 1
    brief = (tmp_path / "data/postinstall-watch/agent-repair-brief.md").read_text()
    assert "command_failed" in brief
    assert "check failed synthetic" not in brief
    assert "doctor ok" not in brief
    assert postinstall_watch.REPOSITORY_URL in brief
    assert "セッションを終了せず" in brief
    status = json.loads((tmp_path / "data/postinstall-watch/status.json").read_text())
    assert status["healthy"] is False
    assert oct((tmp_path / "data/postinstall-watch/agent-repair-brief.md").stat().st_mode & 0o777) == "0o600"

    runner, _ = _runner([(0, ""), (0, "")])
    assert postinstall_watch.run(home=str(tmp_path), repo="/synthetic", once=True, runner=runner) == 0
    assert not (tmp_path / "data/postinstall-watch/agent-repair-brief.md").exists()


def test_failure_brief_names_the_command_that_shows_each_failure(tmp_path):
    """The probes discard their own output, so the brief is the only lead back to
    the details: the account-requiring check and the doctor scopes that ran."""
    results = iter([{"rc": 1}, {"rc": 1, "reason": "services"}])
    rc = postinstall_watch.run(home=str(tmp_path), repo="/synthetic/repo", once=True,
                               runner=lambda argv, timeout: next(results),
                               sleep=lambda _: None, out=lambda _: None)
    assert rc == 1
    brief = (tmp_path / "data/postinstall-watch/agent-repair-brief.md").read_text()
    assert "`~/.local/bin/mcs setup check --require-accounts --offline`" in brief
    assert "`~/.local/bin/mcs doctor --probe services --probe data`" in brief
    assert "`~/.local/bin/mcs setup postinstall`" in brief
    assert "`mcs " not in brief
    # A standalone host passes only without warnings; the brief says so instead of looping.
    assert "注意が1件でも残る間は正常になりません" in brief


@pytest.mark.parametrize("duration,interval", [(float("nan"), 1), (1, float("nan"))])
def test_nonfinite_budget_rejected(tmp_path, duration, interval):
    assert postinstall_watch.run(home=str(tmp_path), repo="/synthetic", duration=duration,
                                 interval=interval, runner=lambda *_: pytest.fail("probe ran")) == 2


def test_deadline_stops_probes_even_when_command_succeeds(tmp_path):
    now = [0.0]
    def runner(argv, timeout):
        assert argv[2] == "check" and timeout == 1
        now[0] += 2
        return {"rc": 0}

    assert postinstall_watch.run(home=str(tmp_path), repo="/synthetic", once=True, duration=1,
                                 clock=lambda: now[0], runner=runner) == 1
    assert "deadline" in (tmp_path / "data/postinstall-watch/agent-repair-brief.md").read_text()


def _shared_doctor(**checks):
    from support_diagnostics import SCHEMA_VERSION
    healthy = {"status": "healthy"}
    return {"schema_version": SCHEMA_VERSION, "software": {"mode": "standalone"},
            "checks": {**dict.fromkeys(("services", "card_worker", "restore_delivery"), healthy),
                       **{name: {"status": status} for name, status in checks.items()}},
            "collection": healthy}


@pytest.mark.parametrize("scope", [None, "collection", "card_worker", "restore_delivery"])
def test_shared_doctor_requires_observations(scope):
    report = _shared_doctor()
    if scope == "collection":
        report["collection"] = {"status": "unknown"}
    elif scope:
        report["checks"][scope] = {"status": "warning"}
    assert postinstall_watch._doctor_result(json.dumps(report).encode())["rc"] == int(scope is not None)
    assert postinstall_watch._doctor_result(b"invalid")["rc"] == 1


@pytest.mark.parametrize("status,rc", [("healthy", 0), ("warning", 0), ("blocked", 1),
                                       ("not_checked", 1), ("unknown", 1)])
def test_services_warning_alone_passes_but_errors_and_unverified_fail(status, rc, monkeypatch):
    # Under Hermes an optional finding (no local AI agent, --no-llm, a worktree
    # checkout) is only a warning; an error or an unanswered launchctl domain still fails.
    monkeypatch.setattr(postinstall_watch.sys, "platform", "darwin")
    report = _shared_doctor(services=status)
    report["software"]["mode"] = "hermes"
    result = postinstall_watch._doctor_result(json.dumps(report).encode())
    assert result["rc"] == rc and (rc == 0 or result["reason"] == "services")


@pytest.mark.parametrize("platform", ["darwin", "linux"])
def test_standalone_services_warning_fails(monkeypatch, platform):
    # A standalone host that is not installed, down or crash-looping is only a
    # services warning, and then no scheduled collection runs at all.
    monkeypatch.setattr(postinstall_watch.sys, "platform", platform)
    result = postinstall_watch._doctor_result(json.dumps(_shared_doctor(services="warning")).encode())
    assert result == {"rc": 1, "reason": "services"}


def _first_run_doctor(tmp_path, monkeypatch, errors, *, incomplete_projects=3):
    """The shared doctor report a new install produces from its own first health record."""
    import time
    from collection_diagnostics import FETCH_LABELS, error_counts
    from support_diagnostics import shared_report
    at = time.time() - 10
    incomplete = {"state": "known", "projects": incomplete_projects,
                  "reasons": {**dict.fromkeys(FETCH_LABELS, 0), "thread_incomplete": incomplete_projects},
                  "parent_bodies": 0, "oldest_observed_age_s": None, "age_unknown": 0}
    health = tmp_path / "data" / "health.json"
    health.parent.mkdir(parents=True, exist_ok=True)
    health.write_text(json.dumps({"at": at, "unread_at": at, "overall": "degraded", "collection_diagnostics": {
        "observed_at": at, "errors": error_counts(errors), "incomplete": incomplete}}))
    import setup_doctor
    collection = setup_doctor._doctor_collection({}, probe=True, home=str(tmp_path))
    healthy = {"status": "healthy", "errors": 0, "warnings": 0}
    return shared_report({"mode": "standalone", "collection": collection,
                          "checks": dict.fromkeys(("services", "card_worker", "restore_delivery"), healthy)})


@pytest.mark.parametrize("errors,incomplete,rc", [
    (["deadline_exceeded", "deadline_deferred:derive"], 3, 0),       # the first import's own backlog
    ([], 3, 0),
    (["session_expired"], 3, 1),                                      # a real failure still fails
    (["deadline_exceeded", "db 7: write_failed"], 0, 1),
    # The shared 'incomplete' bucket also holds errors that need a person
    # (a stopped initial history, an unknown mark result, a refused URL);
    # history_incomplete is also recorded when a history job fails as window_stalled.
    (["deadline_exceeded", "import 7: window_stalled"], 3, 1),
    (["mark 7: mark_result_unknown"], 3, 1),
    (["attachment 7: url_not_allowed"], 3, 1),
    (["import 7: history_incomplete"], 3, 1),
])
def test_first_run_backlog_warning_passes_but_other_collection_errors_fail(
        tmp_path, monkeypatch, errors, incomplete, rc):
    report = _first_run_doctor(tmp_path, monkeypatch, errors, incomplete_projects=incomplete)
    assert report["collection"]["status"] == "warning"
    result = postinstall_watch._doctor_result(json.dumps(report).encode())
    assert result["rc"] == rc and (rc == 0 or result["reason"] == "collection")


def _doctor_fails(reason):
    def run(argv, timeout):
        return {"rc": 0} if argv[2] == "check" else {"rc": 1, "reason": reason}
    return run


@pytest.mark.parametrize("reason", ["collection", "restore_delivery"])
def test_missing_first_collection_waits_without_repair_brief(tmp_path, reason):
    messages = []
    assert postinstall_watch.run(home=str(tmp_path), repo="/synthetic", once=True,
                                 runner=_doctor_fails(reason), out=messages.append) == 1
    status = json.loads((tmp_path / "data/postinstall-watch/status.json").read_text())
    assert status["healthy"] is False and status["healthy_streak"] == 0
    assert "初回収集の完了待ち" in messages[-1]
    assert not (tmp_path / "data/postinstall-watch/agent-repair-brief.md").exists()


@pytest.mark.parametrize("reason,present", [
    ("collection", "health.json"),            # a record exists: unknown means unreadable
    ("restore_delivery", "ledger.db"),        # the ledger exists: the hold is really unverified
    ("restore_delivery", "restore_pending.json"),
    ("card_worker", None),                    # only collection and the restore hold can wait
])
def test_first_collection_wait_never_hides_other_failures(tmp_path, reason, present):
    (tmp_path / "data").mkdir(mode=0o700)
    if present:
        (tmp_path / "data" / present).write_text("synthetic")
    messages = []
    assert postinstall_watch.run(home=str(tmp_path), repo="/synthetic", once=True,
                                 runner=_doctor_fails(reason), out=messages.append) == 1
    brief = (tmp_path / "data/postinstall-watch/agent-repair-brief.md").read_text()
    assert f"doctor (exit 1): {reason}" in brief and "要修正" in messages[-1]


def test_waiting_for_restore_hold_never_hides_blocked_services():
    report = _shared_doctor(services="blocked", restore_delivery="warning")
    assert postinstall_watch._doctor_result(json.dumps(report).encode()) == {"rc": 1, "reason": "services"}


@pytest.mark.parametrize("errors,waiting", [
    (["unread: http_error(status=429)"], True),
    (["rate_limited", "project 7: unread_capped", "deadline_exceeded"], True),
    (["rate_limit", "account_mismatch"], False),
    (["rate_limit", "unread: network_error"], False),
    (["rate_limit", "import 7: window_stalled"], False),
    (["rate_limit", "unknown_failure"], False),
    (["project 7: unread_capped"], True),            # every incomplete patient records its reason
    (["project 7: thread_incomplete", "deadline_exceeded"], True),
    (["probe 7: history_incomplete"], True),
    (["project 7: unread_capped", "session_expired"], False),   # a real failure is not waited on
    (["project 7: unread_capped", "db 7: write_failed"], False),
    (["attach 7: download_failed"], True),           # retried on the next run
    (["attach 7: url_not_allowed"], True),           # permanent: recorded as failed, not repeated
    # incomplete-bucket reasons later runs do not settle fail at once
    (["project 7: unread_capped", "import 7: window_stalled"], False),
    (["mark 7: mark_result_unknown"], False),
    (["backfill 7: coverage_stalled_failed"], False),
    (["thread_read: reply_failed"], False),
])
def test_first_import_incomplete_waits_but_never_passes(tmp_path, monkeypatch, errors, waiting):
    report = _first_run_doctor(tmp_path, monkeypatch, errors)
    result = postinstall_watch._doctor_result(json.dumps(report).encode())
    assert result["rc"] == 1 and result["reason"] == "collection"
    assert result.get("waiting", False) is waiting
    messages = []
    assert postinstall_watch.run(home=str(tmp_path), repo="/synthetic", once=True,
                                 runner=lambda argv, timeout: {"rc": 0} if argv[2] == "check" else result,
                                 out=messages.append) == 1
    brief = tmp_path / "data/postinstall-watch/agent-repair-brief.md"
    assert brief.exists() is not waiting
    assert ("初回収集の完了待ち" in messages[-1]) is waiting


def test_attention_reason_fails_at_once_with_fixed_codes_in_brief(tmp_path, monkeypatch):
    report = _first_run_doctor(tmp_path, monkeypatch, [
        "project 7: unread_capped", "import 7: window_stalled", "mark 8: mark_result_unknown"])
    result = postinstall_watch._doctor_result(json.dumps(report).encode())
    assert result == {"rc": 1, "reason": "collection",
                      "attention": ["window_stalled", "mark_result_unknown"]}
    messages = []
    assert postinstall_watch.run(home=str(tmp_path), repo="/synthetic", once=True,
                                 runner=lambda argv, timeout: {"rc": 0} if argv[2] == "check" else result,
                                 out=messages.append) == 1
    assert "要修正" in messages[-1]
    brief = (tmp_path / "data/postinstall-watch/agent-repair-brief.md").read_text()
    assert "doctor (exit 1): collection" in brief
    assert "window_stalled, mark_result_unknown" in brief


def test_report_without_attention_block_keeps_waiting(tmp_path, monkeypatch):
    report = _first_run_doctor(tmp_path, monkeypatch, ["project 7: unread_capped"])
    del report["collection"]["errors"]["attention"]
    result = postinstall_watch._doctor_result(json.dumps(report).encode())
    assert result == {"rc": 1, "reason": "collection", "waiting": True}


def test_first_collection_wait_still_fails_at_deadline(tmp_path):
    now = [0.0]

    def sleep(seconds):
        now[0] += seconds

    assert postinstall_watch.run(home=str(tmp_path), repo="/synthetic", duration=5, interval=5,
                                 runner=_doctor_fails("collection"), sleep=sleep,
                                 clock=lambda: now[0], out=lambda _: None) == 1
    status = json.loads((tmp_path / "data/postinstall-watch/status.json").read_text())
    assert status["healthy"] is False and status["reason"] == "deadline"
    brief = (tmp_path / "data/postinstall-watch/agent-repair-brief.md").read_text()
    assert "first_collection_pending" in brief and "deadline" in brief
    # A wait that ran out names the sign-in to check instead of a repair.
    assert "`~/.local/bin/mcs setup browser`" in brief
    assert "薬局の共有MCSアカウント" in brief and "登録" in brief


def test_default_runner_does_not_accept_unverified_success(tmp_path, monkeypatch):
    import subprocess
    def probe(argv, *, stdout, stderr, timeout):
        assert stderr == subprocess.DEVNULL
        if argv[2] == "check":
            assert stdout == subprocess.DEVNULL
            return subprocess.CompletedProcess(argv, 0)
        assert "--share" in argv and stdout == subprocess.PIPE
        return subprocess.CompletedProcess(argv, 0, stdout=b"synthetic unverified report")
    monkeypatch.setattr(subprocess, "run", probe)
    assert postinstall_watch.run(home=str(tmp_path), repo="/synthetic", once=True) == 1
    brief = (tmp_path / "data/postinstall-watch/agent-repair-brief.md").read_text()
    assert "diagnosis_unverified" in brief and "synthetic unverified report" not in brief


def test_unverified_output_directory_leaves_external_directory_untouched(tmp_path):
    root = tmp_path / "install"
    data = root / "data"
    data.mkdir(parents=True)
    outside = tmp_path / "elsewhere"
    outside.mkdir(mode=0o755)
    before = outside.stat().st_mode
    (data / "postinstall-watch").symlink_to(outside, target_is_directory=True)
    runner, _ = _runner([(0, ""), (0, "")])
    assert postinstall_watch.run(home=str(root), repo="/synthetic", once=True, runner=runner) == 1
    assert outside.stat().st_mode == before and list(outside.iterdir()) == []


def test_continuous_requires_configured_success_streak(tmp_path):
    runner, calls = _runner([
        (0, "ok1"), (0, "ok2"),
        (0, "ok3"), (0, "ok4"),
    ])
    sleeps = []
    times = iter([0.0, 0.0])
    rc = postinstall_watch.run(home=str(tmp_path), repo="/synthetic/repo", duration=300.0,
                               interval=5.0, stable=2, runner=runner,
                               sleep=sleeps.append, clock=lambda: next(times, 0.0), out=lambda _: None)
    assert rc == 0
    assert len(calls) == 4
    assert sleeps == [5.0]
    status = json.loads((tmp_path / "data/postinstall-watch/status.json").read_text())
    assert status["healthy_streak"] == 2


def test_cli_rejects_unbounded_watch(tmp_path, monkeypatch):
    monkeypatch.setattr(mcs_setup, "HOME", str(tmp_path))
    assert mcs_setup.main(["postinstall", "--duration", "0"]) == 2


def test_cli_wires_postinstall_command(tmp_path, monkeypatch):
    seen = {}

    def fake_run(**kwargs):
        seen.update(kwargs)
        return 0

    monkeypatch.setattr(postinstall_watch, "run", fake_run)
    monkeypatch.setattr(mcs_setup, "HOME", str(tmp_path))
    assert mcs_setup.main(["postinstall", "--once", "--stable", "1"]) == 0
    assert seen["home"] == str(tmp_path)
    assert seen["once"] is True and seen["stable"] == 1
    assert (Path(seen["repo"]) / "mcs" / "ops" / "mcs_setup.py").is_file()


def test_public_setup_route_reaches_postinstall(monkeypatch):
    monkeypatch.setenv("MCS_LIFECYCLE_PINNED", "1")
    seen = []
    monkeypatch.setattr(postinstall_watch, "run", lambda **kwargs: seen.append(kwargs) or 0)
    assert mcs_cli.main(["setup", "postinstall", "--once"]) == 0
    assert seen and seen[0]["once"] is True


def test_installer_accepted_private_root_symlink_is_used_but_child_symlink_stays_rejected(tmp_path):
    target = tmp_path / "target-home"
    target.mkdir(mode=0o700)
    alias = tmp_path / "alias-home"
    alias.symlink_to(target, target_is_directory=True)
    runner, _ = _runner([(0, ""), (0, "")])
    assert postinstall_watch.run(home=str(alias), repo="/synthetic", once=True, runner=runner) == 0
    assert json.loads((target / "data/postinstall-watch/status.json").read_text())["healthy"] is True

    outside = tmp_path / "outside"
    outside.mkdir(mode=0o755)
    (target / "data/postinstall-watch").rename(target / "data/postinstall-watch.saved")
    (target / "data/postinstall-watch").symlink_to(outside, target_is_directory=True)
    def always_ok(*_args):
        return {"rc": 0}
    assert postinstall_watch.run(home=str(alias), repo="/synthetic", once=True, runner=always_ok) == 1
    assert list(outside.iterdir()) == []


def test_deadline_before_required_streak_publishes_failed_status_and_brief(tmp_path):
    now = [0.0]
    runner, _ = _runner([(0, ""), (0, "")])

    def clock():
        return now[0]

    def sleep(seconds):
        now[0] += seconds

    assert postinstall_watch.run(home=str(tmp_path), repo="/synthetic", duration=5, interval=5,
                                 stable=2, runner=runner, sleep=sleep, clock=clock,
                                 out=lambda _: None) == 1
    status = json.loads((tmp_path / "data/postinstall-watch/status.json").read_text())
    assert status["healthy"] is False and status["complete"] is False and status["reason"] == "deadline"
    assert status["healthy_streak"] == 1
    assert "deadline" in (tmp_path / "data/postinstall-watch/agent-repair-brief.md").read_text()


def test_probe_check_uses_offline_mode():
    commands = dict(postinstall_watch._probe_commands(Path("/synthetic/repo")))
    assert commands["check"][-1] == "--offline"
    assert "--require-accounts" in commands["check"]


def test_writable_resolved_root_is_rejected_before_data_is_created(tmp_path):
    target = tmp_path / "target-home"
    target.mkdir(mode=0o777)
    target.chmod(0o777)
    alias = tmp_path / "alias-home"
    alias.symlink_to(target, target_is_directory=True)
    runner, _ = _runner([(0, ""), (0, "")])
    assert postinstall_watch.run(home=str(alias), repo="/synthetic", once=True, runner=runner) == 1
    assert not (target / "data").exists()


def _pre_login_doctor(tmp_path, errors, *, fetched=False, succeeded=False):
    """The shared doctor report from the health record the services leave before the first sign-in."""
    import time
    from collection_diagnostics import FETCH_LABELS, error_counts
    from support_diagnostics import shared_report
    import setup_doctor
    at = time.time() - 10
    incomplete = {"state": "known", "projects": 0, "reasons": dict.fromkeys(FETCH_LABELS, 0),
                  "parent_bodies": 0, "oldest_observed_age_s": None, "age_unknown": 0}
    health = tmp_path / "data" / "health.json"
    health.parent.mkdir(parents=True, exist_ok=True)
    health.write_text(json.dumps({"at": at, "unread_at": at if fetched else None, "last_ok_at": at if succeeded else None,
                                  "overall": "failed" if errors else "degraded",
                                  "errors": list(errors), "collection_diagnostics": {
                                      "observed_at": at, "errors": error_counts(errors),
                                      "incomplete": incomplete}}))
    collection = setup_doctor._doctor_collection({}, probe=True, home=str(tmp_path))
    healthy = {"status": "healthy", "errors": 0, "warnings": 0}
    return shared_report({"mode": "standalone", "collection": collection,
                          "checks": dict.fromkeys(("services", "card_worker", "restore_delivery"), healthy)})


@pytest.mark.parametrize("errors,fetched,waiting", [
    (["unread: session_expired"], False, True),       # first collection after sign-in still running
    (["unread: session_expired"], True, False),       # a collection once fetched: a real expiry
    (["unread: session_expired", "db 7: write_failed"], False, False),
    # The first scheduled check can precede registration of the pharmacy's shared account.
    (["account_unverified"], False, True),
    (["account_unverified", "bootstrap_error", "unread: session_expired"], False, True),
    (["account_unverified"], True, False),
    (["account_unverified", "account_mismatch"], False, False),
    (["account_unverified", "unread: network_error"], False, False),
    (["account_unverified", "unread: http_error(status=503)"], False, False),
    (["account_unverified", "unread: http_error(status=403)"], False, False),
    (["unread: session_expired", "forbidden"], False, False),
    # signed in to another MCS account: the same doctor bucket, but no first collection clears it
    (["account_mismatch"], False, False),
    (["unread: session_expired", "account_mismatch"], False, False),
    (["account_mismatch"], True, False),
    # past the bounded scan the remaining codes are unknown, so nothing is waited on
    (["unread: session_expired"] * 256 + ["account_mismatch"], False, False),
    (["unread: session_expired"] * 257, False, False),
    # before the first sign-in there is no browser and no saved token to read a session from
    (["bootstrap_error"], False, True),
    (["bootstrap_error", "unread: session_expired"], False, True),
    (["bootstrap_error"], True, False),
    # the same doctor bucket holds real connection failures, which no sign-in clears
    (["bootstrap_error", "unread: network_error"], False, False),
    (["unread: http_error(status=503)"], False, False),
    (["bootstrap_error"] * 257, False, False),
])
def test_pre_login_session_expired_waits_for_first_collection(tmp_path, errors, fetched, waiting):
    report = _pre_login_doctor(tmp_path, errors, fetched=fetched)
    result = postinstall_watch._doctor_result(json.dumps(report).encode())
    assert result["rc"] == 1 and result["reason"] == "collection"
    messages = []
    assert postinstall_watch.run(home=str(tmp_path), repo="/synthetic", once=True,
                                 runner=lambda argv, timeout: {"rc": 0} if argv[2] == "check" else result,
                                 out=messages.append) == 1
    brief = tmp_path / "data/postinstall-watch/agent-repair-brief.md"
    assert brief.exists() is not waiting
    assert ("初回収集の完了待ち" in messages[-1]) is waiting


def test_rate_limit_before_first_fetch_waits_without_passing_and_reports_at_deadline(tmp_path):
    report = _pre_login_doctor(tmp_path, ["unread: http_error(status=429)"], fetched=False)
    probe = postinstall_watch._doctor_result(json.dumps(report).encode())
    assert probe == {"rc": 1, "reason": "collection", "waiting": True}
    now = [0.0]
    folder = tmp_path / "data/postinstall-watch"
    brief = folder / "agent-repair-brief.md"

    def sleep(seconds):
        assert not brief.exists()
        status = json.loads((folder / "status.json").read_text())
        assert status["healthy"] is False and status["healthy_streak"] == 0
        now[0] += seconds

    assert postinstall_watch.run(home=str(tmp_path), repo="/synthetic", duration=10, interval=5,
                                 runner=lambda argv, timeout: {"rc": 0} if argv[2] == "check" else probe,
                                 clock=lambda: now[0], sleep=sleep, out=lambda _: None) == 1
    assert now == [10.0]
    text = brief.read_text()
    assert "first_collection_converging" in text and "deadline" in text


def test_unverified_account_after_a_previous_success_never_waits(tmp_path):
    report = _pre_login_doctor(tmp_path, ["account_unverified"], succeeded=True)
    result = postinstall_watch._doctor_result(json.dumps(report).encode())
    assert result == {"rc": 1, "reason": "collection", "login_only": True}
    assert not postinstall_watch._first_collection_pending(str(tmp_path), {"name": "doctor", **result})


@pytest.mark.parametrize("errors,fetched,waiting", [
    ([], False, True),                      # a history-only run after a failed first unread fetch
    ([], True, False),
    (["deadline_exceeded"], False, False),  # the first import's own backlog keeps passing
])
def test_healthy_record_without_an_unread_fetch_waits(tmp_path, errors, fetched, waiting):
    report = _pre_login_doctor(tmp_path, errors, fetched=fetched)
    result = postinstall_watch._doctor_result(json.dumps(report).encode())
    assert result["rc"] == 0
    messages = []
    assert postinstall_watch.run(home=str(tmp_path), repo="/synthetic", once=True,
                                 runner=lambda argv, timeout: {"rc": 0} if argv[2] == "check" else result,
                                 out=messages.append) == int(waiting)
    assert ("初回収集の完了待ち" in messages[-1]) is waiting
    status = json.loads((tmp_path / "data/postinstall-watch/status.json").read_text())
    assert status["healthy"] is not waiting
    assert not (tmp_path / "data/postinstall-watch/agent-repair-brief.md").exists()
