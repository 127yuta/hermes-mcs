"""Only a registered developer approves an update, a rollback or a restore from a screen or a chat (#1306)."""
import json
import sqlite3
import time
import uuid

import pytest

import command_drain
import developer_cli
import homecare_catalog
import homecare_staff_login
import homecare_store
import mcs_config
import mcs_requests
import mcs_update
import mcs_util
import restore_evidence
import settings_ops
import update_developers
import update_execution
import update_launch
import update_reservation
from ledger import Ledger
from mcs_config import validate_config

DEV = "slack:T0SYNTH:U0DEV"
LOGIN = "dev@example.invalid"
_staff_with = developer_cli._staff_with      # the real lookup, under the stub of `terminal`


def _cfg(*developers, **update):
    return {"update": {"mode": "notify", "developers": list(developers), **update}}


def _req(cmd="ops.update_apply", actor=DEV, **fields):
    req = {"version": 1, "cmd": cmd, "command_id": str(uuid.uuid4()), "actor": actor, "human_confirmed": True,
           "project_id": None, "reason": "synthetic"}
    if cmd == "ops.update_apply":
        req.update(tag="v1.2.3", target_sha="a" * 40, base_sha="b" * 40)
    elif cmd in ("ops.update_schedule", "ops.update_undo"):
        begin, end = update_reservation.window("now", time.time())
        req.update(tag="v1.2.3", target_sha="a" * 40, base_sha="b" * 40, start="now", not_before=begin, not_after=end)
    elif cmd == "ops.update_cancel":
        req.update(reservation_id=str(uuid.uuid4()))
    elif cmd == "ops.restore_approve":
        req.update(report_id="a" * 64, backup_sha256="b" * 64, backup_schema=1)
    return {**req, **fields}


@pytest.fixture
def intake(tmp_path, monkeypatch):
    """Apply one command on a temporary ledger under the given configuration."""
    wrapper = tmp_path / "mcs_update.sh"
    wrapper.write_text("#!/bin/sh\n")
    monkeypatch.setattr(update_launch, "HERMES_WRAPPER", str(wrapper))
    monkeypatch.setattr(update_launch, "wrapper_path", lambda *_a, **_k: str(wrapper))

    def apply(req, cfg):
        monkeypatch.setattr(mcs_util, "load_config", lambda *_a: cfg)
        monkeypatch.setattr(mcs_util, "load_config_marked", lambda *_a: cfg)
        db = Ledger(str(tmp_path / "ledger.db"))
        try:
            return mcs_requests.apply_command(db, req)
        finally:
            db.close()
    return apply


@pytest.mark.parametrize("cmd", sorted(update_developers.GATED_COMMANDS))
@pytest.mark.parametrize("actor", [DEV, f"tailscale:{LOGIN}", "discord:42", "staff:1", "local-operator"])
def test_intake_refuses_everyone_while_nobody_is_registered(intake, cmd, actor):
    receipt = intake(_req(cmd, actor), _cfg())
    assert (receipt["outcome"], receipt["error"]) == ("rejected", "developer_not_registered")


@pytest.mark.parametrize("cmd", sorted(update_developers.GATED_COMMANDS - {update_reservation.CANCEL}))
def test_intake_accepts_only_the_registered_actor(intake, cmd, monkeypatch):
    monkeypatch.setattr(update_reservation, "undone_from", lambda _state: ("b" * 40, "a" * 40))
    cfg = _cfg({"actor": DEV})
    assert intake(_req(cmd), cfg)["outcome"] == "applied"
    assert intake(_req(cmd, "slack:T0SYNTH:U0OTHER"), cfg)["error"] == "developer_not_registered"
    assert intake(_req(cmd, "slack:T0OTHER:U0DEV"), cfg)["error"] == "developer_not_registered"


def test_the_terminal_approves_a_restore_with_nobody_registered_but_a_chat_cannot_claim_it(intake):
    assert intake(_req("ops.restore_approve", "synthetic-human", origin="terminal"), _cfg())["outcome"] == "applied"
    assert intake(_req("ops.restore_approve", "synthetic-human"), _cfg())["error"] == "developer_not_registered"
    for actor in (DEV, f"tailscale:{LOGIN}", "staff:1"):
        refused = intake(_req("ops.restore_approve", actor, origin="terminal"), _cfg())
        assert refused["error"] == "developer_not_registered"
    assert mcs_requests.validate(_req("ops.restore_approve", origin="chat")) == "unknown_field"
    assert mcs_requests.validate(_req("ops.update_apply", origin="terminal")) == "unknown_field"


@pytest.mark.parametrize("problem", ["settings", "providers"])
def test_update_intake_waits_for_readable_settings_without_blocking_other_commands(tmp_path, monkeypatch, problem):
    inbox, config, wrapper = tmp_path / "cmd", tmp_path / "config.json", tmp_path / "mcs_update.sh"
    inbox.mkdir()
    wrapper.touch()
    monkeypatch.setattr(mcs_util, "HOME", str(tmp_path))
    monkeypatch.setattr(update_launch, "HERMES_WRAPPER", str(wrapper))
    launched = []
    monkeypatch.setattr(update_launch, "spawn_detached", lambda **_kw: launched.append(True))
    requests = [_req(cmd) for cmd in sorted(update_developers.GATED_COMMANDS - {"ops.restore_approve"})]
    terminal = _req("ops.restore_approve", "synthetic operator", origin="terminal")
    for req in [*requests, terminal]:
        mcs_requests.enqueue(req, str(inbox))
    read = mcs_util.load_config_marked
    config.write_text("{")

    def unavailable():
        if problem == "providers":
            raise mcs_util.ProviderSettingsUnreadable("synthetic")
        return read(str(config))

    ledger = Ledger(str(tmp_path / "ledger.db"))
    try:
        with monkeypatch.context() as patch:
            patch.setattr(mcs_util, "load_config_marked", unavailable)
            patch.setattr(mcs_util, "load_config", unavailable if problem == "providers" else lambda: {})
            result = {"errors": []}
            command_drain.drain_commands(ledger, result, str(inbox))
            assert not ledger.db.in_transaction and result["errors"] == ["developer_unverified"]
            assert [mcs_requests.read_command(path) for path in sorted(inbox.glob("*.json"))] == requests
            assert [r[0] for r in ledger.db.execute("SELECT command_id FROM command_receipts")] == [terminal["command_id"]]
            assert launched == [True]
        # Read the actual registration after repair. A removed developer must not get an approval.
        config.write_text(json.dumps(_cfg()))
        monkeypatch.setattr(mcs_util, "load_config_marked", lambda: read(str(config)))
        result = {"errors": []}
        command_drain.drain_commands(ledger, result, str(inbox))
        assert result["errors"] == ["cmd_invalid: developer_not_registered"] * len(requests)
        assert not list(inbox.glob("*.json")) and launched == [True]
    finally:
        ledger.close()


def test_an_unusable_list_registers_nobody():
    for bad in ("x", [{"actor": DEV}, {"actor": "bad"}], [{"actor": DEV}] * 2, [{"actor": DEV, "staff_id": 1}],
                [{"actor": f"tailscale:{LOGIN}", "staff_id": True}], [{"actor": DEV, "extra": 1}]):
        assert update_developers.registration({"update": {"developers": bad}}, DEV,
                                              login_of=homecare_staff_login.staff_login) is None
        assert any("update.developers" in error for error in
                   validate_config({"runtime_mode": "standalone", "update": {"developers": bad}})[0])


def _receipts(path, *receipts):
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE command_receipts(command_id TEXT,receipt_json TEXT,outcome TEXT,processed_at REAL)")
        for at, (cid, receipt) in enumerate(receipts, 1):
            db.execute("INSERT INTO command_receipts VALUES(?,?,'applied',?)",
                       (cid, json.dumps({"scheduled": True, **receipt}), at))
    db.close()


def test_a_removed_developers_approvals_are_spent_and_affect_nobody_elses(tmp_path, monkeypatch):
    path = tmp_path / "ledger.db"
    mine = {"cmd": "ops.update_apply", "tag": "v1.2.0", "target_sha": "a" * 40, "actor": DEV}
    _receipts(path, ("mine", mine), ("newer", {**mine, "tag": "v1.3.0", "actor": "discord:42"}),
              ("undo", {"cmd": "ops.update_rollback", "actor": "discord:42"}))
    monkeypatch.setattr(update_execution, "LEDGER", str(path))
    monkeypatch.setattr(mcs_util, "load_config_marked", lambda *_a: _cfg({"actor": DEV}))
    candidates, consumed = mcs_update.scan_pending_approvals({"executed": {}})
    assert [row["command_id"] for row in candidates] == ["mine"]
    assert dict(consumed) == {"newer": "developer_not_registered", "undo": "developer_not_registered"}
    monkeypatch.setattr(mcs_util, "load_config_marked", lambda *_a: _cfg())
    candidates, consumed = mcs_update.scan_pending_approvals({"executed": {}})
    assert candidates == [] and set(dict(consumed)) == {"mine", "newer", "undo"}
    # Removed and registered again before anything looked: the earlier approval (at 1) stays ended.
    monkeypatch.setattr(mcs_util, "load_config_marked", lambda *_a: _cfg({"actor": DEV, "registered_at": 1.5}))
    assert "mine" in dict(mcs_update.scan_pending_approvals({"executed": {}})[1])
    assert update_execution.approval_refused("mine") == "developer_not_registered"
    monkeypatch.setattr(mcs_util, "load_config_marked", lambda *_a: _cfg({"actor": DEV, "registered_at": 0.5}))
    assert [row["command_id"] for row in mcs_update.scan_pending_approvals({"executed": {}})[0]] == ["mine"]
    assert update_execution.approval_refused("mine") is None


@pytest.mark.parametrize("cmd", ["ops.update_apply", "ops.update_rollback", "ops.update_schedule", "ops.update_undo"])
def test_the_last_approval_check_notices_that_updates_were_disabled(tmp_path, monkeypatch, cmd):
    path = tmp_path / "ledger.db"
    req = _req(cmd)
    cid = req["command_id"]
    _receipts(path, (cid, req))
    monkeypatch.setattr(update_execution, "LEDGER", str(path))
    cfg = _cfg({"actor": DEV})
    monkeypatch.setattr(mcs_util, "load_config_marked", lambda: cfg)
    assert update_execution.approval_refused(cid) is None
    cfg["update"]["mode"] = "off"
    assert update_execution.approval_refused(cid) == "update_disabled"
    assert update_execution.approval_refused(None) is None    # terminal
    cfg["update"]["mode"] = "notify"
    assert update_execution.approval_refused(cid) is None
    with sqlite3.connect(path) as db:
        db.execute("UPDATE command_receipts SET receipt_json='{'")
    db.close()
    assert update_execution.approval_refused(cid) == "developer_unverified"


def test_settings_that_cannot_be_read_end_no_approval(tmp_path, monkeypatch):
    path, config = tmp_path / "ledger.db", tmp_path / "config.json"
    begin, end = update_reservation.window("morning", 1)
    _receipts(path, ("chat", {"cmd": "ops.update_apply", "tag": "v1.2.0", "target_sha": "a" * 40, "actor": DEV}),
              ("board", {"cmd": "ops.update_schedule", "tag": "v1.3.0", "target_sha": "a" * 40, "base_sha": "b" * 40,
                         "actor": DEV, "start": "morning", "not_before": begin, "not_after": end}))
    monkeypatch.setattr(update_execution, "LEDGER", str(path))
    real = mcs_util.load_config_marked
    monkeypatch.setattr(mcs_util, "load_config_marked", lambda: real(str(config)))
    config.write_text(json.dumps(_cfg({"actor": DEV}))[:-1] + ",}")
    assert mcs_util.config_unreadable()
    assert mcs_update.scan_pending_approvals({"executed": {}}) == ([], [])
    assert update_execution.approval_refused("chat") == "developer_unverified"
    config.write_text(json.dumps(_cfg({"actor": DEV})))
    candidates, consumed = mcs_update.scan_pending_approvals({"executed": {}})
    assert [row["command_id"] for row in candidates] == ["chat"] and dict(consumed) == {"board": "expired"}
    path.write_bytes(b"synthetic: no database")
    assert update_execution.approval_refused("chat") == "developer_unverified"


def test_provider_settings_interruption_holds_the_scan_and_the_last_approval_check(tmp_path, monkeypatch):
    path = tmp_path / "ledger.db"
    _receipts(path, ("chat", {"cmd": "ops.update_apply", "tag": "v1.2.0", "target_sha": "a" * 40, "actor": DEV}))
    monkeypatch.setattr(update_execution, "LEDGER", str(path))

    def unavailable():
        raise mcs_util.ProviderSettingsUnreadable("synthetic")

    monkeypatch.setattr(mcs_util, "load_config_marked", unavailable)
    assert update_execution.scan_pending_approvals({}) == ([], [])
    assert update_execution.approval_refused("chat") == "developer_unverified"
    monkeypatch.setattr(mcs_util, "load_config_marked", lambda: _cfg({"actor": DEV}))
    pending, consumed = update_execution.scan_pending_approvals({})
    assert [item["command_id"] for item in pending] == ["chat"] and not consumed
    assert update_execution.approval_refused("chat") is None


@pytest.fixture
def staff(tmp_path):
    """Two active staff members; the first is the registered developer."""
    path = tmp_path / "homecare.db"
    registry = homecare_catalog.registry(["pharmacy"])
    db = homecare_store.connect(path, registry.modules)
    for name, login in (("合成 開発", LOGIN), ("合成 職員", "other@example.invalid")):
        db.execute("INSERT INTO staff(name,tailscale_login,admin,active,version,created_at,updated_at)"
                   " VALUES(?,?,1,1,1,0,0)", (name, login))
    yield db, registry, path
    db.close()


def test_an_edited_staff_record_neither_keeps_nor_moves_the_permission(staff):
    db, _registry, path = staff
    cfg = _cfg({"actor": f"tailscale:{LOGIN}", "staff_id": 1})

    def allowed(login):
        return update_developers.registration(
            cfg, f"tailscale:{login}", login_of=lambda sid: homecare_staff_login.staff_login(sid, path)) is not None
    assert allowed(LOGIN) and not allowed("other@example.invalid")
    db.execute("UPDATE staff SET tailscale_login='moved@example.invalid' WHERE staff_id=1")
    assert not allowed(LOGIN) and not allowed("moved@example.invalid")
    db.execute("UPDATE staff SET tailscale_login=? WHERE staff_id=2", (LOGIN,))
    assert not allowed(LOGIN)
    db.execute("UPDATE staff SET tailscale_login=NULL WHERE staff_id=2")
    db.execute("UPDATE staff SET tailscale_login=?,active=0 WHERE staff_id=1", (LOGIN,))
    assert not allowed(LOGIN)


def test_an_unreadable_staff_ledger_ends_no_approval_and_takes_no_new_one(staff, tmp_path, monkeypatch):
    import local_backup
    _db, _registry, path = staff
    actor = f"tailscale:{LOGIN}"
    cfg, receipt = _cfg({"actor": actor, "staff_id": 1}), _req("ops.update_apply", actor)
    monkeypatch.setattr(local_backup, "HOMECARE_DB", str(path))
    verified = homecare_staff_login.verified_staff_login
    assert update_developers.approval_refusal(receipt, cfg, 1.0, login_of=verified) is None
    broken = tmp_path / "broken.db"
    broken.write_bytes(b"synthetic, not a database" * 100)
    monkeypatch.setattr(local_backup, "HOMECARE_DB", str(broken))
    assert update_developers.approval_refusal(receipt, cfg, 1.0, login_of=verified) == "developer_unverified"
    assert update_developers.refusal(receipt, cfg, login_of=homecare_staff_login.staff_login) == "developer_not_registered"


@pytest.mark.parametrize("state", ["retired", "moved", "broken", "missing"])
def test_every_approval_path_tells_a_lost_staff_binding_from_an_unread_ledger(
        intake, staff, tmp_path, monkeypatch, capsys, state):
    db, _registry, path = staff
    actor, receipts = f"tailscale:{LOGIN}", tmp_path / "receipts.db"
    cfg = _cfg({"actor": actor, "staff_id": 1})
    update, restore = _req("ops.update_apply", actor), _req("ops.restore_approve", actor)
    cid = update["command_id"]
    _receipts(receipts, (cid, update))
    consent = json.dumps({**restore, "scheduled": True, "origin": "developer"})
    monkeypatch.setattr(update_execution, "LEDGER", str(receipts))
    monkeypatch.setattr(mcs_util, "load_config_marked", lambda *_a: cfg)
    monkeypatch.setattr("local_backup.HOMECARE_DB", str(path))

    def consented():
        return restore_evidence.bound_restore_consent(consent, restore["command_id"], restore, approved_at=1.0)
    assert update_execution.approval_refused(cid) is None and consented()
    if state == "retired":
        db.execute("UPDATE staff SET active=0 WHERE staff_id=1")
    elif state == "moved":
        db.execute("UPDATE staff SET tailscale_login='moved@example.invalid' WHERE staff_id=1")
    else:
        lost = tmp_path / f"{state}.db"
        if state == "broken":
            lost.write_bytes(b"synthetic, not a database" * 100)
        monkeypatch.setattr("local_backup.HOMECARE_DB", str(lost))
    # A stored approval ends only on a known change. An unread ledger keeps it for another check.
    if state in ("retired", "moved"):
        assert update_execution.approval_refused(cid) == "developer_not_registered"
        assert update_execution.scan_pending_approvals({}) == ([], [(cid, "developer_not_registered")])
        assert not consented()
    else:
        assert update_execution.approval_refused(cid) == "developer_unverified"
        assert update_execution.scan_pending_approvals({}) == ([], [])
        with pytest.raises(restore_evidence.RestoreApproverUnverified):
            consented()
    # A new approval is refused either way.
    for req in (update, restore):
        assert intake(req, cfg)["error"] == "developer_not_registered"
    assert developer_cli._list(cfg) == 0 and "無効（職員ID 1" in capsys.readouterr().out


def test_a_check_without_a_staff_lookup_is_an_error_not_an_answer():
    cfg, req = _cfg({"actor": DEV}), _req()
    for check in (lambda: update_developers.registration(cfg, DEV), lambda: update_developers.refusal(req, cfg),
                  lambda: update_developers.approval_refusal(req, cfg, 1.0)):
        with pytest.raises(TypeError, match="login_of"):
            check()


@pytest.mark.parametrize("changes", [
    {"update.developers": [{"actor": DEV}]}, {"update.developers": None}, {"update": {"developers": []}}])
def test_settings_apply_names_the_list_as_forbidden(changes):
    assert settings_ops.validate_changes(changes) == "settings_key_forbidden"


@pytest.mark.parametrize("changes", [{"update": None}, {"update": {"mode": "notify"}}])
def test_settings_apply_cannot_drop_the_list_with_its_block(monkeypatch, changes):
    cfg = _cfg({"actor": DEV})
    monkeypatch.setattr(settings_ops, "read_current", lambda: ({"mode": "legacy", "config": cfg}, cfg, None))
    monkeypatch.setattr(settings_ops, "approval_hash", lambda *_a: "h")
    req = {"changes": changes, "expected_config_hash": "h", "reason": "synthetic", "command_id": "c"}
    assert settings_ops.apply_tx(None, req, object()) == ("settings_key_forbidden", {})


@pytest.fixture
def terminal(monkeypatch):
    """The terminal command over an in-memory configuration."""
    cfg = {"update": {"mode": "notify"}}
    monkeypatch.setattr(settings_ops, "read_current", lambda: (None, cfg, None))

    def save(current, entries):
        cfg["update"]["developers"] = entries
        return True
    monkeypatch.setattr(developer_cli, "_save", save)
    monkeypatch.setattr(developer_cli, "_staff_with", lambda login: None)
    return cfg


def _registered(cfg):
    """The list without the registration times, which every new entry has."""
    return [{key: value for key, value in entry.items() if key != "registered_at"} for entry in cfg["update"]["developers"]]


def test_registering_again_keeps_the_time_only_while_the_registration_stands(terminal, monkeypatch):
    clock = iter((10.0, 20.0, 30.0))
    monkeypatch.setattr(developer_cli.time, "time", lambda: next(clock))
    for step in ("add", "add", "remove", "add"):
        assert developer_cli.main([step, "--chat", DEV]) == 0
        if step == "add":
            seen = terminal["update"]["developers"]
            assert seen in ([{"actor": DEV, "registered_at": 10.0}], [{"actor": DEV, "registered_at": 20.0}])
    assert seen == [{"actor": DEV, "registered_at": 20.0}] and not update_developers.problems(seen)
    for bad in (True, "1", -1, float("inf")):
        assert update_developers.problems([{"actor": DEV, "registered_at": bad}])


def test_the_terminal_adds_lists_and_removes(terminal, capsys):
    assert developer_cli.main([]) == 0 and "登録された開発者はいません" in capsys.readouterr().out
    assert developer_cli.main(["add", "--login", " Dev@Example.invalid "]) == 0
    assert developer_cli.main(["add", "--chat", DEV]) == 0
    assert developer_cli.main(["add", "--chat", DEV]) == 0
    assert _registered(terminal) == [{"actor": f"tailscale:{LOGIN}"}, {"actor": DEV}]
    assert developer_cli.main(["add", "--chat", f"tailscale:{LOGIN}"]) == 1
    assert developer_cli.main(["add", "--chat", "U0DEV"]) == 1
    assert developer_cli.main(["remove", "--chat", DEV]) == 0
    assert "DB復元" in capsys.readouterr().out
    assert developer_cli.main(["remove", "--chat", DEV]) == 1
    assert _registered(terminal) == [{"actor": f"tailscale:{LOGIN}"}]


def test_the_terminal_keeps_other_registrations_when_the_list_is_invalid(terminal, capsys):
    terminal["update"]["developers"] = [{"actor": DEV}, {"actor": ""}]
    assert developer_cli.main(["add", "--login", LOGIN]) == 1
    out = capsys.readouterr().out
    assert "update.developers" in out and "登録を中止" in out
    assert "登録し直してください" not in out
    assert terminal["update"]["developers"] == [{"actor": DEV}, {"actor": ""}]


def test_the_terminal_explains_empty_chat_ids_and_an_invalid_update_block(terminal, capsys):
    assert developer_cli.main(["add", "--chat", ""]) == 1
    assert "形式" in capsys.readouterr().out and "developers" not in terminal["update"]
    terminal["update"] = "broken"
    assert developer_cli.main(["list"]) == 1
    assert "mcs setup check" in capsys.readouterr().out


def test_a_removal_that_could_not_end_the_sessions_can_be_finished_later(terminal, monkeypatch, capsys, tmp_path):
    ledger, revoked, opens = tmp_path / "homecare.db", [], [None, (None, {})]
    ledger.write_bytes(b"")
    monkeypatch.setattr("local_backup.HOMECARE_DB", str(ledger))
    monkeypatch.setattr(developer_cli, "_ledger_call", lambda action: revoked.append(1) or opens.pop(0))
    assert developer_cli.main(["add", "--login", LOGIN]) == 0
    assert developer_cli.main(["remove", "--login", LOGIN]) == 1 and terminal["update"]["developers"] == []
    assert developer_cli.main(["remove", "--login", LOGIN]) == 0 and len(revoked) == 2
    assert "無効にしました" in capsys.readouterr().out


def test_registering_a_staff_login_pins_the_staff_id(terminal, monkeypatch, capsys):
    monkeypatch.setattr(developer_cli, "_staff_with", lambda login: {"staff_id": 3, "name": "合成 開発", "active": 1})
    assert developer_cli.main(["add", "--login", LOGIN]) == 0
    assert _registered(terminal) == [{"actor": f"tailscale:{LOGIN}", "staff_id": 3}]


def test_a_retired_staff_login_is_not_registered_and_later_staff_are_named_in_the_list(
        terminal, staff, monkeypatch, capsys):
    db, _registry, path = staff
    monkeypatch.setattr(developer_cli, "_staff_with", _staff_with)
    monkeypatch.setattr("local_backup.HOMECARE_DB", str(path))
    db.execute("UPDATE staff SET active=0 WHERE staff_id=1")
    assert developer_cli.main(["add", "--login", LOGIN]) == 1
    out = capsys.readouterr().out
    assert "職員ID 1" in out and "以前の登録" not in out and "developers" not in terminal["update"]
    # Registered before the person was entered as staff.
    terminal["update"]["developers"] = [{"actor": f"tailscale:{LOGIN}"}, {"actor": DEV}]
    assert developer_cli.main([]) == 0
    out = capsys.readouterr().out
    assert "退職済みの職員ID 1" in out and out.count("職員ID") == 1
    # The refusal does not read as "not registered" while the earlier entry still authorizes.
    assert developer_cli.main(["add", "--login", LOGIN]) == 1
    assert f"mcs update developers remove --login {LOGIN}" in capsys.readouterr().out
    assert terminal["update"]["developers"] == [{"actor": f"tailscale:{LOGIN}"}, {"actor": DEV}]
    db.execute("UPDATE staff SET active=1 WHERE staff_id=1")
    assert developer_cli.main([]) == 0
    assert "在籍中の職員ID 1" in capsys.readouterr().out
    assert developer_cli.main(["add", "--login", LOGIN]) == 0
    assert _registered(terminal) == [{"actor": DEV}, {"actor": f"tailscale:{LOGIN}", "staff_id": 1}]


def test_the_list_is_shown_when_the_staff_ledger_is_unreadable_or_absent(terminal, monkeypatch, capsys, tmp_path):
    ledger = tmp_path / "homecare.db"
    monkeypatch.setattr(developer_cli, "_staff_with", _staff_with)
    monkeypatch.setattr("local_backup.HOMECARE_DB", str(ledger))
    terminal["update"]["developers"] = [{"actor": f"tailscale:{LOGIN}"}, {"actor": DEV}]
    assert developer_cli.main([]) == 0
    assert "照合" not in capsys.readouterr().out
    ledger.write_bytes(b"not a database" * 100)
    assert developer_cli.main([]) == 0
    out = capsys.readouterr().out
    assert "職員との照合ができません" in out and LOGIN in out and DEV in out


HOST = "synthetic.example-tailnet.ts.net"
BOARDS = [(None, False), ({"tailnet_host": HOST}, True), ({"tailnet_host": HOST, "viewer": "staff"}, False),
          ({"tailnet_host": HOST, "viewer": "personal"}, False),
          ({"tailnet_host": HOST, "viewer": "personal", "https_identity": "a" * 64}, True)]


@pytest.mark.parametrize("remote, writable", BOARDS)
def test_the_writable_board_is_the_one_the_resident_starts_with(tmp_path, remote, writable):
    import mcs_local_chat
    cfg = {"remote_access": remote} if remote else {}
    assert mcs_config.board_writable(cfg) is writable
    if remote:
        assert ("--read-only" not in mcs_local_chat.resident_argv(cfg, tmp_path)) is writable


@pytest.mark.parametrize("remote, writable", BOARDS)
@pytest.mark.parametrize("member", [None, {"staff_id": 3, "name": "合成 開発", "active": 1}])
def test_only_a_board_that_opens_the_page_is_offered_and_gets_a_link(terminal, monkeypatch, capsys, remote, writable, member):
    if remote:
        terminal["remote_access"] = remote
    issued = []
    monkeypatch.setattr(developer_cli, "_staff_with", lambda login: member)
    monkeypatch.setattr(developer_cli, "_ledger_call", lambda _action: issued.append(1) or ("synthetic", remote))
    monkeypatch.setattr(update_developers, "registration",
                        lambda _cfg, actor, **_kw: {"actor": actor, **({"staff_id": 3} if member else {})})
    assert developer_cli.main(["add", "--login", LOGIN]) == 0
    assert ("mcs setup remote" in capsys.readouterr().out) is not writable
    assert developer_cli.main(["link", "--login", LOGIN]) == (0 if writable else 1)
    told = capsys.readouterr().out
    assert ("mcs setup remote" in told) is not writable
    # Only direct HTTPS checks the device, so any other link asks for the person's own one.
    assert ("本人専用の端末" in told) is (writable and not member and "https_identity" not in remote)
    assert len(issued) == (1 if writable and not member else 0)


def test_a_stored_auto_mode_only_notifies():
    from update_policy import update_mode
    assert update_mode({"update": {"mode": "auto"}}) == "notify"
    assert update_mode({}) == update_mode({"update": {"include_prerelease": True}}) == "notify"
    assert update_mode({"update": {"mode": "off"}}) == update_mode({"update": "broken"}) == "off"
    assert {update_mode({"update": {"mode": value}}) for value in ("OFF", None, False, "always")} == {"off"}
    assert not [e for e in validate_config({"runtime_mode": "standalone", "update": {"mode": "auto", "auto_delay_h": 24}})[0]
                if "update." in e]


def test_settings_that_cannot_be_read_are_off_not_the_default(tmp_path, monkeypatch):
    import mcs_util
    import update_launch
    wrapper, broken = tmp_path / "mcs_update.sh", tmp_path / "config.json"
    wrapper.write_text("")
    broken.write_text('{"update": {"mode": "off"')
    unreadable = mcs_util.load_config_marked(str(broken))
    monkeypatch.setattr(mcs_util, "load_config", lambda: {})
    monkeypatch.setattr(mcs_util, "load_config_marked", lambda: unreadable)
    assert mcs_util.config_unreadable()
    assert update_launch.inspect_launch(root=tmp_path, hermes_wrapper=str(wrapper)) == (True, {"mode": "off"})
    monkeypatch.setattr(mcs_util, "load_config_marked", lambda: {})
    assert update_launch.inspect_launch(root=tmp_path, hermes_wrapper=str(wrapper)) == (True, {})
