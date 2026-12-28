"""Resuming a summary must not assume a previously selected channel is still connected."""
import json

import pytest

import mcs_setup
import setup_sections
from test_setup_selected_init import _connected, _select


def _periodic(monkeypatch, tmp_path, cfg, *, via_menu=False, enable=True):
    # Use the actual wizard and confirmation with the same external-operation
    # guards as the selected-init tests. Never supply a new destination here.
    path = _select(monkeypatch, tmp_path, cfg, "periodic", through_menu=True)
    before = path.read_bytes()
    asked = []
    number = str(tuple(setup_sections.SECTIONS).index("periodic") + 1)

    def answer(prompt):
        key = prompt.split("設定項目: ", 1)[1].split()[0].rstrip(":")
        assert key not in asked and key != "periodic_summary.target"
        asked.append(key)
        return {"setup_detail": "3", "setup_sections": number, "setup.save": "1",
                "periodic_summary.enabled": "1" if enable else "2"}.get(key, "")

    monkeypatch.setattr("builtins.input", answer)
    result = mcs_setup.main(["init"] if via_menu else ["init", "--sections", "periodic"])
    return result, asked, path, before


@pytest.mark.parametrize("via_menu", [False, True])
@pytest.mark.parametrize("mode,destination,slack", [
    ("standalone", "slack:C1234567890", False),
    ("standalone", "discord:123456789012345678", False),
    ("standalone", "discord:123456789012345678", True),
    ("standalone", "lineworks:synthetic-room", False),
    ("hermes", "lineworks:synthetic-room", False),
])
def test_summary_cannot_resume_without_its_connector(monkeypatch, tmp_path, capsys, via_menu, mode, destination, slack):
    cfg = _connected() if slack else {"runtime_mode": mode, "mcs_login_id": "synthetic-login", "notify_target": "off"}
    cfg.update(care_team_metadata=False, periodic_summary={"enabled": False, "target": destination})
    result, asked, path, before = _periodic(monkeypatch, tmp_path, cfg, via_menu=via_menu)
    assert result == 1 and "periodic_summary.enabled" in asked and "setup.save" not in asked
    assert path.read_bytes() == before
    assert "「外部通知」と「まとめ配信」" in capsys.readouterr().out


@pytest.mark.parametrize("case", ["configured", "cards-off", "hermes", "record-only", "turn-off", "already-on"])
def test_summary_reuses_the_existing_connection_or_needs_no_connection(monkeypatch, tmp_path, case):
    cfg = _connected() if case in ("configured", "cards-off") else {
        "runtime_mode": "hermes" if case == "hermes" else "standalone",
        "mcs_login_id": "synthetic-login", "notify_target": "off",
    }
    if case == "cards-off":
        cfg["notify"]["interactive"] = "off"
    cfg["care_team_metadata"] = False
    summary = {"enabled": case in ("turn-off", "already-on")}
    if case != "record-only":
        summary["target"] = "slack:C1234567890"
    cfg["periodic_summary"] = summary
    enable = case != "turn-off"
    result, asked, path, _ = _periodic(monkeypatch, tmp_path, cfg, enable=enable)
    assert result == 0 and asked[-1] == "setup.save"
    assert json.loads(path.read_text()) == {**cfg, "periodic_summary": {**summary, "enabled": enable}}
