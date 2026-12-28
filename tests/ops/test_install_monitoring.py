"""Verify the administrator form against synthetic monitoring and update decisions."""
import json
import runpy
import sys
from types import SimpleNamespace

import pytest

import backup_evidence
import health_policy
import health_recovery
import health_report
import install_monitoring
import install_settings
import settings_ops
import update_discovery
import update_policy


def _backup():
    return {"enabled": True, "policy": "/synthetic-private/policy",
            "snapshot_dir": "/synthetic-private/snapshots", "schedule": "15 3,13 * * *",
            "verify_interval_s": 60, "drill_interval_s": 120}


def _fields(cfg):
    return {field["key"]: (row["id"], field)
            for row in install_settings.sections(cfg) for field in row["fields"]}


def test_monitoring_can_load_in_the_demo_without_the_service_host(monkeypatch):
    for name in ("mcs_standalone", "mcs_standalone.service", "health_recovery"):
        monkeypatch.setitem(sys.modules, name, None)
    fields = runpy.run_path(install_monitoring.__file__)["MONITORING"]
    assert fields["auto_recovery.max_attempts"][3] == health_recovery.DEFAULT_MAX_ATTEMPTS
    assert fields["auto_recovery.window_s"][3] == health_recovery.DEFAULT_WINDOW_S


def test_monitoring_shows_only_runtime_defaults_without_pinning_them():
    defaults = {"health.tick_interval_s": 600, "health.max_missed_runs": 2,
                "health.attachment_ocr_retained_warn_days": 30, "auto_recovery.max_attempts": 3,
                "auto_recovery.window_s": 86400, "update.include_prerelease": False}
    fields = _fields({})
    assert fields.keys() & install_monitoring.MONITORING.keys() == defaults.keys()
    for key, expected in defaults.items():
        section, field = fields[key]
        assert field["specified"] is False and field["value"] == expected
        assert install_settings.changes_for({}, section, {key: expected}) == {}
    assert health_policy.freshness_deadline({}) == 1800
    assert health_policy.ocr_retained_warn_days({}) == 30
    assert health_recovery._options({}) == (True, 3, 86400)


@pytest.mark.parametrize("key,section,kind,low,high", [
    ("health.tick_interval_s", "monitoring", "number", 0, 86400),
    ("health.max_missed_runs", "monitoring", "int", 0, 100),
    ("health.attachment_ocr_retained_warn_days", "monitoring", "int", 1, 3650),
    ("backup.verify_interval_s", "monitoring", "int", 1, 2**53 - 1),
    ("backup.drill_interval_s", "monitoring", "int", 1, 2**53 - 1),
    ("auto_recovery.max_attempts", "maintenance", "int", 1, 10),
    ("auto_recovery.window_s", "maintenance", "int", 3600, 604800),
])
def test_monitoring_form_and_receipts_enforce_the_same_bounds(key, section, kind, low, high):
    cfg = {"backup": _backup()}
    row, field = _fields(cfg)[key]
    assert row == section and field["type"] == kind
    assert (field["min"], field["max"]) == (low, high)
    if key.startswith("backup."):
        assert install_monitoring.MONITORING[key][3] is None
        assert field["specified"] is True and field["value"] == cfg["backup"][key.split(".")[1]]
    assert install_settings.changes_for(cfg, section, {key: field["value"]}) == {}
    exclusive = kind == "number"
    assert field.get("minExclusive", False) is exclusive
    for value in (0.25 if exclusive else low, high):
        assert install_settings.changes_for(cfg, section, {key: value}) == {key: value}
    for value in (True, None, "1", low - 1, high + 1, 0 if exclusive else low + 0.5, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            install_settings.changes_for(cfg, section, {key: value})


@pytest.mark.parametrize("override", [
    {"enabled": False}, {"enabled": 1}, {"enabled": None}, {"schedule": "invalid"},
    {"policy": "relative"}, {"snapshot": "/synthetic-private/extra"}, {"verify_interval_s": False},
    {"drill_interval_s": 0}, {"verify_interval_s": None}, {"unexpected": 1},
])
def test_only_explicitly_enabled_valid_backups_expose_either_deadline(override):
    cfg = {"backup": {**_backup(), **override}}
    fields = _fields(cfg)
    for key in ("backup.verify_interval_s", "backup.drill_interval_s"):
        assert key not in fields and not install_monitoring.available(cfg, key)
        with pytest.raises(ValueError):
            install_settings.changes_for(cfg, "monitoring", {key: 30})


def test_missing_or_unrepresentable_backup_values_are_never_replaced_with_defaults():
    key = "backup.verify_interval_s"
    for missing in ("enabled", "verify_interval_s", "drill_interval_s"):
        backup = _backup()
        del backup[missing]
        assert key not in _fields({"backup": backup})
    cfg = {"backup": {**_backup(), "verify_interval_s": 2**53 + 1}}
    assert key not in _fields(cfg)
    with pytest.raises(ValueError):
        install_settings.changes_for(cfg, "monitoring", {key: 60})
    patch = install_settings.changes_for(cfg, "monitoring", {"health.max_missed_runs": 4})
    assert settings_ops.edit_copy(cfg, patch)["backup"]["verify_interval_s"] == 2**53 + 1


def test_monitoring_keeps_sensitive_siblings_out_of_the_form_and_receipt():
    cfg = {"backup": _backup(), "health": {"heartbeat_url": "https://example.invalid/synthetic-private"},
           "auto_recovery": {"enabled": False},
           "update": {"mode": "off", "developers": [{"actor": "tailscale:synthetic-private"}]}}
    fields = _fields(cfg)
    assert "synthetic-private" not in json.dumps(fields)
    for key in ("health.heartbeat_url", "backup.enabled", "backup.schedule", "backup.policy",
                "backup.snapshot", "backup.snapshot_dir", "update.developers"):
        assert key not in fields
        section = "maintenance" if key.startswith("update.") else "monitoring"
        with pytest.raises(ValueError):
            install_settings.changes_for(cfg, section, {key: "synthetic-private"})
    monitoring = {"health.tick_interval_s": 2.5, "health.max_missed_runs": 0,
                  "health.attachment_ocr_retained_warn_days": 8, "backup.drill_interval_s": 42}
    maintenance = {"auto_recovery.max_attempts": 8, "auto_recovery.window_s": 7200,
                   "update.include_prerelease": True}
    patch = install_settings.changes_for(cfg, "monitoring", monitoring)
    patch.update(install_settings.changes_for(cfg, "maintenance", maintenance))
    assert patch == {**monitoring, **maintenance}
    edited = settings_ops.edit_copy(cfg, patch)
    assert edited["health"]["heartbeat_url"] == cfg["health"]["heartbeat_url"]
    assert edited["backup"] == {**_backup(), "drill_interval_s": 42}
    assert edited["update"] == {**cfg["update"], "include_prerelease": True}
    assert update_policy.update_mode(edited) == "off"
    assert health_recovery._options(edited) == (False, 8, 7200)
    assert health_policy.freshness_deadline(edited) == 2
    assert health_policy.ocr_retained_warn_days(edited) == 8


def test_backup_thresholds_only_change_the_age_check(monkeypatch):
    cfg = {"backup": _backup()}
    policy = SimpleNamespace(max_rpo_seconds=3600)
    evidence = {"last_attempt_failed": False, "last_failure_code": None, "last_offsite_at": 900,
                "last_verify_at": 950, "last_drill_at": 900, "last_restore_at": None,
                "source_last_successful_run": 900, "max_rpo_seconds": policy.max_rpo_seconds}
    monkeypatch.setattr(backup_evidence, "load_policy", lambda path: (policy, True))
    monkeypatch.setattr(backup_evidence, "status", lambda data, policy: evidence)
    changes = {"backup.verify_interval_s": 50, "backup.drill_interval_s": 100}
    edited = settings_ops.edit_copy(cfg, install_settings.changes_for(cfg, "monitoring", changes))
    assert health_report.backup_health(cfg, 1001)["state"] == "ok"
    assert health_report.backup_health(edited, 1000)["state"] == "ok"
    assert health_report.backup_health(edited, 1001)["reasons"] == [
        "backup_verify_at_stale", "backup_drill_at_stale"]


def test_prerelease_is_an_explicit_boolean_and_only_expands_update_candidates(monkeypatch):
    key = "update.include_prerelease"
    row, field = _fields({})[key]
    assert row == "maintenance" and field["type"] == "bool" and field["value"] is False
    for value in ("true", 1, 0, None):
        with pytest.raises(ValueError):
            install_settings.changes_for({}, row, {key: value})
    tags = "a" * 40 + "\trefs/tags/v1.0.0\n" + "b" * 40 + "\trefs/tags/v1.1.0-rc1\n"
    monkeypatch.setattr(update_discovery, "git", lambda *a, **kw: SimpleNamespace(returncode=0, stdout=tags))
    monkeypatch.setattr(update_discovery, "github_repository", lambda **kw: "synthetic")
    monkeypatch.setattr(update_discovery, "release_published", lambda *a: True)
    cfg = {}
    for include, tag in ((True, "v1.1.0-rc1"), (False, "v1.0.0")):
        cfg = settings_ops.edit_copy(cfg, install_settings.changes_for(cfg, row, {key: include}))
        assert update_policy.update_mode(cfg) == "notify"
        assert update_discovery.detect_latest(cfg["update"]["include_prerelease"],
                                              checkout="/synthetic", environment={})[0] == tag
