"""Room-scoped closing revisions and legacy carryover on a synthetic ledger."""

import closing_view
import mcs_operations
from notify_testkit import _msg, _patient, led

__all__ = ["led"]


def test_closing_replaces_only_covered_rooms(led):
    db = led.db
    day = "2026-01-01"
    start, end = closing_view._day_bounds(day)
    for pid in (1, 2):
        _patient(led, pid)
        _msg(led, 100 + pid, pid=pid, ts=start + 1)
    db.execute("UPDATE messages SET first_seen=?", (start + 1,))

    def close(scope, command):
        preview = closing_view.closing_input(db, day, scope, now=start + 10)
        req = dict(close_date=day, project_ids=scope, input_hash=preview["input_hash"],
                   actor="homecare:1", command_id=command)
        assert mcs_operations._apply_daily_close_tx(db, req, start + 10)[0] is None

    close(None, "all")
    close([1], "one")
    assert closing_view.closing_input(db, "2026-01-02", now=end)["message_ids"] == [101, 102]
    assert closing_view.closing_input(db, "2026-01-02", [2], now=end)["message_ids"] == [102]
    db.execute("INSERT INTO round_confirmations(message_id,project_id,actor,state,command_id,at) "
               "VALUES(101,1,'homecare:1','confirmed','confirmed',?)", (start + 5,))
    close([1], "empty")
    ids = closing_view.carryover_ids(db, day)
    assert ids == [102]
    assert closing_view.carryover_rows(db, ids, {1}) == []
    assert closing_view.latest(db, day)[-1]["unconfirmed"] == [101, 102]


def test_closing_unknown_scope_does_not_resurrect_older_rows(led):
    db = led.db
    for pid in (1, 2):
        _patient(led, pid)
        _msg(led, 100 + pid, pid=pid)
        db.execute("INSERT INTO daily_closings(close_date,version,actor,command_id,input_hash,counts_json,"
                   "unconfirmed_json,uncounted_json,at) VALUES('2026-01-01',?,'a',?,'h','{}',?,'[]',1)",
                   (pid, str(pid), str([100 + pid])))
    assert closing_view.carryover_ids(db, "2026-01-01") == [102]
    db.execute("DROP TABLE daily_closing_scopes")
    assert closing_view.carryover_ids(db, "2026-01-01") == [102]
