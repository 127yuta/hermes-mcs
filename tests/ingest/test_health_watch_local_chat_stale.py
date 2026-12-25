"""local_chat_status.json staleness: only a fresh heartbeat makes the recorded states current.

After mcs setup remote --off the resident screen never writes again, so the file's last
states must not alert; with the workspace still configured a stale heartbeat is itself
the degradation. Synthetic files only.
"""
import json

import health_watch

NOW = 1_800_000_000.0
CONFIGURED = {"remote_access": {"tailnet_host": "mac-mini.example.ts.net"}}
STOPPED = {"remote_access": {}}


def _status_file(tmp_path, payload):
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    path = data / "local_chat_status.json"
    path.write_text(json.dumps(payload))
    return path


def _observe(tmp_path, payload, cfg, now=NOW):
    _status_file(tmp_path, payload)
    obs = {"status": "ok", "state_reasons": []}
    health_watch._apply_local_chat(obs, str(tmp_path), now, cfg)
    return obs


def _failing_import(at):
    return {
        "heartbeat_at": at,
        "tls": {"state": "active"},
        "patient_import": {"state": "unavailable", "consecutive_failures": 9,
                           "failing_since": at - 3600},
    }


def test_a_fresh_heartbeat_keeps_the_failure_detection(tmp_path):
    obs = _observe(tmp_path, _failing_import(NOW - 20), CONFIGURED)
    assert "local_chat_patient_import_failed" in obs["state_reasons"]
    assert obs["status"] == "degraded"


def test_a_stopped_workspace_never_alerts_on_its_last_file(tmp_path):
    # remote --off saves an empty block: the file simply stops being updated.
    for cfg in (STOPPED, {}, None):
        obs = _observe(tmp_path, _failing_import(NOW - 86400), cfg)
        assert obs["state_reasons"] == [] and obs["status"] == "ok"
        assert "local_chat" not in obs


def test_a_stale_heartbeat_with_the_workspace_configured_is_itself_a_failure(tmp_path):
    payload = _failing_import(NOW - health_watch.LOCAL_CHAT_HEARTBEAT_STALE_S - 60)
    obs = _observe(tmp_path, payload, CONFIGURED)
    assert obs["state_reasons"] == ["local_chat_heartbeat_stale"]
    assert obs["status"] == "degraded"
    # The stale file's own states are not evidence: the sustained import failure in it
    # must not keep alerting as if it were current.
    assert "local_chat_patient_import_failed" not in obs["state_reasons"]


def test_a_stale_heartbeat_without_a_failure_state_still_alerts_when_configured(tmp_path):
    payload = {"heartbeat_at": NOW - 86400, "tls": {"state": "active"},
               "patient_import": {"state": "ready"}}
    obs = _observe(tmp_path, payload, CONFIGURED)
    assert obs["state_reasons"] == ["local_chat_heartbeat_stale"]


def test_a_missing_heartbeat_is_never_current(tmp_path):
    payload = {"tls": {"state": "renewal_failed"},
               "patient_import": {"state": "unavailable", "consecutive_failures": 9,
                                  "failing_since": NOW - 3600}}
    obs = _observe(tmp_path, payload, CONFIGURED)
    assert obs["state_reasons"] == ["local_chat_heartbeat_stale"]
    obs = _observe(tmp_path, payload, STOPPED)
    assert obs["state_reasons"] == []


def test_the_first_certificate_issuance_window_is_not_stale(tmp_path):
    # The first launch of a direct-TLS workspace can hold its start for the certificate
    # issuance; a heartbeat just inside the window still counts as a live screen.
    payload = {"heartbeat_at": NOW - health_watch.LOCAL_CHAT_HEARTBEAT_STALE_S + 30,
               "tls": {"state": "active"}, "patient_import": {"state": "ready"}}
    obs = _observe(tmp_path, payload, CONFIGURED)
    assert obs["state_reasons"] == [] and obs["status"] == "ok"


def test_a_future_clock_skew_heartbeat_within_tolerance_is_fresh(tmp_path):
    payload = {"heartbeat_at": NOW + health_watch.STANDALONE_CLOCK_SKEW_S - 1,
               "tls": {"state": "active"}, "patient_import": {"state": "ready"}}
    obs = _observe(tmp_path, payload, CONFIGURED)
    assert obs["state_reasons"] == []


def test_a_non_dict_or_missing_file_changes_nothing(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "local_chat_status.json").write_text('"just a string"')
    obs = {"status": "ok", "state_reasons": []}
    health_watch._apply_local_chat(obs, str(tmp_path), NOW, CONFIGURED)
    assert obs["state_reasons"] == []
    obs = {"status": "ok", "state_reasons": []}
    health_watch._apply_local_chat(obs, str(tmp_path / "nowhere"), NOW, CONFIGURED)
    assert obs["state_reasons"] == []


def test_the_observe_path_passes_the_config_through(tmp_path, monkeypatch):
    # End to end through _observe: a configured workspace with a stale file degrades.
    import health_report
    monkeypatch.setattr(health_report, "attachment_free_mb", lambda path=None: None)
    _status_file(tmp_path, _failing_import(NOW - 86400))
    obs = health_watch._observe(str(tmp_path), NOW, CONFIGURED, 300)
    assert "local_chat_heartbeat_stale" in obs["state_reasons"]


def test_a_recent_startup_refusal_says_why_the_board_is_down(tmp_path):
    import health_alert_text
    import mcs_local_chat
    _status_file(tmp_path, {"heartbeat_at": NOW - 7200, "tls": {"state": "active"}})
    mcs_local_chat.record_startup_refusal(tmp_path / "data", "tailscale_unconfirmed", now=NOW - 20)
    kept = json.loads((tmp_path / "data" / "local_chat_status.json").read_text())
    assert kept["heartbeat_at"] == NOW - 7200 and kept["tls"] == {"state": "active"}
    obs = {"status": "ok", "state_reasons": []}
    health_watch._apply_local_chat(obs, str(tmp_path), NOW, CONFIGURED)
    assert obs["state_reasons"] == ["local_chat_heartbeat_stale"]
    assert obs["local_chat"]["startup_refused"] == "tailscale_unconfirmed"
    text = "\n".join(health_alert_text._alert_lines(
        {**obs, "alert": True, "disk_alert": False, "run_status": "ok", "health_at": NOW, "last_ok_at": NOW - 7200}))
    assert "Tailscaleのアカウントを確認できません" in text and "自動で起動します" in text
    assert "ケアボードに遅れや不具合があります" in text
    assert "原因未分類" not in text and "unknown" not in text


def test_an_old_or_malformed_refusal_is_not_the_current_reason(tmp_path):
    for refused in ({"reason": "tailscale_unconfirmed", "at": NOW - health_watch.LOCAL_CHAT_HEARTBEAT_STALE_S - 1},
                    {"reason": "Not A Code", "at": NOW - 20}, {"reason": "tailscale_unconfirmed"}, "tailscale"):
        obs = _observe(tmp_path, {"heartbeat_at": NOW - 7200, "startup_refused": refused}, CONFIGURED)
        assert obs["state_reasons"] == ["local_chat_heartbeat_stale"]
        assert obs["local_chat"]["startup_refused"] is None


def test_a_refusal_is_written_even_before_the_first_status(tmp_path):
    import mcs_local_chat
    (tmp_path / "data").mkdir()
    mcs_local_chat.record_startup_refusal(tmp_path / "data", "homecare_ledger_unavailable", now=NOW - 5)
    obs = {"status": "ok", "state_reasons": []}
    health_watch._apply_local_chat(obs, str(tmp_path), NOW, CONFIGURED)
    assert obs["local_chat"]["startup_refused"] == "homecare_ledger_unavailable"
    mcs_local_chat.record_startup_refusal(None, "tailscale_unconfirmed")


def test_every_local_chat_reason_has_staff_wording():
    import health_alert_text
    for code in ("local_chat_heartbeat_stale", "local_chat_tls_renewal_failed", "local_chat_patient_import_failed"):
        meaning, action = health_alert_text._REASON_JA[code]
        assert "ケアボード" in meaning and action
