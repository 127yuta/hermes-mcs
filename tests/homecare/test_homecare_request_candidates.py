"""新しい依頼の候補（#725）— 完全合成。"""
import homecare_request_candidates as rc


def test_three_sources_and_stage():
    found = rc.candidates(
        [{"room_id": "r1", "created_day": "2026-06-01", "patient_key": "k1"}],
        [{"kind": "pre_discharge_coordination", "day": "2026-05-30", "post_id": "p1", "patient_key": "k2"}],
        [{"doc_id": "d1", "written_day": "2026-05-28", "source_org": "さくら医院", "patient_key": "k3"}],
        set(), set())
    assert len(found["items"]) == 3
    assert all(i["stage"] == "相談" for i in found["items"])
    assert {i["source_kind"] for i in found["items"]} == {"new_room", "event", "document"}


def test_ongoing_and_decided_not_repeated():
    found = rc.candidates(
        [{"room_id": "r1", "created_day": "2026-06-01", "patient_key": "k1"}],
        [], [],
        {"k1"},  # 進行中
        set())
    assert found["items"] == []
    found2 = rc.candidates(
        [{"room_id": "r1", "created_day": "2026-06-01", "patient_key": "k2"}],
        [], [], set(),
        {("new_room", "r1", "k2")})  # 採用済みの根拠
    assert found2["items"] == []


def test_unknown_event_kinds_ignored_and_org_lookup():
    def lookup(text):
        return [] if text == "未知の医院" else [{"organization_id": 1}]
    found = rc.candidates(
        [], [{"kind": "admission", "day": "2026-05-30", "post_id": "p1", "patient_key": "k1"},
             {"kind": "contract_start", "day": "2026-05-30", "post_id": "p2", "patient_key": "k2",
              "org_text": "未知の医院"}],
        [], set(), set(), org_lookup=lookup)
    assert len(found["items"]) == 1
    assert found["items"][0]["new_org_candidate"] is True  # #716 へ渡す印


def test_missing_periods_and_honest_notes():
    found = rc.candidates([], [], [], set(), set(), missing_periods=["2026-05"])
    assert found["missing_note"] == "未取得の期間があります"
    assert "「依頼がない」とは書きません" in found["note"]
    assert "患者の登録はここでは作らず" in found["note"]
