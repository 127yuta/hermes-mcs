"""患者ごとの確認事項ビュー: 出典つき引用の分類と複数部屋の統合。"""
from types import SimpleNamespace

import pytest

import local_chat_view
import mcs_util
import patient_channels
import patient_context_refresh
import patient_context_view
import patient_review_view
from patient_context import extract_context
from semantic_testkit import _message
from test_read_model import _artifact, _db, _hash_of


BODIES = {
    1: "対象薬: 架空薬\n残薬: 3日分",
    2: "副作用症状: 架空発疹\n副作用への対応: 中止相談",
    3: "次回確認事項: 架空薬の残数",
    4: "体温: 37.0℃",
}


def _post(mid, body):
    return _message(mid, body=body, posted_at=f"2026-11-{10 + mid}T09:00:00+09:00")


@pytest.fixture
def context_db(tmp_path, monkeypatch):
    db = _db(tmp_path, ())
    db.save_messages([_post(mid, body) for mid, body in BODIES.items()], project_id=1)
    for mid, body in BODIES.items():
        _artifact(db, "extract_v1", mid, {"patient_context": extract_context(body)},
                  {"hash": _hash_of(db, mid)})
    monkeypatch.setattr(patient_context_refresh, "context_view_read",
                        lambda conn, pid, cfg=None: (None, {"complete": True, "status": "complete", "sources": {}}))
    yield db
    db.close()


def _empty_replies(monkeypatch):
    monkeypatch.setattr(patient_context_view, "replies", lambda db, project_id: {"items": []})


def test_review_queues_are_source_linked_citations(context_db, monkeypatch):
    monkeypatch.setattr(patient_context_view, "replies", lambda db, project_id: {"items": [
        {"message_id": 5, "at": "2026-11-15T10:30:00+09:00", "text": "残薬を数えてください",
         "sender": "看護師 合成", "reply": "返信の記録なし", "reply_state": None, "unverified": False},
    ]})
    out = patient_review_view.review(context_db.db, 1, cfg={})
    sections = {section["key"]: section for section in out["sections"]}
    assert list(sections) == ["adherence", "adverse", "requests", "followup", "condition"]

    adherence = sections["adherence"]["items"][0]
    assert adherence["message_id"] == 1 and adherence["project_id"] == 1
    assert adherence["text"] == "残薬: 3日分"
    assert adherence["details"] == [{"key": "residual_quantity", "label": "残薬", "value": "3日分"}]
    assert "投稿1" in adherence["source"] and adherence["source_kind"] == "chat"

    adverse = sections["adverse"]
    assert adverse["total"] == 2
    assert {row["text"] for row in adverse["items"]} == {"副作用症状: 架空発疹", "副作用への対応: 中止相談"}
    assert all(row["message_id"] == 2 for row in adverse["items"])

    request = sections["requests"]["items"][0]
    assert request["message_id"] == 5 and request["text"] == "残薬を数えてください"
    assert request["state_label"] == "返信の記録なし" and request["reply_state"] is None
    assert "11/15 10:30" in request["source"] and "投稿5" in request["source"]

    assert sections["followup"]["items"][0]["text"] == "次回確認事項: 架空薬の残数"
    condition = sections["condition"]["items"][0]
    assert condition["category"] == "observations" and condition["text"] == "体温: 37.0℃"
    for key in ("adherence", "adverse", "followup", "condition"):
        assert all(row["posted_at_ts"] and row["message_id"] for row in sections[key]["items"])


def test_changed_source_posts_do_not_stay_in_review_queues(context_db, monkeypatch):
    _empty_replies(monkeypatch)
    context_db.db.execute("UPDATE messages SET content_hash='edited' WHERE message_id=1")
    context_db.db.commit()
    sections = {section["key"]: section for section in patient_review_view.review(context_db.db, 1, cfg={})["sections"]}
    assert sections["adherence"]["items"] == []
    assert sections["adverse"]["total"] == 2


def _review_record(project_id, rows):
    sections = []
    for key, label in patient_review_view.REVIEW_SECTIONS:
        items = rows.get(key, [])
        sections.append({"key": key, "label": label, "items": items, "total": len(items),
                         "truncated": False, "limit": patient_review_view.REVIEW_LIMIT})
    return {"project_id": project_id, "as_of": None, "analysis_incomplete": False,
            "status": [f"合成状態{project_id}"], "sections": sections}


def test_care_review_merges_integrated_rooms_in_time_order_with_room_status(monkeypatch):
    rows11 = [{"project_id": 11, "message_id": mid, "posted_at_ts": float(mid), "text": f"合成11-{mid}"}
              for mid in range(1, 11)]
    rows22 = [{"project_id": 22, "message_id": mid, "posted_at_ts": float(mid), "text": f"合成22-{mid}"}
              for mid in range(11, 26)]
    records = {11: _review_record(11, {"adherence": rows11}), 22: _review_record(22, {"adherence": rows22})}
    monkeypatch.setattr(patient_channels, "view_projects", lambda view, allowed, project: (11, 22))
    monkeypatch.setattr(mcs_util, "load_config", lambda: {})
    monkeypatch.setattr(patient_review_view, "review", lambda db, pid, cfg=None: records[pid])
    view = SimpleNamespace(db=object(), meta={"generation_id": "synthetic"})

    out = local_chat_view.care_review(view, None, 11)
    assert out["project_ids"] == [11, 22]
    review = out["review"]
    assert review["as_of"] is None
    assert review["status"] == ["MCS ID 11: 合成状態11", "MCS ID 22: 合成状態22"]
    adherence = next(section for section in review["sections"] if section["key"] == "adherence")
    assert adherence["total"] == 25 and len(adherence["items"]) == patient_review_view.REVIEW_LIMIT
    assert adherence["truncated"] is True
    assert [row["posted_at_ts"] for row in adherence["items"][:3]] == [25.0, 24.0, 23.0]
    assert adherence["items"][-1]["posted_at_ts"] == 6.0
    assert {row["project_id"] for row in adherence["items"]} == {11, 22}


def test_review_keeps_distinct_assertions_and_only_source_quotes(context_db, monkeypatch):
    _empty_replies(monkeypatch)
    ev = patient_context_view.evidence(context_db.db, 1, cfg={})
    base = {"message_id": 1, "category": "symptoms", "source": "chat", "quote": "架空症状なし",
            "subject": "patient", "reported_subject": "family", "temporal": {"period": "past"},
            "mention": {"negated": True, "unverified": True}, "view_bucket": "history"}
    attachment = {**base, "source": "attachment_ocr", "message_id": 0, "parent_message_id": 2,
                  "attachment_id": 3, "page": 1, "source_key": "attachment_ocr:synthetic", "source_artifact_id": 4}
    ev["items"] = [
        base, dict(base), {**base, "subject": "family"}, {**base, "reported_subject": "patient"},
        {**base, "details": [{"key": "severity", "value": "合成"}]},
        {**base, "quote": "", "text": "照合できない抽出文"},
        {**base, "message_id": 0, "source": "summary"},
        attachment, {**attachment, "page": 2}, {**attachment, "attachment_id": 5},
        *({**base, "quote": "合" * 500 + tail} for tail in ("甲", "乙")),
    ]
    monkeypatch.setattr(patient_context_view, "evidence", lambda *args, **kwargs: ev)
    rows = patient_review_view.review(context_db.db, 1, cfg={})["sections"][-1]["items"]
    assert len(rows) == len({row["id"] for row in rows}) == 9
    assert all(row["text_kind"] == "quote" and row["quote"] == row["text"] for row in rows)
    assert all(row["unverified"] and row["mention"]["negated"] for row in rows)
    assert all(row["temporal"]["period"] == "past" and row["view_bucket"] == "history" for row in rows)
    assert {(r["subject"], r["reported_subject"]) for r in rows} == {
        ("patient", "family"), ("family", "family"), ("patient", "patient")}
    assert sum(len(row["text"]) == 500 for row in rows) == 2
    ocr = [r for r in rows if r["source_kind"] == "attachment_ocr"]
    assert {(r["attachment_id"], r["page"]) for r in ocr} == {(3, 1), (3, 2), (5, 1)}
    assert all(r["message_id"] == r["parent_message_id"] == 2 and r["source_artifact_id"] == 4 for r in ocr)


def test_review_separates_actions_and_preserves_reply_evidence(context_db, monkeypatch):
    events = [{"message_id": mid, "reply_state": state, "same_time_unordered": True, "revision": "synthetic"}
              for mid, state in [(6, "cancel"), (7, "done")]]
    requests = [{"message_id": 1, "text": "合成依頼", "reply_events": events, "reply_conflict": True},
                {"message_id": 2, "text": "別の合成依頼", "reply_evaluation": "unavailable"}]
    monkeypatch.setattr(patient_context_view, "replies", lambda *args: {"items": requests})
    sections = patient_review_view.review(context_db.db, 1, cfg={})["sections"]
    unknown, conflict = next(s["items"] for s in sections if s["key"] == "requests")
    assert conflict["text_kind"] == "action" and conflict["action"] == "合成依頼" and conflict["quote"] is None
    assert conflict["reply_conflict"] and conflict["reply_events"] == events
    assert unknown["reply_evaluation"] == "unavailable" and unknown["reply_events"] == []
