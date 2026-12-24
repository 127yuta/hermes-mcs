"""合成メモの切り出し、重複、未配置、患者・版の境界を確かめる。"""
import json

import pytest

import homecare_inference_bench as bench
import homecare_memos
import homecare_testkit as kit
import homecare_visits
import pharmacy_memo_draft as draft
from mcs_util import locate_quote_span
from pharmacy_records_reports import TEXT_LIMITS


def assign(text, *groups):
    return draft.accept({"memo": text}, {"items": [{"number": n, "fields": fields} for n, fields in groups]})


def test_verbatim():
    text = "「残りは３．５日分。」と本人が話した｡\r\n保管を説明した。保管を説明した。続き"
    items = assign(text, (1, ["leftover", "guidance", "leftover"]), (2, ["storage"]),
                   (4, ["interactions", "patient_specific", "leftover_none", "unknown"]), (99, ["storage"]))
    assert set(items) == {"leftover", "guidance", "unplaced"}
    assert items["leftover"] == items["guidance"]
    assert [p["text"] for p in items["leftover"]] == [text.split("\r")[0]]
    assert [p["text"] for p in items["unplaced"]] == ["保管を説明した。", "保管を説明した。", "続き"]
    for parts in items.values():
        for p in parts:
            assert text[p["start"]:p["end"]] == p["text"]
    assert json.loads(draft.PURPOSE.prompt_text({"memo": text}))["memo"][3] == [4, "続き"]


def test_limits_and_untrusted_numbers():
    text = "合" * 499 + "。続き。"
    result = assign(text, (1, ["storage"]), (2, ["storage"]))
    assert len(result["storage"][0]["text"]) == 500
    assert result["unplaced"][0]["text"] == "続き。"
    assert "storage" not in assign("合" * 501, (1, ["storage"]))
    assert "storage" not in assign("合成", (True, ["storage"]), (0, ["storage"]))
    assert draft.accept({"memo": "合成"}, {"items": [], "text": "書き換え"}) is None
    assert set(draft.FIELDS) == TEXT_LIMITS.keys() - {"interactions", "patient_specific"}


def test_contact_text_is_eligible_but_clinical_selections_are_not():
    result = assign("合成の連絡。", (1, ["contact_physician", "contact_team", "adverse_event", "leftover_adjustment"]))
    assert set(result) == {"contact_physician", "contact_team"}
    assert result["contact_physician"][0]["text"] == result["contact_team"][0]["text"] == "合成の連絡。"


def test_synthetic_cases_and_default():
    purpose, rows, _, level = bench.load(draft.CODE)
    assert level is None and purpose is kit.REGISTRY.inferences[draft.CODE]
    for row in rows:
        text = row["material"]["memo"]
        keys = list(row["expect"].keys() - {"unplaced"})
        actual = assign(text, (1, keys))
        assert actual == row["expect"]
        for key in keys:
            for p in actual[key]:
                assert locate_quote_span(text, p["text"]) == (p["start"], p["end"])


def test_only_latest_saved_memo(tmp_path):
    db = kit.connect(tmp_path / "homecare.db")
    actor = kit.first_staff(db)["staff_id"]
    patient = kit.patient(db, actor)["patient_id"]
    visit = homecare_visits.create(db, kit.REGISTRY, {"patient_id": patient, "staff_id": actor,
        "kind": "pharmacy.home_visit", "visit_date": "2026-12-10", "start_time": "10:00"}, actor=actor)
    first = homecare_memos.add(db, visit["visit_id"], "合成メモ", actor=actor)
    ids = {"id": first["memo_id"]}
    assert draft.subject(db, ids) == patient
    assert draft.collect(db, ids) == ({"memo": "合成メモ"}, [first["memo_id"], visit["version"]])
    homecare_memos.add(db, visit["visit_id"], "合成の訂正", actor=actor)
    with pytest.raises(ValueError, match="not_found"):
        draft.collect(db, ids)
    db.close()


def test_marks_only_for_drugs_missing_from_both_sources(tmp_path, monkeypatch):
    import pharmacy_api
    import pharmacy_conversation_terms as terms

    db = kit.connect(tmp_path / "homecare.db")
    actor = kit.first_staff(db)["staff_id"]
    patient = kit.patient(db, actor)["patient_id"]
    visit = homecare_visits.create(db, kit.REGISTRY, {"patient_id": patient, "staff_id": actor,
        "kind": "pharmacy.home_visit", "visit_date": "2026-12-10", "start_time": "10:00"}, actor=actor)
    body = "📝カセヌ錠、フセヌ錠、ミセヌ錠を２錠"
    memo = homecare_memos.add(db, visit["visit_id"], body, actor=actor)
    monkeypatch.setattr(terms, "prescription", lambda *args: (["カセヌ"], [], []))
    monkeypatch.setattr(terms, "dictionary_names", lambda rows: (["フセヌ"], None))
    params = dict(patient=str(patient), visit=str(visit["visit_id"]), memo=str(memo["memo_id"]))

    def read(**changes):
        return pharmacy_api.read(db, "conversation-marks", params | changes, registry=kit.REGISTRY)

    start = body.index("ミセヌ")
    assert read() == {"memo_id": memo["memo_id"], "marks": [
        dict(start=start, end=start + 3, kind="drug", match=False)]}
    assert draft.collect(db, {"id": memo["memo_id"]})[0]["memo"] == body
    for wrong in (dict(patient=str(patient + 1)), dict(memo=str(memo["memo_id"] + 1))):
        with pytest.raises(ValueError):
            read(**wrong)
    db.close()
