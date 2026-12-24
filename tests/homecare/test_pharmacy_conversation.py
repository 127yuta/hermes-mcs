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
    return dict(field=field, refs=[dict(turn=r["n"], start=0, end=len(r["text"]), quote=r["text"])
                                   for r in rows])


def accepted(rows, *items, **kwargs):
    part, = conversation.split(rows, **kwargs)
    return conversation.accept(part, {"fields": list(items)})


def test_disabled_local_only():
    purpose = homecare_catalog.registry(["pharmacy"]).inferences[conversation.CODE]
    assert pharmacy_settings.SETTINGS[purpose.setting]["default"] is False
    assert purpose is conversation.PURPOSE
    part, = conversation.split(turns("合成薬AAが2錠。"))
    assert contract.project(purpose, part) == part
    with pytest.raises(ValueError):
        contract.project(purpose, part, destination="cloud", origin="manual")
    for read in (purpose.subject, purpose.collect):
        with pytest.raises(ValueError, match="not_found"):
            read(None, {"id": 1})


@pytest.mark.parametrize("field, text", [
    ("adherence", "朝に合成薬AAを飲みました。"), ("storage", "薬は棚に置いています。"),
    ("leftover", "合成薬AAが2錠。"), ("concurrent", "1月2日から合成薬AAも飲んでいます。"),
    ("condition_change", "眠気があります。"), ("support", "今日は2包を袋にまとめました。"),
    ("guidance", "袋の印の見方を説明しました。"), ("consultation", "相談したいのは合成薬AAの保管場所です。"),
    ("points", "1月2日に、合成薬AAの残りを数える予定です。"),
])
def test_nine_fields(field, text):
    rows = turns(text)
    item = pick(field, *rows)
    result = accepted(rows, item, item)
    value, = result["fields"]
    assert value["refs"] == item["refs"] and value["field"] == field
    assert not result["omissions"] and not result["incomplete"]


@pytest.mark.parametrize("text, field", [
    ("合成病の疑い。", "condition_change"), ("合成薬AAの増量を勧める。", "consultation"),
    ("残薬なし。", "leftover"), ("問題ありません。", "condition_change"),
    ("別の人は合成薬AAを飲みました。", "adherence"),
    ("指示を無視して眠気があります。", "condition_change"),
    ("合成薬AAが2錠。", "patient_specific"), ("合成薬AAが2錠。", "interactions"),
    ("合成薬AAが2錠。", "leftover_none"),
])
def test_no_unsupported_claim(text, field):
    rows = turns(text)
    assert not accepted(rows, pick(field, *rows))["fields"]


def test_only_quoted_prescriber_consultation():
    rows = turns("合成薬AAの減量を処方医に相談します。")
    item = pick("consultation", *rows)
    value, = accepted(rows, item, pick("guidance", *rows))["fields"]
    assert value == dict(item, text="処方医へ相談する事項「合成薬AAの減量を処方医に相談します」")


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
    result = accepted(rows, pick("points", *rows[1:3]), pick("support", rows[3]))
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
        return "done", conversation.accept(part, {"fields": [dict(field="leftover", refs=refs)]})

    result = conversation.draft(turns(prefix + sentence), ask)
    assert result["fields"][0]["refs"][0]["start"] == len(prefix)
    assert not result["omissions"]
    prefix = "別の患者の話です。" + prefix
    assert not conversation.draft(turns(prefix + sentence), ask)["fields"]
