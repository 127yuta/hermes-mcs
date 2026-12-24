"""A rollback never starts toward code that cannot open the home-care ledger (synthetic repo and ledger)."""
import contextlib
import hashlib
import sqlite3

import pytest

import mcs_update
import mcs_util
import service_management
from mcs_update_testkit import updater as updater
from ops_testkit import _git, _make_repo, patch_lifecycle_lookup

FILES = {"core": ["0001_foundation.sql", "0002_visits.sql", "0003_notes.sql"],
         "pharmacy": ["0001_prescriptions.sql", "0002_stock.sql"]}


def _sql(module, name):
    return f"-- 合成の移行 {module}/{name}\nCREATE TABLE {module}_{name[:4]}(id INTEGER);\n"


def _commit(repo, message, **counts):
    for module, count in counts.items():
        folder = repo / "mcs/homecare" / module / "migrations"
        folder.mkdir(parents=True, exist_ok=True)
        for name in FILES[module][:count]:
            (folder / name).write_text(_sql(module, name), encoding="utf-8")
    (repo / "f.txt").write_text(message)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", message)
    return _git(repo, "rev-parse", "HEAD").stdout.strip()


def _ledger(tmp_path, **counts):
    path = tmp_path / "data" / "homecare.db"
    with contextlib.closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE schema_migrations(module TEXT, number INTEGER, name TEXT, sha256 TEXT, "
                   "applied_at REAL, PRIMARY KEY(module, number))")
        db.executemany("INSERT INTO schema_migrations VALUES(?,?,?,?,0)", [
            (module, number, name, hashlib.sha256(_sql(module, name).encode()).hexdigest())
            for module, count in counts.items() for number, name in enumerate(FILES[module][:count], 1)])
    return path


@pytest.fixture
def repo(updater, tmp_path):
    return _make_repo(tmp_path)[0]          # the updater fixture already points REPO here


def _error(sha):
    return mcs_update._rollback_homecare_error({"prev_sha": sha})


def test_without_a_ledger_the_target_is_not_even_read(updater, monkeypatch):
    patch_lifecycle_lookup(monkeypatch, mcs_update, "_git", lambda *a, **k: pytest.fail("no git"))
    patch_lifecycle_lookup(monkeypatch, mcs_update, "_git_out", lambda *a, **k: pytest.fail("no git"))
    assert _error("0" * 40) is None


@pytest.mark.parametrize("stored", [{"core": 2, "pharmacy": 1}, {"core": 1}])
def test_a_ledger_the_target_can_open_passes(repo, tmp_path, stored):
    sha = _commit(repo, "target", core=2, pharmacy=1)
    _ledger(tmp_path, **stored)
    assert _error(sha) is None


@pytest.mark.parametrize("target,stored,named", [
    ({"core": 2, "pharmacy": 1}, {"core": 3, "pharmacy": 1}, "core 3 > 2"),
    ({"core": 2, "pharmacy": 1}, {"core": 2, "pharmacy": 2}, "pharmacy 2 > 1"),
    ({"core": 2}, {"core": 2, "pharmacy": 1}, "pharmacy 1 > 0"),
    ({"core": 1, "pharmacy": 1}, {"core": 3, "pharmacy": 2}, "core 3 > 1, pharmacy 2 > 1"),
])
def test_a_newer_ledger_is_refused_naming_each_module(repo, tmp_path, target, stored, named):
    sha = _commit(repo, "target", **target)
    _ledger(tmp_path, **stored)
    assert _error(sha) == f"rollback_blocked_homecare_schema: ledger {named} ({sha[:12]})"


def test_a_target_from_before_the_ledger_existed_passes(repo, tmp_path):
    sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    _ledger(tmp_path, core=3, pharmacy=2)
    assert _error(sha) is None


@pytest.mark.parametrize("damage", [
    "UPDATE schema_migrations SET sha256='changed' WHERE module='core' AND number=2",
    "DELETE FROM schema_migrations WHERE module='core' AND number=1",
    "DELETE FROM schema_migrations",
    "DROP TABLE schema_migrations",
])
def test_a_record_that_does_not_match_the_target_is_unverified(repo, tmp_path, damage):
    sha = _commit(repo, "target", core=2, pharmacy=1)
    with contextlib.closing(sqlite3.connect(_ledger(tmp_path, core=2, pharmacy=1))) as db, db:
        db.execute(damage)
    assert _error(sha).startswith("rollback_homecare_unverified:")


def test_a_file_that_is_not_a_database_is_unverified(repo, tmp_path):
    sha = _commit(repo, "target", core=2)
    (tmp_path / "data" / "homecare.db").write_bytes(b"synthetic damage " * 64)
    assert _error(sha).startswith("rollback_homecare_unverified:")


def test_a_target_that_cannot_be_read_is_unverified(repo, tmp_path):
    _ledger(tmp_path, core=1)
    assert _error("0" * 40).startswith("rollback_homecare_unverified:")
    moved = repo / "mcs/homecare/elsewhere.sql"
    moved.parent.mkdir(parents=True)
    moved.write_text("-- the feature without its known layout\n")
    assert _error(_commit(repo, "moved")).startswith("rollback_homecare_unverified:")


def _rollback_env(updater, monkeypatch, repo, **target):
    prev = _commit(repo, "target", **target)
    head = _commit(repo, "current", core=3, pharmacy=2)
    state = updater.journal_store.default_state()
    state["applied"] = [{"tag": "v1.1.0", "sha": head, "prev_sha": prev}]
    updater.journal_store.save_state(updater.STATE_PATH, state)
    monkeypatch.setattr(mcs_util, "load_config", lambda: {})
    notices = []
    patch_lifecycle_lookup(monkeypatch, mcs_update, "_enqueue_notice", lambda text, **k: notices.append(text) or True)
    return prev, head, state["applied"], notices


def test_rollback_refuses_before_it_stops_or_changes_anything(updater, repo, tmp_path, monkeypatch):
    _prev, head, applied, notices = _rollback_env(updater, monkeypatch, repo, core=2, pharmacy=1)
    ledger = _ledger(tmp_path, core=3, pharmacy=1)
    before = ledger.read_bytes()
    patch_lifecycle_lookup(monkeypatch, mcs_update, "quiesce", lambda: pytest.fail("no quiesce"))

    assert updater.rollback("rb-1") == 1

    state = updater.journal_store.load_state(updater.STATE_PATH)
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == head
    assert ledger.read_bytes() == before
    assert state["applying"] is None and state["applied"] == applied
    assert state["executed"]["rb-1"]["result"] == "rollback_failed"
    assert "rollback_blocked_homecare_schema: ledger core 3 > 2" in state["executed"]["rb-1"]["detail"]
    assert any("rollback_blocked_homecare_schema" in text for text in notices)


@pytest.mark.parametrize("when", ["before", "during", "unreadable"])
def test_losing_entries_never_allows_abandoning_audio(updater, repo, tmp_path, monkeypatch, when):
    _prev, head, _applied, _notices = _rollback_env(updater, monkeypatch, repo, core=3, pharmacy=2)
    _ledger(tmp_path, core=3, pharmacy=2)
    directory = tmp_path / "data/homecare_audio"
    source = tmp_path / "elsewhere" if when == "unreadable" else directory
    source.mkdir()
    (source / ".ledger-mark").write_text("restored")
    audio = source / ("b" * 32)
    if when == "during":
        patch_lifecycle_lookup(monkeypatch, mcs_update, "quiesce", lambda: audio.write_bytes(b"synthetic"))
        patch_lifecycle_lookup(monkeypatch, mcs_update, "restart_agents", lambda **kw: [])
    else:
        if when == "unreadable":
            directory.symlink_to(source, target_is_directory=True)
        audio.write_bytes(b"synthetic")
        patch_lifecycle_lookup(monkeypatch, mcs_update, "quiesce", lambda: pytest.fail("no quiesce"))
    assert updater.rollback("rb-1", accept_homecare_loss=True) == 1
    state = updater.journal_store.load_state(updater.STATE_PATH)
    reason = "rollback_audio_unverified" if when == "unreadable" else "rollback_audio_retained"
    assert reason in state["executed"]["rb-1"]["detail"]
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == head
    assert audio.read_bytes() == b"synthetic"


def test_automatic_recovery_warns_about_retained_audio_without_blocking_collection(updater, repo, tmp_path, monkeypatch):
    prev, head, _applied, _notices = _rollback_env(updater, monkeypatch, repo, core=2, pharmacy=1)
    ledger = _ledger(tmp_path, core=3, pharmacy=2)
    before = ledger.read_bytes()
    segment = tmp_path / "data/homecare_audio" / ("c" * 32)
    segment.parent.mkdir()
    segment.write_bytes(b"synthetic")
    patch_lifecycle_lookup(monkeypatch, mcs_update, "_services_reconcile", lambda: None)
    monkeypatch.setattr(service_management, "retire_to_snapshot", lambda *a, **k: [])
    notice = updater._rollback_tree({"sha": head, "prev_sha": prev})
    assert "rollback_audio_retained" in notice and "期限" in notice
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == prev
    assert ledger.read_bytes() == before and segment.read_bytes() == b"synthetic"


def test_rollback_goes_on_when_the_ledger_matches_the_target(updater, repo, tmp_path, monkeypatch):
    class Reached(BaseException):
        """Stops the run at the first step after the checks."""

    def reached():
        raise Reached

    _rollback_env(updater, monkeypatch, repo, core=3, pharmacy=2)
    _ledger(tmp_path, core=3, pharmacy=2)
    patch_lifecycle_lookup(monkeypatch, mcs_update, "quiesce", reached)
    with pytest.raises(Reached):
        updater.rollback("rb-1")


def test_the_shared_tree_restore_does_not_refuse_a_newer_ledger(updater, repo, tmp_path, monkeypatch):
    """The apply bail and recovery use it: a refusal there would leave collection stopped."""
    prev, head, _applied, _notices = _rollback_env(updater, monkeypatch, repo, core=2, pharmacy=1)
    _ledger(tmp_path, core=3, pharmacy=2)
    patch_lifecycle_lookup(monkeypatch, mcs_update, "_services_reconcile", lambda: None)
    monkeypatch.setattr(service_management, "retire_to_snapshot", lambda *a, **k: [])

    assert "戻せませんでした" in updater._rollback_tree({"sha": head, "prev_sha": prev})

    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == prev
