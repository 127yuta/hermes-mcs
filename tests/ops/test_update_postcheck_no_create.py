"""更新の事後検証が、無い・0バイトの台帳を書込みモードで作らないことの回帰テスト。"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "mcs", "ops", "update"))

import update_execution  # noqa: E402


def test_missing_ledger_is_never_created(monkeypatch, tmp_path):
    target = tmp_path / "ledger.db"
    monkeypatch.setattr(update_execution, "LEDGER", str(target))
    monkeypatch.setattr(update_execution, "_head_sha", lambda: "x")
    monkeypatch.setattr(update_execution, "_tree_clean", lambda: True)
    monkeypatch.setattr(update_execution, "_check_environment", lambda cfg: ([], []))
    monkeypatch.setattr(update_execution, "_agent_pid", lambda label: 1)
    monkeypatch.setattr("mcs_util.load_config", lambda: {})
    errors = update_execution._postcheck({}, "x")
    assert "ledger_missing" in errors
    assert not target.exists()


def test_zero_byte_ledger_is_not_adopted(monkeypatch, tmp_path):
    target = tmp_path / "ledger.db"
    target.write_bytes(b"")
    monkeypatch.setattr(update_execution, "LEDGER", str(target))
    monkeypatch.setattr(update_execution, "_head_sha", lambda: "x")
    monkeypatch.setattr(update_execution, "_tree_clean", lambda: True)
    monkeypatch.setattr(update_execution, "_check_environment", lambda cfg: ([], []))
    monkeypatch.setattr(update_execution, "_agent_pid", lambda label: 1)
    monkeypatch.setattr("mcs_util.load_config", lambda: {})
    size_before = target.stat().st_size
    errors = update_execution._postcheck({}, "x")
    assert "ledger_invalid" in errors
    assert target.stat().st_size == size_before == 0


def test_a_held_admission_epoch_does_not_fail_an_update(monkeypatch, tmp_path):
    import environment_diagnostics
    held = sorted(environment_diagnostics.ADMISSION_HELD_ERRORS)
    monkeypatch.setattr(update_execution, "LEDGER", str(tmp_path / "missing.db"))
    monkeypatch.setattr(update_execution, "_head_sha", lambda: "x")
    monkeypatch.setattr(update_execution, "_tree_clean", lambda: True)
    monkeypatch.setattr(update_execution, "_check_environment",
                        lambda cfg: ([*held, "synthetic defect"], []))
    monkeypatch.setattr(update_execution, "_agent_pid", lambda label: 1)
    monkeypatch.setattr("mcs_util.load_config", lambda: {})
    errors = update_execution._postcheck({}, "x")
    assert [e for e in errors if e.startswith("new_env_error")] == ["new_env_error: synthetic defect"]
