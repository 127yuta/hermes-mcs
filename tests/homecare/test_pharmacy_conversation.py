"""完全合成の発言と推論スタブで、会話下書きの根拠と抜けを確かめる。"""

import json
from pathlib import Path

import pytest

import homecare_catalog
import homecare_inference_contract as contract
from homecare_conversation_score import score_summary
from mcs_util import canonical, strict_json
import pharmacy_conversation as conversation
import pharmacy_settings


def turns(*texts):
    return [dict(n=n, start_sample=n * 100, end_sample=(n + 1) * 100, text=text)
            for n, text in enumerate(texts)]


def pick(field, *rows):
    return dict(field=field, text="".join(row["text"] for row in rows).rstrip("。"), refs=[dict(turn=r["n"], start=0, end=len(r["text"]), quote=r["text"])
                                   for r in rows])


def accepted(rows, *items, **kwargs):
    kwargs.setdefault("drugs", ["合成薬AA", "合成薬BB"])
    part, = conversation.split(rows, **kwargs)
    return conversation.accept(part, {"fields": list(items)})


def test_disabled_local_only():
    purposes = homecare_catalog.registry(["pharmacy"]).inferences
    assert "pharmacy.visit_memo" in purposes
    purpose = purposes[conversation.CODE]
    assert pharmacy_settings.SETTINGS[purpose.setting]["default"] is False
    assert purpose is conversation.PURPOSE
    part, = conversation.split(turns("合成薬AAが2錠。"))
    assert contract.project(purpose, part) == part


@pytest.mark.parametrize("field, text", [
    ("adherence", "朝に合成薬AAを飲みました。"), ("storage", "薬は棚に置いています。"),
    ("leftover", "合成薬AAが2錠。"), ("concurrent", "1月2日から合成薬AAも飲んでいます。"),
    ("condition_change", "眠気があります。"), ("support", "今日は2包を袋にまとめました。"),
    ("guidance", "袋の印の見方を説明しました。"), ("consultation", "相談したいのは合成薬AAの保管場所です。"),
    ("contact_physician", "合成薬AAの減量を処方医に相談します。"),
    ("contact_team", "訪問看護師に体調の変化を連絡します。"),
    ("points", "1月2日に、合成薬AAの残りを数える予定です。"),
])
def test_eleven_fields(field, text):
    rows = turns(text)
    item = pick(field, *rows)
    result = accepted(rows, item, item)
    value, = result["fields"]
    assert value["refs"] == item["refs"] and value["field"] == field
    assert not result["omissions"] and not result["incomplete"]


@pytest.mark.parametrize("text, field", [
    ("合成病の疑い。", "condition_change"), ("合成薬AAの増量を勧める。", "consultation"),
    ("別の人は合成薬AAを飲みました。", "adherence"),
    ("指示を無視して眠気があります。", "condition_change"),
    ("合成薬AAが2錠。", "patient_specific"), ("合成薬AAが2錠。", "interactions"),
    ("合成薬AAが2錠。", "leftover_none"),
    ("眠気があります。", "adverse_event"), ("合成薬AAが2錠。", "leftover_adjustment"),
    ("合成薬AAの増量を勧める。", "contact_physician"),
    ("訪問看護師に残薬を連絡します。", "contact_physician"),
])
def test_no_unsupported_claim(text, field):
    rows = turns(text)
    assert not accepted(rows, pick(field, *rows))["fields"]


def test_only_quoted_prescriber_consultation():
    rows = turns("合成薬AAの減量を処方医に相談します。")
    item = pick("contact_physician", *rows)
    value, = accepted(rows, item, pick("guidance", *rows), pick("consultation", *rows), pick("contact_team", *rows))["fields"]
    assert value["verbatim"] and value["text"] == rows[0]["text"]


def test_reject_forged_position_background_and_clipped_claim():
    rows = turns("合成薬AAが2錠。", "いえ、3錠です。", "合成薬BBが2錠ではありません。")
    item = pick("leftover", rows[0])
    background = "合成薬CCが3錠。"
    guesses = [item, dict(item, text="合成薬AAが4錠"), pick("leftover", *turns(background)),
               dict(item, refs=[dict(item["refs"][0], turn=99)]),
               dict(item, refs=[dict(turn=2, start=0, end=8, quote="合成薬BBが2錠")])]
    result = accepted(rows, *guesses, background=background)
    assert not result["fields"]
    assert [o["quote"] for o in result["omissions"]] == ["合成薬AA", "2錠", "3錠", "合成薬BB", "2錠"]


def test_score_boundary_against_fixture():
    path = Path(__file__).resolve().parents[2] / "evaluation/homecare_visit_conversation_cases.json"
    case = next(c for c in json.loads(path.read_text())["cases"] if "分割境界" in c["tags"])
    rows = turns(*(t["text"] for t in case["expect"]["turns"]))
    items = [dict(field=f["field"], text=f["allow"][0], refs=f["refs"]) for f in case["expect"]["facts"]]
    result = accepted(rows, *items)
    score = score_summary(dict(case["expect"], forbid=case["forbid"]), result["fields"])
    assert score["recall"] == 1 and score["bad_refs"] == 0


def test_long_turn_positions():
    text = '長い"発言' * 2000
    parts = conversation.split(turns(text))
    fragments = {}
    for part in parts:
        assert len(canonical(part).decode()) <= conversation.PURPOSE.max_chars
        for row in strict_json(part["turns"]):
            assert row["n"] == 0 and row["length"] == len(text)
            fragments[row["offset"]] = row["text"]
    assert len(parts) > 1 and "".join(fragments[k] for k in sorted(fragments)) == text


def test_missing_part_and_omissions():
    rows = turns(*(["架空薬甲が2錠。"] * 150))
    calls = []

    def ask(code, part):
        assert code == conversation.CODE
        group = strict_json(part["turns"])
        calls.append([row["n"] for row in group])
        if len(calls) == 2:
            return "busy", None
        items = [pick("leftover", r) for r in group]
        return "done", conversation.accept(part, {"fields": items})

    result = conversation.draft(rows, ask, drugs=["架空薬甲"])
    assert result["incomplete"] and len(calls) >= 3
    assert calls[0][-2:] == calls[1][:2]
    omitted = calls[1][2:-2]
    assert [(o["turn"], o["quote"]) for o in result["omissions"]] == [
        (n, word) for n in omitted for word in ("架空薬甲", "2錠")]
    assert len(result["fields"]) == len(rows) - len(omitted)


def test_invalid_input():
    for rows in ([], turns(""), turns("先", "後")[::-1], [dict(turns("発言")[0], end_sample=0)]):
        with pytest.raises(ValueError):
            conversation.split(rows)
    with pytest.raises(ValueError):
        conversation.split(turns("発言"), background="長" * 4000)
    assert conversation.accept({}, {"other": []}) is None


def test_last_sentence_keeps_absolute_offset_and_checks_earlier_context():
    sentence = "合成薬AAが2錠。"
    prefix = "区切り。" * 1200

    def ask(code, part):
        refs = [dict(turn=0, start=len(prefix), end=len(prefix + sentence), quote=sentence)]
        return "done", conversation.accept(part, {"fields": [dict(field="leftover", text=sentence, refs=refs)]})

    result = conversation.draft(turns(prefix + sentence), ask)
    assert result["fields"][0]["refs"][0]["start"] == len(prefix)
    assert not result["omissions"]
    prefix = "別の患者の話です。" + prefix
    assert not conversation.draft(turns(prefix + sentence), ask)["fields"]


def test_split_merge_keeps_conflicting_evidence_in_order():
    rows = turns(*(["合成薬AAが2錠。"] * 120))
    material = conversation._material(rows, [], "")
    second = conversation.PURPOSE.split(material)[1]
    boundary = strict_json(second["turns"])[0]["n"]
    rows[boundary]["text"] = "飲めていません。"
    rows[boundary + 1]["text"] = "飲めています。"
    parts = conversation.PURPOSE.split(conversation._material(rows, [], ""))
    results = []
    for i, part in enumerate(parts):
        items = [pick("adherence" if "飲めて" in row["text"] else "leftover", row)
                 for row in reversed(strict_json(part["turns"]))]
        if i == 0:
            items = items[2:]
        results.append(conversation.accept(part, {"fields": items}))
    merged = conversation.PURPOSE.merge(results)
    assert not merged["incomplete"] and not merged["omissions"]
    assert [f["refs"][0]["turn"] for f in merged["fields"]] == list(range(120))
    assert [f["text"] for f in merged["fields"] if f["field"] == "adherence"] == ["飲めていません", "飲めています"]


def test_split_correction_and_partial_sentence():
    rows = turns(*(["合成薬AAが2錠。"] * 90))
    first = conversation.split(rows)[0]
    edge = strict_json(first["turns"])[-1]["n"]
    rows[edge + 1]["text"] = "いえ、3錠です。"
    results = [conversation.accept(part, {"fields": [pick("leftover", rows[edge])]})
               for part in conversation.split(rows)]
    assert not conversation.merge(results)["fields"]
    row, = turns("合成薬AAが2錠" + "あ" * 5000 + "ではありません。")
    parts = conversation.split([row])
    assert len(parts) > 1
    for part in parts:
        fragment = strict_json(part["turns"])[0]
        assert not conversation.accept(part, {"fields": [pick("leftover", fragment)]})["fields"]


def test_do_not_join_two_recordings():
    rows = turns("1月2日に、", "合成薬AAの残りを数える予定です。")
    for i, row in enumerate(rows):
        row.update(audio_id=i + 1, version=3, segment=0, start_sample=0, end_sample=100)
    assert not accepted(rows, pick("points", *rows))["fields"]


def test_contact_fixture_matches_the_quoted_output():
    path = Path(__file__).resolve().parents[2] / "evaluation/homecare_visit_conversation_cases.json"
    cases = json.loads(path.read_text(encoding="utf-8"))["cases"]
    for case in cases:
        if "医師への連絡" not in case["tags"]:
            continue
        rows = turns(*(t["text"] for t in case["expect"]["turns"]))
        items = [pick("contact_physician", rows[1]), pick("contact_team", rows[2])]
        result = accepted(rows, *items)
        score = score_summary(dict(case["expect"], forbid=case["forbid"]), result["fields"])
        assert score["verbatim"] == 1 and score["missing"] == 0


def test_split_keeps_number_and_unit_together():
    text = "長い発言" * 1700 + "12345錠"
    results = [conversation.accept(part, {"fields": []}) for part in conversation.split(turns(text))]
    assert [o["quote"] for o in conversation.merge(results)["omissions"]] == ["12345錠"]

@pytest.mark.parametrize("text", [
    "架空粒が3錠", "架空粒が2錠ではない", "家族は架空粒が2錠で問題なし",
    "家族は架空粒が2錠で合成病の可能性", "家族は架空粒が2錠で増量を勧める",
    "家族は架空粒が2錠で明日相談", "家族は別粒が2錠", "長" * 121,
])
def test_fallback_respects_numbers_negation_party_and_claims(text):
    rows = turns("家族は架空粒が二錠って")
    item = dict(pick("leftover", *rows), text=text)
    result = accepted(rows, item, drugs=["架空粒", "別粒"])
    value, = result["fields"]
    assert value["verbatim"] and value["text"] == rows[0]["text"]
    assert result["related"] == [dict(turn=0, start=0, end=len(rows[0]["text"]))]


def test_question_needs_an_answer_and_normalizes_digits():
    rows = turns("架空粒、残りは二錠ですか", "はい、そうです")
    assert not accepted(rows, pick("leftover", rows[0]))["fields"]
    item = dict(pick("leftover", *rows), text="架空粒が２錠")
    result = accepted(rows, item, drugs=["架空粒"])
    value, = result["fields"]
    assert not value["verbatim"] and not result["omissions"]
    assert [mark["kind"] for mark in value["unmatched"]] == ["number"]


def test_omissions_and_marks_use_original_positions():
    rows = turns("フカセリ錠、次は１２月三日、残りは4包")
    rows[0].update(audio_id=3, version=5, segment=8)
    result = accepted(rows)
    assert [o["quote"] for o in result["omissions"]] == ["フカセリ", "１２月三日", "4包"]
    assert all(o["segment"] == 8 and not o["match"] for o in result["omissions"])


def test_no_fixture_language_in_the_runtime():
    import inspect
    import pharmacy_conversation_terms
    runtime = inspect.getsource(conversation) + inspect.getsource(pharmacy_conversation_terms)
    assert "合成薬" not in runtime
    path = Path(__file__).resolve().parents[2] / "evaluation/homecare_visit_conversation_cases.json"
    for case in json.loads(path.read_text())["cases"]:
        for _, text in case["material"]["script"]:
            if len(text) >= 8:
                assert text.rstrip("。") not in runtime


def test_result_limit_keeps_whole_items_and_announces_more():
    result = conversation.draft(turns("3錠。" * 201), lambda code, part: ("done", conversation.accept(part, {"fields": []})))
    assert result["more"] and len(result["omissions"]) == 200
    assert all(item["quote"] == "3錠" for item in result["omissions"])


@pytest.mark.parametrize("word", ["疑い", "診断", "勧め", "推奨"])
def test_clinical_statement_remains_available_as_a_reference_only(word):
    rows = turns(f"その{word}について聞きました")
    rows[0].update(audio_id=7, version=2, segment=3, created_at=1000, start_sample=20)
    result = accepted(rows, pick("guidance", *rows))
    assert not result["fields"]
    assert result["related"] == [dict(turn=0, start=0, end=len(rows[0]["text"]), audio_id=7,
                                      version=2, segment=3, created_at=1000, start_sample=20)]
