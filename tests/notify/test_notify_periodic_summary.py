"""🗒 まとめ配信 — one record per configured slot, each post reported once,
built from stored extraction only, sent to its own channel. Synthetic temp ledger only."""
from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest

import mcs_config
import notify_flush
import notify_sender
import notify_periodic_summary as summary
from notify_testkit import _at, _llm_extract, _patient, led
from semantic_send_gate import DeferredSend, StaleSend
from periodic_summary_testkit import DAY, ON, T, _events, _post, _records, _text

__all__ = ["led"]


def test_once_per_slot_into_the_dedicated_channel_only(led):
    assert summary.maybe_issue(led, ON, now=_at(DAY, 7, 0)) == 0
    assert summary.maybe_issue(led, {**ON, "periodic_summary": {"target": "discord:2"}}, now=T) == 0
    assert summary.maybe_issue(led, ON, now=T) == 1
    assert summary.maybe_issue(led, ON, now=T + 600) == 0
    [record] = _records(led)
    assert record["slot"] == "2026-10-01T12:00:00+09:00"
    assert (record["since"], record["until"]) == (T - 3600, T)
    assert record["total"] == 0 and _events(led) == []
    assert notify_sender.target(ON, "periodic_summary") == "discord:2"
    assert notify_sender.target(ON, "new_messages") == "discord:1"


def test_a_slot_with_a_post_is_queued_to_the_dedicated_channel_only(led):
    _patient(led)
    _post(led, 100, T - 600, facts={"summary": "残薬の確認", "meds": [{"name": "合成薬A"}]})
    assert summary.maybe_issue(led, ON, now=T) == 1
    [ev] = _events(led)
    assert ev["route"] == "text" and ev["project_id"] is None
    assert "新着 1件" in _text(led) and "残薬の確認" in _text(led)
    assert "12:03以降は次回（13:00）" in _text(led)
    assert notify_sender.target(ON, "periodic_summary") == "discord:2"
    assert notify_sender.target(ON, "new_messages") == "discord:1"


def test_a_section_filter_can_send_pharmacy_only_posts(led):
    cfg = {**ON, "periodic_summary": {**ON["periodic_summary"],
                                      "sections": ["pharmacy"]}}
    _patient(led)
    _post(led, 100, T - 1200, facts={"summary": "総合病院へ入院", "events": ["admission"]})
    assert summary.maybe_issue(led, cfg, now=T) == 1
    assert _records(led)[0]["total"] == 0 and _events(led) == []   # no pharmacy post: nothing is sent
    _post(led, 101, T + 600, facts={"summary": "残薬の確認をお願いしたい"})
    assert summary.maybe_issue(led, cfg, now=_at(DAY, 13, 1)) == 1
    record = _records(led)[-1]
    assert record["total"] == 1 and [e["section"] for e in record["entries"]] == ["pharmacy"]
    text = _text(led)
    assert "💊 **患者A**" in text and "総合病院へ入院" not in text and "その他" not in text


def test_a_summary_never_shares_a_patient_card_or_ops_channel():
    cfg = {"notify_target": "slack:C00000001", "notify_system_target": "slack:C00000002",
           "notify": {"interactive": "slack", "slack": {"channel_id": "C00000004"}},
           "periodic_summary": {"enabled": True, "target": "slack:C00000002"}}
    for shared in ("slack:C00000001", "slack:C00000002", "slack:C00000004"):
        cfg["periodic_summary"]["target"] = shared        # a hand-edited config skips validation
        assert notify_sender.target(cfg, "periodic_summary") is None
        assert any(e.startswith("periodic_summary.target:") for e in mcs_config.validate_config(cfg)[0])
    assert notify_sender.target(cfg, "run_failed") == "slack:C00000002"
    cfg["periodic_summary"]["target"] = "slack:C00000003"
    assert notify_sender.target(cfg, "periodic_summary") == "slack:C00000003"
    assert notify_sender.target(cfg, "run_failed") == "slack:C00000002"


def test_sections_counts_and_one_place_per_post(led):
    _patient(led, 1, name="合成 太郎")
    _patient(led, 2, name="合成 花子")
    _post(led, 100, T - 3000, facts={
        "summary": "便秘薬の服用後に排便あり", "meds": [{"name": "合成薬A"}]})
    _post(led, 101, T - 2900, pid=2, facts={
        "summary": "契約書を家族へ渡した"}, org="みどり薬局")
    _post(led, 102, T - 2800, facts={
        "summary": "総合病院へ入院。合成薬Aは継続", "events": ["admission"],
        "meds": [{"name": "合成薬A"}]})
    _post(led, 103, T - 2700, pid=2, facts={
        "summary": "自宅でお看取り", "events": ["eol", "admission"]})
    _post(led, 104, T - 2600, facts={"summary": "入浴介助を実施"})
    _post(led, 105, T - 2500, facts={"summary": "残薬の確認をお願いしたい"})
    _post(led, 106, T - 2400, body="")                     # attachment only
    _post(led, 107, T - 2300, body="秘密の本文")            # never summarized
    _post(led, 108, T - 2200, facts={
        "summary": "薬剤師へ確認依頼", "requests": [{"to": "薬剤師", "action": "確認"}]})
    _post(led, 109, T - 2100, facts={"events": ["admission"]})              # a projection: facts, no summary
    _post(led, 110, T - 30 * 86400, facts={"summary": "前の投稿"})          # before the window
    _post(led, 111, T - 60, facts={"summary": "履歴取得の投稿"})
    _post(led, 112, T - 2000, facts={"summary": "合成薬Bを増量", "meds": [{"name": "合成薬B", "action": "increase"}]})
    _post(led, 113, T - 1900, facts={"summary": "残薬は4錠", "patient_context": [{
        "category": "medication_management", "text": "残薬は4錠", "evidence": "残薬は4錠", "subject": "patient",
        "details": [{"key": "residual_quantity", "value": "4錠", "evidence": "残薬は4錠"}]}]})
    _post(led, 114, T - 1800, pid=2, facts={"summary": "来週退院の予定", "events": ["discharge"]})
    _post(led, 115, T - 1700, facts={                       # one place per post: the move outranks the stopped medicine
        "summary": "合成病院へ転院", "events": ["transfer"], "meds": [{"name": "合成薬A", "action": "stop"}]})
    led.db.execute("UPDATE messages SET posted_at_ts=? WHERE message_id=111", (T - 30 * 86400,))
    led.db.commit()
    assert summary.maybe_issue(led, ON, now=T) == 1
    lines = _text(led).split("\n")
    # the counts name every icon; each post then carries only its icon, in the sections' order, with no titles between
    assert lines[1] == ("新着 14件　｜　🔄 処方変更 1　📋 服薬状況 1　💊 薬局 3　🏠 みどり薬局 1　🏥 入院 2　"
                        "🚪 退院・転院 2　🕊 逝去・看取り 1　⏳ 要約待ち 1　その他 1")
    assert lines[2:-1] == [
        "🔄 **合成 太郎** 11:29　合成薬Bを増量",
        "📋 **合成 太郎** 11:31　残薬は4錠",
        "💊 **合成 太郎** 11:13　便秘薬の服用後に排便あり",
        "💊 **合成 太郎** 11:21　残薬の確認をお願いしたい",
        "💊 **合成 太郎** 11:26　薬剤師へ確認依頼",
        "🏠 **合成 花子** 11:14　契約書を家族へ渡した",
        "🏥 **合成 太郎** 11:16　総合病院へ入院。合成薬Aは継続",
        "🏥 **合成 太郎** 11:28　区分: 入院",              # no summary text: the card's lines
        "🚪 **合成 花子** 11:33　来週退院の予定",
        "🚪 **合成 太郎** 11:34　合成病院へ転院",
        "🕊 **合成 花子** 11:18　自宅でお看取り",
        "⏳ **合成 太郎** 11:24"]
    assert lines[-1].startswith("-# ※ 添付のみ 1件（中身は未読） ／ ")
    text = "\n".join(lines)
    for absent in ("秘密の本文", "前の投稿", "履歴取得の投稿", "入浴介助", "ありません"):
        assert absent not in text
    # the stored record identifies rooms by id; names are resolved only when rendered
    [record] = _records(led)
    assert not {"太郎", "花子"} & set(json.dumps(record, ensure_ascii=False).split())
    assert "太郎" not in json.dumps(record, ensure_ascii=False)
    assert {e["project_id"] for e in record["entries"]} == {1, 2}


def test_summary_target_words_follow_the_own_profession(led):
    """#520: the summary uses the same centralized own-office target words."""
    cfg = {"notify_target": "discord:1",
           "periodic_summary": {"enabled": True, "target": "discord:2"},
           "signals": {"self_professions": ["看護師"]}}
    _patient(led, 1, name="合成 太郎")
    _post(led, 100, T - 3000, facts={
        "summary": "訪問の確認", "requests": [{"to": "訪問看護ステーション", "action": "確認"}]})
    _post(led, 101, T - 2900, facts={
        "summary": "場所の確認", "requests": [{"to": "薬剤師", "action": "確認"}]})
    assert summary.maybe_issue(led, cfg, now=T) == 1
    [record] = _records(led)
    assert [(e["message_id"], e["section"]) for e in record["entries"]] == [(100, "pharmacy")]
    assert record["other"] == 1


def test_only_statements_about_the_patient_now_pick_a_section(led):
    _patient(led)
    _post(led, 100, T - 600, facts={"summary": "合成薬Aは使っていない", "meds": [
        {"name": "合成薬A", "negated": True}, {"name": "合成薬B", "subject": "family"}]})
    _post(led, 101, T - 500, facts={"summary": "先月の経過を共有", "events": ["admission"], "event_records": [
        {"kind": "admission", "status": "past"}, {"kind": "admission", "subject": "family"},
        {"kind": "eol", "negated": True}, {"kind": "discharge", "status": "past"}]})
    _post(led, 102, T - 400, facts={"summary": "本日入院", "event_records": [{"kind": "admission"}]})
    assert summary.maybe_issue(led, ON, now=T) == 1
    lines = _text(led).split("\n")
    assert lines[1] == "新着 3件　｜　🏥 入院 1　その他 2"
    assert lines[2] == "🏥 **患者A** 11:56　本日入院" and len(lines) == 4


def test_a_conditional_admission_is_not_an_admission_but_a_scheduled_one_is(led):
    _patient(led)
    _post(led, 100, T - 600, facts={"summary": "入院した場合は連絡してほしい", "event_records": [
        {"kind": "admission", "status": "conditional"}]})
    _post(led, 101, T - 500, facts={"summary": "来週入院の予定", "event_records": [
        {"kind": "admission", "status": "planned"}]})
    _post(led, 102, T - 400, facts={"summary": "来週退院の予定", "event_records": [
        {"kind": "discharge", "status": "planned"}]})
    assert summary.maybe_issue(led, ON, now=T) == 1
    lines = _text(led).split("\n")
    assert lines[1] == "新着 3件　｜　🏥 入院 1　🚪 退院・転院 1　その他 1"
    assert lines[2].endswith("　来週入院の予定") and lines[3].endswith("　来週退院の予定")
    assert "入院した場合" not in "\n".join(lines)


def test_a_prescription_change_is_read_as_the_signals_read_it(led):
    _patient(led)
    meds = lambda **med: {"summary": "合成の投稿", "meds": [{"name": "合成薬A", **med}]}       # noqa: E731
    _post(led, 100, T - 900, facts=meds(action="start", status="planned"))
    _post(led, 101, T - 800, facts=meds(action="stop", status="past"))             # a report of what once happened
    _post(led, 102, T - 700, facts=meds(action="none"))                            # named, not changed
    _post(led, 103, T - 600, facts=meds(action="stop", evidence="合成薬Aの管理は出来ない"))      # ability, not a change
    _post(led, 104, T - 500, facts=meds(action="change", unverified=True))
    _post(led, 105, T - 400, facts=meds(action="start", subject="family"))         # another person's medicine
    assert summary.maybe_issue(led, ON, now=T) == 1
    lines = _text(led).split("\n")
    assert lines[1] == "新着 6件　｜　🔄 処方変更 1　💊 薬局 4　その他 1"
    assert lines[2].startswith("🔄 **患者A** 11:48")


def test_medication_status_needs_a_stated_detail_about_the_patient(led):
    _patient(led)
    context = lambda details, **item: {"summary": "合成の投稿", "patient_context": [{       # noqa: E731
        "category": "medication_management", "text": "合成", "evidence": "合成", "subject": "patient",
        "details": [{"key": key, "value": "合成", "evidence": "合成"} for key in details], **item}]}
    _post(led, 100, T - 900, facts=context(["missed_doses"]))
    _post(led, 101, T - 800, facts=context(["support_method", "supporter"]))
    _post(led, 102, T - 700, facts=context(["drug_name", "prescriber"]))            # which medicine, not how it is taken
    _post(led, 103, T - 600, facts=context(["residual_quantity"], subject="family"))
    _post(led, 104, T - 500, facts=context(["swallowing"], category="nutrition"))
    _post(led, 105, T - 400, facts=context([]))
    assert summary.maybe_issue(led, ON, now=T) == 1
    lines = _text(led).split("\n")
    assert lines[1] == "新着 6件　｜　📋 服薬状況 2　その他 4"
    assert lines[2].startswith("📋 **患者A** 11:48") and lines[3].startswith("📋 **患者A** 11:49")


@pytest.mark.parametrize("field,value", [
    ("state", "accepted"), ("progress", '{"sending":1}'), ("payload", '{"text":"other"}'),
])
def test_trimming_an_archived_patient_never_replaces_a_newer_delivery(led, monkeypatch, field, value):
    _patient(led, 1)
    led.outbox_add("periodic_summary", None, {"text": "synthetic", "project_ids": [1]})
    [ev] = _events(led)
    with led.db:
        led.db.execute("UPDATE patients SET is_archived=1 WHERE project_id=1")
        led.db.execute(f"UPDATE notify_outbox SET {field}=? WHERE event_id=?", (value, ev["event_id"]))
    before = _events(led)
    monkeypatch.setattr(notify_flush, "_config", lambda: ON)
    monkeypatch.setattr(summary, "payload_without_archived", lambda *args: {"text": "trimmed", "project_ids": []})
    with pytest.raises(notify_flush._SemanticSnapshotChanged):
        notify_flush._format_event(led, dict(ev))
    assert _events(led) == before


def test_a_queued_summary_drops_only_the_archived_patients_entries(led, monkeypatch):
    _patient(led, 1)
    _patient(led, 2, name="合成 花子")
    _patient(led, 3, name="合成 次郎")
    _post(led, 99, T - 1200, pid=1)
    _post(led, 100, T - 600, pid=1, facts={"summary": "合成薬Aの残薬確認", "meds": [{"name": "合成薬A"}]})
    _post(led, 101, T - 500, pid=2, facts={"summary": "世間話"})            # counted only: not named in the text
    _post(led, 102, T - 400, pid=3, facts={"summary": "合成薬Bの処方確認", "meds": [{"name": "合成薬B"}]})
    assert summary.maybe_issue(led, ON, now=T) == 1
    [ev] = _events(led)
    assert json.loads(ev["payload"])["project_ids"] == [1, 2, 3]       # counted rooms too
    assert "⏳ **患者A** 11:43" in json.loads(ev["payload"])["text"]
    monkeypatch.setattr(notify_flush, "_config", lambda: ON)
    led.db.execute("UPDATE patients SET is_archived=1 WHERE project_id=1")
    text = notify_flush._format_event(led, ev)[0]
    assert "合成薬Aの残薬確認" not in text and "患者A" not in text
    assert "合成薬Bの処方確認" in text and "合成 次郎" in text
    assert "要約待ち" not in text
    assert "新着 2件" in text and "その他 1" in text and "アーカイブした患者の2件は省きました" in text
    # the rest of a partly sent summary is not sent: its remaining chunks were cut from the full text
    started = {**dict(ev), "progress": json.dumps({"next": 1, "sent": ["1"]})}
    with pytest.raises(StaleSend, match="periodic_summary_archived"):
        notify_flush._format_event(led, started)
    # a summary queued by an older version froze only its text, so it is held back whole
    led.outbox_add("periodic_summary", None, {"text": "x", "slot": "y", "project_ids": [1]})
    with pytest.raises(StaleSend, match="periodic_summary_archived"):
        notify_flush._format_event(led, _events(led)[-1])
    # a payload that does not say whom it names is never sent
    led.outbox_add("periodic_summary", None, {"text": "x", "slot": "y"})
    with pytest.raises(ValueError, match="payload_invalid"):
        notify_flush._format_event(led, _events(led)[-1])


def _three_patient_summary(led):
    _patient(led, 1)
    _patient(led, 2, name="合成 花子")
    _patient(led, 3, name="合成 次郎")
    _post(led, 100, T - 600, pid=1, facts={"summary": "合成薬Aの残薬確認", "meds": [{"name": "合成薬A"}]})
    _post(led, 101, T - 500, pid=2, facts={"summary": "合成薬Cの飲み忘れ", "meds": [{"name": "合成薬C"}]})
    _post(led, 102, T - 400, pid=3, facts={"summary": "合成薬Bの処方確認", "meds": [{"name": "合成薬B"}]})
    assert summary.maybe_issue(led, ON, now=T) == 1


def _split_flush(led, monkeypatch, tmp_path, *, fail_at):
    """Flush the summary in short parts; the ``fail_at``-th send (1-based) is refused as not delivered."""
    sent = []

    def fake_send(argv, content, files=None, **kw):
        if len(sent) + 1 == fail_at:
            raise notify_sender.SendFailed("synthetic refusal")
        sent.append(content)

    monkeypatch.setattr(notify_flush, "_config", lambda: ON)
    monkeypatch.setattr(notify_flush, "TEXT_CHUNK_WIDTH", 60)
    monkeypatch.setattr(notify_flush.mcs_util, "hermes_exe", lambda cfg: "/bin/sh")
    monkeypatch.setattr(notify_sender, "send_argv", lambda *args, kind=None: ["hermes"])
    monkeypatch.setattr(notify_sender, "send", fake_send)
    notify_flush.flush(led)
    return sent


def _retry_now(led):
    led.db.execute("UPDATE notify_outbox SET next_try=0 WHERE kind='periodic_summary'")
    led.db.commit()


def test_a_trimmed_summary_resumes_with_the_parts_it_fixed_before_sending(led, monkeypatch, tmp_path):
    """The archived patient is left out before the first part goes out; the resumed send relays
    the same trimmed parts instead of holding the rest back."""
    _three_patient_summary(led)
    led.db.execute("UPDATE patients SET is_archived=1 WHERE project_id=1")
    led.db.commit()
    sent = _split_flush(led, monkeypatch, tmp_path, fail_at=2)
    assert len(sent) == 1
    [ev] = _events(led)
    payload = json.loads(ev["payload"])
    assert payload["project_ids"] == [2, 3] and payload["archived_project_ids"] == [1]
    assert "合成薬Aの残薬確認" not in payload["text"] and "アーカイブした患者の1件は省きました" in payload["text"]
    _retry_now(led)
    sent += _split_flush(led, monkeypatch, tmp_path, fail_at=0)
    [ev] = _events(led)
    assert ev["state"] == "accepted", ev["progress"]
    joined = "\n".join(sent)
    assert "合成薬Aの残薬確認" not in joined
    assert "合成薬Cの飲み忘れ" in joined and "合成薬Bの処方確認" in joined


def test_a_patient_archived_after_a_part_went_out_holds_the_rest(led, monkeypatch, tmp_path):
    _three_patient_summary(led)
    led.db.execute("UPDATE patients SET is_archived=1 WHERE project_id=1")
    led.db.commit()
    sent = _split_flush(led, monkeypatch, tmp_path, fail_at=2)
    assert len(sent) == 1
    led.db.execute("UPDATE patients SET is_archived=1 WHERE project_id=3")
    _retry_now(led)
    assert _split_flush(led, monkeypatch, tmp_path, fail_at=0) == []
    [ev] = _events(led)
    assert ev["state"] == "failed" and ev["next_try"] is None
    assert json.loads(ev["progress"])["hold_reason"] == "stale_after_partial"


def test_an_archived_patients_counted_only_posts_leave_the_counts_too(led, monkeypatch):
    _patient(led, 1)
    _patient(led, 2, name="合成 花子")
    _patient(led, 3, name="合成 次郎")
    _post(led, 100, T - 600, pid=1, facts={"summary": "合成薬Aの残薬確認", "meds": [{"name": "合成薬A"}]})
    _post(led, 101, T - 500, pid=2, facts={"summary": "世間話"})            # 花子's only post: その他
    _post(led, 102, T - 450, pid=3, body="")                                # 次郎: attachment only
    _post(led, 103, T - 400, pid=3, facts={"summary": "天気の話"})          # 次郎: その他
    assert summary.maybe_issue(led, ON, now=T) == 1
    [ev] = _events(led)
    assert "新着 4件" in _text(led) and "その他 2" in _text(led) and "添付のみ 1件" in _text(led)
    monkeypatch.setattr(notify_flush, "_config", lambda: ON)
    led.db.execute("UPDATE patients SET is_archived=1 WHERE project_id=2")
    text = notify_flush._format_event(led, ev)[0]
    assert "新着 3件" in text and "その他 1" in text and "アーカイブした患者の1件は省きました" in text
    led.db.execute("UPDATE patients SET is_archived=1 WHERE project_id=3")
    text = notify_flush._format_event(led, _events(led)[0])[0]
    assert "新着 1件" in text and "その他" not in text and "添付のみ" not in text
    assert "アーカイブした患者の3件は省きました" in text and "合成薬Aの残薬確認" in text


def test_posts_the_patient_notification_leaves_out_are_left_out(led):
    _patient(led, 1)
    _patient(led, 2, name="合成 花子", archived=1)
    facts = {"summary": "残薬の確認", "meds": [{"name": "合成薬A"}]}
    _post(led, 100, T - 600, pid=2, facts=facts)                       # archived room
    _post(led, 101, T - 500, facts=facts)
    _post(led, 102, T - 400, facts=facts)
    _post(led, 103, T - 300, facts=facts)
    led.db.execute("UPDATE messages SET notify_age_excluded=1 WHERE message_id=101")
    led.db.execute("UPDATE messages SET posted_at_ts=? WHERE message_id=102", (T - 3 * 3600,))
    led.db.execute("DELETE FROM messages WHERE message_id=104")
    led.db.commit()
    assert summary.maybe_issue(led, {**ON, "notify_max_age_h": 2}, now=T) == 1
    text = _text(led)
    assert "新着 1件" in text and "合成 花子" not in text


def test_a_summary_proven_undelivered_is_carried_into_the_next_window(led):
    _patient(led)
    _post(led, 100, T - 600, facts={"summary": "一度伝えた内容", "meds": [{"name": "合成薬A"}]})
    assert summary.maybe_issue(led, ON, now=T) == 1
    # no send marker exists: the terminal failure could not have delivered any chunk
    led.db.execute("UPDATE notify_outbox SET state='failed',next_try=NULL")
    led.db.commit()
    _post(led, 101, T + 600, facts={"summary": "新しい内容", "meds": [{"name": "合成薬A"}]})
    assert summary.maybe_issue(led, ON, now=_at(DAY, 13, 1)) == 1
    second = _records(led)[-1]
    assert second["since"] == T - 3600
    text = _text(led)
    assert "新着 2件" in text and "一度伝えた内容" in text and "新しい内容" in text


def test_delivery_history_read_once_and_newest_match_wins(led):
    db = led.db
    with db:
        for i in range(1, 401):
            record = {"slot": str(i), "since": i, "until": i + 1, "content_ids": [i]}
            db.execute("INSERT INTO artifacts(artifact_id,kind,content) VALUES(?,?,?)",
                       (i, summary.KIND, json.dumps(record)))
            db.execute("INSERT INTO notify_outbox(kind,payload,state) VALUES(?,?,'failed')",
                       (summary.KIND, json.dumps({"record_id": i, "slot": str(i)})))
        db.executemany("INSERT INTO notify_outbox(kind,payload,state) VALUES(?,?,?)", [
            (summary.KIND, '{"slot":"1"}', "sent"),
            (summary.KIND, '{"record_id":2}', "pending"),
            (summary.KIND, '{', "failed"),
        ])
    queries = []
    db.set_trace_callback(queries.append)
    try:
        deliveries = summary._latest_deliveries(db)
        assert summary._reported_until(db, deliveries) == 301
        assert summary._missed_delivery_content_ids(db, deliveries) == set(range(3, 401))
    finally:
        db.set_trace_callback(None)
    assert sum("notify_outbox" in sql.lower() for sql in queries) == 1


def test_late_terminal_failure_survives_an_empty_slot_and_is_recovered_once(led):
    _patient(led)
    _post(led, 100, T - 600, facts={"summary": "合成の繰越", "meds": [{"name": "合成薬A"}]})
    assert summary.maybe_issue(led, ON, now=T) == 1
    with led.db:
        led.db.execute("UPDATE notify_outbox SET state='failed',next_try=?", (T + 7200,))
    assert summary.maybe_issue(led, ON, now=_at(DAY, 13, 1)) == 1
    assert _records(led)[-1]["content_ids"] == []
    with led.db:
        led.db.execute("UPDATE notify_outbox SET next_try=NULL WHERE state='failed'")
    assert summary.maybe_issue(led, ON, now=_at(DAY, 14, 1)) == 1
    assert _records(led)[-1]["content_ids"] == [100]
    assert summary.maybe_issue(led, ON, now=_at(DAY, 15, 1)) == 1
    assert _records(led)[-1]["content_ids"] == []


def test_a_carried_post_resolved_in_a_proven_undelivered_summary_is_carried_by_id(led):
    """A carried post can be older than the failed record's window; its first readable summary
    must still reach the next chat copy, whether it is listed or only counted."""
    _patient(led)
    _post(led, 100, T - 1200)
    _post(led, 101, T - 1100)
    assert summary.maybe_issue(led, ON, now=T) == 1
    assert _records(led)[-1]["deferred"] == [100, 101]

    _llm_extract(led, 100, {"summary": "遅れた薬の確認", "meds": [{"name": "合成薬A"}]})
    _llm_extract(led, 101, {"summary": "世間話"})
    assert summary.maybe_issue(led, ON, now=_at(DAY, 13, 1)) == 1
    second = _records(led)[-1]
    assert second["deferred"] == [] and second["content_ids"] == [100, 101]
    assert second["other"] == 1 and [e["message_id"] for e in second["entries"]] == [100]
    second_event = _events(led)[-1]["event_id"]
    led.db.execute("UPDATE notify_outbox SET state='failed',next_try=NULL WHERE event_id=?", (second_event,))
    led.db.commit()

    _post(led, 102, T + 1800, facts={"summary": "新しい薬の確認", "meds": [{"name": "合成薬B"}]})
    assert summary.maybe_issue(led, ON, now=_at(DAY, 14, 1)) == 1
    third = _records(led)[-1]
    assert third["content_ids"] == [100, 101, 102]
    assert third["other"] == 1 and [e["message_id"] for e in third["entries"]] == [100, 102]
    text = _text(led)
    assert "遅れた薬の確認" in text and "新しい薬の確認" in text and "その他 1" in text


def test_retrying_or_partly_sent_summaries_are_not_carried_forward(led):
    _patient(led)
    facts = {"summary": "一度伝えた内容", "meds": [{"name": "合成薬A"}]}
    for index, progress in enumerate(
            (None, json.dumps({"next": 1, "sent": ["1"], "fingerprint": "x"}))):
        led.db.execute("DELETE FROM artifacts WHERE kind='periodic_summary'")
        led.db.execute("DELETE FROM notify_outbox WHERE kind='periodic_summary'")
        led.db.commit()
        first_mid = 100 + index * 10
        _post(led, first_mid, T - 600, facts=facts)
        assert summary.maybe_issue(led, ON, now=T) == 1
        next_try = str(int(T + 3600)) if progress is None else "NULL"
        led.db.execute("UPDATE notify_outbox SET state='failed',next_try=" + next_try + ",progress=?",
                       (progress,))
        led.db.commit()
        _post(led, first_mid + 1, T + 600, facts={"summary": "新しい内容", "meds": [{"name": "合成薬A"}]})
        assert summary.maybe_issue(led, ON, now=_at(DAY, 13, 1)) == 1
        assert _records(led)[-1]["since"] == T
        assert "一度伝えた内容" not in _text(led)


@pytest.mark.parametrize("hold_reason", ["send_outcome_unknown", "restore_text_unverified"])
def test_uncertain_summary_delivery_is_not_carried_forward(led, hold_reason):
    _patient(led)
    _post(led, 100, T - 600, facts={"summary": "一度伝えた内容", "meds": [{"name": "合成薬A"}]})
    assert summary.maybe_issue(led, ON, now=T) == 1
    progress = json.dumps({"hold_reason": hold_reason})
    led.db.execute("UPDATE notify_outbox SET state='failed',next_try=NULL,progress=?", (progress,))
    led.db.commit()
    _post(led, 101, T + 600, facts={"summary": "新しい内容", "meds": [{"name": "合成薬A"}]})
    assert summary.maybe_issue(led, ON, now=_at(DAY, 13, 1)) == 1
    assert _records(led)[-1]["since"] == T
    assert "一度伝えた内容" not in _text(led) and "新しい内容" in _text(led)


def test_a_long_gap_is_limited_to_a_day_and_counts_what_it_skips(led):
    _patient(led)
    led.db.commit()
    assert summary.maybe_issue(led, ON, now=T) == 1
    later = _at("2026-10-04", 9, 0)
    _post(led, 100, later - 2 * 86400, facts={"summary": "二日前の投稿"})
    _post(led, 101, later - 2 * 86400 + 60, facts={"summary": "二日前の投稿"})
    _post(led, 102, later - 600, facts={"summary": "当日の投稿", "meds": [{"name": "合成薬A"}]})
    assert summary.maybe_issue(led, ON, now=later) == 1
    record = _records(led)[-1]
    assert (record["since"], record["skipped"]) == (later - 86400, 2)
    text = _text(led)
    assert "24時間より前の2件は対象外" in text and "当日の投稿" in text and "二日前の投稿" not in text


def test_a_post_waiting_for_extraction_is_carried_until_it_can_be_summarized(led):
    _patient(led)
    _post(led, 100, T - 1200, facts={"summary": "要約済み", "meds": [{"name": "合成薬A"}]})
    _post(led, 101, T - 300)                               # extraction still running
    _post(led, 102, T - 200, facts={"summary": "後の投稿", "meds": [{"name": "合成薬A"}]})
    assert summary.maybe_issue(led, ON, now=T) == 1
    first_record = _records(led)[0]
    assert first_record["until"] == T and first_record["deferred"] == [101]
    first = _text(led)
    assert "新着 2件" in first and "要約済み" in first and "後の投稿" in first
    assert "⏳ **患者A** 11:58" not in first

    assert summary.maybe_issue(led, ON, now=_at(DAY, 13, 1)) == 1
    assert _records(led)[-1]["deferred"] == [101]
    text = _text(led)
    assert "新着 1件" in text and "⏳ 要約待ち 1" in text and "⏳ **患者A** 11:58" in text

    assert summary.maybe_issue(led, ON, now=_at(DAY, 14, 1)) == 1
    assert _records(led)[-1]["deferred"] == [101]
    assert "⏳ 要約待ち 1" in _text(led) and "⏳ **患者A** 11:58" in _text(led)

    _llm_extract(led, 101, {"summary": "遅れた要約", "meds": [{"name": "合成薬A"}]})
    assert summary.maybe_issue(led, ON, now=_at(DAY, 15, 1)) == 1
    assert _records(led)[-1]["deferred"] == []
    text = _text(led)
    assert "遅れた要約" in text and "💊 **患者A** 11:58" in text
    assert "⏳ 要約待ち" not in text


def test_only_waiting_posts_are_recorded_without_an_empty_delivery(led):
    _patient(led)
    _post(led, 100, T - 300)
    assert summary.maybe_issue(led, ON, now=T) == 1
    [record] = _records(led)
    assert record["total"] == 0 and record["deferred"] == [100]
    assert _events(led) == []
    assert summary.maybe_issue(led, ON, now=_at(DAY, 13, 1)) == 1
    assert _records(led)[-1]["deferred"] == [100]
    assert "⏳ 要約待ち 1\n⏳ **患者A** 11:58\n" in _text(led)


def test_summary_issue_runs_before_backlog_jobs_even_when_the_deadline_is_spent(led, monkeypatch):
    import run_check

    order = []
    monkeypatch.setattr(run_check, "_collection_account_ok", lambda *args: True)
    monkeypatch.setattr(run_check, "_stage_fetch", lambda *args, **kwargs: order.append("fetch"))
    monkeypatch.setattr(run_check, "_issue_periodic_summary",
                        lambda *args, **kwargs: order.append("issue"))
    monkeypatch.setattr(run_check, "_run_jobs", lambda *args, **kwargs: order.append("jobs"))
    args = SimpleNamespace(jobs_only=False, no_notify=True, metadata_shadow=False)
    result = {"errors": []}
    run_check._collect_or_drain(None, led, args, ON, result,
                                time.monotonic() + 30, "run", False, None)
    assert order == ["fetch", "issue", "jobs"]

    order.clear()
    result = {"errors": []}
    run_check._collect_or_drain(None, led, args, ON, result,
                                time.monotonic() - 1, "run", False, None)
    assert order == ["issue"]
    assert "periodic_summary_prejobs" in result["stage_elapsed_s"]


def test_summary_issue_is_committed_before_the_expensive_derive_stage(led, monkeypatch):
    import run_check
    import run_derive

    order = []
    monkeypatch.setattr(run_check, "_semantic_enabled", lambda *args: False)
    monkeypatch.setattr(run_check, "_semantic_seeding", lambda cfg: False)
    monkeypatch.setattr(run_check, "_notify_max_age_s", lambda cfg, result: None)
    monkeypatch.setattr(run_check, "_code_changed", lambda result: False)
    monkeypatch.setattr(run_check, "_collect_or_drain", lambda *args, **kwargs: None)
    monkeypatch.setattr(run_check, "_issue_periodic_summary",
                        lambda *args, **kwargs: order.append("issue"))
    monkeypatch.setattr(run_derive, "stage_derive",
                        lambda *args, **kwargs: order.append("derive"))
    monkeypatch.setattr(run_check, "_deliver", lambda *args, **kwargs: None)
    monkeypatch.setattr(run_check, "_run_semantic", lambda *args, **kwargs: None)
    monkeypatch.setattr(run_check, "_rotate_logs", lambda result: None)
    monkeypatch.setattr(run_check, "_housekeeping", lambda result: None)
    monkeypatch.setattr(run_check, "_finish_run", lambda *args, **kwargs: "ok")
    monkeypatch.setattr(run_check, "_write_health", lambda *args, **kwargs: None)
    monkeypatch.setattr(run_check.local_backup, "backup_overdue", lambda: False)

    args = SimpleNamespace(jobs_only=False, no_notify=True, metadata_shadow=False)
    result = {"errors": [], "account_mismatch": True}
    run_check._run_tick_stages(None, led, args, ON, result,
                               time.monotonic() + 30, "run", None, None)
    assert order == ["issue", "derive"]
    assert "periodic_summary_issue" in result["stage_elapsed_s"]


def test_a_grace_period_post_survives_a_quiet_morning_record(led):
    _patient(led)
    _post(led, 100, _at(DAY, 7, 58))
    assert summary.maybe_issue(led, ON, now=_at(DAY, 8, 3)) == 1
    [record] = _records(led)
    assert record["total"] == 0 and record["deferred"] == [100]
    assert _events(led) == []
    assert summary.maybe_issue(led, ON, now=_at(DAY, 9, 3)) == 1
    assert _records(led)[-1]["deferred"] == [100]
    assert "⏳ **患者A** 07:58" in _text(led)


def test_unsummarized_entries_from_legacy_records_are_carried_after_upgrade(led):
    _patient(led)
    _post(led, 99, T - 2400, facts={"summary": "繰り越し後の要約", "meds": [{"name": "合成薬A"}]})
    _post(led, 100, T - 1200)

    def legacy(slot, until, mid, posted):
        return {"slot": slot, "since": until - 3600, "until": until,
                "total": 1, "other": 0, "attachment_only": 0, "unfetched": 0,
                "entries": [{"section": "unsummarized", "project_id": 1, "message_id": mid,
                             "posted_at": posted, "summary": None}]}

    led.artifact_add("periodic_summary", json.dumps(
        legacy("2026-10-01T10:00:00+09:00", T - 1800, 99, T - 2400), ensure_ascii=False))
    led.artifact_add("periodic_summary", json.dumps(
        legacy("2026-10-01T11:00:00+09:00", T - 600, 100, T - 1200), ensure_ascii=False))
    assert summary.maybe_issue(led, ON, now=T) == 1
    assert _records(led)[-1]["deferred"] == [100]
    text = _text(led)
    assert "繰り越し後の要約" in text and "💊 **患者A** 11:23" in text
    assert "⏳ **患者A** 11:43" in text


def test_an_archived_patients_deferred_post_leaves_the_carryover(led):
    _patient(led)
    _post(led, 100, T - 1200)
    assert summary.maybe_issue(led, ON, now=T) == 1
    assert _records(led)[-1]["deferred"] == [100]
    led.db.execute("UPDATE patients SET is_archived=1 WHERE project_id=1")
    led.db.commit()
    assert summary.maybe_issue(led, ON, now=_at(DAY, 13, 1)) == 1
    assert _records(led)[-1]["deferred"] == [] and _records(led)[-1]["total"] == 0
    assert len(_events(led)) == 1


def test_tick_hook_and_text_relay(led, monkeypatch):
    import run_check
    _patient(led)
    _post(led, 100, T - 600, facts={"summary": "残薬の確認", "meds": [{"name": "合成薬A"}]})
    monkeypatch.setattr(summary.time, "time", lambda: T)
    monkeypatch.setattr(notify_flush, "flush", lambda *a, **k: None)
    result = {"errors": []}
    run_check._deliver(led, SimpleNamespace(no_notify=True), ON, result, None)
    assert result.get("periodic_summary") == 1
    assert not [e for e in result["errors"] if "periodic_summary" in e]
    [ev] = _events(led)
    monkeypatch.setattr(notify_flush, "_config", lambda: ON)
    text, files = notify_flush._format_event(led, ev)
    assert text.startswith("## 🗒 MCS まとめ配信　10/1（木）12:00\n新着 1件") and files == []
    # an older summary is still sent after a newer one was issued: each covers different posts
    led.outbox_add("periodic_summary", None, {"text": "newer", "slot": "x", "project_ids": []})
    assert notify_flush._format_event(led, ev)[0] == text
    monkeypatch.setattr(notify_flush, "_config", lambda: {"notify_target": "discord:1"})
    with pytest.raises(StaleSend, match="periodic_summary_disabled"):
        notify_flush._format_event(led, ev)
    broken = {**ON, "periodic_summary": {**ON["periodic_summary"], "schedule": [{"times": ["13:0"]}]}}
    monkeypatch.setattr(notify_flush, "_config", lambda: broken)
    with pytest.raises(DeferredSend, match="periodic_summary_config_invalid"):
        notify_flush._format_event(led, ev)
    unstarted = {**dict(ev), "progress": json.dumps({"next": 0, "sent": []})}
    with pytest.raises(DeferredSend, match="periodic_summary_config_invalid"):
        notify_flush._format_event(led, unstarted)
    started = {**dict(ev), "progress": json.dumps({"next": 1, "sent": ["1"]})}
    assert notify_flush._format_event(led, started)[0] == text


def test_a_card_line_too_long_for_the_chat_is_not_cut(led, monkeypatch):
    _patient(led, 1, name="合成 太郎")
    _post(led, 100, T - 600, facts={"events": ["admission"]})
    long_line = "依頼: 薬局へ確認 " * 30 + "（血圧が160を超えた場合）"
    monkeypatch.setattr(summary, "structured_summary", lambda *a, **k: ([long_line, "区分: 入院"], None))
    assert summary.maybe_issue(led, ON, now=T) == 1
    assert "🏥 **合成 太郎** 11:53　要約なし（本文を確認してください）" in _text(led)
    assert "血圧" not in _text(led) and "依頼" not in _text(led)


def test_unverified_or_unfetched_posts_are_not_reported_as_what_they_are_not(led):
    _patient(led, 1, name="合成 太郎")
    _post(led, 100, T - 600, facts={"summary": "以前に入院歴あり", "events": ["admission"],
                                    "event_records": [{"kind": "admission", "status": "unknown", "unverified": True}]})
    _post(led, 101, T - 500, body="")
    led.db.execute("UPDATE messages SET body_state='unknown' WHERE message_id=101")
    _post(led, 102, T - 400, body="")
    led.db.commit()
    assert summary.maybe_issue(led, ON, now=T) == 1
    text = _text(led)
    assert "🏥" not in text
    assert "添付のみ 1件（中身は未読）" in text
    assert "本文未取得 1件（内容は未確認）" in text


SAMPLE = "\n".join([
    "## 🗒 MCS まとめ配信　10/1（木）12:00",
    "新着 5件　｜　💊 薬局 2　🏥 入院 1　その他 2",
    "💊 **合成 太郎** 11:13　残薬の確認をお願いしたい",
    "💊 **合成 花子** 9/30 21:40　一包化の変更を希望",
    "🏥 **合成 次郎** 11:16　総合病院へ入院",
    "⏳ **合成 三郎** 11:20",
    "※ 添付のみ 1件（中身は未読） ／ 12:03以降は次回（13:00）"])


def test_the_chat_text_leads_with_counts_and_marks_each_post_with_its_icon(led):
    _patient(led, 1, name="合成 太郎")
    _post(led, 100, T - 2400, facts={"summary": "残薬の確認をお願いしたい"})
    _post(led, 101, T - 1800, facts={"summary": "来週の訪問日程"})
    _post(led, 102, T - 1200, body="")
    led.db.execute("UPDATE messages SET body_state='partial' WHERE message_id=102")
    led.db.commit()
    assert summary.maybe_issue(led, ON, now=T) == 1
    lines = _text(led).split("\n")
    assert lines[:3] == ["## 🗒 MCS まとめ配信　10/1（木）12:00", "新着 3件　｜　💊 薬局 1　その他 1",
                         "💊 **合成 太郎** 11:23　残薬の確認をお願いしたい"]
    # one line of notes, in Discord's small text; a body not fetched yet is said to be unread, never left out
    assert lines[3:] == ["-# ※ 本文未取得 1件（内容は未確認） ／ 12:03以降は次回（13:00）"]
    # every other destination has no small-text syntax: the notes are a plain ※ line
    other = summary.render_text(led.db, _records(led)[-1]).split("\n")
    assert other[:3] == lines[:3] and other[3] == lines[3].removeprefix("-# ")


def test_staff_text_cannot_draw_markup(led):
    _patient(led, 1, name="合成*太郎_")
    _post(led, 100, T - 600, facts={"summary": "残薬 **至急** _確認_ [薬局](https://example.invalid) ~~中止~~"})
    assert summary.maybe_issue(led, ON, now=T) == 1
    line = next(row for row in _text(led).split("\n") if row.startswith("💊 "))
    assert line.count("*") == 4 and "_" not in line and "](" not in line and "~~" not in line
    # the office's own name comes from the settings, and the counts line carries it
    record = {**_records(led)[-1], "own": "みどり*薬局_"}
    record["entries"] = [{**record["entries"][0], "section": "own"}]
    counts = summary.render_text(led.db, record).split("\n")[1]
    assert "🏠 みどり" in counts and "*" not in counts and "_" not in counts


def test_the_grammar_reads_back_and_strips_to_plain_lines():
    import summary_markup
    rows = summary_markup.parse(SAMPLE)
    assert [row[0] for row in rows] == ["title", "line", "entry", "entry", "entry", "entry", "note"]
    assert rows[3] == ("entry", "💊", "合成 花子", "9/30 21:40", "一包化の変更を希望")
    assert rows[5] == ("entry", "⏳", "合成 三郎", "11:20", "")
    assert summary_markup.parse("-# ※ 注記") == [("note", "※ 注記")]
    plain = summary_markup.plain(SAMPLE)
    assert "*" not in plain and "#" not in plain
    assert "💊 合成 太郎 11:13　残薬の確認をお願いしたい\n💊 合成 花子 9/30 21:40　一包化の変更を希望" in plain


def test_long_summaries_are_cut_between_lines():
    import summary_markup
    assert summary_markup.chunks(SAMPLE, 1900) == [SAMPLE]
    parts = summary_markup.chunks(SAMPLE, 80)
    assert all(len(part) <= 80 for part in parts) and len(parts) > 2
    # every post stays whole and keeps its icon; a later message says again which summary it continues
    again = "## 🗒 MCS まとめ配信　10/1（木）12:00（続き）"
    assert all(part.split("\n")[0] == again and len(part.split("\n")) > 1 for part in parts[1:])
    assert [line for part in parts for line in part.split("\n") if line != again] == SAMPLE.split("\n")
    # no room for the title beside the line, or no title at all: only the lines themselves
    assert len(summary_markup.chunks(SAMPLE, 45)) > 2 and again not in "\n".join(summary_markup.chunks(SAMPLE, 45))
    assert summary_markup.chunks("あ" * 25, 10) == ["あ" * 10, "あ" * 10, "あ" * 5]


def test_the_flush_cuts_a_summary_for_its_transport(led, monkeypatch, tmp_path):
    import summary_markup
    _patient(led, 1, name="合成 太郎")
    for n in range(40):
        _post(led, 100 + n, T - 3000 + n * 30, facts={"summary": f"残薬の確認 {n} " + "あ" * 60})
    assert summary.maybe_issue(led, ON, now=T) == 1
    text = _text(led)
    wide = summary_markup.chunks(text, notify_flush.TEXT_CHUNK_WIDTH)
    assert len(summary_markup.chunks(text, notify_flush.SUMMARY_FLEX_WIDTH)) > len(wide) > 1
    seen = []
    monkeypatch.setattr(notify_sender, "send", lambda argv, chunk, files, **kw: seen.append((chunk, kw.get("layout"))))
    monkeypatch.setattr(notify_flush, "_config", lambda: ON)
    exe = tmp_path / "hermes"
    exe.write_text("#!/bin/sh\nexit 0\n")
    exe.chmod(0o755)
    monkeypatch.setattr(notify_flush.mcs_util, "hermes_exe", lambda cfg: str(exe))
    notify_flush.flush(led)
    assert [chunk for chunk, _layout in seen] == wide and {layout for _chunk, layout in seen} == {"summary"}
    assert seen[0][0].startswith("## 🗒 MCS まとめ配信　10/1（木）12:00\n")
    assert all(chunk.startswith("## 🗒 MCS まとめ配信　10/1（木）12:00（続き）\n") for chunk, _layout in seen[1:])


def test_only_a_direct_sender_is_told_the_layout(monkeypatch):
    import sys
    from types import SimpleNamespace
    bodies = []
    monkeypatch.setattr(notify_sender.subprocess, "run", lambda argv, input, **kw: bodies.append(input) or SimpleNamespace(
        returncode=0, stdout="", stderr=""))
    notify_sender.send([sys.executable, "/synthetic/lineworks_adapter/__main__.py", "send"], SAMPLE, layout="summary")
    notify_sender.send(["hermes", "send"], SAMPLE, layout="summary")
    notify_sender.send([sys.executable, "/synthetic/mcs_standalone/__main__.py", "send"], "合成の通知")
    assert json.loads(bodies[0]) == {"text": SAMPLE, "files": [], "layout": "summary"}
    # `hermes send` takes the text itself: its Markdown is what Slack and Discord draw
    assert bodies[1].startswith("## 🗒 MCS まとめ配信") and "💊 **合成 太郎** 11:13" in bodies[1]
    assert json.loads(bodies[2]) == {"text": "合成の通知", "files": []}


def test_a_carried_post_older_than_a_day_is_not_counted_as_skipped(led):
    """A post carried by id into the digest is listed, so it is not also 'older than 24h, out of scope'."""
    _patient(led)
    day2 = "2026-10-02"
    _post(led, 100, _at(DAY, 11, 53), facts={"summary": "合成薬Aの確認", "meds": [{"name": "合成薬A"}]})
    assert summary.maybe_issue(led, ON, now=_at(DAY, 12, 3)) == 1
    led.db.execute("UPDATE notify_outbox SET state='failed',next_try=NULL")
    led.db.commit()
    assert summary.maybe_issue(led, ON, now=_at(day2, 13, 1)) == 1
    record = _records(led)[-1]
    assert record["content_ids"] == [100]
    assert record["skipped"] == 0
    assert "24時間より前" not in _text(led)


def test_a_carried_post_still_unlisted_counts_as_skipped(led):
    """A carried extraction-pending post is in no digest: with a pharmacy-only filter it stays
    unlisted, so once older than 24h it is counted as out of scope like any other missed post."""
    cfg = {**ON, "periodic_summary": {**ON["periodic_summary"], "sections": ["pharmacy"]}}
    _patient(led)
    day2 = "2026-10-02"
    _post(led, 100, _at(DAY, 11, 53), facts={"summary": "合成薬Aの確認", "meds": [{"name": "合成薬A"}]})
    _post(led, 101, _at(DAY, 11, 53))   # extraction never completes: pending on both days
    assert summary.maybe_issue(led, cfg, now=_at(DAY, 12, 3)) == 1
    led.db.execute("UPDATE notify_outbox SET state='failed',next_try=NULL")
    led.db.commit()
    assert summary.maybe_issue(led, cfg, now=_at(day2, 13, 1)) == 1
    record = _records(led)[-1]
    assert record["content_ids"] == [100]
    assert 101 not in record["content_ids"]
    assert record["skipped"] == 1
    assert "24時間より前の1件は対象外" in _text(led)
