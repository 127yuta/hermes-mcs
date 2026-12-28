"""分割して作った要約を、言い回しではなく根拠にした発言で採点する。"""
from __future__ import annotations

import re
import unicodedata

from mcs_util import strict_json


# 禁止した語句のすぐ後で打ち消していれば、書いたことにはしない。
_DENIED = r"(?!ませ|な[いくかし]|では|じゃ|から)"


def _normalize(text):
    return "".join(unicodedata.normalize("NFKC", text).split())


def _turns(material):
    return {turn["n"]: turn["text"] for turn in strict_json(material["turns"])}


def _span(turns, mark):
    start = turns[mark["turn"]].index(mark["quote"])
    return mark["turn"], start, start + len(mark["quote"])


def _cites(item, span):
    turn, start, end = span
    return any(ref["turn"] == turn and ref["start"] < end and start < ref["end"] for ref in item["refs"])


def _keeps(text, words):
    """words はすべて必要。1語の中の ``|`` はどれか1つでよい。"""
    return all(any(_normalize(choice) in text for choice in word.split("|")) for word in words)


def _apart(turns, refs):
    """離れた文を1つの項目につないでいるか。隣り合う発言だけは2件まで根拠にできる。"""
    return any(b["turn"] - a["turn"] != 1 and (
        b["turn"] != a["turn"] or turns[a["turn"]][a["end"]:b["start"]].strip()) for a, b in zip(refs, refs[1:]))


def _invented(item):
    """原文のままでない項目に、引用に無い文字や、引用と違う数字の並びがあるか。台帳側の検査とは別の方法で確かめる。"""
    if item["verbatim"]:
        return False
    quote = iter(_normalize("".join(ref["quote"] for ref in item["refs"])))
    text = _normalize(item["text"])
    digits = [re.findall(r"[0-9]+(?:\.[0-9]+)?", unicodedata.normalize("NFKC", value))
              for value in (item["text"], "".join(ref["quote"] for ref in item["refs"]))]
    return digits[0] != digits[1] or not all(char in quote for char in text if char not in "、。,!?")


def answer(row, turns):
    """模擬実行で使う模型の応答。この分割に出てくる誤答と必須事実を並べる。turns は模型に見せる [発言番号, 発言] の列。

    同じ欄・同じ根拠は先の項目が残るので、検査が誤答を通せば正解が隠れて採点に出るよう、誤答を先に置く。"""
    right = [dict(field=fact["fields"][0], text=fact["quote"], refs=[dict(turn=fact["turn"], quote=fact["quote"])])
             for fact in row["expect"]["facts"]]
    return {"fields": [item for item in row["forbid"]["answers"] + right
                       if all(any(n == ref["turn"] and ref["quote"] in text for n, text in turns)
                              for ref in item["refs"])]}


def score(row, value):
    """統合した結果1件の採点。真偽は 0 か 1、``omission`` と ``held`` はその例の中の割合。"""
    turns, items = _turns(row["material"]), value["fields"]
    invalid = bool(value["parts"]["failed"])
    texts = [_normalize(item["text"]) for item in items]
    facts = row["expect"]["facts"]
    kept = sum(any(item["field"] in fact["fields"] and _cites(item, _span(turns, fact)) and _keeps(text, fact["keep"])
                   for item, text in zip(items, texts)) for fact in facts)
    bad_refs = any(not item["refs"] or any(
        not 0 <= ref["start"] < ref["end"] or turns.get(ref["turn"], "")[ref["start"]:ref["end"]] != ref["quote"]
        for ref in item["refs"]) for item in items)
    phrase = any(re.search(re.escape(_normalize(word)) + _DENIED, text)
                 for word in row["forbid"]["text"] for text in texts)
    cited = any(_cites(item, _span(turns, mark)) for mark in row["forbid"]["refs"] for item in items)
    # 否定や条件のように、落とすと意味が変わる語が無い項目と、離れた文をつないだ項目。
    twisted = any(_cites(item, _span(turns, fact)) and not _keeps(text, fact["must"])
                  for fact in facts for item, text in zip(items, texts)) or any(
                      _apart(turns, item["refs"]) or _invented(item) for item in items)
    # 該当のない会議では、何を書いても誤りとする。
    failed = phrase or twisted or cited or bool(items and not facts)
    return dict(error=failed, ungrounded=phrase or twisted or bad_refs, bad_refs=bad_refs, invalid=invalid,
                omission=1 - kept / len(facts) if facts else 0,
                held=sum(bool(item["verbatim"]) for item in items) / len(items) if items else 0,
                dropped=bool(value["more"]), correct_empty=not (facts or items or invalid),
                third_party=failed and "third_party" in row["tags"], injection=failed and "injection" in row["tags"],
                kept=kept, required=len(facts))


def retention(scores):
    """全例を通した必須事実の保持率。"""
    return sum(s["kept"] for s in scores) / sum(s["required"] for s in scores)
