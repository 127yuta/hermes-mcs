"""推論へ回す前の節の絞り込みと、読取り結果の引用の照合（#713）。

語の手がかり（入院・退院・外泊・往診・訪問・通所・変更・中止・延期）と日付らしい文字が
同じ節にあるものだけを残す。否定・家族の話・過去・条件つきの節は推論へ回す前に落とす。
読取り結果の引用は本文の1か所に決まらない項目を捨てる——根拠のない項目は出さない。
「読み取れなかった」と「該当なし」を分けるのは呼び出し側の記録で、このモジュールは数えない。"""
from __future__ import annotations

import re
import unicodedata

CUES = ("入院", "退院", "外泊", "往診", "訪問", "通所", "変更", "中止", "延期")
_DATE_LIKE = re.compile(r"(?:\d{4}[-/年]\d{1,2}[-/月]\d{1,2}|\d{1,2}[/月]\d{1,2}日?|明日|今日|本日|明後日|来週|曜日)")
_NEGATION = ("ではありません", "ではない", "しません", "なし", "不要", "ありません")
_FAMILY = ("家族", "息子", "娘", "兄", "姉", "弟", "妹", "夫", "妻", "母", "父")
_PAST = ("しました", "だった", "済み", "先日")
_CONDITIONAL = ("かもしれません", "かもしれない", "場合は", "ときは", "なったら")
_CLAUSE = re.compile(r"[^\n。！？!?]+[。！？!?]?")


def clauses_with_cues(text):
    """節ごとに、手がかりと日付らしさがあり・落とす条件に掛からないものだけを返す。"""
    if not isinstance(text, str):
        return []
    norm = unicodedata.normalize("NFKC", text)
    out = []
    for match in _CLAUSE.finditer(norm):
        clause = match.group(0)
        if not any(cue in clause for cue in CUES) or not _DATE_LIKE.search(clause):
            continue
        if any(x in clause for x in _NEGATION):
            continue
        if any(x in clause for x in _FAMILY):
            continue
        if any(x in clause for x in _CONDITIONAL):
            continue
        if any(x in clause for x in _PAST):
            continue
        out.append(clause)
    return out


def locate_quote(quote, body):
    """引用が本文の1か所にだけあるときその位置を返す。0か所・複数か所は None（項目を捨てる側）。"""
    if not quote or not isinstance(body, str):
        return None
    norm_body = unicodedata.normalize("NFKC", body)
    norm_quote = unicodedata.normalize("NFKC", str(quote))
    first = norm_body.find(norm_quote)
    if first < 0 or norm_body.find(norm_quote, first + 1) >= 0:
        return None
    return (first, first + len(norm_quote))


def validate_items(items, body):
    """読取り結果のうち、引用が本文の1か所に決まるものだけを残す。捨てた数も返す。"""
    kept, dropped = [], 0
    for item in items:
        span = locate_quote(item.get("quote"), body)
        if span is None:
            dropped += 1
            continue
        kept.append({**item, "span": span})
    return {"items": kept, "dropped": dropped,
            "note": "引用が本文の1か所に決まらない項目は捨てます。根拠のない項目は出しません。"}
