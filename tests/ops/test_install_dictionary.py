"""Admin dictionary choices use fictional archives and private temporary files only."""
from datetime import date, timedelta
import json
from pathlib import Path
import re

import pytest

import drug_map
import import_drug_master as importer
import install_dictionary as settings
import mcs_drug
import mcs_util
from test_import_drug_master import _row
from test_mcs_drug_bundled import _bundle, _future_rows

ACTOR = "synthetic-staff-7"


@pytest.fixture
def home(tmp_path, monkeypatch):
    folder = tmp_path / "home"
    folder.mkdir(mode=0o700)
    monkeypatch.setattr(mcs_util, "HOME", str(folder))
    monkeypatch.setattr(mcs_drug, "BUNDLE", _bundle(tmp_path))
    return folder


def _choice(cfg, mode):
    return {"mode": mode, "revision": settings.view(cfg)["revision"],
            "terms_confirmed": mode != "off", "policy_confirmed": mode != "off"}


def _apply(cfg, mode):
    return settings.changes_for(cfg, _choice(cfg, mode), ACTOR)


def test_dictionary_selection_is_explicit_private_and_reversible(home):
    cfg = {"other": "secret-setting"}
    initial = settings.view(cfg)
    assert set(initial) == {"mode", "edition", "rows", "revision", "terms_url", "source_url",
                            "review_on", "current_edition", "current", "can_build"}
    assert not initial["current"]
    assert initial["mode"] == "off" and initial["can_build"] and initial["rows"] == 2
    assert initial["edition"] == importer.EDITION and not initial["current_edition"]
    assert initial["terms_url"] == "https://example.invalid/terms"
    assert initial["source_url"] == importer.SOURCE_URL
    assert re.fullmatch("[0-9a-f]{64}", initial["revision"])
    assert not list(home.iterdir())
    with pytest.raises(ValueError):
        _apply(cfg, "off")
    files = []
    for mode in ("on", "reference"):
        previous = cfg.copy()
        changed = _apply(cfg, mode)
        assert cfg == previous and set(changed) == {"drug_map"}
        cfg.update(changed)
        dictionary, error = drug_map.configured(cfg)
        assert not error and dictionary.approved is (mode == "on")
        path = Path(cfg["drug_map"]["path"])
        files.append(path)
        source = json.loads(path.read_bytes())["source"]
        assert source.get("approved_by") == (ACTOR if mode == "on" else None)
        assert source["status_policy"]["confirmed_by"] == ACTOR
        assert source["terms_checked_on"] == date.today().isoformat()
        public = settings.view(cfg)
        assert public["mode"] == mode and public["current_edition"] == importer.EDITION
        assert public["review_on"] == "" and public["can_build"]
        assert all(v not in json.dumps(public) for v in (ACTOR, str(home), "secret-setting", dictionary.sha256))
        assert _apply(cfg, mode) == {}
    assert files[0] != files[1]
    assert _apply(cfg, "off") == {"drug_map": None}
    assert all(p.is_file() for p in files) and not (home / "config.json").exists()


@pytest.mark.parametrize("override", [
    {"terms_confirmed": False}, {"policy_confirmed": False}, {"terms_confirmed": 1},
    {"policy_confirmed": "yes"}, {"mode": "other"}, {"actor": "spoof"}, {"revision": 0},
])
@pytest.mark.parametrize("mode", ["on", "reference"])
def test_refuses_missing_or_forged_confirmation(home, override, mode):
    choice = _choice({}, mode)
    with pytest.raises(ValueError):
        settings.changes_for({}, {**choice, **override}, ACTOR)
    assert not list(home.iterdir())


def test_actor_and_all_fields_required(home):
    choice = _choice({}, "on")
    for key in choice:
        with pytest.raises(ValueError):
            settings.changes_for({}, {k: v for k, v in choice.items() if k != key}, ACTOR)
    with pytest.raises(ValueError):
        settings.changes_for({}, choice, " ")
    assert not list(home.iterdir())


@pytest.mark.parametrize("change", ["terms", "policy", "date", "archive", "pin", "missing"])
def test_review_must_match_at_apply(home, monkeypatch, change):
    cfg = _apply({}, "reference")
    choice = _choice(cfg, "on")
    folder = mcs_drug.BUNDLE / importer.EDITION
    if change == "terms":
        path = folder / "manifest.json"
        manifest = json.loads(path.read_text())
        manifest["terms"]["url"] += "/revised"
        path.write_text(json.dumps(manifest))
    elif change == "policy":
        monkeypatch.setitem(mcs_drug.BUNDLED_POLICY, "candidate_change_values", ["0"])
    elif change == "date":
        class Tomorrow(date):
            @classmethod
            def today(cls):
                return date.today() + timedelta(days=1)
        monkeypatch.setattr(settings, "date", Tomorrow)
    elif change == "archive":
        next(folder.glob("*.zip")).write_bytes(b"changed")
    elif change == "pin":
        cfg = {}
    else:
        Path(cfg["drug_map"]["path"]).unlink()
        assert settings.view(cfg)["mode"] == "invalid"
        for mode in ("on", "off"):
            with pytest.raises(ValueError):
                _apply(cfg, mode)
    monkeypatch.setattr(mcs_drug, "install_bundled", lambda *a, **kw: pytest.fail("stale conversion"))
    with pytest.raises(RuntimeError, match="^settings_changed$"):
        settings.changes_for(cfg, choice, ACTOR)


def test_manual_file_requires_explicit_detach(home):
    cfg = _apply({}, "reference")
    private = Path(cfg["drug_map"]["path"])
    manual = home / "manual.json"
    private.rename(manual)
    cfg["drug_map"]["path"] = str(manual)
    assert not settings.view(cfg)["can_build"]
    with pytest.raises(ValueError):
        _apply(cfg, "on")
    assert _apply(cfg, "off") == {"drug_map": None} and manual.is_file()


def test_bundle_changed_inside_conversion_is_not_linked(home, monkeypatch):
    original = mcs_drug.install_bundled

    def changed(*args, **kwargs):
        path = mcs_drug.BUNDLE / importer.EDITION / "manifest.json"
        manifest = json.loads(path.read_text())
        manifest["terms"]["revision"] = 2
        path.write_text(json.dumps(manifest))
        return original(*args, **kwargs)

    monkeypatch.setattr(mcs_drug, "install_bundled", changed)
    with pytest.raises(RuntimeError, match="^settings_changed$"):
        _apply({}, "on")
    assert not list(home.iterdir())


def test_held_conversion_is_not_linked(home, tmp_path, monkeypatch):
    row = _row()
    row[0] = "1"
    monkeypatch.setattr(mcs_drug, "BUNDLE", _bundle(tmp_path / "deleted", [row]))
    with pytest.raises(ValueError):
        _apply({}, "on")
    assert not list(home.iterdir())


def test_same_mode_rebuilds_when_review_is_due(home, tmp_path, monkeypatch):
    rows, boundary = _future_rows()
    monkeypatch.setattr(mcs_drug, "BUNDLE", _bundle(tmp_path / "future", rows))
    cfg = _apply({}, "reference")
    assert settings.view(cfg)["review_on"] == boundary.isoformat()
    assert settings.view(cfg)["current"]
    assert _apply(cfg, "reference") == {}

    class ReviewDay(date):
        @classmethod
        def today(cls):
            return boundary

    monkeypatch.setattr(settings, "date", ReviewDay)
    monkeypatch.setattr(mcs_drug, "date", ReviewDay)
    assert not settings.view(cfg)["current"]
    updated = _apply(cfg, "reference")
    assert settings.view(updated)["current"]
    assert updated["drug_map"]["sha256"] != cfg["drug_map"]["sha256"]
    assert settings.view(updated)["review_on"] > boundary.isoformat()
    assert Path(cfg["drug_map"]["path"]).is_file()


def test_missing_new_output_is_never_selected(home, monkeypatch):
    original = mcs_drug.install_bundled

    def removed(*args, **kwargs):
        result = original(*args, **kwargs)
        Path(result["path"]).unlink()
        return result

    monkeypatch.setattr(mcs_drug, "install_bundled", removed)
    with pytest.raises(ValueError):
        _apply({}, "on")
