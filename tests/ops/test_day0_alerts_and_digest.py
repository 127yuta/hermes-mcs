"""Synthetic Day-0 alert-suppression and next-morning digest history-exclusion tests."""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

from collection_diagnostics import FETCH_LABELS, error_counts
import clinical_urgency
import followup_queue
import health_watch
from inference_version import CURRENT_VERSION, VERSION_KEY
import initial_import_state
from ledger import Ledger
import mcs_ocr
import notify_digest
import notify_morning_brief


def _ocr_cfg() -> dict:
    return {
        "health": {"tick_interval_s": 300, "max_missed_runs": 2},
        "attachment_ocr": {"enabled": True, "executable": "/synthetic/yomitoku"},
    }


def test_mcs_ocr_waits_quietly_on_day0_but_fails_when_initialized_db_disappears(
    tmp_path, monkeypatch, capsys
):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    db_path = data_dir / "ledger.db"
    status_path = data_dir / "attachment_ocr_status.json"
    monkeypatch.setattr(mcs_ocr, "DB", str(db_path))
    monkeypatch.setattr(mcs_ocr, "DATA", str(data_dir))
    monkeypatch.setattr(mcs_ocr, "load_config", _ocr_cfg)
    monkeypatch.setattr(sys, "argv", ["mcs_ocr.py", "--run"])

    assert mcs_ocr.main() == 0
    assert not status_path.exists()
    out = json.loads(capsys.readouterr().out)
    assert out == {"attachment_ocr": {"reason": "awaiting_initial_collection"}}

    # Once collection has run (health.json exists), a missing ledger.db is a real fault.
    (data_dir / "health.json").write_text(
        json.dumps({"overall": "ok", "at": 1000.0, "state_reasons": []}),
        encoding="utf-8",
    )
    assert mcs_ocr.main() == 1
    assert status_path.is_file()
    recorded = json.loads(status_path.read_text(encoding="utf-8"))
    assert recorded["reason"] == "database_unavailable"
    capsys.readouterr()

    # A dangling symlink at ledger.db is never treated as Day-0 waiting.
    (data_dir / "health.json").unlink()
    status_path.unlink()
    db_path.symlink_to(data_dir / "missing.db")
    assert mcs_ocr.main() == 1
    assert json.loads(status_path.read_text(encoding="utf-8"))["reason"] == "database_unavailable"


def test_health_watch_holds_day0_missing_with_ocr_enabled(tmp_path):
    cfg = _ocr_cfg()
    first = health_watch.evaluate(str(tmp_path), now=1000.0, cfg=cfg)
    assert first["status"] == "missing"
    assert first["alert"] is False and first["alert_held"] is True

    mid = health_watch.evaluate(str(tmp_path), now=1899.0, cfg=cfg)
    assert mid["alert"] is False and mid["alert_held"] is True

    due = health_watch.evaluate(str(tmp_path), now=1900.0, cfg=cfg)
    assert due["status"] == "missing" and due["alert"] is True and due["alert_held"] is False


def test_health_watch_keeps_holding_day0_once_first_run_created_the_ledger(tmp_path):
    # The first run creates ledger.db while holding run.lock, so mcs_ocr cannot
    # record its status until health.json is written: still the first-write wait.
    cfg = _ocr_cfg()
    first = health_watch.evaluate(str(tmp_path), now=1000.0, cfg=cfg)
    assert first["alert"] is False and first["alert_held"] is True
    (tmp_path / "data").mkdir(exist_ok=True)
    sqlite3.connect(tmp_path / "data" / "ledger.db").close()
    second = health_watch.evaluate(str(tmp_path), now=1300.0, cfg=cfg)
    assert second["status"] == "missing"
    assert second["state_reasons"] == ["attachment_ocr_status_missing"]
    assert second["alert"] is False and second["alert_held"] is True
    due = health_watch.evaluate(str(tmp_path), now=1900.0, cfg=cfg)
    assert due["alert"] is True and due["alert_held"] is False


def test_health_watch_holds_day0_when_the_ledger_already_exists(tmp_path):
    (tmp_path / "data").mkdir()
    sqlite3.connect(tmp_path / "data" / "ledger.db").close()
    first = health_watch.evaluate(str(tmp_path), now=1000.0, cfg=_ocr_cfg())
    assert first["status"] == "missing"
    assert first["alert"] is False and first["alert_held"] is True


def _write_unauthenticated_health(home: Path, at: float, *, account_errors=None, **fields) -> Path:
    incomplete = {
        "state": "known",
        "projects": 0,
        "reasons": dict.fromkeys(FETCH_LABELS, 0),
        "parent_bodies": 0,
        "oldest_observed_age_s": None,
        "age_unknown": 0,
    }
    payload = {
        "overall": "failed",
        "run_status": "session_expired",
        "at": at,
        "unread_at": None,
        "last_ok_at": None,
        "state_reasons": ["session_expired", "stage_errors"],
        "collection_diagnostics": {
            "observed_at": at,
            "errors": error_counts(["unread: session_expired(status=401)"]),
            "incomplete": incomplete,
        },
    }
    if account_errors is not None:
        payload.update(run_status="failed", state_reasons=["run_failed", "stage_errors"],
                       run={"stop": {"stage": "account", "category": "login"}}, errors=account_errors)
        payload["collection_diagnostics"]["errors"] = error_counts(account_errors)
    payload.update(fields)
    health_path = home / "data" / "health.json"
    health_path.parent.mkdir(parents=True, exist_ok=True)
    health_path.write_text(json.dumps(payload), encoding="utf-8")
    return health_path


def test_health_watch_holds_initial_unauthenticated_session_expired_until_login_or_deadline(
    tmp_path,
):
    cfg = _ocr_cfg()

    # Scenario A: login completes inside the initial freshness deadline; later expiry alerts at once.
    home_a = tmp_path / "install_a"
    _write_unauthenticated_health(home_a, 995.0)
    first = health_watch.evaluate(str(home_a), now=1000.0, cfg=cfg)
    assert first["status"] == "failed"
    assert first["alert"] is False and first["alert_held"] is True

    _write_unauthenticated_health(home_a, 1295.0)
    second = health_watch.evaluate(str(home_a), now=1300.0, cfg=cfg)
    assert second["alert"] is False and second["alert_held"] is True

    # A complete healthy OCR status as mcs_ocr writes it: every count, a known queue, private mode.
    ocr_status = home_a / "data" / "attachment_ocr_status.json"
    ocr_status.write_text(
        json.dumps({"at": 1490.0, "complete": 0, "empty": 0, "failed": 0, "unsupported": 0,
                    "deferred": 0, "pending_failed": 0, "local_done": 0, "local_deferred": 0,
                    "queue_status": "known"}),
        encoding="utf-8",
    )
    ocr_status.chmod(0o600)
    (home_a / "data" / "health.json").write_text(
        json.dumps(
            {
                "overall": "ok",
                "run_status": "ok",
                "at": 1495.0,
                "unread_at": 1495.0,
                "last_ok_at": 1495.0,
                "state_reasons": [],
            }
        ),
        encoding="utf-8",
    )
    healthy = health_watch.evaluate(str(home_a), now=1500.0, cfg=cfg)
    assert healthy["status"] == "ok" and healthy["alert"] is False

    # A session_expired after any completed login must alert immediately without Day-0 grace.
    _write_unauthenticated_health(home_a, 1795.0)
    later_expiry = health_watch.evaluate(str(home_a), now=1800.0, cfg=cfg)
    assert later_expiry["status"] == "failed"
    assert later_expiry["alert"] is True and later_expiry["alert_held"] is False

    # Scenario B: if login never happens within one deadline from first observation, alert fires.
    home_b = tmp_path / "install_b"
    missing = health_watch.evaluate(str(home_b), now=1000.0, cfg=cfg)
    assert missing["alert"] is False and missing["alert_held"] is True

    _write_unauthenticated_health(home_b, 1295.0)
    still_waiting = health_watch.evaluate(str(home_b), now=1300.0, cfg=cfg)
    assert still_waiting["alert"] is False and still_waiting["alert_held"] is True

    _write_unauthenticated_health(home_b, 1895.0)
    overdue = health_watch.evaluate(str(home_b), now=1900.0, cfg=cfg)
    assert overdue["status"] == "failed"
    assert overdue["alert"] is True and overdue["alert_held"] is False

    # Scenario C: the missing health.json already alerted at the deadline, so a
    # first unauthenticated health.json after it alerts at once, not one more deadline later.
    home_c = tmp_path / "install_c"
    assert health_watch.evaluate(str(home_c), now=1000.0, cfg=cfg)["alert_held"] is True
    missing_due = health_watch.evaluate(str(home_c), now=1900.0, cfg=cfg)
    assert missing_due["status"] == "missing" and missing_due["alert"] is True
    _write_unauthenticated_health(home_c, 2195.0)
    login_after_due = health_watch.evaluate(str(home_c), now=2200.0, cfg=cfg)
    assert login_after_due["status"] == "failed"
    assert login_after_due["alert"] is True and login_after_due["alert_held"] is False


def test_initial_unverified_account_shares_one_deadline_with_missing_and_expired(tmp_path):
    cfg = _ocr_cfg()
    first = health_watch.evaluate(str(tmp_path), now=1000, cfg=cfg)
    assert first["status"] == "missing" and first["alert_held"] is True
    _write_unauthenticated_health(tmp_path, 1295)
    assert health_watch.evaluate(str(tmp_path), now=1300, cfg=cfg)["alert_held"] is True
    for now in (1600, 1899, 1900):
        _write_unauthenticated_health(tmp_path, now - 5, account_errors=["account_unverified"])
        report = health_watch.evaluate(str(tmp_path), now=now, cfg=cfg)
        assert report["status"] == "failed"
        assert report["alert_held"] is (now < 1900)
        assert report["alert"] is (now == 1900)
        state = json.loads((tmp_path / health_watch.STATE_REL).read_text(encoding="utf-8"))
        if now < 1900:
            assert state["initial_login_wait_since"] == 1000
            assert not state.get("initial_login_done")
        else:
            assert state["initial_login_done"] is True
            assert "initial_login_wait_since" not in state


def test_first_login_uses_one_snapshot_and_alerts_on_next_mismatch(tmp_path, monkeypatch):
    path = _write_unauthenticated_health(tmp_path, 995, account_errors=["account_unverified"])
    read = health_watch.safe_io.read_json_nofollow
    reads = []

    def replace_after_read(filename, *args, **kwargs):
        value = read(filename, *args, **kwargs)
        if Path(filename) == path:
            reads.append(value["at"])
            _write_unauthenticated_health(tmp_path, 1295, account_errors=["account_mismatch"])
        return value

    monkeypatch.setattr(health_watch.safe_io, "read_json_nofollow", replace_after_read)
    first = health_watch.evaluate(str(tmp_path), now=1000, cfg=_ocr_cfg())
    assert reads == [995]
    assert first["alert_held"] is True and first["alert"] is False
    assert "account_unverified" not in json.dumps(first)
    second = health_watch.evaluate(str(tmp_path), now=1300, cfg=_ocr_cfg())
    assert reads == [995, 1295]
    assert second["alert"] is True and second["alert_held"] is False
    assert "account_mismatch" not in json.dumps(second)


@pytest.mark.parametrize("errors, fields", [
    (["account_mismatch"], {}),
    (["unread: network_error"], {}),
    (["account_unverified", "account_mismatch"], {}),
    (["account_unverified", "unread: network_error"], {}),
    (["account_unverified", "session_expired"], {}),
    (["session_expired", "account_mismatch"],
     {"run_status": "session_expired", "state_reasons": ["session_expired", "stage_errors"]}),
    (["account_unverified", "account_unverified"], {}),
    (["account_unverified"], {"unread_at": 900}),
    (["account_unverified"], {"last_ok_at": 900}),
    (["account_unverified"], {"errors": None}),
    (["account_unverified"], {"state_reasons": ["run_failed"]}),
    (["account_unverified"], {"state_reasons": ["run_failed", "stage_errors", "backup_not_verified"]}),
    (["account_unverified"], {"run": {"stop": {"stage": "unread", "category": "network"}}}),
    (["account_unverified"], {"collection_diagnostics": None}),
])
def test_initial_account_wait_requires_only_a_confirmed_first_login_failure(tmp_path, errors, fields):
    _write_unauthenticated_health(tmp_path, 995, account_errors=errors, **fields)
    report = health_watch.evaluate(str(tmp_path), now=1000, cfg=_ocr_cfg())
    assert report["status"] == "failed"
    assert report["alert"] is True and report["alert_held"] is False


def test_stale_diagnostics_cannot_confirm_the_initial_account_wait(tmp_path):
    path = _write_unauthenticated_health(tmp_path, 995, account_errors=["account_unverified"])
    record = json.loads(path.read_text(encoding="utf-8"))
    record["collection_diagnostics"]["observed_at"] = 695
    path.write_text(json.dumps(record), encoding="utf-8")
    report = health_watch.evaluate(str(tmp_path), now=1000, cfg=_ocr_cfg())
    assert report["alert"] is True and report["alert_held"] is False


def test_account_wait_never_restarts_after_success_even_if_the_next_record_loses_history(tmp_path):
    _write_unauthenticated_health(tmp_path, 995, overall="ok", run_status="ok",
                                  unread_at=995, last_ok_at=995, state_reasons=[])
    assert health_watch.evaluate(str(tmp_path), now=1000, cfg={})["status"] == "ok"
    _write_unauthenticated_health(tmp_path, 1295, account_errors=["account_unverified"])
    report = health_watch.evaluate(str(tmp_path), now=1300, cfg={})
    assert report["alert"] is True and report["alert_held"] is False


def _insert_post(led: Ledger, mid: int, pid: int, posted_ts: int | None, first_seen: float, body: str):
    posted_at = "2026-10-01T07:00:00+09:00" if posted_ts is not None else ""
    led.db.execute(
        "INSERT INTO messages(message_id,project_id,sender_name,profession,organization,"
        "posted_at,posted_at_ts,body_text,content_hash,body_state,parent_id,first_seen) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            mid,
            pid,
            "合成 看護師",
            "看護師",
            "合成訪問看護",
            posted_at,
            posted_ts,
            body,
            f"{mid:064x}",
            "full",
            None,
            first_seen,
        ),
    )
    led.db.commit()


def test_daily_digest_excludes_initial_import_history_and_keeps_live_posts(tmp_path):
    led = Ledger(str(tmp_path / "ledger.db"))
    try:
        morning = 1790809500.0  # 08:05 JST synthetic morning
        install_ts = int(morning - 3600)
        led.db.execute(
            "INSERT INTO patients(project_id,patient_name,station_name,is_archived) VALUES(?,?,?,0)",
            (1, "合成 太郎", "合成薬局"),
        )
        with led.db:
            initial_import_state.start_tx(
                led, 1, install_ts, float(install_ts), boundary_source="server"
            )
        # Historical post inside 24h (e.g. posted 2h before install, imported during initial walk).
        _insert_post(led, 101, 1, install_ts - 7200, install_ts + 10, "本人が急変し至急確認が必要です。過去履歴")
        # Undated historical post imported during initial walk.
        _insert_post(led, 102, 1, None, install_ts + 15, "日時不明の過去履歴")
        with led.db:
            classified = initial_import_state.classify_tx(led, 1, [101, 102], float(install_ts + 20))
        assert classified == {101, 102}

        # Attach a current urgent + medication extract_llm fact to historical post 101 to verify no leakage.
        led.db.execute(
            "INSERT INTO artifacts(kind,project_id,message_id,content,model,meta,created_at) "
            "VALUES('extract_llm',1,101,?,'test',?,?)",
            (
                json.dumps(
                    {
                        "urgency": "high",
                        "urgency_evidence": ["本人が急変し至急確認が必要です"],
                        "summary": "過去履歴の要約",
                        "meds": [{"drug": "合成錠", "action": "change", "subject": "patient"}],
                    },
                    ensure_ascii=False,
                ),
                json.dumps({"hash": f"{101:064x}", VERSION_KEY: CURRENT_VERSION}),
                float(install_ts + 20),
            ),
        )
        led.db.commit()
        assert clinical_urgency.message_urgency(led.db, 101) == "llm"

        cfg = {
            "notify_target": "discord:12345",
            "periodic_summary": {"enabled": True},
            "daily_digest": {"enabled": True, "hour_jst": 0, "skip_when_quiet": False},
        }
        scope_state: dict = {}
        parts = notify_digest.daily_parts(
            led.db, cfg, morning - 86400, morning, scope_state=scope_state
        )
        rendered = notify_digest.parts_text(parts, "plain")
        assert "新着 0件・緊急度高 0件" in rendered
        assert "まとめ配信:" not in rendered
        assert scope_state["morning_snapshot"]["new_posts_24h"] == 0
        # The periodic morning brief reads the same shared snapshot directly (no digest rows):
        # the history post's clinical facts must not reach its counts or its quiet verdict.
        brief = notify_morning_brief.snapshot(led.db, cfg, morning - 86400, morning)
        assert brief["new_posts_24h"] == 0
        assert brief["periodic_bridge"]["counts"] == {}
        assert brief["periodic_bridge"]["total_listed"] == 0
        assert brief["action"]["urgent_posts"] == []

        # Now add one genuinely new post after install boundary; only it is counted.
        _insert_post(led, 103, 1, install_ts + 600, install_ts + 610, "導入後の新着連絡")
        with led.db:
            assert initial_import_state.classify_tx(led, 1, [103], float(install_ts + 615)) == set()
        rows = followup_queue.new_message_rows(
            led.db, morning - 86400, morning, lambda _pid: True
        )
        assert [r["message_id"] for r in rows] == [103]
        parts_after = notify_digest.daily_parts(led.db, cfg, morning - 86400, morning)
        rendered_after = notify_digest.parts_text(parts_after, "plain")
        assert "新着 1件・緊急度高 0件" in rendered_after
    finally:
        led.close()


def test_new_message_rows_tolerates_minimal_stub_schema_and_non_json_metadata():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    try:
        db.executescript(
            """
            CREATE TABLE patients (project_id INTEGER PRIMARY KEY, is_archived INTEGER);
            CREATE TABLE messages (
                message_id INTEGER PRIMARY KEY,
                project_id INTEGER,
                profession TEXT,
                posted_at_ts INTEGER,
                first_seen REAL,
                body_state TEXT
            );
            INSERT INTO patients VALUES (1, 0);
            INSERT INTO messages VALUES (10, 1, '薬剤師', 1000, 1005.0, 'full');
            """
        )
        rows = followup_queue.new_message_rows(db, 900.0, 1100.0, lambda _pid: True)
        assert [r["message_id"] for r in rows] == [10]

        db.executescript(
            """
            CREATE TABLE message_metadata (
                message_id INTEGER,
                source TEXT,
                content TEXT,
                PRIMARY KEY (message_id, source)
            );
            INSERT INTO message_metadata VALUES (10, 'capture', 'not-json');
            """
        )
        rows = followup_queue.new_message_rows(db, 900.0, 1100.0, lambda _pid: True)
        assert [r["message_id"] for r in rows] == [10]
    finally:
        db.close()
