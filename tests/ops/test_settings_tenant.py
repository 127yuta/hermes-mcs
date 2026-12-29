"""A settings plan and the receipt transaction must both preserve the installation's identity."""
from contextlib import closing
import json
import uuid

import pytest

from ledger import Ledger
import mcs_requests
import settings_cli
import settings_ops
import tenant_record
from test_tenant_config_edit import (
    LOGIN, OTHER_LOGIN, OTHER_USER, PRIVATE, USER, _files, install as install,
)


def _receipt(ledger, command_id):
    rows = ledger.db.execute("SELECT outcome, receipt_json FROM command_receipts WHERE command_id=?",
                             (command_id,)).fetchall()
    assert len(rows) == 1
    receipt = json.loads(rows[0]["receipt_json"])
    assert receipt["outcome"] == rows[0]["outcome"]
    return receipt


@pytest.mark.parametrize("enrolled, changes", [
    (True, {"mcs_login_id": OTHER_LOGIN}),
    (True, {"mcs_login_id": None}),
    (True, {"mcs_account_user_id": OTHER_USER}),
    (True, {"mcs_account_user_id": None, "stamps": {"account_user_id": OTHER_USER}}),
    (False, {"mcs_login_id": OTHER_LOGIN}),
])
def test_disallowed_identity_has_no_apply_plan_or_applied_receipt(
        install, tmp_path, monkeypatch, capsys, enrolled, changes):
    root = install(enrolled=enrolled, mcs_account_user_id=USER)
    before = _files(root)
    args = []
    for key, value in changes.items():
        args.extend(["--set", key + "=" + json.dumps(value)])
    monkeypatch.setattr(settings_cli, "state", lambda cfg: pytest.fail("do not render the rejected plan"))
    monkeypatch.setattr(settings_cli, "sync_services", lambda: pytest.fail("rejected settings reached services"))
    assert settings_cli.main(["plan", *args]) == 2
    output = capsys.readouterr().out
    plan = json.loads(output)
    assert plan["changed"] is False and plan["error"]
    assert not {"changes", "route", "apply_args", "expected_config_hash"} & plan.keys()

    command_id = str(uuid.uuid4())
    with closing(Ledger(str(tmp_path / "receipts.db"))) as ledger:
        monkeypatch.setattr(settings_cli, "record_settings_approval", lambda req: mcs_requests.apply_command(ledger, req))
        for _ in range(2):
            assert settings_cli.main(["apply", *args, "--confirm-human", "--reason", "synthetic approval",
                                      "--command-id", command_id]) == 1
            receipt = _receipt(ledger, command_id)
            assert receipt["outcome"] == "rejected" and receipt["error"] == "settings_tenant_unverified"
            assert "settings_apply" not in receipt
    output += capsys.readouterr().out + json.dumps(receipt)
    assert all(value not in output for value in (LOGIN, OTHER_LOGIN, PRIVATE, str(root)))
    assert _files(root) == before


def test_approval_rechecks_registration_and_preserves_the_rejected_receipt(
        install, tmp_path, monkeypatch, capsys):
    root = install(mcs_account_user_id=USER)
    monkeypatch.setattr(settings_cli, "state", lambda cfg: {})
    assert settings_cli.main(["plan", "--set", "trickle_pages=9"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["route"] == "apply"
    req = {"version": 1, "cmd": settings_ops.CMD, "command_id": str(uuid.uuid4()),
           "actor": "synthetic-human", "human_confirmed": True, "project_id": None,
           "reason": "synthetic approval", "changes": plan["changes"],
           "expected_config_hash": plan["expected_config_hash"]}
    with closing(Ledger(str(tmp_path / "receipts.db"))) as ledger:
        # The settings hash is unchanged. An unfinished registration must block even an unrelated edit.
        pending = root / tenant_record.PENDING
        pending.write_bytes((root / tenant_record.NAME).read_bytes())
        pending.chmod(0o600)
        before = _files(root)
        stale = {**req, "command_id": str(uuid.uuid4()), "expected_config_hash": "0" * 64}
        assert mcs_requests.apply_command(ledger, stale)["error"] == "settings_changed"
        rejected = mcs_requests.apply_command(ledger, req)
        assert rejected["outcome"] == "rejected" and rejected["error"] == "settings_tenant_unverified"
        assert _files(root) == before
        pending.unlink()
        assert mcs_requests.apply_command(ledger, req) == rejected
        assert "trickle_pages" not in settings_ops.read_current()[1]

        fresh = {**req, "command_id": str(uuid.uuid4())}
        saved = mcs_requests.apply_command(ledger, fresh)
        assert saved["outcome"] == "applied" and saved["reason"] == req["reason"]
        assert settings_ops.read_current()[1]["trickle_pages"] == 9
        assert _receipt(ledger, req["command_id"]) == rejected
