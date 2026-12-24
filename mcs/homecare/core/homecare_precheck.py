"""書面と渡された記録を照合し、出力前に確かめる箇所を返す（#719）。"""
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

import clinical_medication_text as medication
from homecare_document_checks import MAX_SOURCE_CHARS, figure_spans
from mcs_util import fold_map
from referral_document import written_dates


@dataclass(frozen=True)
class Text:
    item: str
    label: str
    value: str
    kinds: tuple[str, ...] = ("drug", "amount", "date", "party")


@dataclass(frozen=True)
class Drug:
    name: str
    strengths: tuple[str, ...] = ()
    per_dose: tuple[str, ...] = ()
    per_day: tuple[str, ...] = ()
    days: tuple[str, ...] = ()
    previous: bool = False
    daily_dose: tuple[str, ...] = ()


@dataclass(frozen=True)
class Material:
    drugs: tuple[Drug, ...] = ()
    dates: tuple[tuple[str, str], ...] = ()
    other_patients: tuple[str, ...] = ()
    own_names: tuple[str, ...] = ()
    recipient_names: tuple[str, ...] = ()
    internal_texts: tuple[str, ...] = ()
    recognise: Callable[[str], bool] | None = None


@dataclass(frozen=True)
class Issue:
    kind: str
    item: str
    start: int
    end: int
    found: str
    against: str
    row: str = ""
    choices: tuple = ()


@dataclass(frozen=True)
class Result:
    issues: tuple[Issue, ...]
    unread_dates: int
    notices: tuple[str, ...]


_SENTENCE = re.compile(r"[^。！？!?\r\n]+")
_CHANGE = re.compile("前回|から|→|変更|増量|減量|中止")
_ROLE = re.compile("変更|開始|中止|処方|訪問|次回")
_DATE = re.compile(
    r"(?<![\d./])((?:(?:(?:明治|大正|昭和|平成|令和)(?:元|\d{1,3})|\d{4})年)?\d{1,2}月\d{1,2}日"
    r"|(?:\d{4}/)?\d{1,2}/\d{1,2}(?![\d/])|\d{4}-\d{1,2}-\d{1,2}(?!\d))"
    r"\s*(?:\(([月火水木金土日])(?:曜(?:日)?)?\)|([月火水木金土日])曜(?:日)?)?")
_WEEK = "月火水木金土日"
_UNIT = re.compile(r"\s*(ミリグラム|㎎|mg|mcg|μg|g|ml|%|錠|包|枚|カプセル|回|日分|日間|日)")
_NAME = re.compile(r"[一-龠々ァ-ヶーa-z][一-龠々ァ-ヶーa-z0-9]{0,38}?(?:"
                   + medication.MED_FORMS + r")(?=\d|は|を|が|、|$)")


def _fold(value):
    return fold_map(value, casefold=True)[0]


def _unit(value):
    return {"ミリグラム": "mg", "mcg": "μg", "日分": "日", "日間": "日"}.get(value, value)


def _quantity(value):
    spans = list(figure_spans(value))
    if len(spans) == 1:
        _, end, number = spans[0]
        return number, _unit(_fold(value[end:]))
    return None


def _amounts(value, offset, drugs, emit):
    for start, end, number in figure_spans(value):
        match = _UNIT.match(value, end)
        if not match:
            continue
        unit = _unit(_fold(match[1]))
        prefix = _fold(value[max(0, start - 8):start])[-2:]
        if unit == "日":
            if match[1] == "日" or prefix.endswith("月"):
                continue
            field = "days"
        elif unit == "回":
            if prefix != "1日":
                continue
            field = "per_day"
        elif prefix in ("1回", "1日"):
            field = "per_dose" if prefix == "1回" else "daily_dose"
        elif unit in ("錠", "包", "枚", "カプセル"):
            continue
        else:
            field = "strengths"
        expected = [v for drug in drugs for v in getattr(drug, field)]
        if field == "strengths" and not expected:
            expected = [s for drug in drugs if (s := medication.medication_surface(drug.name)["strength"])]
        if expected and not any(_quantity(v) in ((number, unit), (number, "")) for v in expected):
            emit("amount", offset + start, offset + match.end(), "、".join(expected))


def _medicines(raw, material, emit):
    folded, starts, ends = fold_map(raw, casefold=True)
    names = {}
    for drug in material.drugs:
        name = _fold(drug.name)
        strength = medication.medication_surface(name)["strength"]
        if strength:
            name = name.removesuffix(strength)
        if name:
            names.setdefault(name, []).append(drug)
    spans = [(m.start(), m.end()) for name in names for m in re.finditer(re.escape(name), folded)]
    spans.extend(m.span() for m in _NAME.finditer(folded)
                 if not re.search(r"\d錠$", m[0]) and not medication.GENERIC_MEDICATION_FORM.fullmatch(m[0]))
    if material.recognise:
        spans.extend(m.span() for m in medication.written_medication_mentions(folded)
                     if material.recognise(m[0]))
    mentions = []
    for start, end in sorted(set(spans), key=lambda pair: (pair[0], -pair[1])):
        if not mentions or mentions[-1][1] <= start:
            mentions.append((start, end))
    change = _CHANGE.search(raw)
    for index, (start, end) in enumerate(mentions):
        drugs = [d for d in names.get(folded[start:end], ()) if change or not d.previous]
        if not drugs:
            emit("drug", starts[start], ends[end - 1], "、".join(d.name for d in material.drugs if not d.previous)
                 or "現在の処方を確かめる")
            continue
        left = ends[end - 1]
        right = starts[mentions[index + 1][0]] if index + 1 < len(mentions) else len(raw)
        _amounts(raw[left:right].translate(_WIDTH).lower(), left, drugs, emit)


_WIDTH = str.maketrans("ＭＧｍｇＬｌ％／－（）", "MGmgLl%/-()")


def _dates(raw, material, emit):
    if not _ROLE.search(raw):
        return 0
    unread = 0
    for match in _DATE.finditer(raw.translate(_WIDTH)):
        token, short, long = match.groups()
        if token.count("/") == 1:
            token = token.replace("/", "月") + "日"
        parsed = written_dates(token)
        if not parsed or not parsed[0]["valid"]:
            unread += 1
            continue
        value = parsed[0]["value"]
        weekday = short or long
        same = [iso for _, iso in material.dates if iso == value or
                (value.startswith("--") and iso[4:] == value[1:])]
        if not same or (weekday and all(_WEEK[date.fromisoformat(iso).weekday()] != weekday for iso in same)):
            against = "、".join(f"{label} {iso}（{_WEEK[date.fromisoformat(iso).weekday()]}）"
                               for label, iso in material.dates)
            emit("date", match.start(), match.start(1) + len(match[0].rstrip()), against or "記録の日付を確かめる")
    return unread


def _parties(raw, material, emit):
    folded, starts, ends = fold_map(raw, casefold=True)
    others = set(map(_fold, material.other_patients)) - set(map(_fold, material.own_names))
    notes = {_fold(m[0]) for text in material.internal_texts for m in _SENTENCE.finditer(text)}
    for words, minimum, label in ((others, 3, "患者の氏名を確かめる"), (notes, 12, "内部の注意書きを確かめる")):
        for word in sorted(words):
            if len(word) >= minimum:
                for hit in re.finditer(re.escape(word), folded):
                    emit("party", starts[hit.start()], ends[hit.end() - 1], label)
    if material.recipient_names:
        for line in re.finditer(r"^[^\r\n。]{1,100}?(?:御中|先生|様)[ \t　]*$", raw, re.M):
            name = re.sub(r"^(?:宛先:)?(.*?)(?:御中|先生|様)$", r"\1", _fold(line[0]))
            if name not in set(map(_fold, material.recipient_names)):
                emit("party", *line.span(), "、".join(material.recipient_names))


def compare(texts, material):
    """照合位置は各項目の原文の文字単位、終端を含まない。"""
    issues = []
    unread = 0
    limited = False
    for text in texts:
        if len(text.value) > MAX_SOURCE_CHARS:
            raise ValueError("invalid_fields")

        def emit(kind, start, end, against, *, item=text, base=0):
            if kind in item.kinds:
                issues.append(Issue(kind, item.item, base + start, base + end,
                                    item.value[base + start:base + end], against))

        if "party" in text.kinds:
            _parties(text.value, material, emit)
        for sentence in _SENTENCE.finditer(text.value):
            def report(*args, base=sentence.start(), send=emit):
                send(*args, base=base)

            if "date" in text.kinds:
                unread += _dates(sentence[0], material, report)
            if "drug" in text.kinds or "amount" in text.kinds:
                limited |= material.recognise is None
                _medicines(sentence[0], material, report)
    notices = ("薬の名前は一部だけ照合しています。",) if limited else ()
    return Result(tuple(issues), unread, notices)
