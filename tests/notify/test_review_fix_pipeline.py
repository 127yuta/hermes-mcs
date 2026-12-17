"""Synthetic check that the shared morning snapshot never counts initial-import history as new clinical posts."""
from __future__ import annotations

import json

from inference_version import CURRENT_VERSION, VERSION_KEY
import initial_import_state
from ledger import Ledger
import notify_morning_brief

MORNING = 1790809500.0  # 08:05 JST synthetic morning
INSTALL_TS = int(MORNING - 3600)


def _post_with_med_change(led: Ledger, mid: int, posted_ts: int, first_seen: float) -> None:
    led.db.execute(
        "INSERT INTO messages(message_id,project_id,sender_name,profession,organization,"
        "posted_at,posted_at_ts,body_text,content_hash,body_state,parent_id,first_seen) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (mid, 1, "合成 看護師", "看護師", "合成訪問看護", "2026-10-01T07:00:00+09:00", posted_ts,
         "合成錠を変更しました", f"{mid:064x}", "full", None, first_seen))
    led.db.execute(
        "INSERT INTO artifacts(kind,project_id,message_id,content,model,meta,created_at) "
        "VALUES('extract_llm',1,?,?,'test',?,?)",
        (mid, json.dumps({"meds": [{"drug": "合成錠", "action": "change", "subject": "patient"}]},
                         ensure_ascii=False),
         json.dumps({"hash": f"{mid:064x}", VERSION_KEY: CURRENT_VERSION}), first_seen))
    led.db.commit()


def test_morning_snapshot_clinical_counts_exclude_initial_import_history(tmp_path):
    led = Ledger(str(tmp_path / "ledger.db"))
    try:
        led.db.execute(
            "INSERT INTO patients(project_id,patient_name,station_name,is_archived) VALUES(1,?,?,0)",
            ("合成 太郎", "合成薬局"))
        with led.db:
            initial_import_state.start_tx(led, 1, INSTALL_TS, float(INSTALL_TS), boundary_source="server")
        _post_with_med_change(led, 101, INSTALL_TS - 7200, INSTALL_TS + 10)
        with led.db:
            assert initial_import_state.classify_tx(led, 1, [101], float(INSTALL_TS + 20)) == {101}

        # The morning brief (periodic summary) reads this snapshot directly, without the daily digest.
        snap = notify_morning_brief.snapshot(led.db, {}, MORNING - 86400, MORNING)
        assert snap["new_posts_24h"] == 0
        assert snap["periodic_bridge"]["counts"] == {} and snap["periodic_bridge"]["total_listed"] == 0

        _post_with_med_change(led, 103, INSTALL_TS + 600, INSTALL_TS + 610)
        with led.db:
            assert initial_import_state.classify_tx(led, 1, [103], float(INSTALL_TS + 615)) == set()
        snap = notify_morning_brief.snapshot(led.db, {}, MORNING - 86400, MORNING)
        assert snap["new_posts_24h"] == 1
        assert snap["periodic_bridge"]["total_listed"] == 1
    finally:
        led.close()
