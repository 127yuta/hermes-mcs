"""Synthetic checks for the recorded review of the access and output logs (ops.log_review)."""
from contextlib import closing
import json
import os
import shutil
import sqlite3
import uuid

import pytest

import access_log
import homecare_catalog
import homecare_outputs
import homecare_records
import homecare_store
import log_review
import mcs_compliance
import mcs_requests
import mcs_util
from ledger import Ledger

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def site(tmp_path, monkeypatch):
    """A synthetic install with an empty ledger and two access-log records."""
    monkeypatch.setattr(mcs_util, "HOME", str(tmp_path))
    (tmp_path / "data").mkdir()
    Ledger(str(tmp_path / "data" / "ledger.db")).close()
    _views(tmp_path, 2)
    return tmp_path


def _views(root, count):
    for number in range(count):
        access_log.record(root / "data", via="local_chat", actor="staff:1", op="view", kind="homecare.patient",
                          project_id=101 + number, now=1_790_000_000 + number)


def _outputs(root, count, path=None):
    with closing(homecare_store.connect(path or homecare_store.default_path(root), REGISTRY.modules)) as db:
        row = db.execute("SELECT staff_id FROM staff").fetchone()
        actor = row[0] if row else homecare_records.create(
            db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
            actor=None, registry=REGISTRY)["staff_id"]
        for number in range(count):
            with homecare_store.transaction(db):
                homecare_outputs.record_output(db, actor, "report", {"n": number}, "csv", "basic", number)


def _log_file(root):
    folder = root / "data" / access_log.DIR_NAME
    return next(folder / name for name in sorted(os.listdir(folder)) if name.startswith("access-"))


def _cut_newest(root):
    lines = _log_file(root).read_bytes().splitlines(keepends=True)
    _log_file(root).write_bytes(b"".join(lines[:-1]))


def _req(**changes):
    return {"version": 1, "cmd": log_review.CMD, "command_id": str(uuid.uuid4()), "actor": "管理薬剤師 合成",
            "human_confirmed": True, "project_id": None, "reason": "合成の点検", "days": 31, "restart": [], **changes}


def _apply(root, **changes):
    with closing(Ledger(str(root / "data" / "ledger.db"))) as ledger:
        return mcs_requests.apply_command(ledger, _req(**changes))


def test_a_review_keeps_who_when_and_the_value_the_next_one_compares_with(site):
    _outputs(site, 1)
    first = _apply(site)
    assert (first["outcome"], first["ok"], first["actor"], first["reason"], first["days"]) == (
        "applied", True, "管理薬剤師 合成", "合成の点検", 31)
    assert {name: (entry["records"], entry["compared"]) for name, entry in first["logs"].items()} == {
        "access_log": (2, False), "output_log": (1, False)}
    _views(site, 1)
    _outputs(site, 2)
    second = _apply(site)
    assert second["ok"] and all(entry["compared"] for entry in second["logs"].values())
    assert second["logs"]["access_log"]["baseline"] == {
        "records": 3, "head": access_log.verify(site / "data")["head"], "unchained": 0}
    assert second["logs"]["output_log"]["records"] == 3


def test_removed_newest_records_fail_every_review_until_someone_restarts_the_count(site):
    good = _apply(site)["logs"]["access_log"]["baseline"]
    _cut_newest(site)
    assert access_log.verify(site / "data")["ok"]  # the chain alone does not show it
    for _ in range(2):  # a failed review never becomes the value the next one trusts
        failed = _apply(site)
        assert failed["outcome"] == "applied" and not failed["ok"]
        entry = failed["logs"]["access_log"]
        assert (entry["ok"], entry["problem"], entry["baseline"]) == (False, "records_missing", good)
    other = _apply(site, restart=["output_log"])
    assert not other["ok"]
    restarted = _apply(site, restart=["access_log"], reason="復元したため数え直す")
    assert restarted["ok"]
    assert restarted["logs"]["access_log"]["restarted"] == {"problem": "records_missing", "baseline": good}
    assert restarted["logs"]["access_log"]["baseline"]["records"] == 1
    assert _apply(site)["logs"]["access_log"]["compared"]


def test_an_edit_inside_the_chain_cannot_be_restarted(site):
    _apply(site)
    path = _log_file(site)
    path.write_bytes(path.read_bytes().replace(b'"project_id":101', b'"project_id":999'))
    for restart in ([], ["access_log"]):
        entry = _apply(site, restart=restart)["logs"]["access_log"]
        assert not entry["ok"] and entry["problem"] == "chain_broken" and "restarted" not in entry


@pytest.mark.parametrize("wipe", ["ledger", "chain", "newest"])
def test_output_records_that_disappear_after_a_review_are_reported(site, wipe):
    _outputs(site, 2)
    assert _apply(site)["ok"]
    path = homecare_store.default_path(site)
    if wipe == "ledger":
        os.unlink(path)
    else:
        with closing(homecare_store.connect(path, REGISTRY.modules)) as db:
            db.execute("PRAGMA foreign_keys=OFF")
            for table in ("output_event_chain", "output_events"):
                db.execute(f"DROP TRIGGER {table}_append_only_delete")
            db.execute("DELETE FROM output_event_chain" + ("" if wipe == "chain" else " WHERE output_id=2"))
            if wipe == "newest":
                db.execute("DELETE FROM output_events WHERE output_id=2")
    receipt = _apply(site)
    assert not receipt["ok"] and receipt["logs"]["access_log"]["ok"]
    assert receipt["logs"]["output_log"]["problem"] == "records_missing"


def test_more_records_outside_the_chain_than_last_time_are_reported(site):
    _outputs(site, 2)

    def drop_links():
        with closing(homecare_store.connect(homecare_store.default_path(site), REGISTRY.modules)) as db:
            db.execute("DROP TRIGGER IF EXISTS output_event_chain_append_only_delete")
            db.execute("DELETE FROM output_event_chain")

    drop_links()
    assert _apply(site)["logs"]["output_log"]["baseline"] == {
        "records": 0, "head": access_log.GENESIS, "unchained": 2, "ledger": str(homecare_store.default_path(site))}
    _outputs(site, 1)
    drop_links()
    entry = _apply(site)["logs"]["output_log"]
    assert (entry["ok"], entry["problem"], entry["unchained"]) == (False, "unchained_changed", 3)
    os.unlink(homecare_store.default_path(site))  # none of them was chained, but they were counted
    assert _apply(site)["logs"]["output_log"]["problem"] == "unchained_changed"


def test_reviews_before_and_after_the_chain_was_added_count_the_same_records(site):
    _outputs(site, 2)
    path = homecare_store.default_path(site)
    with closing(sqlite3.connect(path)) as db:  # a ledger without the chain; later migrations stay applied
        db.execute("DROP TABLE output_event_chain")
        db.execute("DELETE FROM schema_migrations WHERE module='core' AND number=56")
        db.commit()
    before = _apply(site)["logs"]["output_log"]
    assert before["ok"] and (before["state"], before["unchained"]) == ("not_migrated", 2)
    with closing(homecare_store.connect(path, REGISTRY.modules)):
        pass  # the update adds the chain
    after = _apply(site)["logs"]["output_log"]
    assert after["ok"] and after["compared"] and after["unchained"] == 2 and "state" not in after


def test_a_log_that_cannot_be_read_is_recorded_as_failed(site):
    os.chmod(site / "data" / access_log.DIR_NAME, 0o755)
    receipt = _apply(site)
    entry = receipt["logs"]["access_log"]
    assert receipt["outcome"] == "applied" and not entry["ok"] and entry["problem"] == "access_log_untrusted"
    assert entry["baseline"] is None


def test_a_site_without_any_access_log_is_not_shown_as_a_plain_zero(site):
    assert "state" not in _apply(site)["logs"]["access_log"]
    shutil.rmtree(site / "data" / access_log.DIR_NAME)
    gone = _apply(site)["logs"]["access_log"]
    assert (gone["ok"], gone["problem"]) == (False, "records_missing")
    entry = _apply(site, restart=["access_log"])["logs"]["access_log"]
    assert (entry["ok"], entry["records"], entry["state"]) == (True, 0, "no_access_log")
    again = _apply(site)["logs"]["access_log"]
    assert again["ok"] and again["compared"] and again["state"] == "no_access_log"


def test_the_named_ledger_is_the_one_checked(site):
    named = site / "other" / "homecare.db"
    named.parent.mkdir()
    _outputs(site, 3, path=named)
    assert _apply(site, homecare_db=str(named))["logs"]["output_log"]["records"] == 3
    assert _apply(site, homecare_db=str(named))["ok"]
    forgotten = _apply(site)["logs"]["output_log"]
    assert (forgotten["ok"], forgotten["problem"]) == (False, "ledger_changed")
    assert forgotten["baseline"]["ledger"] == str(named)
    missing = _apply(site, homecare_db=str(site / "absent.db"))["logs"]["output_log"]
    assert missing["problem"] == "ledger_not_found"


def test_a_copy_of_the_ledger_does_not_pass_for_the_one_reviewed_before(site):
    _outputs(site, 2)
    _apply(site)
    copy = site / "copy.db"
    shutil.copy(homecare_store.default_path(site), copy)
    entry = _apply(site, homecare_db=str(copy))["logs"]["output_log"]
    assert (entry["ok"], entry["problem"], entry["ledger"]) == (False, "ledger_changed", str(copy))
    moved = _apply(site, homecare_db=str(copy), restart=["output_log"])["logs"]["output_log"]
    assert moved["ok"] and moved["restarted"]["problem"] == "ledger_changed"
    assert "content_problem" not in entry and "content_problem" not in moved["restarted"]


@pytest.mark.parametrize("damage, problem", [("newest", "records_missing"), ("edited", "record_changed")])
def test_moving_the_ledger_does_not_hide_what_changed_in_it(site, damage, problem):
    _outputs(site, 3)
    good = _apply(site)["logs"]["output_log"]["baseline"]
    moved = site / "moved.db"
    os.rename(homecare_store.default_path(site), moved)
    with closing(sqlite3.connect(moved)) as db:
        for trigger in ("output_event_chain_append_only_delete", "output_events_append_only_delete",
                        "output_events_append_only_update"):
            db.execute(f"DROP TRIGGER {trigger}")
        if damage == "newest":
            db.execute("DELETE FROM output_event_chain WHERE output_id=3")
            db.execute("DELETE FROM output_events WHERE output_id=3")
        else:
            db.execute("UPDATE output_events SET row_count=99 WHERE output_id=2")
        db.commit()
    entry = _apply(site, homecare_db=str(moved))["logs"]["output_log"]
    assert (entry["problem"], entry["content_problem"], entry["baseline"]) == ("ledger_changed", problem, good)
    again = _apply(site, homecare_db=str(moved), restart=["output_log"])["logs"]["output_log"]
    if damage == "newest":
        assert again["ok"] and again["restarted"]["content_problem"] == problem
    else:
        assert (again["ok"], again["problem"], again["baseline"]) == (False, problem, good)
        assert again["restart_failed"]["problem"] == "ledger_changed"


def test_another_ledger_that_cannot_be_read_is_still_reported_as_another_ledger(site):
    _outputs(site, 1)
    good = _apply(site)["logs"]["output_log"]["baseline"]
    broken = site / "broken.db"
    broken.write_bytes(b"not a database" * 100)
    other = _apply(site, homecare_db=str(broken))["logs"]["output_log"]
    assert (other["ok"], other["problem"], other["baseline"]) == (False, "ledger_changed", good)
    shutil.copy(broken, homecare_store.default_path(site))
    same = _apply(site)["logs"]["output_log"]
    assert (same["ok"], same["problem"]) == (False, other["content_problem"])
    assert "content_problem" not in same


def test_a_linked_data_directory_still_finds_the_ledger(site):
    _outputs(site, 2)
    os.rename(site / "data", site / "volume")
    os.symlink(site / "volume", site / "data")
    assert _apply(site)["logs"]["output_log"]["records"] == 2


def test_the_same_command_id_returns_the_stored_review(site):
    command_id = str(uuid.uuid4())
    first = _apply(site, command_id=command_id)
    _views(site, 3)
    assert _apply(site, command_id=command_id) == first
    assert _apply(site, command_id=command_id, reason="別の結果")["error"] == "command_id_conflict"


@pytest.mark.parametrize("changes, error", [
    ({"human_confirmed": False}, "human_confirmation_required"),
    ({"reason": " "}, "bad_reason"), ({"reason": "確" * 501}, "bad_reason"),
    ({"days": 0}, "bad_days"), ({"days": True}, "bad_days"),
    ({"restart": ["other"]}, "bad_restart"), ({"restart": ["output_log", "access_log"]}, "bad_restart"),
    ({"homecare_db": "data/homecare.db"}, "bad_homecare_db"),
    ({"project_id": 1}, "bad_project_id"), ({"head": "a" * 64}, "unknown_field"),
])
def test_a_malformed_review_is_refused(site, changes, error):
    receipt = _apply(site, **changes)
    assert (receipt["outcome"], receipt["error"]) == ("rejected", error) and "logs" not in receipt


def _cli(capsys, *argv):
    code = mcs_compliance.main(["log-review", *argv])
    return code, [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]


def test_the_command_records_shows_and_fails_on_a_mismatch(site, capsys):
    who = ("record", "--by", "管理薬剤師 合成", "--confirm-human", "--reason")
    code, (recorded,) = _cli(capsys, *who, "印のある利用者を確認")
    assert code == 0 and recorded["ok"] and recorded["days"] == 31
    _cut_newest(site)
    code, (failed,) = _cli(capsys, *who, "一致しない")
    assert code == 1 and failed["logs"]["access_log"]["problem"] == "records_missing"
    code, (restarted,) = _cli(capsys, *who, "復元したため", "--restart", "access_log")
    assert code == 0 and restarted["logs"]["access_log"]["restarted"]
    assert _cli(capsys, "show") == (0, [restarted, failed, recorded])
    assert _cli(capsys, "show", "--limit", "1") == (0, [restarted])


def test_nothing_is_recorded_without_the_ledger_or_the_confirmation(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(mcs_util, "HOME", str(tmp_path))
    (tmp_path / "data").mkdir()
    assert mcs_compliance.main(["log-review", "record", "--by", "合成", "--reason", "点検", "--confirm-human"]) == 1
    out = capsys.readouterr().out
    assert "保存記録" in out and "外部AI" not in out
    with pytest.raises(SystemExit):
        mcs_compliance.main(["log-review", "record", "--by", "合成", "--reason", "点検"])


def test_chat_operations_cannot_record_a_review():
    from adapters.common import human_commands
    assert log_review.CMD not in human_commands._PROJECTLESS_OPS
    assert log_review.CMD.removeprefix("ops.") not in human_commands.CONTROL_FIELDS
