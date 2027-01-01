"""Module-aware stat selection (#2019): an office without the pharmacy module must not compute
pharmacy-business statistics, while common stats keep their values and the explicit request
of an uninstalled stat is refused before any query. Synthetic DB only."""
import sqlite3

import pytest

import mcs_stats
from mcs_stats import run_stats
from views_testkit import SCHEMA, SNAP_TS, _msg

CLINIC_ONLY = frozenset(("clinic",))
PHARMACY_ONLY = frozenset(("pharmacy",))

MED_STATS = {"meds", "med_mentions", "med_change_burden", "adherence_events",
             "rx_expiry", "med_change_followup", "transition_reconciliation"}


@pytest.fixture
def db():
    conn = sqlite3.connect(":memory:")
    conn.executescript(SCHEMA)
    conn.execute("INSERT INTO snapshot_meta VALUES (1,'g',?)", (SNAP_TS,))
    yield conn
    conn.close()


def test_every_registry_entry_declares_its_module_ownership():
    # the pharmacy-business set is exactly the medication-dependent stats
    tagged = {name for name, decl in mcs_stats.REGISTRY.items() if decl.get("module") == "pharmacy"}
    assert tagged == MED_STATS
    # every other stat is common: no other occupation names appear
    assert {decl.get("module") for decl in mcs_stats.REGISTRY.values()} <= {None, "pharmacy"}


def test_operational_preset_drops_pharmacy_stats_for_a_clinic_office(db):
    _msg(db, 1)
    legacy = run_stats(db, SNAP_TS, {"preset": "operational", "limit": 5})["stats"]
    clinic = run_stats(db, SNAP_TS, {"preset": "operational", "limit": 5}, modules=CLINIC_ONLY)["stats"]
    dropped = set(legacy) - set(clinic)
    assert dropped == MED_STATS & set(legacy)
    assert dropped, "the operational preset must contain pharmacy-business stats to drop"
    # common stats keep their values byte-identically
    for name in clinic:
        assert clinic[name] == legacy[name], name


def test_pharmacy_office_output_is_identical_to_the_legacy_surface(db):
    _msg(db, 1)
    legacy = run_stats(db, SNAP_TS, {"preset": "operational", "limit": 5})["stats"]
    pharmacy = run_stats(db, SNAP_TS, {"preset": "operational", "limit": 5}, modules=PHARMACY_ONLY)["stats"]
    assert pharmacy == legacy
    legacy_rx = run_stats(db, SNAP_TS, {"preset": "pharmacy", "limit": 5})["stats"]
    pharmacy_rx = run_stats(db, SNAP_TS, {"preset": "pharmacy", "limit": 5}, modules=PHARMACY_ONLY)["stats"]
    assert pharmacy_rx == legacy_rx


def test_pharmacy_preset_is_empty_but_valid_for_a_clinic_office(db):
    result = run_stats(db, SNAP_TS, {"preset": "pharmacy", "limit": 5}, modules=CLINIC_ONLY)
    assert result["stats"] == {}


def test_uninstalled_module_stats_are_never_queried(db, monkeypatch):
    calls = []
    for name in MED_STATS:
        if "fn" in mcs_stats.REGISTRY[name]:
            monkeypatch.setitem(mcs_stats.REGISTRY[name], "fn",
                                lambda db, scope, _name=name: calls.append(_name) or {})
    run_stats(db, SNAP_TS, {"preset": "operational", "limit": 5}, modules=CLINIC_ONLY)
    run_stats(db, SNAP_TS, {"preset": "pharmacy", "limit": 5}, modules=CLINIC_ONLY)
    assert calls == []


class _NoDb:
    def execute(self, *a, **kw):
        raise AssertionError("a query reached the database")


def test_explicit_request_of_an_uninstalled_stat_is_refused_before_any_query(db):
    for args in ({"stat": "meds"}, {"stats": ["data_quality", "rx_expiry"]}):
        with pytest.raises(ValueError, match="stat_module_not_installed"):
            run_stats(_NoDb(), SNAP_TS, args, modules=CLINIC_ONLY)


def test_explicit_request_of_common_stats_runs_for_a_clinic_office(db):
    result = run_stats(db, SNAP_TS, {"stat": "data_quality", "limit": 5}, modules=CLINIC_ONLY)
    assert result["stats"]["data_quality"]["status"] == "ok"


def test_unknown_stat_still_wins_over_module_filtering(db):
    with pytest.raises(ValueError, match="unknown_stat"):
        run_stats(db, SNAP_TS, {"stat": "no_such_stat"}, modules=CLINIC_ONLY)


def test_listing_annotates_availability_without_hiding_existence(db):
    rows = {row["name"]: row for row in run_stats(db, SNAP_TS, {"list": True}, modules=CLINIC_ONLY)["registry"]}
    assert rows["meds"]["module"] == "pharmacy" and rows["meds"]["available"] is False
    assert rows["data_quality"]["module"] is None and rows["data_quality"]["available"] is True
    # the legacy listing keeps its exact shape: no selection keys without an office set
    legacy = run_stats(db, SNAP_TS, {"list": True})["registry"]
    assert all(set(row) == {"name", "tier", "needs"} for row in legacy)


def test_stats_available_preserves_order_and_common_stats():
    names = ["meds", "data_quality", "rx_expiry", "overview"]
    assert mcs_stats.stats_available(names, CLINIC_ONLY) == ["data_quality", "overview"]
    assert mcs_stats.stats_available(names, None) == names


# ---------- the operator CLI applies the same selection ----------

def _published_snapshot(tmp_path):
    import ledger
    live = tmp_path / "ledger.db"
    store = ledger.Ledger(str(live))
    store.close()
    return ledger.publish_snapshot(str(live), str(tmp_path / "snapshots"))


def _clinic_office(monkeypatch):
    import homecare_catalog
    import mcs_util
    monkeypatch.setattr(homecare_catalog, "permitted_modules", lambda: frozenset(("pharmacy", "clinic")))
    monkeypatch.setattr(mcs_util, "load_config_checked",
                        lambda *a, **kw: {"homecare": {"modules": ["clinic"]}})


def test_cli_listing_and_explicit_selection_follow_the_office_modules(tmp_path, monkeypatch, capsys):
    import json as _json

    import mcs_view
    _clinic_office(monkeypatch)
    snap = _published_snapshot(tmp_path)
    assert mcs_view.main(["--snapshot", str(snap), "stats", "--list"]) == 0
    rows = {row["name"]: row for row in _json.loads(capsys.readouterr().out)["registry"]}
    assert rows["meds"]["available"] is False and rows["data_quality"]["available"] is True
    assert mcs_view.main(["--snapshot", str(snap), "stats", "--stat", "meds"]) == 1
    assert "stat_module_not_installed" in capsys.readouterr().out
    assert mcs_view.main(["--snapshot", str(snap), "stats", "--preset", "operational"]) == 0
    out = _json.loads(capsys.readouterr().out)
    assert "meds" not in out["stats"] and "data_quality" in out["stats"]


def test_cli_without_an_office_config_keeps_the_legacy_surface(tmp_path, capsys):
    import json as _json

    import mcs_view
    snap = _published_snapshot(tmp_path)
    assert mcs_view.main(["--snapshot", str(snap), "stats", "--stat", "meds"]) == 0
    assert "meds" in _json.loads(capsys.readouterr().out)["stats"]
