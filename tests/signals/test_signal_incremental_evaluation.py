"""Patient-scoped incremental signal evaluation preserves full-evaluation parity and timers."""
import json
import time
from datetime import datetime, timedelta, timezone

import mcs_signals
import signal_list_stats
import signal_policy
import signal_store
from ops_testkit import DAY, _extract_v1, _msg
from signal_detector_testkit import _extract_doc, _projection, _req_item, _states, led as led  # noqa: F401


JST = timezone(timedelta(hours=9))
ALL = {name for name, _ in mcs_signals.DETECTORS}


def _jst(y, m, d, hh=0, minute=0):
    return datetime(y, m, d, hh, minute, tzinfo=JST).timestamp()


def _scheduled(led, now, cfg=None, **kwargs):
    return mcs_signals.evaluate(led, cfg or {}, now=now, scheduled=True, **kwargs)


def _seed_patients(db, count=5):
    for pid in range(1, count + 1):
        db.execute(
            "INSERT OR REPLACE INTO patients(project_id, patient_name, is_archived, fetch_state, history_floor) "
            "VALUES(?, ?, 0, 'complete', -1)",
            (pid, f"合成患者{pid}"),
        )
    db.commit()


def _normalized_states(db):
    raw = signal_store.latest_signal_states(db)
    out = {}
    for k, v in sorted(raw.items()):
        if v is None:
            out[k] = None
        else:
            out[k] = {
                "type": v.get("type"),
                "project_id": v.get("project_id"),
                "state": v.get("state"),
                "evidence": v.get("evidence"),
                "context": v.get("context"),
                "note": v.get("note"),
            }
    return out


def test_single_patient_update_runs_incremental_and_matches_full(led, tmp_path):
    from ledger import Ledger

    t0 = _jst(2026, 9, 21, 12, 0)
    t1 = _jst(2026, 9, 21, 12, 5)
    full_led = Ledger(str(tmp_path / "full.db"))
    try:
        for lg in (led, full_led):
            _seed_patients(lg.db, count=5)
            # Existing signals on patients 1 and 2
            _msg(lg.db, 10, pid=1, ts=t0 - 5 * DAY, chash="h10")
            _extract_doc(lg.db, 10, "h10", requests=[_req_item("医師", "フロセミド処方")])
            _msg(lg.db, 20, pid=2, ts=t0 - 5 * DAY, chash="h20")
            _extract_doc(lg.db, 20, "h20", requests=[_req_item("医師", "アムロジピン処方")])
            lg.db.commit()
            _scheduled(lg, t0)

        # Add a new post only for patient 3
        for lg in (led, full_led):
            _msg(lg.db, 30, pid=3, ts=t1 - 60, chash="h30")
            _extract_doc(lg.db, 30, "h30", requests=[_req_item("医師", "リクシアナ処方")])
            lg.db.commit()

        inc_res = _scheduled(led, t1)
        full_res = mcs_signals.evaluate(full_led, {}, now=t1)

        assert inc_res["input_changed"] is True
        assert inc_res["scoped_projects"] == 1
        assert set(inc_res["detectors_ran"]) == ALL
        assert inc_res["open"] == full_res["open"]
        assert _normalized_states(led.db) == _normalized_states(full_led.db)
        assert signal_list_stats.current_open_counts(
            led.db, {}, mcs_signals.complete_eval_at(led.db)
        ) == signal_list_stats.current_open_counts(
            full_led.db, {}, mcs_signals.complete_eval_at(full_led.db)
        )
        # Untouched patients' signals were not rewritten or dropped
        assert _states(led.db)["rx_request_visibility:1:10"] == "open"
        assert _states(led.db)["rx_request_visibility:2:20"] == "open"
        assert _states(led.db)["rx_request_visibility:3:30"] == "open"
    finally:
        full_led.close()


def test_multiple_patient_updates_and_majority_fallback(led):
    t0 = _jst(2026, 9, 21, 12, 0)
    _seed_patients(led.db, count=6)
    _scheduled(led, t0)

    # 2 of 6 patients updated -> incremental
    _msg(led.db, 101, pid=1, ts=t0 + 60, chash="h101")
    _extract_doc(led.db, 101, "h101", requests=[_req_item("医師", "薬A処方")])
    _msg(led.db, 102, pid=2, ts=t0 + 60, chash="h102")
    _extract_doc(led.db, 102, "h102", requests=[_req_item("医師", "薬B処方")])
    led.db.commit()

    inc = _scheduled(led, t0 + 120)
    assert inc["input_changed"] is True
    assert inc["scoped_projects"] == 2
    assert _states(led.db)["rx_request_visibility:1:101"] == "open"
    assert _states(led.db)["rx_request_visibility:2:102"] == "open"

    # 4 of 6 patients updated (> 50%) -> full evaluation fallback
    for pid in (1, 2, 3, 4):
        _msg(led.db, 200 + pid, pid=pid, ts=t0 + 180, chash=f"h20{pid}")
    led.db.commit()

    full = _scheduled(led, t0 + 240)
    assert full["input_changed"] is True
    assert "scoped_projects" not in full
    assert set(full["detectors_ran"]) == ALL


def test_deletion_and_rollback_fall_back_to_full_evaluation(led):
    t0 = _jst(2026, 9, 21, 12, 0)
    _seed_patients(led.db, count=5)
    _msg(led.db, 10, pid=1, ts=t0 - DAY, chash="h10")
    _extract_doc(led.db, 10, "h10", requests=[_req_item("医師", "薬A処方")])
    led.db.commit()
    _scheduled(led, t0)
    assert _states(led.db)["rx_request_visibility:1:10"] == "open"

    # Deleting a message reduces count -> must fall back to full evaluation
    led.db.execute("DELETE FROM artifacts WHERE message_id=10")
    led.db.execute("DELETE FROM messages WHERE message_id=10")
    led.db.commit()

    res = _scheduled(led, t0 + 120)
    assert res["input_changed"] is True
    assert "scoped_projects" not in res
    assert _states(led.db)["rx_request_visibility:1:10"] == "resolved"


def test_incremental_preserves_full_timer_for_30m_and_jst_midnight(led):
    t0 = _jst(2026, 9, 21, 23, 40)
    _seed_patients(led.db, count=5)
    _msg(led.db, 1, pid=1, ts=t0 - DAY, chash="h1")
    _extract_v1(led.db, 1, "h1", [{"start": "2026-09-01", "end": "2026-09-25", "raw": "9/1-9/25"}])
    led.db.commit()

    _scheduled(led, t0)
    assert mcs_signals.complete_eval_at(led.db) == t0

    # Incremental update at 23:45 must NOT advance ran_at / complete_eval_at
    _msg(led.db, 2, pid=2, ts=t0 + 60, chash="h2")
    led.db.commit()
    inc = _scheduled(led, t0 + 300)
    assert inc["scoped_projects"] == 1
    assert mcs_signals.complete_eval_at(led.db) == t0

    # Crossing JST midnight (00:05, only 25 min after t0) must trigger full evaluation
    crossed = _scheduled(led, _jst(2026, 9, 22, 0, 5))
    assert "scoped_projects" not in crossed
    assert set(crossed["detectors_ran"]) == ALL
    assert mcs_signals.complete_eval_at(led.db) == _jst(2026, 9, 22, 0, 5)

    # Another incremental update at 00:15 must NOT prevent 30m full evaluation at 00:35
    _msg(led.db, 3, pid=3, ts=_jst(2026, 9, 22, 0, 10), chash="h3")
    led.db.commit()
    inc2 = _scheduled(led, _jst(2026, 9, 22, 0, 15))
    assert inc2["scoped_projects"] == 1
    assert mcs_signals.complete_eval_at(led.db) == _jst(2026, 9, 22, 0, 5)

    due = _scheduled(led, _jst(2026, 9, 22, 0, 35))
    assert "scoped_projects" not in due
    assert set(due["detectors_ran"]) == ALL
    assert mcs_signals.complete_eval_at(led.db) == _jst(2026, 9, 22, 0, 35)


def test_settings_archive_threshold_and_request_changes_fall_back_to_full(led, monkeypatch):
    t0 = _jst(2026, 9, 21, 12, 0)
    _seed_patients(led.db, count=5)
    _msg(led.db, 1, pid=1, ts=t0 - DAY, chash="h1")
    led.db.commit()
    _scheduled(led, t0)

    # Settings change -> full
    cfg = {"signals": {"self_organizations": ["合成薬局"]}}
    r1 = _scheduled(led, t0 + 60, cfg)
    assert r1["input_changed"] is True and "scoped_projects" not in r1

    # Archive change -> full
    led.db.execute("UPDATE patients SET is_archived=1 WHERE project_id=1")
    led.db.commit()
    r2 = _scheduled(led, t0 + 120, cfg)
    assert r2["input_changed"] is True and "scoped_projects" not in r2

    # Threshold change -> full
    default, low, high = signal_policy.THRESHOLDS["fyi_max_age_d"]
    monkeypatch.setitem(signal_policy.THRESHOLDS, "fyi_max_age_d", (default - 1, low, high))
    r3 = _scheduled(led, t0 + 180, cfg)
    assert r3["input_changed"] is True and "scoped_projects" not in r3

    # Requests change -> full
    led.db.execute(
        "INSERT INTO requests(project_id, source_message_id, source_hash, title, status, "
        "due_date, created_at, updated_at, revision) "
        "VALUES(2, 1, 'h1', 'req', 'open', '2026-09-01', ?, ?, 1)",
        (t0 - 20 * DAY, t0 + 200),
    )
    led.db.commit()
    r4 = _scheduled(led, t0 + 240, cfg)
    assert r4["input_changed"] is True and "scoped_projects" not in r4


def test_short_deadline_mid_incremental_recovers_via_full_on_next_tick(led):
    t0 = _jst(2026, 9, 21, 12, 0)
    _seed_patients(led.db, count=5)
    _scheduled(led, t0)

    _msg(led.db, 50, pid=2, ts=t0 + 60, chash="h50")
    _extract_doc(led.db, 50, "h50", requests=[_req_item("医師", "薬X処方")])
    led.db.commit()

    cut = _scheduled(led, t0 + 120, deadline=time.monotonic() - 1)
    assert set(cut["detectors_deferred"]) == ALL
    # Watermark and fingerprint must be dropped so next tick recovers completely
    state = json.loads(led.db.execute(
        "SELECT content FROM artifacts WHERE kind=? ORDER BY artifact_id DESC LIMIT 1",
        (mcs_signals.EVAL_KIND,),
    ).fetchone()[0])
    assert "input_fingerprint" not in state
    assert "watermark" not in state

    recovered = _scheduled(led, t0 + 180)
    assert recovered["input_changed"] is True
    assert "scoped_projects" not in recovered
    assert set(recovered["detectors_ran"]) == ALL
    assert _states(led.db)["rx_request_visibility:2:50"] == "open"


def _init_semantic_sched(db, now):
    db.execute(
        "INSERT OR REPLACE INTO fetch_jobs"
        "(kind, project_id, message_id, payload, state, next_try, created_at, updated_at) "
        "VALUES('semantic_sched', 0, 0, ?, 'done', 0, ?, ?)",
        (json.dumps({"source_epoch": 0, "analysis_epoch": 0}), now, now),
    )
    db.commit()


def test_extract_run_pending_with_initialized_semantic_sched_uses_incremental_and_matches_full(
    led, tmp_path
):
    import extract
    from ledger import Ledger

    t0 = _jst(2026, 9, 21, 12, 0)
    t1 = _jst(2026, 9, 21, 12, 5)
    full_led = Ledger(str(tmp_path / "full_sched.db"))
    try:
        for lg in (led, full_led):
            _seed_patients(lg.db, count=5)
            _init_semantic_sched(lg.db, t0)
            _msg(lg.db, 10, pid=1, ts=t0 - 5 * DAY, chash="h10", body="経過観察中です。")
            _extract_doc(lg.db, 10, "h10", requests=[_req_item("医師", "フロセミド処方")])
            lg.db.commit()
            extract.run_pending(lg)
            _scheduled(lg, t0)

        # Add one new message for patient 3 and run the real rule extractor
        for lg in (led, full_led):
            _msg(
                lg.db, 30, pid=3, ts=t1 - 60, chash="h30",
                body="処方期間は9/1-9/25の予定です。飲み忘れがあります。",
            )
            lg.db.commit()
            out = extract.run_pending(lg)
            assert out["done"] == 1
            assert out["pids"] == [3]

        # Confirm analysis_epoch was actually incremented by extract.run_pending()
        sched = json.loads(led.db.execute(
            "SELECT payload FROM fetch_jobs WHERE kind='semantic_sched' "
            "AND project_id=0 AND message_id=0"
        ).fetchone()[0])
        assert sched["analysis_epoch"] >= 1

        inc_res = _scheduled(led, t1)
        full_res = mcs_signals.evaluate(full_led, {}, now=t1)

        assert inc_res["input_changed"] is True
        assert inc_res["scoped_projects"] == 1
        assert set(inc_res["detectors_ran"]) == ALL
        assert inc_res["open"] == full_res["open"]
        assert _normalized_states(led.db) == _normalized_states(full_led.db)
        assert signal_list_stats.current_open_counts(
            led.db, {}, mcs_signals.complete_eval_at(led.db)
        ) == signal_list_stats.current_open_counts(
            full_led.db, {}, mcs_signals.complete_eval_at(full_led.db)
        )
    finally:
        full_led.close()


def test_inplace_rewrite_and_unaccounted_epoch_bumps_fall_back_to_full(led):
    import extract

    t0 = _jst(2026, 9, 21, 12, 0)
    _seed_patients(led.db, count=5)
    _init_semantic_sched(led.db, t0)
    _msg(led.db, 10, pid=1, ts=t0 - DAY, chash="h10", body="処方は9/1-9/25です。")
    led.db.commit()
    extract.run_pending(led)
    _scheduled(led, t0)

    # 1. Pure in-place rewrite of an existing extract_v1 row + analysis_epoch bump -> full fallback
    with led.db:
        led.db.execute(
            "UPDATE artifacts SET content=json_set(content,'$.med_periods',json('[]')) "
            "WHERE kind='extract_v1' AND message_id=10"
        )
        led.bump_inference_analysis_epoch_tx(1)
    r1 = _scheduled(led, t0 + 60)
    assert r1["input_changed"] is True
    assert "scoped_projects" not in r1

    # 2. Normal append + an extra unaccounted analysis_epoch bump in same tick -> full fallback
    _msg(led.db, 20, pid=2, ts=t0 + 90, chash="h20", body="経過良好です。")
    led.db.commit()
    extract.run_pending(led)
    with led.db:
        led.db.execute("BEGIN IMMEDIATE")
        led.bump_inference_analysis_epoch_tx(1)
    r2 = _scheduled(led, t0 + 120)
    assert r2["input_changed"] is True
    assert "scoped_projects" not in r2

    # 3. source_epoch bump -> full fallback
    _msg(led.db, 40, pid=4, ts=t0 + 210, chash="h40", body="経過良好です。")
    led.db.commit()
    extract.run_pending(led)
    with led.db:
        led.db.execute("BEGIN IMMEDIATE")
        led.bump_inference_source_epoch_tx()
    r3 = _scheduled(led, t0 + 240)
    assert r3["input_changed"] is True
    assert "scoped_projects" not in r3


def test_error_artifact_cannot_absorb_other_patients_projection_invalidation(led, tmp_path):
    """extract_llm_errors._fail_tx() does not bump analysis_epoch, so it must never
    provide epoch allowance that masks another patient's projection invalidation."""
    import extract_llm_errors
    import semantic_publication
    from ledger import Ledger

    t0 = _jst(2026, 9, 21, 12, 0)
    t1 = _jst(2026, 9, 21, 12, 5)
    full_led = Ledger(str(tmp_path / "full_err_inv.db"))
    try:
        proj_ids = {}
        for name, lg in (("inc", led), ("full", full_led)):
            _seed_patients(lg.db, count=5)
            _init_semantic_sched(lg.db, t0)
            # Patient 1: message that will fail extract_llm
            _msg(lg.db, 10, pid=1, ts=t0 - DAY, chash="h10", body="経過観察中です。")
            # Patient 2: canonical_projection that produces an open signal
            _msg(lg.db, 20, pid=2, ts=t0 - DAY, chash="h20", body="フロセミド処方をお願いします。")
            _projection(
                lg.db, 20, "h20",
                {"meds": [], "symptoms": [], "events": [],
                 "requests": [_req_item("医師", "フロセミド処方")]},
                pid=2,
            )
            proj_ids[name] = lg.db.execute(
                "SELECT MAX(artifact_id) FROM artifacts WHERE kind='canonical_projection' AND message_id=20"
            ).fetchone()[0]
            lg.db.commit()
            _scheduled(lg, t0)
            assert _states(lg.db)["rx_request_visibility:2:20"] == "open"

        # Coinciding in one tick:
        # - Patient 1 gets an extract_llm error artifact via real _fail_tx() (no epoch bump)
        # - Patient 2's canonical_projection is invalidated via real _write_projection_transitions() (+1 epoch)
        for name, lg in (("inc", led), ("full", full_led)):
            with lg.db:
                extract_llm_errors._fail_tx(
                    lg, {"message_id": 10, "project_id": 1, "content_hash": "h10"}, attempts=0
                )
            semantic_publication._write_projection_transitions(
                lg.db,
                expiring_rows=[(2, 20, proj_ids[name])],
                expired=[("expired_test", proj_ids[name])],
                revived=[],
                adopted_projects={2},
            )

        inc_res = _scheduled(led, t1)
        full_res = mcs_signals.evaluate(full_led, {}, now=t1)

        # Must fall back to full evaluation and resolve Patient 2's signal!
        assert inc_res["input_changed"] is True
        assert "scoped_projects" not in inc_res
        assert _states(led.db)["rx_request_visibility:2:20"] == "resolved"
        assert _normalized_states(led.db) == _normalized_states(full_led.db)
        assert inc_res["open"] == full_res["open"]
    finally:
        full_led.close()


