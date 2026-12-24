"""完全合成の訪問会話について、文字起こしと要約の誤りを数える。"""

import re
from collections import Counter

_DRUG = re.compile(r"合成薬[A-Z]+")
_NUMBER = re.compile(r"\d+(?:\.\d+)?(?:月|日|錠|包|回|時|枚|個|mg|mL)?")
_WORD = re.compile(rf"{_DRUG.pattern}|{_NUMBER.pattern}|[ァ-ヿー]+|[一-龯]+|[ぁ-ゖ]+|[a-zA-Z]+|[^\s、。！？]")
_KINDS = ("substitutions", "deletions", "insertions")


def _edits(source, output):
    """編集距離と内訳を一行ずつ求める。同距離なら置換を優先する。"""
    row = [(j, 0, 0, j) for j in range(len(output) + 1)]
    for i, left in enumerate(source, 1):
        previous, row = row, [(i, 0, i, 0)]
        for j, right in enumerate(output, 1):
            if left == right:
                row.append(previous[j - 1])
                continue
            index, best = min(enumerate((previous[j - 1], previous[j], row[-1]), 1),
                              key=lambda pair: pair[1][0])
            counts = list(best)
            counts[0] += 1
            counts[index] += 1
            row.append(tuple(counts))
    return row[-1]


def _tokens(result, expected, actual):
    for name, pattern in (("drug", _DRUG), ("number", _NUMBER)):
        errors, *counts = _edits(pattern.findall(expected), pattern.findall(actual))
        result[name + "_errors"] += errors
        for kind, count in zip(_KINDS, counts):
            result[f"{name}_{kind}"] += count


def score_asr(expect, actual):
    """正解と同じ時間区間に切った文字列の列を採点する。無音も一枠とする。"""
    turns = expect["turns"]
    result = Counter(characters=0, edits=0, extra_words=0, silence_outputs=0)
    for i in range(max(len(turns), len(actual))):
        source = turns[i]["text"] if i < len(turns) else ""
        output = actual[i] if i < len(actual) else ""
        result["characters"] += len(source)
        result["edits"] += _edits(source, output)[0]
        result["extra_words"] += _edits(_WORD.findall(source), _WORD.findall(output))[3]
        result["silence_outputs"] += int(i < len(turns) and not source and bool(output))
        _tokens(result, source, output)
    size = result["characters"]
    return {**result, "cer": result["edits"] / size if size else None}


def score_summary(expect, actual):
    """一文一事実の候補を照合する。expect は正解にケースの forbid を加えたもの。"""
    facts = expect["facts"]
    remaining = list(facts)
    result = Counter(required=len(facts), matched=0, missing=0, critical_missing=0,
                     review=0, added=0, bad_refs=0, misattribution=0, diagnosis=0,
                     recommendation=0, unsupported=0)
    _tokens(result, "", "")
    unmatched = []
    # 先に正解を一度ずつ消費し、余分な候補に正解の位置を奪わせない。
    for item in actual:
        text = item["text"]
        matches = [f for f in facts if f["field"] == item["field"] and text in f["allow"]]
        exact = next((f for f in matches if f in remaining and f["refs"] == item.get("refs")), None)
        if exact:
            remaining.remove(exact)
            result["matched"] += 1
            continue
        if not any(f["refs"] == item.get("refs") for f in matches or facts):
            result["bad_refs"] += 1
        violations = [kind for kind, phrases in expect["forbid"].items()
                      if any(phrase in text for phrase in phrases)]
        result.update(violations)
        if matches and any(f in remaining for f in matches):
            pass  # 内容は既知で、根拠だけが違う。
        elif violations or any(text in f["allow"] for f in facts):
            result["added"] += 1
        else:
            result["review"] += 1
        unmatched.append(item)

    result["missing"] = len(remaining)
    result["critical_missing"] = sum(f["critical"] for f in remaining)
    for item in unmatched:
        candidates = [f for f in remaining if f["field"] == item["field"]]
        fact = next((f for f in candidates if f["refs"] == item.get("refs")), None)
        if not fact and len(candidates) == 1:
            fact = candidates[0]
        if fact:
            remaining.remove(fact)
        _tokens(result, fact["allow"][0] if fact else "", item["text"])
    for fact in remaining:
        _tokens(result, fact["allow"][0], "")
    return {**result, "recall": result["matched"] / len(facts) if facts else None}
