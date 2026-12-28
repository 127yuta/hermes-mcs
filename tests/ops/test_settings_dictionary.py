"""Private dictionary files must still match a queued staff setting at publication."""
from contextlib import closing
import json
from pathlib import Path

import pytest

import config_edit
import install_dictionary
from ledger import Ledger
import mcs_drug
import mcs_requests
import settings_ops
from test_mcs_drug_bundled import _bundle
from test_mcs_setup_drug_map import _dictionary
from test_settings_ops import _req
from test_tenant_config_edit import install as install

STAFF = "homecare:7"


def _request(changes, actor=STAFF):
    state, cfg, meta = settings_ops.read_current()
    return _req(cfg, changes, actor=actor, expected_config_hash=settings_ops.approval_hash(state, cfg, meta))


def _select(mode):
    _, cfg, _ = settings_ops.read_current()
    changes = install_dictionary.changes_for(cfg, {
        "mode": mode, "revision": install_dictionary.view(cfg)["revision"],
        "terms_confirmed": mode != "off", "policy_confirmed": mode != "off",
    }, STAFF)
    return _request(changes)


@pytest.fixture
def selected(install, tmp_path, monkeypatch):
    root = install()
    monkeypatch.setattr(mcs_drug, "BUNDLE", _bundle(tmp_path))
    with closing(Ledger(str(tmp_path / "receipts.db"))) as ledger:
        first = _select("reference")
        assert mcs_requests.apply_command(ledger, first)["outcome"] == "applied"
        yield ledger, root / "config.json", Path(first["changes"]["drug_map"]["path"])


@pytest.mark.parametrize("target", ["source", "output", "detach"])
def test_staff_selection_refuses_changed_files_before_receipt(selected, target):
    ledger, config, source = selected
    req = _select("off" if target == "detach" else "on")
    before = config.read_bytes()
    if target == "output":
        Path(req["changes"]["drug_map"]["path"]).write_bytes(b"substitution")
    elif target == "detach":
        source.unlink()
    else:
        source.chmod(0o644)
    result = mcs_requests.apply_command(ledger, req)
    assert result["outcome"] == "rejected" and result["error"] == "settings_changed"
    assert "settings_apply" not in result and config.read_bytes() == before


@pytest.mark.parametrize("target", ["source", "output"])
def test_locked_publication_and_replay_require_same_files(selected, monkeypatch, target):
    ledger, config, source = selected
    req = _select("on")
    path = source if target == "source" else Path(req["changes"]["drug_map"]["path"])
    before = config.read_bytes()
    saved = path.read_bytes()
    apply = config_edit.apply

    def swap_before_save(*args, **kwargs):
        path.write_bytes(b"substitution")
        return apply(*args, **kwargs)

    monkeypatch.setattr(config_edit, "apply", swap_before_save)
    with pytest.raises(ValueError, match="^settings_changed$"):
        mcs_requests.apply_command(ledger, req)
    monkeypatch.setattr(config_edit, "apply", apply)
    with pytest.raises(ValueError, match="^settings_changed$"):
        mcs_requests.apply_command(ledger, req)
    assert config.read_bytes() == before
    path.write_bytes(saved)
    assert mcs_requests.apply_command(ledger, req)["outcome"] == "applied"
    assert json.loads(config.read_bytes())["drug_map"] == req["changes"]["drug_map"]


def test_detach_removes_key_and_preserves_file(selected):
    ledger, config, source = selected
    req = _select("off")
    result = mcs_requests.apply_command(ledger, req)
    assert result["outcome"] == "applied"
    assert "drug_map" not in json.loads(config.read_bytes()) and source.is_file()
    assert mcs_requests.apply_command(ledger, req) == result


def test_unrelated_staff_edit_and_manual_cli_repair_accept_missing_source(selected, tmp_path):
    ledger, config, source = selected
    source.unlink()
    other = _request({"trickle_pages": 9})
    assert mcs_requests.apply_command(ledger, other)["outcome"] == "applied"
    manual = _dictionary(tmp_path, "manual.json")
    req = _request({"drug_map": manual}, actor="synthetic-cli")
    assert mcs_requests.apply_command(ledger, req)["outcome"] == "applied"
    saved = json.loads(config.read_bytes())
    assert saved["trickle_pages"] == 9 and saved["drug_map"] == manual
