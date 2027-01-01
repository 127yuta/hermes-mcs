"""Resident reads of system status and office statistics: counts only, unrestricted scope and audited."""
import json
import sqlite3
import time
from types import SimpleNamespace

import pytest

from local_chat_ops_testkit import call
from local_chat_ops_testkit import env as env  # noqa: F401


def test_cloud_budget_summary_distinguishes_automatic_defaults_and_explicit_caps():
    from local_chat_system import _cloud_budget_summary

    automatic = {"mode": "auto", "daily_cost_limit_usd": 40, "monthly_cost_limit_usd": 360,
                 "default_caps": ["daily_cost_limit_usd", "monthly_cost_limit_usd"], "usd_jpy": None}
    assert _cloud_budget_summary({}) == automatic
    assert _cloud_budget_summary({"cloud_llm": {}}) == automatic
    assert _cloud_budget_summary({"cloud_llm": {"mode": "off", "daily_cost_limit_usd": 0}}) == {
        **automatic, "mode": "off", "daily_cost_limit_usd": 0, "default_caps": ["monthly_cost_limit_usd"]}
    assert _cloud_budget_summary({"cloud_llm": {
        "mode": "on", "project_ids": [73], "daily_cost_limit_usd": 1.25, "monthly_cost_limit_usd": None}}) == {
        **automatic, "mode": "on", "daily_cost_limit_usd": 1.25, "monthly_cost_limit_usd": None, "default_caps": []}
    for broken in (None, {"mode": "private-value"}, {"daily_cost_limit_usd": False}):
        assert _cloud_budget_summary({"cloud_llm": broken}) == {"mode": "unknown"}


@pytest.mark.parametrize("block,delivers,record_only", [
    ({}, False, False),
    ({"enabled": False, "target": "discord:34567890"}, False, False),
    ({"enabled": True}, False, True),
    ({"enabled": True, "target": "slack:new"}, False, True),
    ({"enabled": True, "target": "discord:34567890"}, True, False),
    ({"enabled": True, "schedule": []}, False, False),
])
def test_summary_configuration_distinguishes_recording_from_delivery(tmp_path, block, delivers, record_only):
    import local_chat_system

    path = tmp_path / "config.json"
    path.write_text(json.dumps({"mcs_login_id": "synthetic", "notify_target": "off", "periodic_summary": block}))
    handler = SimpleNamespace(server=SimpleNamespace(config_path=path))
    status = local_chat_system._config_summary(handler)
    assert status["available"] is True
    assert status["periodic_summary"] is delivers
    assert status["periodic_summary_record_only"] is record_only
    assert "34567890" not in json.dumps(status)


def test_system_status_returns_counts_and_operational_lines_without_patient_names(env):
    now = time.time()
    (env.server.access_log_dir / "health.json").write_text(json.dumps({
        "at": now, "overall": "ok", "unread_at": now, "collection": "incomplete",
        "semantic_jobs": {"pending": 2, "oldest_age_s": 30},
        "extract_qc_jobs": {"pending": 1, "oldest_age_s": 20},
        "notify": {"pending": 3, "oldest_age_s": 10},
        "run": {"last_interrupt": {"status": "recorded", "reason": None, "detected_at": None, "count_24h": 0}},
        "backup": {"state": "disabled", "local": {"state": "missing"}}}))
    status, raw = call(env.server, "GET", "/api/ops/system.status", cookie=env.cookie)
    answer = json.loads(raw)
    assert status == 200
    assert answer["patients"] == {"total": 1, "not_complete": 1}
    assert answer["operation"]["queues"]["semantic_jobs"]["pending"] == 2
    assert answer["operation"]["queues"]["notify"]["pending"] == 3
    assert any("意味チェック" in line for line in answer["operation"]["lines"])
    assert "合成 花子" not in raw.decode() and "合成記録" not in raw.decode()
    assert len(answer["operation"]["lines"]) == len(set(answer["operation"]["lines"]))


def test_system_status_keeps_operation_records_when_the_snapshot_cannot_be_opened(env, tmp_path):
    now = time.time()
    (env.server.access_log_dir / "health.json").write_text(json.dumps({
        "at": now, "overall": "ok", "unread_at": now, "collection": "incomplete",
        "notify": {"pending": 3, "oldest_age_s": 10}}))
    env.server.snapshot = str(tmp_path / "not-published.db")
    status, raw = call(env.server, "GET", "/api/ops/system.status", cookie=env.cookie)
    answer = json.loads(raw)
    assert status == 200 and answer["snapshot_error"] == "snapshot_unavailable"
    assert "snapshot" not in answer and "patients" not in answer
    assert answer["operation"]["queues"]["notify"]["pending"] == 3
    assert "homecare_files" in answer


def test_system_status_homecare_file_counts(tmp_path, monkeypatch):
    import hashlib
    import homecare_catalog
    import homecare_store
    import local_backup
    import local_chat_system

    backups = tmp_path / "backups"
    monkeypatch.setattr(local_backup, "BACKUP_DIR", str(backups))
    monkeypatch.setattr(local_backup, "FILES_BACKUP_DIR", str(backups / "homecare_files"))
    monkeypatch.setattr(local_backup, "HOMECARE_DB", str(tmp_path / "missing.db"))

    handler = SimpleNamespace(server=SimpleNamespace(homecare=str(tmp_path / "missing.db")))
    assert local_chat_system._homecare_files(handler)["available"] is False

    registry = homecare_catalog.registry(["pharmacy"])
    homecare_db = tmp_path / "homecare.db"
    db = homecare_store.connect(homecare_db, registry.modules)
    db.close()
    files_root = tmp_path / "homecare_files"
    files_root.mkdir(mode=0o700)
    digest = hashlib.sha256(b"x").hexdigest()
    (files_root / digest).write_bytes(b"x")  # orphan: no ledger row names it

    handler = SimpleNamespace(server=SimpleNamespace(homecare=str(homecare_db)))
    info = local_chat_system._homecare_files(handler)
    assert info["available"] is True and info["orphan_content"] == 1
    assert info["missing_content"] == 0 and info["last_backup"] is None
    archived = backups / "homecare_files"
    archived.mkdir(parents=True, exist_ok=True)
    (archived / "unrelated.files").write_text("")
    (backups / "homecare-20261102.db").write_bytes(b"copy")
    (backups / "homecare-20261102.db.files").write_text("")
    (backups / "homecare-20261103.db").write_bytes(b"copy")
    (backups / "homecare-20261104.db").symlink_to(backups / "homecare-20261103.db")
    (backups / "homecare-20261103.db.files").symlink_to(backups / "homecare-20261102.db.files")
    info = local_chat_system._homecare_files(handler)
    assert info["days_with_content"] == 1 and info["last_backup"] == "20261103" and info["copy_state"] == "unverified"


def test_statistics_for_a_clinic_office_drop_the_pharmacy_stat_counts(env):
    """#2019: an office without the pharmacy module neither computes nor publishes pharmacy-business
    counts; an absent entry is not an observable zero, so the keys disappear entirely while the
    common counts keep their values."""
    import homecare_catalog

    status, raw = call(env.server, "GET", "/api/ops/statistics", cookie=env.cookie)
    assert status == 200
    pharmacy_counts = json.loads(raw)["counts"]
    # reinstall the office ledger as clinic-only: the registry and its database always move together
    import homecare_store

    registry = homecare_catalog.registry(("clinic",))
    clinic_db = env.server.homecare.parent / "homecare-clinic.db"
    import shutil

    shutil.copy(env.server.homecare, clinic_db)  # keep the redeemed staff session valid
    homecare_store.connect(clinic_db, registry.modules).close()
    env.server.homecare_registry = registry
    env.server.homecare = clinic_db
    status, raw = call(env.server, "GET", "/api/ops/statistics", cookie=env.cookie)
    assert status == 200
    clinic_counts = json.loads(raw)["counts"]
    for key in ("expiring", "periods", "no_follow", "last_7d", "last_14d", "last_30d", "window", "changes"):
        assert key in pharmacy_counts, key
        assert key not in clinic_counts, key
    for key in ("chat_posts", "open", "posts", "rooms"):
        assert clinic_counts.get(key) == pharmacy_counts.get(key), key


def test_statistics_rejects_restricted_sessions_and_returns_only_numbers(env):
    path = "/api/ops/statistics"
    status, raw = call(env.server, "GET", path, cookie=env.cookie)
    assert status == 200
    result = json.loads(raw)
    assert set(result) == {"snapshot", "counts", "coop_labels"}
    assert result["coop_labels"]["enrollment"] and result["coop_labels"]["unavailable"] and result["coop_labels"]["doc_missing"]
    assert result["counts"]["chat_posts"] == 0
    assert result["counts"]["stamp_observed"] == 0
    assert result["counts"]["coop_total"] == 0
    assert result["counts"]["open"] == 1
    assert all(v is None or type(v) in (int, float) for v in result["counts"].values())
    assert "合成 花子" not in raw.decode() and "合成記録" not in raw.decode()
    assert call(env.server, "GET", path + "?project=1", cookie=env.cookie)[0] == 400
    env.server.allowed = {1}
    assert call(env.server, "GET", path, cookie=env.cookie)[0] == 403


def test_statistics_period_endpoint_shape_permissions_and_favorites(env):
    path = "/api/ops/statistics.period?start=2026-12-01&end=2026-12-07"
    status, raw = call(env.server, "GET", path, cookie=env.cookie)
    assert status == 200
    result = json.loads(raw)
    assert set(result) == {"selected", "previous", "current", "choices", "favorites", "favorite_actors", "snapshot"}
    for report in (result["selected"], result["previous"], result["current"]):
        assert set(report) == {"start", "end", "sections", "series", "tables", "missing", "series_coverage", "unavailable"}
    assert result["selected"]["start"] == "2026-12-01" and result["selected"]["end"] == "2026-12-07"
    assert result["previous"]["end"] == "2026-11-30"
    assert result["favorites"] == []
    # The snapshot field is the meta object the shared api() helper generation-checks on every screen.
    assert sorted(result["snapshot"]) == ["generated_at", "generation_id"]
    # Only fixed labels, aggregate values and dates: no fixture name or post text reaches the payload.
    text = raw.decode()
    assert "合成 花子" not in text and "合成記録" not in text and "合成の依頼" not in text
    # The comparison mode shifts the whole window.
    status, raw = call(env.server, "GET", path + "&compare=year", cookie=env.cookie)
    assert status == 200
    assert json.loads(raw)["previous"]["start"] == "2025-12-01"
    # A malformed or incomplete query is a plain 400.
    for bad in ("/api/ops/statistics.period", path + "&compare=daily", path.replace("2026-12-01", "2026-13-01"),
                path + "&filter=patient"):
        assert call(env.server, "GET", bad, cookie=env.cookie)[0] == 400
    # The office report stays closed to room-restricted and to unauthenticated tailnet sessions.
    env.server.allowed = {1}
    assert call(env.server, "GET", path, cookie=env.cookie)[0] == 403
    env.server.allowed = None
    assert call(env.server, "GET", path)[0] == 403
    # Favorites are written through the ledger and shared back in the next report.
    status, raw = call(env.server, "POST", "/api/hc/statistics.favorite",
                       {"section": "訪問日別の実績", "favorite": True}, cookie=env.cookie)
    assert status == 200, raw
    status, raw = call(env.server, "GET", path, cookie=env.cookie)
    assert json.loads(raw)["favorites"] == ["訪問日別の実績"]
    status, raw = call(env.server, "POST", "/api/hc/statistics.favorite",
                       {"section": "訪問日別の実績", "favorite": "yes"}, cookie=env.cookie)
    assert status == 400 and json.loads(raw)["error"] == "invalid_fields"
    status, raw = call(env.server, "POST", "/api/hc/statistics.favorite",
                       {"section": "訪問日別の実績", "favorite": False}, cookie=env.cookie)
    assert status == 200
    status, raw = call(env.server, "GET", path, cookie=env.cookie)
    assert json.loads(raw)["favorites"] == []


def test_cooperation_statistics():
    import homecare_catalog
    import homecare_statistics

    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE pharmacy_cooperation_enrollments(status, contracted, patient_explained,
                                                       professions_explained, initial_document_delivered);
        INSERT INTO pharmacy_cooperation_enrollments VALUES('preparing',0,1,0,0),('ended',0,0,0,0);
        CREATE TABLE pharmacy_cooperation_cases(patient_id, status, urgency, settlement_status);
        INSERT INTO pharmacy_cooperation_cases VALUES(1,'accepted','high','unconfirmed'),
            (1,'reported','high','invoiced'),(2,'cancelled','high','unconfirmed');
    """)
    db.execute("PRAGMA query_only=ON")
    counts = homecare_statistics.office_counts(db, homecare_catalog.registry(["pharmacy"]))
    assert (counts["coop_total"], counts["coop_contract"], counts["coop_patient"]) == (2, 1, 0)
    assert (counts["cases_people"], counts["cases_total"], counts["cases_urgent"]) == (2, 3, 1)
    assert (counts["cases_invoiced"], counts["cases_unconfirmed"]) == (1, 0)
    db.close()


def test_cooperation_statistics_missing_tables_are_empty():
    import homecare_catalog
    import homecare_statistics

    db = sqlite3.connect(":memory:")
    assert homecare_statistics.office_counts(db, homecare_catalog.registry(["pharmacy"])) == {}
    db.close()


def test_system_status_requires_unrestricted_scope_and_audit(env):
    import access_log
    status, _raw = call(env.server, "GET", "/api/ops/system.status", cookie=env.cookie)
    assert status == 200
    entries = [e for e in access_log.read(env.server.access_log_dir) if e["kind"] == "system_status"]
    assert len(entries) == 1 and entries[0]["outcome"] == "ok"
    env.server.allowed = {1}
    assert call(env.server, "GET", "/api/ops/system.status", cookie=env.cookie)[0] == 403
    env.server.allowed = None
    blocker = env.server.access_log_dir / "blocked"
    blocker.write_text("synthetic")
    env.server.access_log_dir = blocker
    status, raw = call(env.server, "GET", "/api/ops/system.status", cookie=env.cookie)
    assert status == 503 and json.loads(raw) == {"error": "access_log_unavailable"}
