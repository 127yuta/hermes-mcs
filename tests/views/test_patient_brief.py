"""Synthetic visit-sheet reads: scoped, read-only, one snapshot."""
import hashlib
import json
from datetime import datetime
from pathlib import Path

import pytest

import mcs_view
import patient_brief
from common_testkit import ledger_fixture
from test_local_chat import snapshot as snapshot  # noqa: F401 - shared synthetic snapshot fixture


led = ledger_fixture(patients=(1, 2))


def _brief(snapshot, **kwargs):
    view = mcs_view.View(snapshot)
    try:
        return patient_brief.visit_brief(view, 1, cfg={}, **kwargs)
    finally:
        view.close()


def test_brief_has_every_visit_section_scoped_to_the_patient(snapshot):
    before = hashlib.sha256(Path(snapshot).read_bytes()).digest()
    brief = _brief(snapshot)
    assert [s["key"] for s in brief["sections"]] == list(patient_brief.VISIT_SECTIONS)
    assert all(s["title"] for s in brief["sections"])
    assert all(set(item) <= set(patient_brief.ITEM_KEYS) for s in brief["sections"] for item in s["items"])
    assert brief["signals"]["key"] == "signals" and brief["read_only"] is True
    text = json.dumps(brief, ensure_ascii=False)
    assert "非対象" not in text and "合成疾患123" not in text  # another patient's facts never leak
    assert hashlib.sha256(Path(snapshot).read_bytes()).digest() == before


def test_since_the_previous_visit_is_used_for_changes(snapshot):
    brief = _brief(snapshot, since=0, sections=("changes",))
    assert brief["since"] == 0 and [s["key"] for s in brief["sections"]] == ["changes"]


@pytest.mark.parametrize("kwargs", [{"since": -1}, {"since": True}, {"sections": ("measurements",)},
                                    {"sections": ("unknown",)}, {"role": "nope"}])
def test_arguments_are_strict(snapshot, kwargs):
    with pytest.raises(ValueError):
        _brief(snapshot, **kwargs)


def test_unknown_patient_is_refused(snapshot):
    view = mcs_view.View(snapshot)
    try:
        with pytest.raises(ValueError, match="unknown_project"):
            patient_brief.visit_brief(view, 99, cfg={})
    finally:
        view.close()


def test_signals_without_a_completed_run_do_not_claim_none(snapshot):
    signals = _brief(snapshot)["signals"]
    assert signals["items"] == []
    assert signals["empty"] == "確認できた範囲では該当なし。"
    assert signals["notes"] == ["判定完了は未確認です。"]


def test_unreadable_signals_keep_the_limit_visible_even_after_a_run(monkeypatch):
    import mcs_signals

    found = {"items": [], "pipeline_last_run_at": 1.0, "errors": ["signal_state_corrupt"], "truncated": False}
    monkeypatch.setattr(mcs_signals, "current_open", lambda *args, **kwargs: found)
    partial = patient_brief.open_signals(None, 1)
    assert partial["empty"] == "確認できた範囲では該当なし。"
    assert partial["notes"] == ["一部のシグナルの状態を読み取れません。"]
    found["errors"] = []
    observed = patient_brief.open_signals(None, 1)
    assert observed["empty"] == "未解消シグナルなし。"
    assert not observed["notes"]


def test_open_signals_keep_citation_ids_and_notes_without_reading_posts(led):
    def add(key, at, evidence, *, pid=1, state="open"):
        led.artifact_add_tx("signal_v1", json.dumps({
            "project_id": pid, "state": state, "type": "request_overdue",
            "detected_at": at, "note": key, "evidence": evidence}), project_id=pid, meta={"key": key})

    with led.db:
        add("old", 1, {})
        add("invalid", 2, {"message_id": 2**63})
        add("single", 3, {"message_id": 31})
        add("discharge", 4, {"message_ids": [True], "discharge_message_id": 41, "message_id": 42})
        add("many", 5, {"message_ids": [51, 52], "discharge_message_id": 53})
        add("closed", 6, {"message_id": 61})
        add("closed", 6, {"message_id": 61}, state="resolved")
        add("other", 7, {"message_id": 71}, pid=2)
        led.artifact_add_tx("signal_v1", "{", project_id=1, meta={"key": "broken"})

    # The cited posts have not been fetched. Their IDs still belong on the card.
    queries = []
    led.db.set_trace_callback(queries.append)
    try:
        card = patient_brief.open_signals(led.db, 1, limit=4)
    finally:
        led.db.set_trace_callback(None)
    assert not any("messages" in sql.lower() for sql in queries)
    assert [(item["text"], item["message_id"]) for item in card["items"]] == [
        ("many", 52), ("discharge", 41), ("single", 31), ("invalid", None)]
    assert all(item["group"] == "期限超過" and item["quotes"] is None for item in card["items"])
    assert card["notes"] == ["判定完了は未確認です。判定済みの分を表示しています。",
                             "新しい順に4件を表示（全5件）。", "一部のシグナルの状態を読み取れません。"]


def test_visit_signal_pages_keep_older_posts_in_their_authorized_rooms(led, tmp_path, monkeypatch):
    import ledger
    import local_chat_homecare
    import mcs_util

    monkeypatch.setattr(mcs_util, "load_config", lambda: {})
    with led.db:
        for pid, kind, count in ((1, "medical", 101), (2, "patient", 51)):
            led.db.execute("UPDATE patients SET patient_name='合成', project_type=?, karte_id=71, "
                           "is_archived=0, fetch_state='complete' WHERE project_id=?", (kind, pid))
            for i in range(1, count + 1):
                mid = pid * 1000 + i
                led.artifact_add_tx("signal_v1", json.dumps({
                    "project_id": pid, "state": "open", "type": "request_overdue",
                    "detected_at": 1000 - i, "evidence": {"message_id": mid}}),
                    project_id=pid, meta={"key": str(mid)})
        led.db.execute("INSERT INTO messages(message_id,project_id,posted_at_ts,body_text,body_state,content_hash) "
                       "VALUES(2051,2,949,'合成の原文','full','source')")
    snapshot = ledger.publish_snapshot(str(tmp_path / "ledger.db"), str(tmp_path / "snapshots"))
    pair = {"project_id": 1, "project_ids": [1, 2], "since": 2000}
    with local_chat_homecare.sheet_reader(snapshot, {1, 2})([1, 2]) as (_, render):
        first = next(card for card in render(pair)["sections"] if card["key"] == "signals")
        pages = [first, *(render(pair, section="signals", page=p)["panel"] for p in (1, 2))]
        assert [(p["page"], p["pages"], p["total"], p["shown"], p["more"]) for p in pages] == [
            (0, 3, 152, 100, 52), (1, 3, 152, 51, 1), (2, 3, 152, 1, 0)]
        for pid, count in ((1, 101), (2, 51)):
            assert [r["message_id"] for p in pages for r in p["items"] if r["project_id"] == pid] == [
                pid * 1000 + i for i in range(1, count + 1)]
        source = render(pair, part="evidence", source=2, message=2051)["message"]
        assert (source["project_id"], source["body_text"]) == (2, "合成の原文")
    with local_chat_homecare.sheet_reader(snapshot, {2})([2]) as (_, render):
        single = {"project_id": 2, "since": 2000}
        first = next(card for card in render(single)["sections"] if card["key"] == "signals")
        assert (first["total"], first["shown"], first["more"], first["pages"]) == (51, 50, 1, 2)
        last = render(single, section="signals", page=1)["panel"]
        assert [item["message_id"] for item in last["items"]] == [2051]
        assert (last["page"], last["total"], last["more"]) == (1, 51, 0)
        with pytest.raises(ValueError, match="project_not_allowed"):
            render(pair, section="signals", page=1)


def test_the_brief_reads_the_patients_evidence_once_for_every_section(snapshot, monkeypatch):
    import patient_context_view
    calls = []
    real = patient_context_view.evidence
    monkeypatch.setattr(patient_context_view, "evidence",
                        lambda db, pid, *, cfg=None: calls.append(pid) or real(db, pid, cfg=cfg))
    brief = _brief(snapshot)
    assert calls == [1]
    # The same sections as each card reading its own evidence.
    view = mcs_view.View(snapshot)
    try:
        now = view.meta["generated_at"]
        alone = [patient_brief.section(view.db, 1, key, cfg={}, now=now) for key in patient_brief.VISIT_SECTIONS]
    finally:
        view.close()
    assert brief["sections"] == alone and len(calls) == 1 + len(patient_brief.VISIT_SECTIONS)
    # A refused argument reads nothing.
    with pytest.raises(ValueError):
        _brief(snapshot, sections=("changes", "unknown"))
    assert len(calls) == 1 + len(patient_brief.VISIT_SECTIONS)


def test_the_brief_reads_the_replies_and_care_events_once_for_every_section(snapshot, monkeypatch):
    import patient_context_view
    calls = {"replies": [], "care_events": []}
    real = {name: getattr(patient_context_view, name) for name in calls}
    monkeypatch.setattr(patient_context_view, "replies",
                        lambda db, pid: calls["replies"].append(pid) or real["replies"](db, pid))
    monkeypatch.setattr(patient_context_view, "care_events",
                        lambda db, pid, *, cfg=None: calls["care_events"].append(pid) or real["care_events"](db, pid, cfg=cfg))
    brief = _brief(snapshot)
    # 訪問前の確認 and 連絡・返答の確認 share one replies reading; 訪問前の確認 and 全体像 one care-events reading.
    assert calls == {"replies": [1], "care_events": [1]}
    view = mcs_view.View(snapshot)
    try:
        now = view.meta["generated_at"]
        alone = [patient_brief.section(view.db, 1, key, cfg={}, now=now) for key in patient_brief.VISIT_SECTIONS]
    finally:
        view.close()
    assert brief["sections"] == alone
    assert calls == {"replies": [1, 1, 1], "care_events": [1, 1, 1]}


def test_every_section_and_the_signals_say_how_many_rows_there_are_and_are_shown(snapshot):
    brief = _brief(snapshot)
    for card in (*brief["sections"], brief["signals"]):
        assert card["shown"] == len(card["items"]) <= card["total"]


def test_a_later_page_keeps_the_count_of_the_whole_section(snapshot):
    import local_chat_view

    view = mcs_view.View(snapshot)
    try:
        for key in ("changes", "signals"):
            panel = local_chat_view.panel(view, {1}, 1, key)["panel"]
            assert panel["shown"] == len(panel["items"]) <= panel["total"]
    finally:
        view.close()


def test_requests_carry_the_post_time_that_splits_them_at_the_last_visit(tmp_path):
    import ledger
    from extract_testkit import _hash, _message
    from inference_version import CURRENT_VERSION, VERSION_KEY

    posted = {1: "2026-01-10T09:00:00+09:00", 2: "2026-01-10T11:00:00+09:00"}
    since = datetime.fromisoformat("2026-01-10T10:00:00+09:00").timestamp()
    store = ledger.Ledger(str(tmp_path / "ledger.db"))
    try:
        for mid, at in posted.items():
            store.save_messages([_message(mid, body=f"合成依頼{mid}をお願いします。", posted_at=at)])
            store.artifact_add("extract_v1", json.dumps({"requests": [{"kind": "rule", "ctx": f"合成依頼{mid}"}]}),
                               project_id=1, message_id=mid, meta={"hash": _hash(store, mid), VERSION_KEY: CURRENT_VERSION})
        rows = patient_brief.section(store.db, 1, "replies", cfg={}, now=since + 86400, since=since)["items"]
    finally:
        store.close()
    times = {row["message_id"]: row["posted_at_ts"] for row in rows}
    assert times == {mid: datetime.fromisoformat(at).timestamp() for mid, at in posted.items()}
    assert times[1] < since < times[2]


def test_verified_guidance_label_stays_with_the_reader_across_pages(led, tmp_path, monkeypatch):
    import ledger
    import local_chat_homecare
    import mcs_util

    monkeypatch.setattr(mcs_util, "load_config", lambda: {})
    # One change between visits, then more than a full page after the delivery. Patient 2 is out of scope.
    with led.db:
        for mid in range(1, 36):
            at = 1768006900 if mid == 1 else 1768454500
            led.db.execute("INSERT INTO messages(message_id,project_id,posted_at_ts,body_state,content_hash) "
                           "VALUES(?,?,?,'deleted','gone')", (mid, 2 if mid == 35 else 1, at - 2))
            led.db.executemany("INSERT INTO message_revisions(message_id,seq,content_hash,prev_content_hash,"
                               "body_state,observed_at) VALUES(?,?,?,?,?,?)",
                               [(mid, 1, "a", None, "full", at - 1), (mid, 2, "gone", "a", "deleted", at)])
    snapshot = ledger.publish_snapshot(str(tmp_path / "ledger.db"), str(tmp_path / "snapshots"))
    with local_chat_homecare.sheet_reader(snapshot, {1})([1]) as (_, render):
        for guided, since, label in ((True, 1768006800, "前回の指導記録"), (False, 1768454400, "前回の訪問")):
            link = {"project_id": 1, "since": since, "from_guidance": guided}
            initial = render(link)
            first = next(card for card in initial["sections"] if card["key"] == "changes")
            following = render(link, section="changes", page=1)
            returned = render(link)
            assert initial["since"] == returned["since"] == since
            assert initial["snapshot"] == following["snapshot"] == returned["snapshot"]
            expected = next(line for line in first["head"] if line.startswith(label + ": "))
            assert expected in following["panel"]["head"]
            assert expected in next(card for card in returned["sections"] if card["key"] == "changes")["head"]
            assert first["total"] == following["panel"]["total"] == (34 if guided else 33)
            assert following["panel"]["page"] == 1 and following["panel"]["items"]
            ids = {row["message_id"] for row in first["items"]}
            assert ids.isdisjoint(row["message_id"] for row in following["panel"]["items"])
            assert first == next(card for card in returned["sections"] if card["key"] == "changes")


def test_the_visit_sheet_builds_the_same_now_only_when_enabled(snapshot, monkeypatch):
    import patient_state_now

    plain = _brief(snapshot)
    assert "now" not in plain
    monkeypatch.setattr(patient_state_now, "PATIENT_NOW_ENABLED", True)
    brief = _brief(snapshot)
    view = mcs_view.View(snapshot)
    try:
        panel = patient_brief.section(view.db, 1, "states", cfg={}, now=view.meta["generated_at"])
    finally:
        view.close()
    now = brief.pop("now")
    assert brief == plain and now == panel["now"]
    assert set(now) == {"version", "basis", "status", "rows", "attention", "pending", "plans", "sources"}
