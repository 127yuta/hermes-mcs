"""The updater's environment check (baseline and post-merge) hands the
check the updater's own AGENTS_DIR, so a test or root override reaches
both callers (synthetic stubs only)."""
import update_apply
import update_execution
import update_preflight
import update_recovery
import update_restore
import update_runtime_migration
from types import SimpleNamespace

import environment_diagnostics
import ledger
from ops_testkit import patch_updater
from ops_testkit import _mk_schema
import mcs_update
import mcs_util


def test_baseline_and_postcheck_pass_the_updater_agents_dir(monkeypatch, tmp_path):
    agents = str(tmp_path / "synthetic-agents")
    patch_updater(monkeypatch, "AGENTS_DIR", agents)
    patch_updater(monkeypatch, "_service_paths", lambda: {})
    patch_updater(monkeypatch, "_head_sha", lambda: "synthetic-sha")
    monkeypatch.setattr(mcs_update, "_tree_clean", lambda: True)
    monkeypatch.setattr(update_apply, '_tree_clean', mcs_update._tree_clean)
    monkeypatch.setattr(update_execution, '_tree_clean', mcs_update._tree_clean)
    monkeypatch.setattr(update_preflight, '_tree_clean', mcs_update._tree_clean)
    monkeypatch.setattr(update_recovery, '_tree_clean', mcs_update._tree_clean)
    monkeypatch.setattr(update_restore, '_tree_clean', mcs_update._tree_clean)
    monkeypatch.setattr(update_runtime_migration, '_tree_clean', mcs_update._tree_clean)
    patch_updater(monkeypatch, "_agent_pid", lambda label: 123)
    monkeypatch.setattr(mcs_util, "load_config", lambda: {})
    _mk_schema(tmp_path / "ledger.db", 8)
    monkeypatch.setattr(ledger, "Ledger", lambda path:
                        SimpleNamespace(db=SimpleNamespace(close=lambda: None)))
    seen = []
    monkeypatch.setattr(environment_diagnostics, "check_environment",
                        lambda cfg, **facts: seen.append(facts) or ([], []))
    monkeypatch.setattr(mcs_update, "LEDGER", str(tmp_path / "ledger.db"))
    monkeypatch.setattr(update_execution, "LEDGER", mcs_update.LEDGER)

    assert mcs_update._baseline_check({}) == []
    assert mcs_update._postcheck({}, "synthetic-sha") == []
    assert [facts["agents_dir"] for facts in seen] == [agents, agents]
