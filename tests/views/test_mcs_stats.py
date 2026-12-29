"""Synthetic-DB tests for the stats layer (MCS-STAT-PROSPECTIVE App. C
subset): period semantics, denominator honesty, read-only boundary,
capability-gated statuses. No live DB, network, or real patient data."""
import json
import sqlite3
from datetime import datetime, timezone

import pytest

import mcs_stats
import stats_medications
from semantic_projection import PROJECTION_VERSION
from views_testkit import SCHEMA, SNAP_TS, _msg
from views_testkit import _extract as _shared_extract
import ledger
from mcs_stats import run_stats
from inference_version import CURRENT_VERSION, VERSION_KEY


def _extract(db, mid, chash, meds, events=None):
    """Seed a current extraction without changing the shared view fixture."""
    _shared_extract(db, mid, chash, meds, events=events)
    db.execute("UPDATE artifacts SET meta=json_set(meta, ?, ?) WHERE artifact_id=last_insert_rowid()",
               (f"$.{VERSION_KEY}", CURRENT_VERSION))


@pytest.fixture
def db():
    conn = sqlite3.connect(":memory:")
    conn.executescript(SCHEMA)
    conn.execute("INSERT INTO snapshot_meta VALUES (1,'g',?)", (SNAP_TS,))
    yield conn
    conn.close()


def run(db, **args):
    args.setdefault("limit", 20)
    return mcs_stats.run_stats(db, SNAP_TS, args)["stats"]


# --- period semantics (AT-019 class) ---

def test_until_must_exceed_since(db):
    with pytest.raises(ValueError, match="bad_period"):
        run(db, stat="overview", since="2026-09-01", until="2026-09-01")


def test_bare_dates_are_jst_and_until_exclusive(db):
    _msg(db, 1, ts=1756652400)   # 2025-09-01 00:00 JST
    _msg(db, 2, ts=1756652399)   # 2025-08-31 23:59:59 JST
    _msg(db, 3, ts=1756738800)   # 2025-09-02 00:00 JST
    st = run(db, stat="overview", since="2025-09-01",
             until="2025-09-02")["overview"]
    assert st["posts_in_scope"] == 1  # half-open [since, until)


def test_as_of_after_snapshot_rejected(db):
    with pytest.raises(ValueError, match="as_of_after_snapshot"):
        run(db, stat="overview", as_of="2027-01-01T00:00:00+09:00")


def test_naive_datetime_rejected(db):
    with pytest.raises(ValueError, match="bad_time_arg"):
        run(db, stat="overview", since="2026-09-01T10:00:00")


# --- denominator honesty (AT-026 class) ---

def test_zero_denominator_is_null_not_zero_percent(db):
    st = run(db, stat="data_quality")["data_quality"]
    r = st["stages"]["fetched"]
    assert r["denominator"] == 0 and r["value"] is None
    assert r["reason"] == "denominator_zero"


def test_doc_burden_empty_is_null(db):
    st = run(db, stat="doc_burden")["doc_burden"]
    assert st["hhi"] is None and st["top1_share"]["value"] is None


def test_doc_burden_separates_missing_identity_and_missing_name(db):
    _msg(db, 1, sender=1, name="known")
    _msg(db, 2, sender=1, name=None)
    _msg(db, 3, sender=None, name="display name without identity")
    _msg(db, 4, sender=None, name=None)
    st = run(db, stat="doc_burden")["doc_burden"]
    assert st["unknown_sender_posts"] == 2
    assert st["nameless_sender_posts"] == 2
    assert st["sender_count"] == 2


# --- registry / capability gating ---

def test_unknown_stat_rejected(db):
    with pytest.raises(ValueError, match="unknown_stat"):
        run(db, stat="bogus")


def test_canonical_facts_stat(db):
    """T5: canonical_projection canonical_facts stay enumerable —
    total / by_kind / evidenced counts over current artifacts only."""
    _msg(db, 1)
    _msg(db, 2)
    facts = [
        {"fact_id": "f1", "kind": "medication_event",
         "evidence_quote": "アムロジピン"},
        {"fact_id": "f2", "kind": "allergy_intolerance",
         "evidence_quote": "ペニシリン"},
        {"fact_id": "f3", "kind": "vital_lab", "evidence_quote": None}]
    # stale projection (hash mismatch) must not be counted
    db.execute(
        "INSERT INTO artifacts(kind,project_id,message_id,content,meta) "
        "VALUES ('canonical_projection',1,?,?,?)",
        (1, json.dumps({"canonical_facts": facts}),
         json.dumps({VERSION_KEY: CURRENT_VERSION, "hash": "different-hash", "projection_version": PROJECTION_VERSION})))
    db.execute(
        "INSERT INTO artifacts(kind,project_id,message_id,content,meta) "
        "VALUES ('canonical_projection',1,?,?,?)",
        (2, json.dumps({"canonical_facts": facts}),
         json.dumps({VERSION_KEY: CURRENT_VERSION, "hash": "h1", "projection_version": PROJECTION_VERSION})))
    st = run(db, stat="canonical_facts")["canonical_facts"]
    assert st["status"] == "ok"
    assert st["total"] == 3                       # msg1 stale -> excluded
    assert st["by_kind"] == {"medication_event": 1,
                            "allergy_intolerance": 1, "vital_lab": 1}
    assert st["evidenced"] == 2


def test_med_change_followup_stat(db):
    """Change mention >=7d before as_of with no later post and no
    registered request -> counted in no_followup_record."""
    _msg(db, 1, chash="h1", ts=SNAP_TS - 30 * 86400)   # pid 1, no follow-up
    _extract(db, 1, "h1", [{"name": "薬A", "action": "stop"}])
    _msg(db, 2, pid=2, chash="h2", ts=SNAP_TS - 30 * 86400)
    _extract(db, 2, "h2", [{"name": "薬B", "action": "start"}])
    _msg(db, 3, pid=2, ts=SNAP_TS - 29 * 86400)  # same-room follow-up
    st = run(db, stat="med_change_followup")["med_change_followup"]
    assert st["status"] == "ok"
    assert st["window_days"] == 7
    assert "approved follow-up window: 7 days" in st["notes"][0]
    assert st["change_mentions_7d_plus"]["numerator"] == 2
    nf = st["no_followup_record"]
    assert nf["total"] == 1 and nf["items"][0]["message_id"] == 1


def test_med_change_followup_suppressed_by_request(db):
    _msg(db, 1, chash="h1", ts=SNAP_TS - 30 * 86400)
    _extract(db, 1, "h1", [{"name": "薬A", "action": "stop"}])
    db.execute("INSERT INTO requests(request_id,project_id,status,"
               "due_date,updated_at,source_message_id,created_at) "
               "VALUES (1,1,'open',NULL,0,1,0)")
    st = run(db, stat="med_change_followup")["med_change_followup"]
    assert st["no_followup_record"]["total"] == 0


def test_med_change_followup_deleted_post_is_not_a_followup(db):
    _msg(db, 1, chash="h1", ts=SNAP_TS - 30 * 86400)
    _extract(db, 1, "h1", [{"name": "薬A", "action": "stop"}])
    _msg(db, 2, ts=SNAP_TS - 29 * 86400, state="deleted")
    assert run(db, stat="med_change_followup")["med_change_followup"]["no_followup_record"]["total"] == 1


def test_med_change_followup_uses_signal_patient_scope(db):
    """Same scoping as the signal: family-scoped items, archived rooms and corrupt rows are not counted."""
    _msg(db, 1, chash="h1", ts=SNAP_TS - 30 * 86400)
    db.execute("UPDATE messages SET body_text=? WHERE message_id=1", ("母の状態：\n合成薬Aを開始。",))
    db.execute("INSERT INTO artifacts(kind,message_id,content,meta) VALUES ('extract_llm',1,?,?)", (json.dumps(
        {"meds": [{"name": "合成薬A", "action": "start", "evidence": "合成薬Aを開始"}]}), json.dumps({VERSION_KEY: CURRENT_VERSION, "hash": "h1"})))
    _msg(db, 2, pid=2, chash="h2", ts=SNAP_TS - 30 * 86400)
    _extract(db, 2, "h2", [{"name": "薬B", "action": "stop"}])
    db.execute("INSERT INTO patients(project_id,is_archived) VALUES (2,1)")
    _msg(db, 3, pid=3, chash="h3", ts=SNAP_TS - 30 * 86400)
    db.execute("INSERT INTO artifacts(kind,message_id,content,meta) VALUES ('extract_llm',3,'{broken',?)",
               (json.dumps({VERSION_KEY: CURRENT_VERSION, "hash": "h3"}),))
    _msg(db, 4, pid=4, chash="h4", ts=SNAP_TS - 30 * 86400)
    _extract(db, 4, "h4", [{"name": "薬D", "action": "stop"}])
    st = run(db, stat="med_change_followup")["med_change_followup"]
    assert st["status"] == "ok"
    assert [r["message_id"] for r in st["no_followup_record"]["items"]] == [4]
    assert "合成薬A" not in json.dumps(run(db, stat="meds")["meds"], ensure_ascii=False)


def test_med_change_followup_uses_approved_followup_days(db):
    db.row_factory = sqlite3.Row   # as on the ledger snapshot connection the stats read in production
    db.execute("INSERT INTO artifacts(kind,message_id,content,meta) VALUES ('signal_policy_v1',NULL,?,NULL)",
               (json.dumps({"command_id": "c", "actor": "t", "policy": {"followup_days": 3}}),))
    _msg(db, 1, chash="h1", ts=SNAP_TS - 5 * 86400)
    _extract(db, 1, "h1", [{"name": "薬A", "action": "stop"}])
    _msg(db, 2, ts=SNAP_TS - 1 * 86400)   # 4 days later: outside the approved 3-day window
    st = run(db, stat="med_change_followup")["med_change_followup"]
    assert st["window_days"] == 3
    assert "approved follow-up window: 3 days" in st["notes"][0]
    assert "legacy key" in st["notes"][0]
    assert st["change_mentions_7d_plus"]["numerator"] == 1
    assert st["no_followup_record"]["total"] == 1


def test_transition_reconciliation_stat(db):
    _msg(db, 1, chash="h1", ts=SNAP_TS - 5 * 86400)
    _extract(db, 1, "h1", [], events=["discharge"])
    _msg(db, 2, chash="h2", ts=SNAP_TS - 3 * 86400)
    _extract(db, 2, "h2", [{"name": "薬A", "action": "change"}])
    st = run(db, stat="transition_reconciliation")[
        "transition_reconciliation"]
    assert st["status"] == "ok"
    assert st["cooccurrences"]["total"] == 1
    assert st["cooccurrences"]["items"][0]["discharge_message_id"] == 1


def test_transition_reconciliation_ignores_surface_text(db):
    """A 退院 body substring without a typed discharge event does NOT
    count — coverage is extract_llm events, not raw text."""
    _msg(db, 1, ts=SNAP_TS - 5 * 86400)
    db.execute("UPDATE messages SET body_text='退院となりました' "
               "WHERE message_id=1")
    _msg(db, 2, chash="h2", ts=SNAP_TS - 3 * 86400)
    _extract(db, 2, "h2", [{"name": "薬A", "action": "change"}])
    st = run(db, stat="transition_reconciliation")[
        "transition_reconciliation"]
    assert st["status"] == "ok"
    assert st["cooccurrences"]["total"] == 0


def test_rx_expiry_window(db):
    """extract_v1 med_periods ending within 14d of as_of are counted;
    past/far-future periods are not."""
    _msg(db, 1, chash="h1")
    db.execute(
        "INSERT INTO artifacts(kind,message_id,content,meta) "
        "VALUES ('extract_v1',?,?,?)",
        (1, json.dumps({"med_periods": [
            {"start": "2026-09-01", "end": "2026-09-30", "raw": "9/1-30"},
            {"start": "2020-01-01", "end": "2020-02-01", "raw": "old"},
            {"start": "2026-09-01", "end": "2027-01-01", "raw": "far"}]}),
         json.dumps({VERSION_KEY: CURRENT_VERSION, "hash": "h1"})))
    st = run(db, stat="rx_expiry")["rx_expiry"]
    assert st["status"] == "ok"
    assert st["expiring_periods"]["total"] == 1
    assert st["expiring_periods"]["items"][0]["days_left"] == 9


def test_open_loop_partial_honesty(db):
    st = run(db, stat="open_loop_aging")["open_loop_aging"]
    assert st["status"] == "partial"
    assert st["text_candidates"]["status"] == "unavailable"


# --- correctness on synthetic data ---

def test_overview_counts(db):
    _msg(db, 1, pid=1)
    _msg(db, 2, pid=2, sender=2, prof="薬剤師")
    db.execute("INSERT INTO patients VALUES (1,0,'ok',0,NULL),(2,1,'done',0,NULL)")
    st = run(db, stat="overview")["overview"]
    assert st["rooms_total"] == 2 and st["posts_in_scope"] == 2
    assert st["rooms_by_state"]["archived"] == 1


def test_overview_project_scope_hides_other_rooms(db):
    _msg(db, 1, pid=1, ts=1789900000)
    _msg(db, 2, pid=2, sender=2, prof="薬剤師", ts=1789800000)
    db.execute("INSERT INTO patients VALUES (1,0,'ok',0,NULL),(2,1,'done',0,NULL)")
    st = run(db, stat="overview", project=1)["overview"]
    assert st["rooms_total"] == 1 and st["posts_in_scope"] == 1
    assert st["rooms_by_state"] == {"ok": 1}
    assert st["stored_range"] == {"first_posted_ts": 1789900000,
                                  "last_posted_ts": 1789900000}


def test_parsed_requires_current_revision(db):
    _msg(db, 1, chash="new")
    _extract(db, 1, "old", [])          # stale parse -> not counted
    _msg(db, 2, chash="h2")
    _extract(db, 2, "h2", [])          # current -> counted
    st = run(db, stat="data_quality")["data_quality"]
    assert st["stages"]["parsed_current_revision"]["numerator"] == 1
    assert st["stale_parsed"] == 1


def test_meds_counts_actions(db):
    _msg(db, 1, chash="h1")
    _extract(db, 1, "h1", [{"name": "マグミット", "action": "start"},
                           {"name": "ツロブテロールテープ", "action": "none"}])
    st = run(db, stat="meds")["meds"]
    assert st["action_totals"]["start"] == 1
    assert st["action_totals"]["none"] == 1
    assert st["distinct_names"] == 2


def test_meds_scans_med_messages_once(db, monkeypatch):
    """ST-007's name table and candidate block share one read."""
    _msg(db, 1, chash="h1")
    _extract(db, 1, "h1", [{"name": "マグミット", "action": "start"}])
    calls = []
    real = stats_medications._med_messages
    monkeypatch.setattr(stats_medications, "_med_messages",
                        lambda *a, **k: calls.append(1) or real(*a, **k))
    st = run(db, stat="meds")["meds"]
    assert len(calls) == 1
    assert st["by_ingredient_candidate"]["mentions"] == \
        sum(st["action_totals"].values()) == 1


def test_med_change_burden_excludes_unknown_day(db):
    """posted_at_ts NULL -> day 'unknown' must not leak into dated
    windows (string compare 'unknown' >= cutoff is always true)."""
    _msg(db, 1, chash="h1", ts=None)
    _extract(db, 1, "h1", [{"name": "薬A", "action": "start"}])
    _msg(db, 2, chash="h2", ts=1789900000)  # 2026-09-20, inside 7d
    _extract(db, 2, "h2", [{"name": "薬B", "action": "stop"}])
    st = run(db, stat="med_change_burden")["med_change_burden"]
    w7 = st["windows"]["last_7d"]
    assert w7["total"] == 1 and w7["items"][0]["change_mentions"] == 1


def test_open_loop_aging_buckets(db):
    for rid, due, status in [
            (1, "2026-09-18", "open"),      # ~3d overdue -> 0-7d
            (2, "2026-08-25", "open"),      # ~27d -> 8-30d
            (3, "2026-07-01", "open"),      # ~82d -> 31-90d
            (4, "2026-01-01", "open"),      # >90d -> over_90d
            (5, None, "open"),              # no_due
            (6, "2026-09-18", "done"),      # closed -> excluded
            (7, "2026-09-18", "cancelled"), # closed -> excluded
            (8, "2027-01-01", "in_progress")]:  # future -> not_yet_due
        db.execute("INSERT INTO requests(request_id,project_id,status,"
                   "due_date,updated_at) VALUES (?,?,?,?,?)",
                   (rid, 1, status, due, 0))
    st = run(db, stat="open_loop_aging")["open_loop_aging"]
    b = st["age_buckets"]
    assert b["0-7d"] == 1 and b["8-30d"] == 1 and b["31-90d"] == 1
    assert b["over_90d"] == 1 and b["no_due"] == 1
    assert b["not_yet_due"] == 1
    assert st["formal_open_requests"]["total"] == 6


def test_non_dict_med_element_skipped(db):
    _msg(db, 1, chash="h1")
    _extract(db, 1, "h1", [{"name": "薬A", "action": "start"},
                           None, "garbage"])
    st = run(db, stat="meds")["meds"]
    assert st["status"] == "ok"
    assert st["action_totals"]["start"] == 1


def test_until_clamped_below_since_is_bad_period(db):
    # since is after the snapshot's as_of: until clamps to as_of and
    # inverts the range — must surface bad_period, not an empty ok
    with pytest.raises(ValueError, match="bad_period"):
        run(db, stat="overview", since="2026-10-01", until="2026-11-01")


def test_until_clamped_to_as_of_keeps_freeze_point(db):
    # until > as_of clamps to as_of: the clamped bound is the freeze point
    # itself and must stay inclusive like the no-until path — a post in the
    # exact as_of second belongs to the frozen stats.
    _msg(db, 1, ts=SNAP_TS)
    _msg(db, 2, ts=SNAP_TS + 1)  # after the freeze — never in scope
    st = run(db, stat="overview", until="2999-01-01")["overview"]
    assert st["posts_in_scope"] == 1


def test_duplicate_current_artifacts_not_double_counted(db):
    _msg(db, 1, chash="h1")
    _extract(db, 1, "h1", [{"name": "薬A", "action": "start"}])
    _extract(db, 1, "h1", [{"name": "薬A", "action": "start"}])  # dup
    st = run(db, stat="meds")["meds"]
    assert st["action_totals"]["start"] == 1


def test_stats_never_touch_write_path(db, tmp_path):
    """AT-001 class: stats hold no connection of their own — they only
    receive the caller's read connection. Prove a write inside a stat
    cannot happen by handing a strictly read-only connection."""
    live = tmp_path / "live.db"
    conn = sqlite3.connect(str(live))
    conn.executescript(SCHEMA)
    conn.execute("INSERT INTO snapshot_meta VALUES (1,'g',?)", (SNAP_TS,))
    conn.commit()
    conn.close()
    ro = sqlite3.connect(f"file:{live}?mode=ro", uri=True)
    st = run(ro, stat="overview")["overview"]
    assert st["status"] == "ok"
    with pytest.raises(sqlite3.OperationalError):
        ro.execute("INSERT INTO messages(message_id,project_id) "
                   "VALUES (1,1)")
    ro.close()


def test_stats_cli_rejects_bad_limit_but_caps_silently(db):
    for i in range(3):
        _msg(db, 100 + i, pid=9)
    st = run(db, stat="patient_activity", limit=2)["patient_activity"]
    assert st["windows"]["last_7d"]["returned"] <= 2


def test_invalid_due_dates_preserve_other_request_counts(db):
    for rid, due in enumerate(("", "!synthetic-invalid-date", None, "2026-09-18"), 1):
        db.execute("INSERT INTO requests(request_id,project_id,status,due_date) "
                   "VALUES (?,1,'open',?)", (rid, due))
    st = run(db, stat="open_loop_aging")["open_loop_aging"]
    assert st["status"] == "partial"
    assert st["formal_open_requests"]["total"] == 4
    assert st["age_buckets"]["no_due"] == 3
    assert st["age_buckets"]["0-7d"] == 1
    assert st["oldest_open_due"] == "2026-09-18"
    rows = {row["request_id"]: row for row in st["formal_open_requests"]["items"]}
    assert rows[1]["due_unparseable"] and rows[2]["due_unparseable"]
    assert rows[3]["due_unparseable"] is None


def test_nonfinite_limit_is_a_validation_error(db):
    with pytest.raises(ValueError, match="bad_limit"):
        run(db, stat="patient_activity", limit=float("inf"))


def test_same_hash_reextraction_counts_the_newest_row(db):
    """Stats read the same generation every display reader shows — the
    newest current extraction, not the oldest."""
    _msg(db, 1, chash="h1")
    _extract(db, 1, "h1", [{"name": "OLD", "action": "start"}])
    _extract(db, 1, "h1", [{"name": "NEW", "action": "stop"}])
    st = run(db, stat="meds")["meds"]
    assert st["action_totals"].get("stop") == 1
    assert not st["action_totals"].get("start")


def test_as_of_freezes_the_window_without_until(db):
    """A post after as_of is not counted whether or not --until is
    given (refstats pins as_of to freeze its windows)."""
    _msg(db, 1, chash="h1", ts=int(SNAP_TS) - 100)   # 2026-09-21 JST
    _extract(db, 1, "h1", [{"name": "薬A", "action": "start"}])
    frozen = run(db, stat="meds", as_of="2026-09-20")["meds"]
    bounded = run(db, stat="meds", as_of="2026-09-20",
                  until="2026-12-01")["meds"]
    assert not frozen["action_totals"].get("start")
    assert frozen["action_totals"] == bounded["action_totals"]
    burden = run(db, stat="med_change_burden",
                 as_of="2026-09-20")["med_change_burden"]
    assert burden["busiest_days"]["total"] == 0


def test_stale_parsed_counts_only_messages_without_current_extraction(db):
    _msg(db, 1, chash="h2")
    _extract(db, 1, "h1", [{"name": "薬A", "action": "start"}])  # old rev
    _extract(db, 1, "h2", [{"name": "薬A", "action": "start"}])  # current
    st = run(db, stat="data_quality")["data_quality"]
    assert st["stale_parsed"] == 0


def test_parsed_counts_v4_current_message_without_extract_llm(db):
    """A v4-current message has no current extract_llm row by design;
    data_quality must count it parsed like the fact stats read it."""
    _msg(db, 1, chash="h2")
    _extract(db, 1, "h1", [{"name": "薬A", "action": "start"}])  # old rev
    db.execute(
        "INSERT INTO artifacts(kind,project_id,message_id,content,meta) "
        "VALUES ('semantic_facts_v4',1,1,?,?)",
        (json.dumps({"meds": []}),
         json.dumps({VERSION_KEY: CURRENT_VERSION, "hash": "h2", "engine_version": 4, "projection_version": PROJECTION_VERSION})))
    st = run(db, stat="data_quality")["data_quality"]
    assert st["stages"]["parsed_current_revision"]["numerator"] == 1
    assert st["stale_parsed"] == 0

def test_request_is_not_overdue_on_its_due_date(db):
    db.execute("INSERT INTO requests(request_id,project_id,status,"
               "due_date,updated_at) VALUES (1,1,'open','2026-09-21',0)")
    db.execute("INSERT INTO requests(request_id,project_id,status,"
               "due_date,updated_at) VALUES (2,1,'open','2026-09-20',0)")
    st = run(db, stat="open_loop_aging")["open_loop_aging"]
    assert st["age_buckets"]["not_yet_due"] == 1
    assert st["age_buckets"]["0-7d"] == 1
    days = {r["request_id"]: r["days_since_due"]
            for r in st["formal_open_requests"]["items"]}
    assert days == {1: 0, 2: 1}


def test_capability_evidence_is_not_a_med_change(db):
    """「〜は出来ない」 capability spans are excluded from change burden and
    follow-up stats (same contract as the signals); a plain stop counts."""
    old = SNAP_TS - 30 * 86400
    _msg(db, 1, chash="h1", ts=old)
    _extract(db, 1, "h1", [{"name": "インスリン", "action": "stop",
                            "evidence": "自己注射は出来ない"}])
    _msg(db, 2, pid=2, chash="h2", ts=old)
    _extract(db, 2, "h2", [{"name": "薬B", "action": "stop",
                            "evidence": "薬Bは中止"}])
    st = run(db, stat="med_change_followup")
    nf = st["med_change_followup"]["no_followup_record"]
    assert [r["message_id"] for r in nf["items"]] == [2]
    st = run(db, stat="med_change_burden")
    days = st["med_change_burden"]["busiest_days"]["items"]
    assert [r["project_id"] for r in days] == [2]


# Stats say when a scope does not apply and that a count is not a rate.
NOW = 1_800_000_000


def _stat(tmp_path, name, args=None):
    store = ledger.Ledger(str(tmp_path / "ledger.db"))
    try:
        return run_stats(store.db, NOW, {"stat": name, **(args or {})})["stats"][name]
    finally:
        store.close()


def test_card_parts_says_the_time_and_project_scope_do_not_apply(tmp_path):
    st = _stat(tmp_path, "card_parts", {"as_of": "2026-09-01"})
    assert st["status"] == "ok"
    assert any("--as-of/--since/--until/--project do not apply" in n for n in st["notes"])


def test_change_mentions_is_documented_as_a_count_not_a_rate(tmp_path):
    st = _stat(tmp_path, "med_change_followup")
    assert set(st["change_mentions_7d_plus"]) == {
        "numerator", "denominator", "unit", "value", "reason"}
    assert any("not a follow-up or missed-work rate" in n for n in st["notes"])


# --- MP-01 inflow ---

def _inflow_schema(db):
    db.execute("ALTER TABLE patients ADD COLUMN project_type TEXT")
    db.executescript("""
CREATE TABLE message_metadata(message_id INTEGER,source TEXT,content TEXT,checked_at REAL,last_error TEXT);
CREATE TABLE message_reaction_actors(message_id INTEGER,actor_id INTEGER,reaction_type TEXT,
  profession TEXT,observed_at REAL,actor_name TEXT,organization TEXT,removed_at REAL);
CREATE TABLE notification_view_manifests(manifest_id INTEGER PRIMARY KEY,card_id INTEGER,
  render_rev INTEGER,source_generation INTEGER,presentation_generation INTEGER,digest INTEGER,
  shown TEXT,invalidated INTEGER,created_at REAL);
CREATE TABLE notification_cards(card_id INTEGER PRIMARY KEY,card_key TEXT UNIQUE,kind TEXT,
  project_id INTEGER,root_message_id INTEGER,anchor_key TEXT,created_at REAL,updated_at REAL);
CREATE TABLE notification_acknowledgements(ack_id INTEGER PRIMARY KEY,card_id INTEGER,
  manifest_id INTEGER,actor TEXT,command_id TEXT,created_at REAL,withdrawn_at REAL);
CREATE TABLE notification_triage(card_id INTEGER,owner TEXT,defer_until REAL,state TEXT,
  revision INTEGER,last_actor TEXT,updated_at REAL);
CREATE TABLE notification_renders(delivery_id TEXT PRIMARY KEY,card_id INTEGER,op TEXT,
  render_rev INTEGER,manifest_id INTEGER,route_epoch INTEGER,transport TEXT,team_id TEXT,
  channel_id TEXT,state TEXT,created_at REAL,updated_at REAL);
CREATE TABLE notification_delivery_attempts(attempt_id TEXT PRIMARY KEY,delivery_id TEXT,
  begin_command_id TEXT,state TEXT,created_at REAL,finished_at REAL);
""")
    for pid in range(1, 11):
        state = "pending" if pid == 4 else "complete"
        db.execute("INSERT INTO patients(project_id,is_archived,fetch_state,created_at,patient_name,project_type) "
                   "VALUES (?,0,?,0,?, 'patient')", (pid, state, f"合成{pid}"))
    db.execute("INSERT INTO artifacts(kind,project_id,content,meta) VALUES ('station_staff_v1',NULL,?,?)",
               (json.dumps({"staff": [{"staff_id": 7, "is_self": True}, {"staff_id": 8}]}), "{}"))


def test_inflow_stat_counts_volume_confirmation_and_delivery_without_names(db):
    _inflow_schema(db)
    base = int(SNAP_TS) - 2 * 86400
    _msg(db, 1, pid=1, sender=7, prof="看護師", org="自ステーション", ts=base)
    _msg(db, 2, pid=1, sender=9, prof="医師", org="連携医療機関", ts=base + 3600)
    _msg(db, 3, pid=2, sender=7, prof="看護師", org="自ステーション", ts=base + 86400)
    _msg(db, 4, pid=3, sender=10, prof="薬剤師", org="薬局", ts=base + 90000, state="partial")
    _msg(db, 5, pid=4, sender=7, prof="看護師", org="自ステーション", ts=base + 100000)
    for mid, ts in ((1, base + 100), (3, base + 86500), (5, base + 100100)):
        db.execute("INSERT INTO message_metadata(message_id,source,content,checked_at) VALUES (?,?,?,?)",
                   (mid, 'capture', json.dumps({"reactions": {"value": [], "observed_at": ts}}), ts))
    db.execute("INSERT INTO artifacts(kind,message_id,content,meta) VALUES ('extract_llm',1,?,?)",
               (json.dumps({"urgency": "routine", "requests": [{"action": "合成確認"}]}), json.dumps({"hash": "h1", VERSION_KEY: CURRENT_VERSION})))
    db.execute("INSERT INTO artifacts(kind,message_id,content,meta) VALUES ('loop_candidate',1,?,?)",
               (json.dumps({"loop_id": "loop_syn", "description": "合成", "assignee_text": "看護師",
                            "origin": {"message_id": 1}}), "{}"))
    db.execute("INSERT INTO message_reaction_actors(message_id,actor_id,reaction_type,observed_at) "
               "VALUES (1,7,'accepted',?)", (base + 7200,))
    db.execute("INSERT INTO notification_cards(card_id,card_key,kind,project_id,root_message_id,anchor_key,created_at,updated_at) "
               "VALUES (1,'card-syn','thread',1,2,'anchor',?,?)", (base + 4000, base + 4000))
    db.execute("INSERT INTO notification_view_manifests(manifest_id,card_id,render_rev,source_generation,presentation_generation,shown,created_at) "
               "VALUES (1,1,1,1,1,'shown',?)", (base + 4000,))
    db.execute("INSERT INTO notification_acknowledgements(card_id,manifest_id,actor,command_id,created_at) "
               "VALUES (1,1,'actor','cmd-syn',?)", (base + 10000,))
    db.execute("INSERT INTO notification_renders(delivery_id,card_id,op,render_rev,route_epoch,transport,team_id,channel_id,state,created_at,updated_at) "
               "VALUES ('d1',1,'create',1,1,'slack','T1','C1','delivered',?,?)", (base + 4000, base + 10000))
    db.execute("INSERT INTO notification_delivery_attempts(attempt_id,delivery_id,begin_command_id,state,created_at,finished_at) "
               "VALUES ('a1','d1','b1','delivered',?,?)", (base + 9000, base + 10000))
    db.execute("INSERT INTO notification_renders(delivery_id,card_id,op,render_rev,route_epoch,transport,team_id,channel_id,state,created_at,updated_at) "
               "VALUES ('d2',1,'update',2,1,'slack','T1','C2','unknown',?,?)", (base + 10000, base + 11000))
    db.execute("INSERT INTO notification_delivery_attempts(attempt_id,delivery_id,begin_command_id,state,created_at,finished_at) "
               "VALUES ('a2','d2','b2','unknown',?,?)", (base + 10000, base + 11000))

    st = run(db, stat="inflow")["inflow"]
    assert st["status"] == "ok", st
    assert st["posts"]["total"] == 4
    assert st["posts"]["uncountable_posts"] == 1
    assert st["posts"]["per_day"]["max"] == 2
    assert st["patients"]["rooms_with_posts"] == 3
    # room 3 has only a partial post: unavailable, not a room with zero posts
    assert st["patients"]["zero_post_rooms"] == 6
    assert st["patients"]["uncountable_only_rooms"] == 1
    assert st["senders"]["by_profession"] == {"看護師": 3, "医師": 1}
    assert st["senders"]["own_station_posts"]["numerator"] == 3
    assert st["urgency"]["normal"] == 1 and st["urgency"]["unextracted"] == 3, st["urgency"]
    assert st["requests"]["extracted_posts"] == 1
    assert st["requests"]["loop_candidates"] == 1
    assert st["requests"]["assignee_recorded"]["value"] == 1
    assert st["confirmation"]["card_by_kind"] == {"thread": 1}
    assert st["confirmation"]["posts_with_any_confirmation"] == 2
    assert st["confirmation"]["posts_without_confirmation"] == 1
    assert st["confirmation"]["uncountable_confirmation_posts"] == 1
    assert st["confirmation"]["unconfirmed_over_24h"] == 1
    assert st["confirmation"]["first_confirmation_seconds"]["observed"] == 2
    dests = st["deliveries_by_destination"]["destinations"]
    assert len(dests) == 2
    assert sum(d["create"] for d in dests) == 1
    assert sum(d["unknown"] for d in dests) == 1
    rendered = json.dumps(st, ensure_ascii=False)
    assert "合成1" not in rendered and "channel_id" not in rendered and "sender_id" not in rendered and "sender_name" not in rendered


def test_inflow_delivery_respects_project_scope_and_period(db):
    _inflow_schema(db)
    base = int(SNAP_TS) - 2 * 86400
    old = int(SNAP_TS) - 40 * 86400
    for card_id, project in ((1, 1), (2, 2), (3, 1), (4, 1)):
        db.execute("INSERT INTO notification_cards(card_id,card_key,kind,project_id,root_message_id,created_at,updated_at) "
                   "VALUES (?,?,?,?,1,?,?)", (card_id, f"card-{card_id}", "thread", project, base, base))
    rows = [
        ("d1", 1, "delivered", "delivered", base, base + 100),
        ("d2", 2, "delivered", "delivered", base, base + 100),
        ("d3", 3, "unknown", "unknown", old, base + 100),
        ("d4", 4, "unknown", "unknown", base, old)]
    for delivery, card, state, attempt_state, created, finished in rows:
        db.execute("INSERT INTO notification_renders(delivery_id,card_id,op,render_rev,route_epoch,transport,team_id,channel_id,state,created_at,updated_at) "
                   "VALUES (?,?,'create',1,1,'slack','T1',?,?,?,?)", (delivery, card, "C" + str(card), state, created, created))
        db.execute("INSERT INTO notification_delivery_attempts(attempt_id,delivery_id,begin_command_id,state,created_at,finished_at) "
                   "VALUES (?,?,?,?,?,?)", ("a-" + delivery, delivery, "b-" + delivery, attempt_state, created, finished))
    st = run(db, stat="inflow", project=1)["inflow"]
    dests = st["deliveries_by_destination"]["destinations"]
    assert sum(row["create"] for row in dests) == 1
    assert sum(row["unknown"] for row in dests) == 1


def test_inflow_self_reaction_aggregate_counts_confirmation_without_actor_walk(db):
    _inflow_schema(db)
    base = int(SNAP_TS) - 2 * 86400
    _msg(db, 1, pid=1, sender=7, ts=base)
    db.execute("INSERT INTO message_metadata(message_id,source,content,checked_at) VALUES (1,'capture',?,?)",
               (json.dumps({"reactions": {"observed_at": base + 100, "value": [
                   {"type": "accepted", "count": 1, "self_reacted": True}]}}), base + 100))
    st = run(db, stat="inflow")["inflow"]
    assert st["confirmation"]["posts_with_any_confirmation"] == 1
    assert st["confirmation"]["posts_without_confirmation"] == 0
    assert st["confirmation"]["first_confirmation_seconds"]["observed"] == 0


def test_inflow_reads_capture_metadata_for_all_posts_in_one_query(db):
    _inflow_schema(db)
    base = int(SNAP_TS) - 2 * 86400
    for mid in (1, 2, 3):
        _msg(db, mid, pid=1, sender=9, ts=base + mid)
    db.execute("INSERT INTO message_metadata(message_id,source,content,checked_at) VALUES (2,'capture',?,?)",
               (json.dumps({"reactions": {"observed_at": base + 100, "value": [
                   {"type": "accepted", "count": 1, "self_reacted": True}]}}), base + 100))
    statements = []
    db.set_trace_callback(statements.append)
    try:
        st = run(db, stat="inflow")["inflow"]
    finally:
        db.set_trace_callback(None)
    assert st["confirmation"]["posts_with_any_confirmation"] == 1
    assert sum("FROM message_metadata WHERE message_id" in sql for sql in statements) == 1


def test_inflow_empty_denominators_are_null_and_unknown_is_not_zero(db):
    _inflow_schema(db)
    st = run(db, stat="inflow")["inflow"]
    assert st["posts"]["total"] == 0
    assert st["posts"]["outside_weekday_8_20"]["value"] is None
    assert st["patients"]["top10_share"]["value"] is None
    assert st["requests"]["assignee_recorded"]["value"] is None
    assert st["confirmation"]["card_confirmed"]["value"] is None
    assert st["confirmation"]["posts_without_confirmation"] == 0


def test_inflow_zero_post_rooms_exclude_unavailable_and_incompletely_fetched_rooms(db):
    _inflow_schema(db)
    base = int(SNAP_TS) - 2 * 86400
    _msg(db, 1, pid=1, ts=base)
    _msg(db, 2, pid=2, ts=base, state="partial")
    patients = run(db, stat="inflow")["inflow"]["patients"]
    # rooms 1 (posts), 2 (partial only) and 4 (fetch pending) are not verified zero
    assert patients["zero_post_rooms"] == 7
    assert patients["uncountable_only_rooms"] == 1
    assert patients["incomplete_fetch_rooms_excluded_from_confirmation"] == 1


def test_inflow_unknown_own_station_leaves_unanswered_posts_uncounted(db):
    _inflow_schema(db)
    db.execute("DELETE FROM artifacts WHERE kind='station_staff_v1'")
    base = int(SNAP_TS) - 2 * 86400
    _msg(db, 1, pid=1, sender=9, ts=base)
    _msg(db, 2, pid=1, sender=7, ts=base + 600)
    db.execute("UPDATE messages SET parent_id=1 WHERE message_id=2")
    db.execute("INSERT INTO message_metadata(message_id,source,content,checked_at) VALUES (1,'capture',?,?)",
               (json.dumps({"reactions": {"value": [], "observed_at": base + 100}}), base + 100))
    confirmation = run(db, stat="inflow")["inflow"]["confirmation"]
    assert confirmation["own_response_observation"]["state"] == "unknown"
    assert confirmation["posts_without_confirmation"] == 0
    assert confirmation["unconfirmed_over_24h"] == 0
    assert confirmation["uncountable_confirmation_posts"] == 2


def test_inflow_extracted_request_posts_count_each_post_once_from_current_extracts(db):
    _inflow_schema(db)
    base = int(SNAP_TS) - 2 * 86400
    _msg(db, 1, pid=1, ts=base)
    doc = json.dumps({"requests": [{"action": "合成確認"}]})
    for kind, chash in (("extract_v1", "h1"), ("extract_llm", "h1"), ("extract_llm", "old-hash")):
        db.execute("INSERT INTO artifacts(kind,message_id,content,meta) VALUES (?,1,?,?)",
                   (kind, doc, json.dumps({"hash": chash, VERSION_KEY: CURRENT_VERSION})))
    requests = run(db, stat="inflow")["inflow"]["requests"]
    assert requests["extracted_posts"] == 1


def test_inflow_card_confirmation_is_bounded_at_the_period_end(db):
    _inflow_schema(db)
    base = int(SNAP_TS) - 3 * 86400
    until = base + 86400
    _msg(db, 1, pid=1, sender=9, ts=base)
    _msg(db, 2, pid=1, sender=9, ts=base + 60)
    for mid in (1, 2):
        db.execute("INSERT INTO message_metadata(message_id,source,content,checked_at) VALUES (?,'capture',?,?)",
                   (mid, json.dumps({"reactions": {"value": [], "observed_at": base + 100}}), base + 100))
    for card_id, root in ((1, 1), (2, 2)):
        db.execute("INSERT INTO notification_cards(card_id,card_key,kind,project_id,root_message_id,created_at,updated_at) "
                   "VALUES (?,?,'thread',1,?,?,?)", (card_id, f"card-{card_id}", root, base + 10, base + 10))
    # card 1: acknowledged and assigned only after the period end
    db.execute("INSERT INTO notification_acknowledgements(card_id,manifest_id,actor,command_id,created_at) "
               "VALUES (1,1,'actor','cmd-late',?)", (until + 100,))
    db.execute("INSERT INTO notification_triage(card_id,state,revision,updated_at) VALUES (1,'assigned',1,?)",
               (until + 200,))
    # card 2: assigned inside the period; the stored time is the last update, not the first
    db.execute("INSERT INTO notification_triage(card_id,state,revision,updated_at) VALUES (2,'assigned',1,?)",
               (base + 7200,))
    until_text = datetime.fromtimestamp(until, timezone.utc).isoformat()
    confirmation = run(db, stat="inflow", until=until_text)["inflow"]["confirmation"]
    assert confirmation["card_confirmed"]["numerator"] == 1
    assert confirmation["posts_with_any_confirmation"] == 1
    assert confirmation["posts_without_confirmation"] == 1
    assert confirmation["first_confirmation_seconds"]["observed"] == 0


def test_inflow_first_ack_counts_each_card_but_times_each_post_once(db):
    from types import SimpleNamespace

    import office_report

    _inflow_schema(db)
    day = office_report.day_at(SNAP_TS - 2 * 86400)
    start = office_report.midnight(day)
    previous, end = start - 86400, start + 86400
    for mid in (1, 2, 3, 4):
        _msg(db, mid, pid=1, sender=9, ts=start)
    db.execute("INSERT INTO message_metadata(message_id,source,content) VALUES (3,'capture',?)",
               (json.dumps({"reactions": {"value": [], "observed_at": start + 60}}),))
    db.executemany(
        "INSERT INTO notification_cards(card_id,kind,project_id,root_message_id,created_at) VALUES (?,?,?,?,?)",
        [(1, "thread", 1, 1, start + 600), (2, "signal", 1, 1, start),
         (3, "thread", 1, 2, start), (4, "thread", 1, 3, start), (5, "thread", 1, 4, start),
         (6, "thread", 2, 6, start), (7, "thread", 1, 1, start - 1), (8, "thread", 1, 1, end),
         (9, "thread", 1, 9, previous)])
    db.executemany(
        "INSERT INTO notification_acknowledgements(card_id,actor,created_at,withdrawn_at) VALUES (?,?,?,?)",
        [(1, "a", start + 5400, None), (1, "b", start + 900, end + 1),
         (1, "a", start + 2400, None), (1, "c", start + 2400, None),
         (2, "a", start + 7200, None), (4, "a", start + 60, start + 90),
         (4, "b", end, None), (6, "a", start - 3600, None),
         (7, "a", start, None), (9, "a", previous + 5400, None)])
    db.executemany("INSERT INTO notification_triage(card_id,state,updated_at) VALUES (?,?,?)",
                   [(3, "assigned", start + 120), (4, "deferred", end)])

    period = {"since": str(day), "until": str(office_report.day_at(end))}
    result = run(db, stat="inflow", project=1, **period)["inflow"]["confirmation"]
    assert result["card_by_kind"] == {"thread": 4, "signal": 1}
    assert result["card_confirmed"] == {
        "numerator": 3, "denominator": 5, "unit": "cards", "value": 0.6, "reason": None}
    assert result["posts_with_any_confirmation"] == 2
    assert result["posts_without_confirmation"] == 1
    assert result["uncountable_confirmation_posts"] == 1
    assert result["first_confirmation_seconds"] == {"observed": 1, "median": 2400, "p90": 2400}
    assert run(db, stat="inflow", project="1", **period)["inflow"]["confirmation"]["cards"] == 0

    # The report times cards across rooms. The pre-period ack contributes to
    # the median (-1, 0.5, 2 hours), but only nonnegative waits meet a deadline.
    view = SimpleNamespace(db=db, meta={"generated_at": SNAP_TS})
    report = office_report.build(view, None, office_report.options(f"start={day}&end={day}"))
    section = "通知・期間内の確認操作"
    assert report["selected"]["sections"][section] == (
        ("カード", 6), ("確認までの中央値", 0.5, "時間"), ("1時間以内", 16.7, "%"),
        ("3時間以内", 33.3, "%"), ("6時間以内", 33.3, "%"), ("24時間以内", 33.3, "%"))
    # The acknowledgement at the start of the selected day is too late for card 7.
    assert report["previous"]["sections"][section] == (
        ("カード", 2), ("確認までの中央値", 1.5, "時間"), ("1時間以内", 0.0, "%"),
        ("3時間以内", 50.0, "%"), ("6時間以内", 50.0, "%"), ("24時間以内", 50.0, "%"))


def test_inflow_text_ack_ids_share_one_card_and_one_minimum(db):
    _inflow_schema(db)
    # Only the acknowledgement side uses TEXT. Both spellings match integer card 1.
    db.execute("ALTER TABLE notification_acknowledgements DROP COLUMN card_id")
    db.execute("ALTER TABLE notification_acknowledgements ADD COLUMN card_id TEXT")
    posted = int(SNAP_TS) - 2 * 86400
    _msg(db, 1, pid=1, sender=9, ts=posted)
    db.execute("INSERT INTO message_metadata(message_id,source,content) VALUES (1,'capture',?)",
               (json.dumps({"reactions": {"value": [], "observed_at": posted + 60}}),))
    db.execute("INSERT INTO notification_cards(card_id,kind,project_id,root_message_id,created_at) "
               "VALUES (1,'thread',1,1,?)", (posted,))
    db.executemany("INSERT INTO notification_acknowledgements(card_id,created_at) VALUES (?,?)",
                   [("1", posted + 60), ("01", posted - 1)])

    result = run(db, stat="inflow")["inflow"]["confirmation"]
    assert result["cards"] == result["card_confirmed"]["numerator"] == 1
    # The earliest acknowledgement predates the post. The later one cannot replace it.
    assert result["first_confirmation_seconds"] == {"observed": 0, "median": None, "p90": None}
    assert result["posts_with_any_confirmation"] == 0
    assert result["unconfirmed_over_24h"] == 1


@pytest.mark.parametrize("column", ["card_id", "created_at", "withdrawn_at"])
def test_inflow_missing_ack_column_keeps_card_counts_unavailable(db, column):
    _inflow_schema(db)
    db.execute("INSERT INTO notification_cards(card_id,kind,project_id,created_at) "
               "VALUES (1,'thread',1,?)", (SNAP_TS - 60,))
    db.execute(f"ALTER TABLE notification_acknowledgements DROP COLUMN {column}")
    single = run(db, stat="inflow")["inflow"]["confirmation"]
    batch = run(db, stats=["inflow"])["inflow"]["confirmation"]
    assert single["cards"] == 0 and "cards_available" not in single
    assert batch["cards_available"] is False


def test_inflow_stamp_metadata_observed_after_period_end_is_uncounted(db):
    _inflow_schema(db)
    base = int(SNAP_TS) - 2 * 86400
    _msg(db, 1, pid=1, sender=7, ts=base)
    db.execute("INSERT INTO message_metadata(message_id,source,content,checked_at) VALUES (1,'capture',?,?)",
               (json.dumps({"reactions": {"value": [], "observed_at": SNAP_TS + 10}}), SNAP_TS + 10))
    st = run(db, stat="inflow")["inflow"]
    assert st["confirmation"]["posts_without_confirmation"] == 0
    assert st["confirmation"]["uncountable_confirmation_posts"] == 1



def test_daily_closing_counts_zero_unconfirmed_days(tmp_path):
    store = ledger.Ledger(str(tmp_path / "ledger.db"))
    try:
        with store.db:
            rows = [
                ("2026-12-08", 1, {"confirmed": 2, "assigned": 0, "deferred": 0, "external_done": 0, "unconfirmed": 1}, [100], []),
                ("2026-12-09", 1, {"confirmed": 3, "assigned": 0, "deferred": 0, "external_done": 0, "unconfirmed": 0}, [], []),
                ("2026-12-09", 2, {"confirmed": 3, "assigned": 1, "deferred": 0, "external_done": 0, "unconfirmed": 0}, [], [2]),
            ]
            for index, (day, version, counts, unconfirmed, uncounted) in enumerate(rows, 1):
                store.db.execute(
                    "INSERT INTO daily_closings(close_date,version,actor,command_id,input_hash,counts_json,unconfirmed_json,uncounted_json,at) "
                    "VALUES(?,?,?,?,?,?,?,?,?)",
                    (day, version, "homecare:1", f"cmd-{index}", "0" * 64,
                     json.dumps(counts), json.dumps(unconfirmed), json.dumps(uncounted), index))
        result = run_stats(store.db, SNAP_TS, {"stat": "daily_closing"})["stats"]["daily_closing"]
        assert result["status"] == "ok"
        assert result["close_days"] == 2
        assert result["zero_unconfirmed_days"] == {"numerator": 1, "denominator": 2, "value": 0.5, "unit": "close_days", "reason": None}
        assert result["category_totals"]["confirmed"] == 5
        assert result["category_totals"]["assigned"] == 1
        assert result["days_with_uncounted_rooms"] == 1
        assert result["closing_rows"] == 3 and result["latest_versions"] == 2
        with store.db:
            # a closing older than the window ending at the newest close date is not read
            store.db.execute(
                "INSERT INTO daily_closings(close_date,version,actor,command_id,input_hash,counts_json,unconfirmed_json,uncounted_json,at) "
                "VALUES('2025-01-01',5,'homecare:1','cmd-old',?,'{}','[]','[]',0)", ("0" * 64,))
        result = run_stats(store.db, SNAP_TS, {"stat": "daily_closing"})["stats"]["daily_closing"]
        assert result["close_days"] == 2 and result["closing_rows"] == 3 and result["latest_versions"] == 2
    finally:
        store.close()


def test_office_counts_use_full_register_and_complete_weeks(db):
    from local_chat_system import office_counts

    db.row_factory = sqlite3.Row
    db.execute("INSERT INTO patients VALUES(1,0,'complete',0,'synthetic')")
    for mid, days in enumerate((0, 1, 7, 8, 14, 15, 31), 1):
        _msg(db, mid, ts=SNAP_TS - days * 86400)
    for rid, due in enumerate(("2026-09-21", "2026-09-20", "2026-09-13", None, "bad", "2026-09-22"), 1):
        db.execute("INSERT INTO requests VALUES(?,1,'open',?,0,0,NULL)", (rid, due))
    db.execute("PRAGMA query_only=ON")
    stats = run(db, stats=mcs_stats.OFFICE_STATS, limit=1)
    counts = office_counts(stats)
    assert (counts["week"], counts["previous"], counts["posts"]) == (2, 2, 5)  # inflow excludes the exact snapshot instant
    assert (counts["open"], counts["overdue"], counts["over_week"], counts["today"]) == (6, 2, 1, 1)
    assert counts["invalid"] == counts["undated"] == 1
    assert "days" not in counts and "cards" not in counts
    assert all(value is None or type(value) in (int, float) for value in counts.values())
    names = [name for name in mcs_stats.REGISTRY if name != "interaction_latency"]
    assert set(run(db, stats=names)) == set(names)
    assert "due_today" not in run(db, stat="open_loop_aging")["open_loop_aging"]


def test_chat_processing_and_stamp_direction(db):
    _inflow_schema(db)
    base = int(SNAP_TS) - 3600
    for mid, sender in enumerate((7, 8, 7, 9, 9), 1):
        _msg(db, mid, sender=sender, ts=base)
    for field in ("first_seen", "notified_at", "notify_age_excluded"):
        db.execute(f"ALTER TABLE messages ADD COLUMN {field} INTEGER")
    db.execute("UPDATE messages SET first_seen=?, notified_at=?, notify_age_excluded=0", (base + 10, base + 35))
    db.execute("UPDATE messages SET notify_age_excluded=1 WHERE message_id=2")
    db.execute("UPDATE messages SET first_seen=? WHERE message_id=3", (base - 1,))
    db.execute("UPDATE messages SET notified_at=NULL WHERE message_id=4")
    for mid, amount in ((1, 4), (2, 3), (3, 0), (4, 2)):
        value = [{"type": "viewed", "count": amount, "self_reacted": True}]
        content = json.dumps({"reactions": {"value": value, "observed_at": SNAP_TS + (1 if mid == 4 else -1)}})
        db.execute("INSERT INTO message_metadata VALUES(?, 'capture', ?, ?, NULL)", (mid, content, base + 60))
    stats = run(db, stats=mcs_stats.OFFICE_STATS)
    stamps = stats["stamps"]["counts"]
    assert stamps["stamp_sent"] == stamps["sent_viewed"] == 2
    assert stamps["stamp_received"] == stamps["received_viewed"] == 3
    assert (stamps["stamp_observed"], stamps["stamp_failed"], stamps["stamp_missing"]) == (2, 1, 2)
    timing = stats["chat_processing"]["counts"]
    assert (timing["capture_measured"], timing["capture_median"]) == (4, 10)
    assert (timing["notification_measured"], timing["notification_p90"], timing["age_excluded"]) == (2, 25, 1)
    db.execute("DELETE FROM artifacts WHERE kind='station_staff_v1'")
    assert "stamp_received" not in run(db, stat="stamps")["stamps"]["counts"]
    # Initial-import history keeps its capture timing but never enters notification timing:
    # its notified_at is re-notification bookkeeping, not a dispatched notification.
    db.execute("INSERT INTO message_metadata VALUES(5, 'capture', ?, NULL, NULL)",
               (json.dumps({"_initial_import": {"role": "history"}}),))
    timing = run(db, stat="chat_processing")["chat_processing"]["counts"]
    assert timing["notification_measured"] == 1 and timing["capture_measured"] == 4
    # Deleted posts leave the measurement population entirely.
    db.execute("INSERT INTO messages(message_id,project_id,parent_id,sender_id,sender_name,sender_type,profession,"
               "organization,posted_at,posted_at_ts,body_text,body_state,content_hash,first_seen,notified_at,notify_age_excluded)"
               " VALUES(6,1,NULL,7,'n6','staff','看護師','orgA','2026-09-20T10:00:00+09:00',?,'b','deleted','h6',?,?,0)",
               (base, base + 10, base + 35))
    timing = run(db, stat="chat_processing")["chat_processing"]["counts"]
    assert timing["chat_posts"] == 5 and timing["capture_measured"] == 4 and timing["notification_measured"] == 1
    # A deleted post is no acquisition gap and contributes no reactions to the stamp statistics.
    before = run(db, stat="stamps")["stamps"]["counts"]
    db.execute("INSERT INTO messages(message_id,project_id,parent_id,sender_id,sender_name,sender_type,profession,"
               "organization,posted_at,posted_at_ts,body_text,body_state,content_hash)"
               " VALUES(7,1,NULL,7,'n7','staff','看護師','orgA','2026-09-20T10:00:00+09:00',?,'b','deleted','h7')", (base,))
    after = run(db, stat="stamps")["stamps"]["counts"]
    assert after == before


def _signal(db, key, state, pid=1, content=None):
    body = content if content is not None else json.dumps(
        {"project_id": pid, "state": state, "type": "synthetic", "evidence": {}, "detected_at": 1})
    db.execute("INSERT INTO artifacts(kind,project_id,content,meta) VALUES ('signal_v1',?,?,?)",
               (pid, body, json.dumps({"key": key})))


def test_open_signals_count_the_latest_state_and_withhold_an_unreadable_one(db):
    from local_chat_system import office_counts

    db.row_factory = sqlite3.Row
    _signal(db, "a", "open")
    _signal(db, "b", "open", pid=2)
    _signal(db, "b", "dismissed", pid=2)   # the latest row decides: b is closed
    _signal(db, "c", "open", pid=2)
    assert run(db, stat="open_signals")["open_signals"]["open"] == 2
    assert run(db, stat="open_signals", project=2)["open_signals"]["open"] == 1
    assert office_counts(run(db, stats=mcs_stats.OFFICE_STATS, limit=1))["signals_open"] == 2
    _signal(db, "a", "", content="not json")   # an unreadable latest row may hide a closed state
    result = run(db, stat="open_signals")["open_signals"]
    assert result["status"] == "partial" and "open" not in result
    counts = office_counts(run(db, stats=mcs_stats.OFFICE_STATS, limit=1))
    assert "signals_open" not in counts and counts["signals_open_unreadable"] == 1
