"""節の絞り込みと引用の照合（#713）— 完全合成。"""
from clinical_cue_filter import clauses_with_cues, locate_quote, validate_items


def test_cue_and_date_required():
    text = "6月10日に入院します。退院しました。薬を変更。"
    found = clauses_with_cues(text)
    assert found == ["6月10日に入院します。"]  # 過去の節と日付のない節は残らない


def test_negation_family_conditional_dropped():
    text = ("明日入院ではありません。明日外泊します。明後日は家族の受診があります。"
            "来週入院になるかもしれません。6月10日に退院します。")
    found = clauses_with_cues(text)
    assert "明日外泊します。" in found and "6月10日に退院します。" in found
    assert len(found) == 2


def test_quote_must_be_located_exactly_once():
    body = "明日往診します。よろしくお願いします。明日往診します。"
    assert locate_quote("明日往診します", body) is None  # 2か所
    assert locate_quote("ない文言", body) is None
    assert locate_quote("よろしくお願いします", body) is not None


def test_validate_items_drops_unlocated():
    body = "明日外泊します。来週月曜に退院します。"
    items = [{"quote": "明日外泊します", "kind": "outing"}, {"quote": "書かれていない", "kind": "discharge"}]
    found = validate_items(items, body)
    assert len(found["items"]) == 1 and found["dropped"] == 1
    assert found["items"][0]["span"] == (0, 7)
