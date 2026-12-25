"""Synthetic resident service, requests and receipts shared by the resident-operation tests."""
from email.message import Message
from io import BytesIO
import json
from types import SimpleNamespace

import pytest

import ledger
import local_chat_homecare as hc
import mcs_local_chat as chat

TAILNET = "synthetic-mac.example-tail.ts.net"
IDENT = chat.IDENTITY
HASH1 = "ab" * 32
HASH2 = "cd" * 32


@pytest.fixture
def env(tmp_path):
    import homecare_store
    import homecare_catalog
    root = tmp_path
    live = root / "data" / "ledger.db"
    live.parent.mkdir()
    store = ledger.Ledger(str(live))
    with store.db:
        store.db.execute("INSERT INTO patients(project_id,patient_name,fetch_state) VALUES(1,'合成 花子','incomplete')")
        store.db.execute("INSERT INTO messages(message_id,project_id,sender_id,sender_name,posted_at_ts,"
                         "body_text,body_state,content_hash,first_seen) VALUES(100,1,7,'合成 看護師',1000,'合成記録','full',?,1000)",
                         (HASH1,))
        store.db.execute("INSERT INTO requests(project_id,source_message_id,source_hash,title,status,revision,"
                         "created_at,updated_at) VALUES(1,100,?,'合成の依頼','open',1,1000,1000)", (HASH1,))
        store.db.execute("INSERT INTO followup_items(item_id,source_key,kind,project_id,message_id,priority,"
                         "first_seen_at,last_seen_at,opened_at) VALUES(?,?,?,?,?,?,?,?,?)",
                         ("a" * 32, "own:100", "mention", 1, 100, 20, 1000, 1000, 1000))
    snapdir = root / "data" / "snapshots"
    snapshot = ledger.publish_snapshot(str(live), str(snapdir))
    store.close()
    inbox = root / "data" / "cmd"
    inbox.mkdir()
    cmd_int = root / "data" / "cmd_int"
    cmd_int.mkdir()
    homecare = root / "homecare.db"
    registry = homecare_catalog.registry(("pharmacy",))
    homecare_store.connect(homecare, registry.modules).close()
    server = SimpleNamespace(server_port=8765, token="cap", csrf="synthetic-csrf", snapshot=snapshot,
                             allowed=None, homecare=homecare, homecare_registry=registry, route_settings=None,
                             tailnet_host=TAILNET, cmd_int=cmd_int, access_log_dir=root / "data",
                             command_inbox=inbox, live_ledger=live, denials=chat.DenialRecords(),
                             mark_activity=lambda: None)
    import homecare_sessions
    db = homecare_store.connect(homecare, registry.modules)
    token = homecare_sessions.issue_enrollment(db, first_admin=True)
    session, staff = homecare_sessions.redeem(db, token, "nurse@example.invalid", registry=registry, name="合成 薬剤師")
    db.close()
    return SimpleNamespace(server=server, cookie=session, staff=staff, inbox=inbox, cmd_int=cmd_int, live=live, snapshot=snapshot)


def call(server, method, path, body=None, cookie=None, login="nurse@example.invalid", capability=False, csrf=None):
    obj = chat.ChatHandler.__new__(chat.ChatHandler)
    obj.server, obj.path, obj.headers, obj.serve_peer = server, path, Message(), True
    data = b"" if body is None else json.dumps(body).encode()
    host = "127.0.0.1:8765" if capability else TAILNET
    rows = [("Host", host), ("Origin", f"http://{host}" if capability else "https://" + TAILNET),
            ("Sec-Fetch-Site", "same-origin"),
            ("Content-Type", "application/json"), ("Content-Length", str(len(data)))]
    if csrf is not None:
        rows.append(("X-MCS-CSRF", csrf))
    elif capability:
        rows.append(("X-MCS-CSRF", server.csrf))
    elif method == "POST" and cookie:
        code, raw = call(server, "GET", "/api/session", cookie=cookie, login=login)
        if code == 200 and (csrf := json.loads(raw).get("csrf")):
            rows.append(("X-MCS-CSRF", csrf))
    if cookie is not None:
        rows.append(("Cookie", f"{hc.SESSION_COOKIE}={cookie}"))
    for name, value in rows + ([(IDENT, login)] if login else []):
        obj.headers[name] = value
    obj.rfile = BytesIO(data)
    results = []
    obj._send = lambda *args: results.append(args)
    obj.wfile = BytesIO()
    obj.send_response = lambda status: results.append((status,))
    obj.send_header = lambda *a: None
    obj.end_headers = lambda: None
    obj.do_POST() if method == "POST" else obj.do_GET()
    if results and len(results[0]) == 1:
        return results[0][0], obj.wfile.getvalue() or b"{}"
    return results[0][0], (results[0][1:] or (b"{}",))[0]


CREATE = {"action": "create", "project_id": 1, "source_message_id": 100,
          "title": "合成タイトル", "reason": "合成の理由"}


def preview(env, body=CREATE, **kw):
    kw.setdefault("cookie", env.cookie)
    return call(env.server, "POST", "/api/ops/request.preview", body, **kw)
