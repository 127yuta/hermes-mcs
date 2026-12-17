"""Synthetic Day-0 care-board contracts before the first MCS collection snapshot or live ledger exists."""
from email.message import Message
from io import BytesIO
import json
import sqlite3
from types import SimpleNamespace

import pytest

import access_log
import homecare_api
import homecare_catalog
import homecare_links
import homecare_records
import homecare_sessions
import homecare_store
import ledger
import local_chat_homecare as hc
import mcs_local_chat as chat

TAILNET = "synthetic-day0.example-tail.ts.net"
LOGIN = "admin@example.invalid"


def _resident_call(server, method, path, body=None, *, cookie=None, login=LOGIN, csrf=None):
    obj = chat.ChatHandler.__new__(chat.ChatHandler)
    obj.server, obj.path, obj.headers, obj.serve_peer = server, path, Message(), True
    raw = b"" if body is None else json.dumps(body).encode()
    rows = [
        ("Host", TAILNET),
        ("Origin", f"https://{TAILNET}"),
        ("Sec-Fetch-Site", "same-origin"),
        ("Content-Type", "application/json"),
        ("Content-Length", str(len(raw))),
    ]
    if csrf is not None:
        rows.append(("X-MCS-CSRF", csrf))
    elif method == "POST" and cookie is not None:
        status, sess_raw = _resident_call(server, "GET", "/api/session", cookie=cookie, login=login)
        if status == 200:
            token = json.loads(sess_raw).get("csrf")
            if token:
                rows.append(("X-MCS-CSRF", token))
    if cookie is not None:
        rows.append(("Cookie", f"{hc.SESSION_COOKIE}={cookie}"))
    if login is not None:
        rows.append((chat.IDENTITY, login))
    for name, value in rows:
        obj.headers[name] = value
    obj.rfile = BytesIO(raw)
    sent = []
    obj._send = lambda *args: sent.append(args)
    obj.wfile = BytesIO()
    obj.send_response = lambda status: sent.append((status,))
    obj.send_header = lambda *_args: None
    obj.end_headers = lambda: None
    if method == "POST":
        obj.do_POST()
    else:
        obj.do_GET()
    if sent and len(sent[0]) == 1:
        return sent[0][0], obj.wfile.getvalue() or b"{}"
    return sent[0][0], (sent[0][1:] or (b"{}",))[0]


def _day0_env(tmp_path):
    registry = homecare_catalog.registry(("pharmacy",))
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    inbox = data_dir / "cmd"
    inbox.mkdir()
    cmd_int = data_dir / "cmd_int"
    cmd_int.mkdir()
    missing_snapshot = data_dir / "snapshots" / "ledger-snapshot.db"
    missing_live = data_dir / "ledger.db"
    homecare_path = data_dir / "homecare.db"
    db = homecare_store.connect(homecare_path, registry.modules)
    try:
        token = homecare_sessions.issue_enrollment(db, first_admin=True)
        cookie, staff = homecare_sessions.redeem(
            db, token, LOGIN, registry=registry, name="合成 管理者"
        )
    finally:
        db.close()
    server = SimpleNamespace(
        server_port=8765,
        token="synthetic-day0-capability",
        csrf="synthetic-day0-csrf",
        snapshot=missing_snapshot,
        allowed=None,
        homecare=homecare_path,
        homecare_registry=registry,
        route_settings=None,
        tailnet_host=TAILNET,
        cmd_int=cmd_int,
        access_log_dir=data_dir,
        command_inbox=inbox,
        live_ledger=missing_live,
        read_only=False,
        viewer_login=None,
        https_identity=None,
        denials=chat.DenialRecords(),
    )
    return SimpleNamespace(
        server=server,
        cookie=cookie,
        staff=staff,
        registry=registry,
        homecare_path=homecare_path,
        missing_snapshot=missing_snapshot,
        missing_live=missing_live,
        data_dir=data_dir,
    )


def test_day0_homecare_and_closing_carryover_work_before_first_snapshot(tmp_path):
    env = _day0_env(tmp_path)
    assert not env.missing_snapshot.exists()
    assert not env.missing_live.exists()

    # Missing path and broken symlink both return empty lists without touching sqlite.
    assert hc.mcs_patients(env.missing_snapshot, None) == []
    assert hc.mcs_patients(None, None) == []
    assert hc.mcs_activity(env.missing_snapshot, None) == []
    assert hc.mcs_activity(env.missing_snapshot, None, project_ids=[101]) == []
    assert hc.mcs_activity(env.missing_snapshot, None, project_ids=[]) == []
    assert hc.identity_candidates(env.missing_snapshot) == []

    dangling = tmp_path / "dangling-snapshot.db"
    dangling.symlink_to(env.missing_snapshot)
    assert hc.mcs_patients(dangling, None) == []
    assert hc.mcs_activity(dangling, None) == []

    # Pre-auth session response keeps its minimal contract; signed-in session exposes snapshot_ready=False.
    unauth_status, unauth_raw = _resident_call(env.server, "GET", "/api/session", cookie=None)
    assert unauth_status == 200
    assert json.loads(unauth_raw) == {"authenticated": False, "resident": True}

    sess_status, sess_raw = _resident_call(env.server, "GET", "/api/session", cookie=env.cookie)
    sess = json.loads(sess_raw)
    assert sess_status == 200 and sess["snapshot_ready"] is False

    # Register a new patient and exercise patient, sheet, scope, participation, and link-candidates routes.
    create_status, create_raw = _resident_call(
        env.server,
        "POST",
        "/api/hc/patient.create",
        {"values": {"name": "合成 初回患者", "kana": "ゴウセイ ショカイカンジャ", "phone": "000-0000-0000"}},
        cookie=env.cookie,
    )
    assert create_status == 200, create_raw
    patient_record = json.loads(create_raw)["record"]
    pid = patient_record["patient_id"]

    # Direct homecare_api reads with mcs_patients/mcs_activity wired to the missing snapshot.
    db = homecare_store.connect(env.homecare_path, env.registry.modules)
    try:
        for route, params in (
            ("scope", {"scope": "home"}),
            ("patient", {"patient": str(pid)}),
            ("sheet", {"patient": str(pid)}),
            ("participation", {}),
            ("link-candidates", {}),
        ):
            got = homecare_api.read(
                db,
                route,
                params,
                registry=env.registry,
                mcs_patients=lambda: hc.mcs_patients(env.missing_snapshot, None),
                mcs_activity=lambda project_ids=None: hc.mcs_activity(
                    env.missing_snapshot, None, project_ids
                ),
            )
            assert isinstance(got, dict), route
    finally:
        db.close()

    # HTTP resident endpoints under api/hc/* and Day-0 closing.carryover all succeed without 503.
    for path in (
        "/api/hc/scope?scope=home",
        f"/api/hc/patient?patient={pid}",
        f"/api/hc/sheet?patient={pid}",
        "/api/hc/participation",
        "/api/hc/link-candidates",
        "/api/hc/identity-candidates",
    ):
        status, raw = _resident_call(env.server, "GET", path, cookie=env.cookie)
        assert status == 200, (path, status, raw)

    update_status, update_raw = _resident_call(
        env.server,
        "POST",
        "/api/hc/patient.update",
        {
            "id": pid,
            "expected_version": patient_record["version"],
            "values": {"address": "合成市合成町1-1"},
        },
        cookie=env.cookie,
    )
    assert update_status == 200, update_raw
    assert json.loads(update_raw)["record"]["address"] == "合成市合成町1-1"

    carry_status, carry_raw = _resident_call(
        env.server, "GET", "/api/ops/closing.carryover", cookie=env.cookie
    )
    carry = json.loads(carry_raw)
    assert carry_status == 200
    assert carry["items"] == [] and carry["count"] == 0 and carry["snapshot_ready"] is False
    entries = [
        entry
        for entry in access_log.read(env.data_dir)
        if entry.get("kind") == "closing_carryover"
    ]
    assert len(entries) == 1 and entries[0]["outcome"] == "ok"

    # Snapshot-owned MCS timeline/directory endpoints still fail closed with 503 snapshot_unavailable.
    for mcs_path in ("/api/patients", "/api/followups", "/api/people"):
        m_status, m_raw = _resident_call(env.server, "GET", mcs_path, cookie=env.cookie)
        assert m_status == 503 and json.loads(m_raw) == {"error": "snapshot_unavailable"}


def test_corrupt_snapshot_or_corrupt_ledger_still_fails_closed(tmp_path):
    env = _day0_env(tmp_path)
    env.missing_snapshot.parent.mkdir(parents=True, exist_ok=True)
    env.missing_snapshot.write_bytes(b"corrupt-not-a-sqlite-file")

    with pytest.raises(sqlite3.Error):
        hc.mcs_patients(env.missing_snapshot, None)
    with pytest.raises(sqlite3.Error):
        hc.mcs_activity(env.missing_snapshot, None)
    with pytest.raises(sqlite3.Error):
        hc.mcs_activity(env.missing_snapshot, None, project_ids=[1])
    # An explicit empty project list needs no snapshot open at all.
    assert hc.mcs_activity(env.missing_snapshot, None, project_ids=[]) == []

    db = homecare_store.connect(env.homecare_path, env.registry.modules)
    try:
        pid = homecare_records.create(
            db,
            "patient",
            {"name": "合成 破損検証", "kana": "ゴウセイ ハソン", "phone": "000-0000-0000"},
            actor=env.staff["staff_id"],
            registry=env.registry,
        )["patient_id"]
        homecare_links.link(db, pid, 1, actor=env.staff["staff_id"])
    finally:
        db.close()

    for path in (
        "/api/hc/scope?scope=home",
        f"/api/hc/patient?patient={pid}",
        f"/api/hc/sheet?patient={pid}",
        "/api/hc/participation",
        "/api/hc/link-candidates",
    ):
        status, raw = _resident_call(env.server, "GET", path, cookie=env.cookie)
        assert status == 503 and json.loads(raw) == {"error": "storage_unavailable"}, path

    # Once a snapshot file exists (or live_ledger is corrupt / a broken symlink), carryover fails closed with 503.
    status, raw = _resident_call(env.server, "GET", "/api/ops/closing.carryover", cookie=env.cookie)
    assert status == 503 and json.loads(raw) == {"error": "closing_unavailable"}

    env.missing_snapshot.unlink()
    env.missing_live.write_bytes(b"corrupt-live-ledger")
    status, raw = _resident_call(env.server, "GET", "/api/ops/closing.carryover", cookie=env.cookie)
    assert status == 503 and json.loads(raw) == {"error": "closing_unavailable"}


def test_local_startup_missing_snapshot_and_localhost_host_header_guidance(tmp_path, capsys):
    missing = tmp_path / "no-snapshot-yet.db"
    with pytest.raises(SystemExit) as missing_exit:
        chat.main(["--snapshot", str(missing), "--all-patients"])
    assert missing_exit.value.code == 2
    err_missing = capsys.readouterr().err
    assert "初回収集のスナップショットがまだ作成されていません" in err_missing
    assert "mcs setup accounts" in err_missing
    assert "公開済みのスナップショットを開けないため、サーバーは起動していません。" in err_missing

    # An existing unpublished live ledger still reports the standard message without claiming Day-0 absence.
    live = tmp_path / "live.db"
    ledger.Ledger(str(live)).close()
    with pytest.raises(SystemExit) as live_exit:
        chat.main(["--snapshot", str(live), "--all-patients"])
    assert live_exit.value.code == 2
    err_live = capsys.readouterr().err
    assert "初回収集のスナップショットがまだ作成されていません" not in err_live
    assert "公開済みのスナップショットを開けないため、サーバーは起動していません。" in err_live

    # Local mode keeps the strict 127.0.0.1:PORT Host check while explaining localhost refusals without leaking token.
    obj = chat.ChatHandler.__new__(chat.ChatHandler)
    obj.server = SimpleNamespace(
        server_port=8765,
        token="secret-capability-token",
        snapshot="unused",
        allowed={1},
        tailnet_host=None,
        homecare=None,
    )
    obj.path = "/secret-capability-token/"
    obj.headers = Message()
    obj.headers["Host"] = "localhost:8765"
    sent = []
    obj._send = lambda *args: sent.append(args)
    obj.do_GET()
    assert sent[0][0] == 403
    guidance = sent[0][1].decode("utf-8")
    assert "127.0.0.1" in guidance and "localhost" in guidance
    assert "secret-capability-token" not in guidance


def _linked_patient(env):
    db = homecare_store.connect(env.homecare_path, env.registry.modules)
    try:
        pid = homecare_records.create(
            db,
            "patient",
            {"name": "合成 連携患者", "kana": "ゴウセイ レンケイ", "phone": "000-0000-0000"},
            actor=env.staff["staff_id"],
            registry=env.registry,
        )["patient_id"]
        homecare_links.link(db, pid, 1, actor=env.staff["staff_id"])
    finally:
        db.close()
    return pid


def test_publish_marker_name_matches_the_publisher():
    import maintenance

    assert hc.PUBLISH_MARKER == maintenance.SNAPSHOT_SIG_NAME


def test_snapshot_that_vanished_after_a_publish_fails_closed(tmp_path):
    env = _day0_env(tmp_path)
    pid = _linked_patient(env)
    marker = env.missing_snapshot.parent / hc.PUBLISH_MARKER
    marker.parent.mkdir(parents=True, exist_ok=True)

    # A failed first publish keeps only its retry note: still the first day.
    marker.write_text(json.dumps({"commands_retry": {"failed_at": 1.0}}), encoding="utf-8")
    assert hc.snapshot_unpublished(env.missing_snapshot) is True
    assert hc.mcs_patients(env.missing_snapshot, None) == []

    # A recorded publish without the copy is a fault, never an empty first day.
    marker.write_text(json.dumps({"sig": {}, "published_at": 1797000000.0}), encoding="utf-8")
    assert hc.snapshot_unpublished(env.missing_snapshot) is False
    with pytest.raises(sqlite3.Error):
        hc.mcs_patients(env.missing_snapshot, None)
    with pytest.raises(sqlite3.Error):
        hc.mcs_activity(env.missing_snapshot, None)
    with pytest.raises(sqlite3.Error):
        hc.identity_candidates(env.missing_snapshot)

    sess_status, sess_raw = _resident_call(env.server, "GET", "/api/session", cookie=env.cookie)
    assert sess_status == 200 and json.loads(sess_raw)["snapshot_ready"] is True
    for path in (
        "/api/hc/scope?scope=home",
        f"/api/hc/patient?patient={pid}",
        f"/api/hc/sheet?patient={pid}",
        "/api/hc/participation",
        "/api/hc/link-candidates",
    ):
        status, raw = _resident_call(env.server, "GET", path, cookie=env.cookie)
        assert status == 503 and json.loads(raw) == {"error": "storage_unavailable"}, path
    for path in ("/api/ops/closing.carryover", "/api/ops/closing.history"):
        status, raw = _resident_call(env.server, "GET", path, cookie=env.cookie)
        assert status == 503 and json.loads(raw) == {"error": "closing_unavailable"}, path

    # An unreadable marker is not evidence of the first day either.
    marker.write_text("{not json", encoding="utf-8")
    assert hc.snapshot_unpublished(env.missing_snapshot) is False


def test_closing_history_separates_first_day_from_a_ledger_fault(tmp_path):
    env = _day0_env(tmp_path)
    for path in ("/api/ops/closing.history", "/api/ops/closing.history?through=2026-01-02"):
        status, raw = _resident_call(env.server, "GET", path, cookie=env.cookie)
        assert status == 503 and json.loads(raw) == {"error": "closing_not_ready"}, path

    # The same first day with an unreadable live ledger is a fault the screen must show.
    env.missing_live.write_bytes(b"corrupt-live-ledger")
    status, raw = _resident_call(env.server, "GET", "/api/ops/closing.history", cookie=env.cookie)
    assert status == 503 and json.loads(raw) == {"error": "closing_unavailable"}
