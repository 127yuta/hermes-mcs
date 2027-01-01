"""書面と渡された記録を照合し、出力前に確かめる箇所を返す（#719）。"""
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date

import clinical_medication_text as medication
from homecare_document_checks import figure_spans
from mcs_util import fold_map
from referral_document import written_dates

# 照合する書面の1項目の上限（文字）。
MAX_SOURCE_CHARS = 200_000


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
    total: tuple[str, ...] = ()


@dataclass(frozen=True)
class Collation:
    """A provider-specific collation contribution (#2003): who collates, against what,
    and how the execution ended.

    ``provider`` identifies the contributing occupation's collation (the pharmacy's drug
    master), ``target`` what the text is collated against (the current prescriptions),
    and ``state`` is ``executed`` when the collation actually ran or ``failed`` when its
    material could not be fetched. The contribution never appears in a composition whose
    occupations do not declare it: without it the drug/amount check kinds are inert, so a
    composition that runs no prescription collation never shows a prescription mismatch.
    """
    provider: str
    target: str
    state: str = "executed"

    def __post_init__(self):
        if (not isinstance(self.provider, str) or not self.provider
                or not isinstance(self.target, str)
                or self.state not in ("executed", "failed")):
            raise ValueError("invalid_fields")


@dataclass(frozen=True)
class Material:
    drugs: tuple[Drug, ...] = ()
    dates: tuple[tuple[str, str], ...] = ()
    other_patients: tuple[str, ...] = ()
    own_names: tuple[str, ...] = ()
    recipient_names: tuple[str, ...] = ()
    internal_texts: tuple[str, ...] = ()
    recognise: Callable[[str], bool] | None = None
    # None: this composition contributes no drug collation — drug/amount kinds are inert.
    # "failed": the material could not be fetched — mismatches are never emitted, and the
    # review is told to confirm against the original instead of silently omitting the check.
    collation: Collation | None = None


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


@dataclass(frozen=True)
class OutputDeclaration:
    """出力種別ごとの照合契約。計画・報告・予定表は種別別の宣言で接続する。"""
    output_kind: str
    label: str
    kinds: tuple[str, ...]
    tracks_source_change: bool = False


OUTPUT_DECLARATIONS = {
    "document": OutputDeclaration("document", "書面", ("drug", "amount", "date", "party"), tracks_source_change=True),
    "care-plan-document": OutputDeclaration("care-plan-document", "計画書", ("drug", "amount", "date", "party"),
                                            tracks_source_change=True),
    "daily-visits": OutputDeclaration("daily-visits", "その日の訪問の一覧", ("date", "party", "amount")),
    "schedule-patient": OutputDeclaration("schedule-patient", "患者・家族向け予定表", ("date", "party"),
                                          tracks_source_change=True),
    "schedule-facility": OutputDeclaration("schedule-facility", "施設向け予定表", ("date", "party"),
                                           tracks_source_change=True),
    "schedule-organization": OutputDeclaration("schedule-organization", "関係事業所向け予定表", ("date", "party"),
                                               tracks_source_change=True),
}


def declaration(output_kind: str) -> OutputDeclaration:
    """登録済みの出力種別宣言を返す。未登録の種別は拒否する。"""
    spec = OUTPUT_DECLARATIONS.get(output_kind)
    if spec is None:
        raise ValueError("unknown_output_kind")
    return spec


def compare_output(output_kind: str, texts, material: Material) -> Result:
    """出力種別宣言に定められた照合群だけを適用して照合する。"""
    spec = declaration(output_kind)
    allowed = frozenset(spec.kinds)
    scoped = tuple(replace(text, kinds=tuple(kind for kind in text.kinds if kind in allowed)) for text in texts)
    return compare(scoped, material)


_SENTENCE = re.compile(r"[^。！？!?\r\n]+")
DOSE_UNIT = r"ミリグラム|㎎|mg|mcg|μg|g|ml|%|錠|包|枚|カプセル"
_AMOUNT_UNIT = rf"{DOSE_UNIT}|回|日分|日間|日"
_UNIT = re.compile(rf"\s*({_AMOUNT_UNIT})")
_CHANGE = re.compile(rf"前回|→|変更|増量|減量|中止|\d(?:{DOSE_UNIT}|回|日分)から")
_RATIO = re.compile(r"\s*/\s*(?:dl|ml|l|kg|g)(?![a-z])")
_DAILY = re.compile(r"\s*/\s*日")
_REMAINDER = re.compile(r"残(?:薬|り)?(?:は|が|の|:)?(?:あと)?(?:約|およそ)?$")
_DOSE_SUM = re.compile(r"(?<!\d)1(日|回)量?の?合?計:?$")
_TIMED_SUM = re.compile(r"(?:朝|昼|夕|夜|寝る前|就寝前)(?:食[前後]?)?の?合?計:?$")
_TOTAL = re.compile(r"(?:合計|(?<![時集統会設推累小])計|全部で|総数|全量):?$")
_COUNT_FORM = re.compile(rf"[\d半一二三四五六七八九十](?:{medication.MED_FORMS})$")
_ROLE = re.compile(r"次回(?:の?訪問)?|変更|開始|終了|中止|処方|調剤|訪問|依頼")
# 前回の日付は材料に無いので、今回の訪問や処方の日付とは比べない（前回だけを別の役割として扱う）。
_BEFORE = re.compile(
    rf"(前々?回(?:の?(?:{_ROLE.pattern}|受診))?|次の訪問|{_ROLE.pattern})"
    r"(?:の日|日|時|予定日?)?\s*(?:は|の)?\s*[:：(（]?\s*$")
_AFTER = re.compile(rf"\s*(?:に|から)?({_ROLE.pattern})")
_DATE = re.compile(
    r"(?<![\d./])((?:(?:(?:明治|大正|昭和|平成|令和)(?:元|\d{1,3})|\d{4})年)?\d{1,2}月\d{1,2}日"
    rf"|(?:\d{{4}}/)?\d{{1,2}}/\d{{1,2}}(?![\d/]|\s*(?:{DOSE_UNIT}))"
    r"|\d{4}-\d{1,2}-\d{1,2}(?!\d))"
    r"\s*(?:\(([月火水木金土日])(?:曜(?:日)?)?\)|([月火水木金土日])曜(?:日)?)?", re.I)
_FRACTION_AFTER_UNIT = re.compile(rf"(?:{DOSE_UNIT})\s*\(\s*$", re.I)
_WEEK = "月火水木金土日"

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


def _amounts(value, offset, drugs, emit, notices, *, totals=False, totals_only=False):
    for start, end, number in figure_spans(value):
        match = _UNIT.match(value, end)
        prefix = _fold(value[max(0, start - 12):start])
        if not match:
            if not totals_only and (_DOSE_SUM.search(prefix) or prefix.endswith(("1回", "1回量", "1日", "1日量"))):
                notices.add("単位を読み取れない用量は照合していません。")
            continue
        unit = _unit(_fold(match[1]))
        if (_REMAINDER.search(prefix) or prefix.endswith("/") or
                _RATIO.match(value, match.end())):
            continue
        daily = _DAILY.match(value, match.end())
        dose_sum = _DOSE_SUM.search(prefix)
        if _TIMED_SUM.search(prefix):
            continue
        if dose_sum and unit not in ("回", "日"):
            if "残" in prefix or (daily and dose_sum[1] == "回"):
                continue
            field = "daily_dose" if dose_sum[1] == "日" else "per_dose"
        elif _TOTAL.search(prefix) and unit in ("錠", "包", "枚", "カプセル"):
            if not totals or daily or "残" in prefix or len(drugs) != 1:
                continue
            field = "total"
        elif totals_only:
            continue
        elif daily and unit not in ("日", "回"):
            field = "daily_dose"
        elif unit == "日":
            if match[1] == "日" or prefix.endswith("月"):
                continue
            field = "days"
        elif unit == "回":
            if not prefix.endswith("1日"):
                continue
            field = "per_day"
        elif prefix.endswith(("1回", "1回量", "1日", "1日量")):
            field = "per_dose" if prefix.endswith(("1回", "1回量")) else "daily_dose"
        elif unit in ("錠", "包", "枚", "カプセル"):
            continue
        else:
            field = "strengths"
        expected = [v for drug in drugs for v in getattr(drug, field)]
        # 1回量を錠数から重量へ換算するには、ここで扱わない薬学的な判断が要る。
        if field in ("per_dose", "daily_dose", "total"):
            known = [(v, _quantity(v)) for v in expected]
            expected = [v for v, q in known if q and q[1] == unit]
            if not expected:
                different = [v for v, q in known if q and _UNIT.fullmatch(q[1])]
                if different:
                    emit("amount", offset + start, offset + (daily or match).end(),
                         "、".join(different) + "（単位が異なるため換算していません）")
                elif known:
                    notices.add("記録の単位を読み取れない用量は照合していません。")
                continue
        if expected and not any(_quantity(v) in ((number, unit), (number, "")) for v in expected):
            emit("amount", offset + start, offset + (daily or match).end(), "、".join(expected))


def _drug_names(drugs):
    names = {}
    for drug in drugs:
        name = _fold(drug.name)
        strength = medication.medication_surface(name)["strength"]
        if strength:
            name = name.removesuffix(strength)
            if not drug.strengths:
                drug = replace(drug, strengths=(strength,))
        if name:
            names.setdefault(name, []).append(drug)
    pattern = re.compile("|".join(map(re.escape, sorted(names, key=len, reverse=True)))) if names else None
    return names, pattern


def _medicines(raw, material, drug_index, emit, previous, notices):
    folded, starts, ends = fold_map(raw, casefold=True)
    names, pattern = drug_index
    spans = [m.span() for m in pattern.finditer(folded)] if pattern else []
    spans.extend(m.span() for m in _NAME.finditer(folded)
                 if not m[0].endswith(("粘着テープ", "サージカルテープ")) and not _COUNT_FORM.search(m[0])
                 and not medication.GENERIC_MEDICATION_FORM.fullmatch(m[0]))
    if material.recognise:
        spans.extend(m.span() for m in medication.written_medication_mentions(folded)
                     if material.recognise(m[0]))
    mentions = []
    for start, end in sorted(set(spans), key=lambda pair: (pair[0], -pair[1])):
        if not mentions or mentions[-1][1] <= start:
            mentions.append((start, end))
    if not mentions and previous:
        _amounts(raw.translate(_WIDTH).lower(), 0, previous, emit, notices, totals=True, totals_only=True)
    carry = ()
    change = _CHANGE.search(folded)
    for index, (start, end) in enumerate(mentions):
        drugs = [d for d in names.get(folded[start:end], ()) if change or not d.previous]
        if not drugs:
            emit("drug", starts[start], ends[end - 1], "、".join(d.name for d in material.drugs if not d.previous)
                 or "現在の処方を確かめる")
            continue
        left = ends[end - 1]
        right = starts[mentions[index + 1][0]] if index + 1 < len(mentions) else len(raw)
        if len(mentions) == 1 and "残薬" not in folded[:start] and "残り" not in folded[:start]:
            carry = drugs
        _amounts(raw[left:right].translate(_WIDTH).lower(), left, drugs, emit, notices, totals=bool(carry))
    return carry


_WIDTH = str.maketrans("ＭＧｍｇＬｌＤｄＫｋ％／－（）", "MGmgLlDdKk%/-()")


def _date_role(label):
    for word, role in (("前回", "前回"), ("前々回", "前回"), ("次", "次回")):
        if label.startswith(word):
            return role
    role = _ROLE.search(label)
    return role and role[0]


def _dates(raw, material, emit):
    if not _ROLE.search(raw):
        return 0
    unread = 0
    text = raw.translate(_WIDTH)
    for match in _DATE.finditer(text):
        token, short, long = match.groups()
        if token.count("/") == 1:
            if (_FRACTION_AFTER_UNIT.search(text, max(0, match.start() - 16), match.start())
                    and text[match.end(1):].lstrip().startswith(")")):
                continue
            token = token.replace("/", "月") + "日"
        parsed = written_dates(token)
        if not parsed or not parsed[0]["valid"]:
            unread += 1
            continue
        value = parsed[0]["value"]
        weekday = short or long
        attached = _BEFORE.search(raw[max(0, match.start() - 16):match.start()]) or _AFTER.match(raw, match.end())
        dates = material.dates
        if attached:
            role = _date_role(attached[1])
            dates = [(label, iso) for label, iso in dates if _date_role(label) == role]
            if not dates:
                continue
        same = [iso for _, iso in dates if iso == value or
                (value.startswith("--") and iso[4:] == value[1:])]
        if not same or (weekday and all(_WEEK[date.fromisoformat(iso).weekday()] != weekday for iso in same)):
            against = "、".join(f"{label} {iso}（{_WEEK[date.fromisoformat(iso).weekday()]}）"
                               for label, iso in dates)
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


def _collation_state(material):
    """The effective drug-collation state of this material (#2003).

    An explicit contribution decides first. Without one, a material carrying the
    provider's drug-collation inputs (prescription rows or the master recogniser) means
    the provider executed its collation — the long-standing pharmacy shape. A material
    with neither is no collation at all: the composition runs none, and drug/amount
    kinds stay inert instead of emitting pharmacy-shaped guidance.
    """
    if material.collation is not None:
        return material.collation.state
    if material.drugs or material.recognise is not None:
        return "executed"
    return None


def compare(texts, material):
    """照合位置は各項目の原文の文字単位、終端を含まない。"""
    issues = []
    unread = 0
    limited = False
    skipped = set()
    index = _drug_names(material.drugs)
    for text in texts:
        if len(text.value) > MAX_SOURCE_CHARS:
            raise ValueError("invalid_fields")

        def emit(kind, start, end, against, *, item=text, base=0):
            if kind in item.kinds:
                issues.append(Issue(kind, item.item, base + start, base + end,
                                    item.value[base + start:base + end], against))

        if "party" in text.kinds:
            _parties(text.value, material, emit)
        previous, last = (), 0
        for sentence in _SENTENCE.finditer(text.value):
            def report(*args, base=sentence.start(), send=emit):
                send(*args, base=base)

            if "date" in text.kinds:
                unread += _dates(sentence[0], material, report)
            if ("drug" in text.kinds or "amount" in text.kinds) and _collation_state(material) == "executed":
                limited |= material.recognise is None
                gap = text.value[last:sentence.start()]
                if gap not in ("\n", "\r", "\r\n"):
                    previous = ()
                previous = _medicines(sentence[0], material, index, report, previous, skipped)
                last = sentence.end()
    notices = ("医薬品マスターが使えないため、文中の薬の名前は一部だけ照合しています。",) if limited else ()
    if _collation_state(material) == "failed":
        # 照合材料を取得できなかった確認は省略しない: 不一致は出さず、原文での再確認へ戻す
        notices += ("処方の照合材料を取得できなかったため、薬の名前と用量は照合できていません。原文で確認してください。",)
    return Result(tuple(issues), unread, notices + tuple(sorted(skipped)))
