"""合成の時間区間と一文ずつのスタブで採点の内訳を検証する。"""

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
