"""取込の健全さ（#689）— 完全合成。"""
from datetime import date, timedelta

import homecare_intake_health as ih

TODAY = date(2026, 6, 3)


def test_disabled_environment_no_notices():
    found = ih.health([{"name": "nsips", "enabled": False, "last_success_at": None}], TODAY)
    assert found["intakes"][0]["notices"] == [] and found["intakes"][0]["disabled"] is True


def test_job_stopped_vs_no_files_distinguished():
    stopped = ih.health([{"name": "x", "enabled": True, "last_success_at": TODAY - timedelta(days=3),
                          "job_heartbeats": set()}], TODAY)
    kinds = [n["kind"] for n in stopped["intakes"][0]["notices"]]
    assert "job_stopped" in kinds
    running = ih.health([{"name": "x", "enabled": True, "last_success_at": TODAY - timedelta(days=3),
                          "job_heartbeats": {TODAY}}], TODAY)
    kinds2 = [n["kind"] for n in running["intakes"][0]["notices"]]
    assert "no_files" in kinds2 and "job_stopped" not in kinds2


def test_volume_drop_excludes_holidays_and_warmup():
    counts = {}
    for w in range(1, 5):
        d = TODAY - timedelta(weeks=w)
        counts[d] = 10
    counts[TODAY] = 1  # 急に減った
    found = ih.health([{"name": "x", "enabled": True, "last_success_at": TODAY,
                        "job_heartbeats": {TODAY}, "daily_counts": counts}], TODAY)
    kinds = [n["kind"] for n in found["intakes"][0]["notices"]]
    assert "volume_drop" in kinds
    # 連休は比べる対象から外す → 出ない
    found2 = ih.health([{"name": "x", "enabled": True, "last_success_at": TODAY,
                         "job_heartbeats": {TODAY}, "daily_counts": counts}], TODAY,
                       vacations=[TODAY - timedelta(weeks=w) for w in range(1, 5)])
    kinds2 = [n["kind"] for n in found2["intakes"][0]["notices"]]
    assert "volume_drop" not in kinds2


def test_unparseable_and_backlog():
    intake = {"name": "x", "enabled": True, "last_success_at": TODAY, "job_heartbeats": {TODAY},
              "total_records": 100, "unparseable": {"bad_format": 25},
              "waiting": [{"days": 8}, {"days": 2}]}
    found = ih.health([intake], TODAY)
    kinds = {n["kind"]: n for n in found["intakes"][0]["notices"]}
    assert "unparseable_rise" in kinds and kinds["unparseable_rise"]["by_code"] == {"bad_format": 25}
    assert "backlog" in kinds and kinds["backlog"]["count"] == 1  # 決めた日数を超えるものだけ


def test_no_names_in_wording():
    intake = {"name": "x", "enabled": True, "last_success_at": None}
    found = ih.health([intake], TODAY)
    for notice in found["intakes"][0]["notices"]:
        assert ih.wording_is_clean(notice)


def test_received_until(db):
    db.execute("INSERT INTO import_batches(source, filename, content_hash, byte_size, parser, record_count,"
               " duplicate_count, state, hold_reason, received_at) VALUES('nsips','','h1',10,'',3,0,'parsed','',1000)")
    db.execute("INSERT INTO import_batches(source, filename, content_hash, byte_size, parser, record_count,"
               " duplicate_count, state, hold_reason, received_at) VALUES('nsips','','h2',10,'',3,0,'parsed','',2000)")
    db.commit()
    found = ih.received_until(db, "nsips")
    assert found["received_until"] == 2000
    assert "確かめられない" in found["note"]
