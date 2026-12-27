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
