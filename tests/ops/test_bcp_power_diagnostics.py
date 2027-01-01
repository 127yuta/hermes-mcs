"""Stubbed read-only macOS BCP diagnostics for FileVault and pmset."""
from types import SimpleNamespace

import environment_diagnostics


def _runner(vault, power, calls):
    def run(argv, **kwargs):
        assert isinstance(kwargs.get("timeout"), (int, float)) and kwargs["timeout"] <= 15
        calls.append(argv)
        if argv == ["/usr/bin/fdesetup", "status"]:
            return SimpleNamespace(returncode=0, stdout=vault, stderr="")
        if argv == ["/usr/bin/pmset", "-g"]:
            return SimpleNamespace(returncode=0, stdout=power, stderr="")
        raise AssertionError(argv)
    return run


def test_bcp_accepts_filevault_sleep_prevention_and_autorestart_on():
    calls = []
    power = "System-wide power settings:\nCurrently in use:\n sleep                0\n autorestart          1\n"
    assert environment_diagnostics.bcp_power_warnings(
        _runner("FileVault is On.\n", power, calls), platform="darwin") == []
    assert calls == [["/usr/bin/fdesetup", "status"], ["/usr/bin/pmset", "-g"]]


def test_bcp_accepts_filevault_off_but_still_checks_power_and_unknown_states():
    calls = []
    assert environment_diagnostics.bcp_power_warnings(
        _runner("FileVault is Off.\n", " sleep 0\n autorestart 1\n", calls), platform="darwin") == []
    assert calls == [["/usr/bin/fdesetup", "status"], ["/usr/bin/pmset", "-g"]]
    power = "Currently in use:\n sleep                1\n autorestart          0\n"
    warnings = environment_diagnostics.bcp_power_warnings(
        _runner("FileVault is Off.\n", power, calls), platform="darwin")
    assert not any("FileVault" in line for line in warnings)
    assert any("スリープ防止" in line for line in warnings)
    assert any("停電後の自動再起動" in line for line in warnings)

    warnings = environment_diagnostics.bcp_power_warnings(
        _runner("unrecognized\n", "Currently in use:\n", calls), platform="darwin")
    assert any("状態が不明" in line and "自動ログインは両立しない" in line for line in warnings)
    assert not any("代わりの対策" in line for line in warnings)
    assert any("スリープ防止" in line and "不明" in line for line in warnings)
    assert any("停電後の自動再起動" in line and "不明" in line for line in warnings)


def test_filevault_progress_is_recognized_without_accepting_extra_diagnostics():
    power = " sleep 0\n autorestart 1\n"
    for state, direction in (("On", "Encryption"), ("Off", "Decryption")):
        text = f"FileVault is {state}.\n  {direction} in progress: Percent completed = 42.5\n"
        assert environment_diagnostics._filevault_state(text) == direction
        assert environment_diagnostics.bcp_power_warnings(_runner(text, power, []), platform="darwin") == []
    for extra in ("FileVault is Off.", "synthetic detail", "Encryption in progress: Percent completed = 120",
                  "Decryption in progress"):
        warnings = environment_diagnostics.bcp_power_warnings(
            _runner("FileVault is On.\n" + extra, power, []), platform="darwin")
        assert len(warnings) == 1 and "状態が不明" in warnings[0] and extra not in warnings[0]


def test_bcp_command_failure_is_unknown_and_linux_is_out_of_scope():
    def failed(_argv, **_kwargs):
        return SimpleNamespace(returncode=1, stdout="", stderr="")
    warnings = environment_diagnostics.bcp_power_warnings(failed, platform="darwin")
    assert any("FileVault" in line and "確認できません" in line for line in warnings)
    assert any("pmset" in line and "確認できません" in line for line in warnings)
    assert environment_diagnostics.bcp_power_warnings(failed, platform="linux") == [
        "macOS以外のため、FileVaultと電源設定のBCP点検は対象外です"]
