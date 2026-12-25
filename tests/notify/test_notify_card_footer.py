"""Synthetic card footer contracts for shared local links."""

import ledger
from notify_card_footer import _footer


def test_thread_card_link_is_optional_and_carries_no_patient_values(tmp_path):
    store = ledger.Ledger(str(tmp_path / "ledger.db"))
    try:
        with store.db:
            store.db.execute("INSERT INTO patients(project_id,patient_name,fetch_state) VALUES(1,'合成 花子','complete')")
            store.db.execute("INSERT INTO followup_items(item_id,source_key,kind,project_id,message_id,priority,first_seen_at,last_seen_at,opened_at) VALUES(?,?,?,?,?,?,?,?,?)",
                             ("c" * 32, "urgent:123", "urgent", 1, 123, 3, 1.0, 1.0, 1.0))
        card = {"card_id": "card-1", "kind": "thread", "project_id": 1, "root_message_id": 123,
                "delivery_state": "active", "thread_state": "open"}
        cfg = {"remote_access": {"tailnet_host": "mac-mini.example.ts.net"},
               "notify": {"card_local_link": True}}
        footer, _toggles = _footer(store.db, card, [123], 1, stamp_details=True, cfg=cfg)
        text = "\n".join(item["text"] for item in footer)
        assert "まちそいで開く: https://mac-mini.example.ts.net/#item=" + "c" * 32 in text
        assert "合成 花子" not in text
        assert "#item=123" not in text
        direct = {**cfg["remote_access"], "viewer": "personal", "https_identity": "f" * 64}
        footer, _toggles = _footer(store.db, card, [123], 1, stamp_details=True, cfg={**cfg, "remote_access": direct})
        assert any("まちそいで開く: https://mac-mini.example.ts.net:8443/#item=" + "c" * 32 in item["text"]
                   for item in footer)
        store.db.execute("UPDATE followup_items SET item_id=?", ("g" * 32,))
        footer, _toggles = _footer(store.db, card, [123], 1, stamp_details=True, cfg=cfg)
        assert not any("まちそいで開く" in item["text"] or "#item=" in item["text"] for item in footer)
        store.db.execute("UPDATE followup_items SET item_id=?", ("c" * 32,))
        footer, _toggles = _footer(store.db, card, [123], 1, stamp_details=True,
                                   cfg={"remote_access": cfg["remote_access"]})
        assert not any("まちそいで開く" in item["text"] or "#item=" in item["text"] for item in footer)
        footer, _toggles = _footer(store.db, card, [123, 124], 1, stamp_details=True, cfg=cfg)
        assert not any("まちそいで開く" in item["text"] or "#item=" in item["text"] for item in footer)
    finally:
        store.close()


def test_round_confirmation_appears_on_card_footer(tmp_path, monkeypatch):
    store = ledger.Ledger(str(tmp_path / "ledger.db"))
    try:
        with store.db:
            store.db.execute("INSERT INTO patients(project_id,patient_name,fetch_state) VALUES(1,'合成 花子','complete')")
            store.db.execute(
                "INSERT INTO round_confirmations(message_id,project_id,actor,state,command_id,at) "
                "VALUES(123,1,'homecare:7','confirmed','12345678-1234-4234-8234-123456789abc',100)")
        card = {"card_id": "card-1", "kind": "thread", "project_id": 1, "root_message_id": 123,
                "delivery_state": "active", "thread_state": "open"}
        import notify_homecare
        monkeypatch.setattr(notify_homecare, "read", lambda query, default=None: [(7, "合成 職員")])
        footer, _toggles = _footer(store.db, card, [123], 1, stamp_details=True, cfg={})
        text = "\n".join(item["text"] for item in footer)
        assert "画面の記録 — 確認: 合成 職員 01-01 09:01" in text
        monkeypatch.setattr(notify_homecare, "read", lambda query, default=None: [])
        footer, _toggles = _footer(store.db, card, [123], 1, stamp_details=True, cfg={})
        text = "\n".join(item["text"] for item in footer)
        assert "画面の記録 — 確認: 在宅の職員 01-01 09:01" in text
    finally:
        store.close()


def test_shared_records_use_a_fixed_order_and_label_signal_dismissal(tmp_path, monkeypatch):
    import json
    store = ledger.Ledger(str(tmp_path / "ledger.db"))
    try:
        with store.db:
            store.db.execute("INSERT INTO patients(project_id,patient_name,fetch_state) VALUES(1,'合成 花子','complete')")
            for n, (state, at) in enumerate((("external_done", 300), ("assigned", 200), ("confirmed", 100))):
                store.db.execute(
                    "INSERT INTO round_confirmations(message_id,project_id,actor,state,command_id,at) "
                    "VALUES(123,1,'homecare:7',?,?,?)",
                    (state, f"12345678-1234-4234-8234-12345678900{n}", at))
        from notify_testkit import _msg
        _msg(store, 123, body="合成の本文", ts=50)
        store.artifact_add("signal_v1", json.dumps({"state": "dismissed", "dismissed_by": "homecare:7",
                                                    "dismissed_at": 400}),
                           project_id=1, message_id=123, meta={"key": "synthetic-signal"})
        card = {"card_id": "card-1", "kind": "thread", "project_id": 1, "root_message_id": 123,
                "delivery_state": "active", "thread_state": "open"}
        import notify_homecare
        monkeypatch.setattr(notify_homecare, "read", lambda query, default=None: [(7, "合成 職員")])
        footer, _toggles = _footer(store.db, card, [123], 1, stamp_details=True, cfg={})
        line = next(line for item in footer for line in item["text"].split("\n") if line.startswith("画面の記録"))
        assert line == ("画面の記録 — 確認: 合成 職員 01-01 09:01 · 担当: 合成 職員 01-01 09:03"
                        " · MCSの外で対応: 合成 職員 01-01 09:05 · アラート却下: 合成 職員 01-01 09:06")
    finally:
        store.close()


def test_footer_batches_local_evidence_without_scanning_delivery_history(tmp_path):
    import json
    import confirmation_view

    store = ledger.Ledger(str(tmp_path / "ledger.db"))
    try:
        db = store.db
        with db:
            db.execute("INSERT INTO patients(project_id,patient_name,fetch_state) VALUES(1,'合成','complete')")
            db.execute("INSERT INTO messages(message_id,project_id,posted_at_ts) VALUES(123,1,50),(124,1,60)")
            db.executemany(
                "INSERT INTO round_confirmations(message_id,project_id,actor,state,command_id,at,withdrawn_at) "
                "VALUES(?,1,'slack:team:U01','confirmed',?,?,?)",
                [(123, "round-1", 110, None), (124, "round-2", 220, 230)])
            db.executemany(
                "INSERT INTO artifacts(kind,project_id,message_id,content,model,meta,created_at) "
                "VALUES('signal_v1',1,?,?,'human',?,?)",
                [(mid, json.dumps({"state": state, "dismissed_by": "slack:team:U02"}),
                  json.dumps({"key": "shared-signal"}), at) for mid, state, at in
                 ((123, "dismissed", 120), (124, "open", 240))])
        shown = [123, 124]
        expected = {mid: [r for r in confirmation_view.confirmations(db, [mid], as_of=300)[mid]
                          if r["source"] in ("local_round", "outside")] for mid in shown}
        assert [r["source"] for r in expected[123]] == ["local_round", "outside"]
        assert expected[124] == []
        assert confirmation_view.shared_records(db, shown, as_of=300) == expected
        assert len(confirmation_view.shared_records(db, shown, as_of=225)[124]) == 1
        card = {"card_id": "card-1", "kind": "thread", "project_id": 1, "root_message_id": 123,
                "delivery_state": "active", "thread_state": "open"}
        statements = []
        db.set_trace_callback(statements.append)
        try:
            footer, _ = _footer(db, card, shown, 1, stamp_details=True, cfg={})
        finally:
            db.set_trace_callback(None)
        text = "\n".join(item["text"] for item in footer)
        assert "アラート却下" in text and "確認:" in text
        assert not any("json_each(m.shown)" in sql for sql in statements)
        assert sum("FROM round_confirmations" in sql for sql in statements) == 1
    finally:
        store.close()


def test_renamed_screen_link_keeps_the_stored_card_fingerprint():
    import notify_render

    def fingerprint(text):
        return notify_render.content_fingerprint(
            {"containers": [], "footer": [{"type": "text", "text": text}], "shown": [1], "page": 1})

    link = "https://mac-mini.example.ts.net/#item=" + "c" * 32
    assert fingerprint("まちそいで開く: " + link) == fingerprint("ケアボードで開く: " + link)
    assert fingerprint("まちそいで開く: " + link) != fingerprint("まちそいで開く: " + link[:-1] + "d")
