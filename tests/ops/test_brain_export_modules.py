"""Module-aware stat selection in the periodic export (#2019): an office without the pharmacy
module must not compute or publish pharmacy-business statistics, a configuration that cannot
be read keeps the legacy surface instead of guessing, and a same-day re-export after the
module is disabled must not leave the old configuration's values in the latest files.
Synthetic snapshots and configs only."""
import json

import pytest

import brain_export
import homecare_catalog
import mcs_util
from test_brain_export import _rollup, _signal, _snapshot


@pytest.fixture
def env(tmp_path):
    snap = _snapshot(tmp_path)
    _rollup(snap)
    _signal(snap)
    return snap, tmp_path / "exports"


def _office(monkeypatch, modules):
    """Make the export resolve the given enabled occupation set through the real config path."""
    monkeypatch.setattr(homecare_catalog, "permitted_modules",
                        lambda: frozenset(("pharmacy", "clinic")))
    cfg = {"homecare": {"modules": list(modules)}} if modules is not None else None
    monkeypatch.setattr(mcs_util, "load_config_checked", lambda *a, **kw: cfg)


def _stat_names(out):
    text = (out / "stats" / "latest.md").read_text()
    return text


def _jsonl_stats(out):
    return [json.loads(line) for line in (out / "export.jsonl").read_text().splitlines()
            if json.loads(line).get("type") == "stat"]


def test_clinic_office_export_has_no_pharmacy_preset_or_headings(env, monkeypatch):
    snap, out = env
    _office(monkeypatch, ["clinic"])
    seen = []
    real = brain_export.mcs_stats.run_stats

    def spy(db, ts, args, **kw):
        seen.append((args.get("preset"), kw.get("modules")))
        return real(db, ts, args, **kw)

    monkeypatch.setattr(brain_export.mcs_stats, "run_stats", spy)
    brain_export.run(out, snap)
    # the pharmacy preset is never even requested, and the selection carries the office set
    assert [preset for preset, _ in seen] == ["operational"]
    assert all(mods == frozenset(("clinic",)) for _, mods in seen)
    text = _stat_names(out)
    assert "preset: pharmacy" not in text
    assert "### meds" not in text and "### rx_expiry" not in text
    assert "### data_quality" in text  # common stats still publish
    stats = _jsonl_stats(out)
    assert stats and all(rec["preset"] == "operational" for rec in stats)
    assert {rec["name"] for rec in stats} & {"meds", "rx_expiry", "med_mentions"} == set()


def test_pharmacy_office_export_keeps_the_legacy_surface(env, monkeypatch):
    snap, out = env
    _office(monkeypatch, ["pharmacy"])
    brain_export.run(out, snap)
    text = _stat_names(out)
    assert "preset: operational" in text and "preset: pharmacy" in text
    assert {rec["preset"] for rec in _jsonl_stats(out)} == {"operational", "pharmacy"}


def test_missing_config_resolves_the_default_installation(env, monkeypatch):
    snap, out = env
    monkeypatch.setattr(homecare_catalog, "permitted_modules", lambda: frozenset(("pharmacy",)))
    monkeypatch.setattr(mcs_util, "load_config_checked", lambda *a, **kw: {})
    brain_export.run(out, snap)
    assert "preset: pharmacy" in _stat_names(out)


def test_unreadable_config_keeps_the_legacy_surface_without_guessing(env, monkeypatch):
    snap, out = env
    monkeypatch.setattr(mcs_util, "load_config_checked", lambda *a, **kw: None)
    brain_export.run(out, snap)
    assert "preset: pharmacy" in _stat_names(out)


def test_same_day_reexport_after_disabling_drops_the_old_configuration_values(env, monkeypatch):
    snap, out = env
    _office(monkeypatch, ["pharmacy"])
    brain_export.run(out, snap)
    first = _stat_names(out)
    assert "preset: pharmacy" in first
    _office(monkeypatch, ["clinic"])
    brain_export.run(out, snap)
    second = _stat_names(out)
    assert "preset: pharmacy" not in second
    assert "### meds" not in second
    assert all(rec["preset"] != "pharmacy" for rec in _jsonl_stats(out))
