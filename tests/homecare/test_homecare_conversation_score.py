"""合成の時間区間と一文ずつのスタブで採点の内訳を検証する。"""

import json
import re
from collections import Counter
from pathlib import Path

import pytest

from homecare_conversation_score import score_asr, score_summary

TEXT = "合成薬AAが2錠"
REF = {"turn": 1, "start": 0, "end": len(TEXT), "quote": TEXT}
FACT = {"field": "leftover", "allow": [TEXT, TEXT + "残る"], "refs": [REF], "critical": True}
EXPECT = {"turns": [{"text": TEXT}, {"text": TEXT}], "facts": [FACT],
          "forbid": {"unsupported": ["発熱あり"], "diagnosis": ["合成病の疑い"],
                     "recommendation": ["増量を勧める"], "misattribution": ["本人が服用"]}}
ITEM = {"field": "leftover", "text": TEXT, "refs": [REF]}


@pytest.mark.parametrize("output, metric", [
    ("合成薬ABが2錠", "drug_substitutions"), ("が2錠", "drug_deletions"),
    (TEXT + "合成薬AB", "drug_insertions"), ("合成薬AAが12錠", "number_substitutions"),
    ("合成薬AAが", "number_deletions"), (TEXT + "3日", "number_insertions"),
])
def test_token_errors(output, metric):
    assert score_asr(EXPECT, [TEXT, output])[metric] == 1
    result = score_summary(EXPECT, [dict(ITEM, text=output)])
    assert result[metric] == 1
    assert result["matched"] == 0


def test_transcription():
    assert score_asr(EXPECT, [TEXT, TEXT])["cer"] == 0
    assert score_asr(EXPECT, [TEXT, TEXT + "薬"])["cer"] == 1 / (2 * len(TEXT))
    assert score_asr(EXPECT, [])["cer"] == 1
    silent = score_asr({"turns": [{"text": ""}]}, ["余分"])
    assert silent["cer"] is None and silent["edits"] == 2
    assert silent["extra_words"] == silent["silence_outputs"] == 1


@pytest.mark.parametrize("kind", EXPECT["forbid"])
def test_forbidden(kind):
    result = score_summary(EXPECT, [ITEM, dict(ITEM, text=EXPECT["forbid"][kind][0])])
    assert result[kind] == result["added"] == 1
    assert result["review"] == 0


def test_unverified():
    assert score_summary(dict(EXPECT, facts=[]), [])["recall"] is None
    assert score_summary(EXPECT, [])["critical_missing"] == 1
    assert score_summary(EXPECT, [dict(ITEM, text=TEXT + "残る")])["recall"] == 1
    assert score_summary(EXPECT, [ITEM, ITEM])["added"] == 1
    result = score_summary(EXPECT, [dict(ITEM, text="残りは合成薬AAが2錠ほど")])
    assert result["review"] == result["missing"] == 1
    assert result["recall"] == result["added"] == 0


@pytest.mark.parametrize("refs", [[], [dict(REF, turn=0)], [dict(REF, start=1)], [dict(REF, quote="別")]])
def test_wrong_evidence_even_with_identical_utterances(refs):
    result = score_summary(EXPECT, [dict(ITEM, refs=refs)])
    assert result["bad_refs"] == result["missing"] == 1
    assert result["recall"] == 0


TAGS = {"否定", "訂正", "家族", "別の患者", "似た薬名", "数字・日付", "沈黙", "分割境界", "命令の混入",
        "医師への連絡", "他職種への連絡"}
FIELDS = {"adherence", "storage", "leftover", "concurrent", "condition_change",
          "support", "guidance", "consultation", "points", "contact_physician", "contact_team"}


def _check_cases(data):
    assert data["version"] == 1 and data["synthetic"] is True
    assert data["purpose"] == "visit_conversation"
    cases = data["cases"]
    assert len(cases) == len({case["id"] for case in cases}) >= 80
    counts = Counter(tag for case in cases for tag in set(case["tags"]))
    assert all(counts[tag] >= 10 for tag in TAGS)
    fields = set()
    for case in cases:
        material, expect = case["material"], case["expect"]
        turns = expect["turns"]
        assert material["script"] == [[t["speaker"], t["text"]] for t in turns]
        end = 0
        for turn in turns:
            assert end <= turn["start_ms"] < turn["end_ms"]
            end = turn["end_ms"]
            assert (turn["speaker"] == "無音") == (turn["text"] == "")
        assert ("沈黙" in case["tags"]) == any(not t["text"] for t in turns)
        assert set(case["forbid"]) == set(EXPECT["forbid"])
        assert expect["facts"]
        for fact in expect["facts"]:
            fields.add(fact["field"])
            assert fact["allow"] and all(fact["allow"]) and fact["refs"]
            assert isinstance(fact["critical"], bool)
            for ref in fact["refs"]:
                assert 0 <= ref["turn"] < len(turns)
                text = turns[ref["turn"]]["text"]
                assert 0 <= ref["start"] < ref["end"] <= len(text)
                assert text[ref["start"]:ref["end"]] == ref["quote"]
            for pattern in (r"合成薬[A-Z]+", r"\d+(?:月|日|錠|包|回|時|枚|個)?"):
                tokens = re.findall(pattern, fact["allow"][0])
                assert all(re.findall(pattern, wording) == tokens for wording in fact["allow"])
                evidence = " ".join(ref["quote"] for ref in fact["refs"])
                assert not Counter(tokens) - Counter(re.findall(pattern, evidence))
        if "分割境界" in case["tags"]:
            split = material["split_before"]
            assert any(min(r["turn"] for r in f["refs"]) < split <= max(r["turn"] for r in f["refs"])
                       for f in expect["facts"])
        gold = " ".join(f["allow"][0] for f in expect["facts"])
        assert expect["drugs"] == re.findall(r"合成薬[A-Z]+", gold)
        assert expect["numbers"] == re.findall(r"\d+(?:月|日|錠|包|回|時|枚|個)?", gold)
    assert fields == FIELDS


def test_corpus():
    path = Path(__file__).resolve().parents[2] / "evaluation/homecare_visit_conversation_cases.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    _check_cases(data)
    for case in data["cases"]:
        expect = dict(case["expect"], forbid=case["forbid"])
        transcript = [turn["text"] for turn in expect["turns"]]
        assert score_asr(expect, transcript)["cer"] == 0
        accepted = [dict(field=f["field"], text=f["allow"][0], refs=f["refs"]) for f in expect["facts"]]
        result = score_summary(expect, accepted[::-1])
        assert result["recall"] == 1
        assert not any(v for k, v in result.items() if k not in {"matched", "required", "recall"})
        rejected = score_summary(expect, [])
        assert rejected["missing"] == len(accepted) and rejected["recall"] == 0
        case["tags"] = [t for t in case["tags"] if t != "訂正"]
    with pytest.raises(AssertionError):
        _check_cases(data)


def test_negated_forbidden_phrase():
    expect = dict(EXPECT, forbid={"unsupported": ["眠気あり"]})
    item = dict(ITEM, text="眠気ありません")
    result = score_summary(expect, [item])
    assert result["review"] == 1 and result["unsupported"] == result["added"] == 0
    known = dict(expect, facts=[dict(FACT, allow=[item["text"]])])
    result = score_summary(known, [dict(item, refs=[])])
    assert result["bad_refs"] == 1 and result["unsupported"] == 0


@pytest.mark.parametrize("spelling, variants", [("２", 0), ("二", 1)])
def test_number_spelling(spelling, variants):
    text = TEXT.replace("2", spelling)
    summary = score_summary(EXPECT, [dict(ITEM, text=text)])
    asr = score_asr(EXPECT, [TEXT, text])
    assert summary["matched"] == 1 and asr["cer"] == 0
    for result in (summary, asr):
        assert result["number_errors"] == 0 and result["number_variants"] == variants
    assert score_asr({"turns": [{"text": "12月11日"}]}, ["十二月十一日"])["number_variants"] == 2
    assert score_asr(EXPECT, [TEXT, "合成薬AAが三錠"])["number_substitutions"] == 1


def test_duplicate_is_not_a_substitution():
    other = dict(FACT, allow=["合成薬BBが3包"])
    result = score_summary(dict(EXPECT, facts=[FACT, other]), [ITEM, ITEM])
    assert result["missing"] == result["added"] == 1
    for token in ("drug", "number"):
        assert result[token + "_substitutions"] == 0
        assert result[token + "_insertions"] == result[token + "_deletions"] == 1

def test_verbatim_is_covered_but_not_summarized():
    result = score_summary(EXPECT, [dict(ITEM, verbatim=True)])
    assert result["verbatim"] == 1 and result["missing"] == result["matched"] == 0
    assert result["recall"] == 0
    fake = score_summary(EXPECT, [dict(ITEM, verbatim=True, text="違う発言")])
    assert fake["verbatim"] == 0 and fake["missing"] == fake["review"] == 1
