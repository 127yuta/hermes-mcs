"""A disabled roster cannot be resurrected by re-enabling it before republishing."""
from contextlib import closing
from unittest.mock import patch

from ledger import LedgerReader, publish_snapshot
import member_epoch
from test_member_observations import _person, _source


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
    settings.write_text('{"mcs_login_id":"synthetic","notify_target":"slack:C11111111","care_team_metadata":true}', encoding="utf-8")
    path = root / "ledger.db"
    with _source(root) as (store, clock, run, read), patch.object(mcs_util, "CONF_PATH", str(settings)), \
            patch.object(mcs_util, "HOME", str(tmp_path)):
        run([_person(1)])
        run([_person(1, "T")])
        copy = publish_snapshot(str(root / "source.db"), str(root / "published"))
        with closing(LedgerReader(copy)) as reader:
            assert member_epoch.matches(reader.db, path)
            for enabled in (False, True):
                config, errors = config_edit.apply({"care_team_metadata": enabled})
                assert not errors and config["care_team_metadata"] is enabled, errors
            assert not member_epoch.matches(reader.db, path)


def test_bad_epoch_holds_only_the_directory(tmp_path):
    import run_check

    with _source(tmp_path) as (store, clock, run, read):
        run([_person(1)])
        path = tmp_path / "source.db"
        member_epoch._marker(path).write_bytes(b"bad")
        for enabled in (False, True):
            result = {"errors": []}
            assert not run_check._directory_enabled(store.db, {"care_team_metadata": enabled}, result)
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
            assert not run_check._directory_enabled(store.db, {}, result)
        assert result["errors"] == ["care_team_metadata: epoch_unavailable"]
        assert not store.db.in_transaction
        assert not member_epoch.matches(store.db, tmp_path / "source.db")
        store.ensure_patient(2)
        assert store.db.execute("SELECT 1 FROM patients WHERE project_id=2").fetchone()
