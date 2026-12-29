"""A disabled roster cannot be resurrected by re-enabling it before republishing."""
from contextlib import closing
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from ledger import LedgerReader, publish_snapshot
import member_epoch
from test_member_observations import _person, _source


def test_only_readable_settings_with_an_omitted_or_true_choice_enable_the_directory():
    from mcs_util import UnreadableConfig

    assert member_epoch.enabled({})
    assert member_epoch.enabled({"care_team_metadata": True})
    for cfg in (None, [], False, UnreadableConfig(), UnreadableConfig(care_team_metadata=True)):
        assert not member_epoch.enabled(cfg)
    for value in (False, None, 0, 1, "true", "false", {}, []):
        assert not member_epoch.enabled({"care_team_metadata": value})


def test_disable_invalidates_even_an_open_copy_until_publication(tmp_path):
    path = tmp_path / "source.db"
    with _source(tmp_path) as (store, clock, run, read):
        run([_person(1)])
        run([_person(1, "T")])
        copy = publish_snapshot(str(path), str(tmp_path / "published"))
        with closing(LedgerReader(copy)) as reader:
            assert member_epoch.matches(reader.db, path)
            member_epoch.synchronize(store.db, enabled=False)
            assert not member_epoch.matches(reader.db, path)
            changes = store.db.total_changes
            member_epoch.synchronize(store.db, enabled=False)
            member_epoch.synchronize(store.db, enabled=True)
            assert changes == store.db.total_changes
            assert not member_epoch.matches(reader.db, path)
            assert read()["state"] == "unknown"
            assert run([_person(1)])["state"] == "baseline"
        copy = publish_snapshot(str(path), str(tmp_path / "published"))
        with closing(LedgerReader(copy)) as reader:
            assert member_epoch.matches(reader.db, path)
            with patch.object(member_epoch, "_read", side_effect=OSError):
                assert not member_epoch.matches(reader.db, path)


def test_interrupted_disable_is_reconciled_before_new_baseline(tmp_path):
    path = tmp_path / "source.db"
    with _source(tmp_path) as (store, clock, run, read):
        run([_person(1)])
        with patch.object(member_epoch, "mark_snapshot_dirty", side_effect=InterruptedError):
            try:
                member_epoch.synchronize(store.db, enabled=False)
            except InterruptedError:
                pass
            else:
                raise AssertionError("expected interrupted transaction")
        assert not member_epoch.matches(store.db, path)
        member_epoch.synchronize(store.db, enabled=True)
        assert member_epoch.matches(store.db, path)
        assert read()["state"] == "unknown"


def test_settings_toggle_without_intervening_run_cannot_revive_old_snapshot(tmp_path):
    import config_edit
    import mcs_util

    root = tmp_path / "data"
    root.mkdir()
    settings = tmp_path / "config.json"
    settings.write_text('{"mcs_login_id":"synthetic","notify_target":"slack:C11111111"}', encoding="utf-8")
    path = root / "ledger.db"
    with _source(root) as (store, clock, run, read), patch.object(mcs_util, "CONF_PATH", str(settings)), \
            patch.object(mcs_util, "HOME", str(tmp_path)):
        run([_person(1)])
        run([_person(1, "T")])
        copy = publish_snapshot(str(root / "source.db"), str(root / "published"))
        with closing(LedgerReader(copy)) as reader:
            assert member_epoch.matches(reader.db, path)
            for enabled in (False, True):
                before = member_epoch._read(path)
                config, errors = config_edit.apply({"care_team_metadata": enabled})
                assert not errors and config["care_team_metadata"] is enabled, errors
                marker = member_epoch._read(path)
                assert marker and marker != before
                assert not member_epoch.matches(reader.db, path)
                assert member_epoch.contact_epoch(reader.db, path) is None
                assert not config_edit.apply({"care_team_metadata": enabled})[1]
                assert member_epoch._read(path) == marker


def test_init_toggle_and_interruption_fence_the_old_generation(tmp_path):
    import os
    import setup_config_snapshot as setup

    settings = tmp_path / "config.json"
    path = tmp_path / "data" / "ledger.db"
    with patch.object(setup, "CONF_PATH", str(settings)):
        def save(enabled):
            cfg, initial = setup._init_config_snapshot()
            cfg.update(mcs_login_id="synthetic", notify_target="local", care_team_metadata=enabled)
            setup._init_save_config(cfg, initial, SimpleNamespace())

        save(True)
        assert setup._init_config_snapshot()[0]["care_team_metadata"] is True
        path.parent.mkdir(exist_ok=True)
        for enabled in (False, True):
            before = member_epoch._read(path)
            save(enabled)
            marker = member_epoch._read(path)
            assert marker and marker != before
            save(enabled)
            assert member_epoch._read(path) == marker

        original = settings.read_bytes()
        with patch.object(member_epoch, "invalidate", side_effect=OSError), TestCase().assertRaises(OSError):
            save(False)
        assert settings.read_bytes() == original and member_epoch._read(path) == marker

        replace = os.replace

        def fail_config_only(src, dst):
            if str(dst) == str(settings):
                raise OSError("synthetic config publication failure")
            return replace(src, dst)

        with patch.object(os, "replace", fail_config_only), TestCase().assertRaises(OSError):
            save(False)
        assert settings.read_bytes() == original
        assert member_epoch._read(path) not in (None, marker)


def test_bad_epoch_holds_only_the_directory(tmp_path):
    import run_check

    with _source(tmp_path) as (store, clock, run, read):
        run([_person(1)])
        path = tmp_path / "source.db"
        member_epoch._marker(path).write_bytes(b"bad")
        for cfg in ({}, {"care_team_metadata": False}, {"care_team_metadata": True}):
            result = {"errors": []}
            assert not run_check._directory_enabled(store.db, cfg, result)
            assert result["errors"] == ["care_team_metadata: epoch_unavailable"]
            assert not member_epoch.matches(store.db, path)
            assert not store.db.in_transaction


def test_failed_opt_out_write_is_rolled_back_and_does_not_stop_collection(tmp_path):
    import sqlite3
    import run_check

    with _source(tmp_path) as (store, clock, run, read):
        run([_person(1)])
        result = {"errors": []}
        with patch.object(member_epoch, "mark_snapshot_dirty", side_effect=sqlite3.OperationalError):
            assert not run_check._directory_enabled(store.db, {"care_team_metadata": False}, result)
        assert result["errors"] == ["care_team_metadata: epoch_unavailable"]
        assert not store.db.in_transaction
        assert not member_epoch.matches(store.db, tmp_path / "source.db")
        store.ensure_patient(2)
        assert store.db.execute("SELECT 1 FROM patients WHERE project_id=2").fetchone()
