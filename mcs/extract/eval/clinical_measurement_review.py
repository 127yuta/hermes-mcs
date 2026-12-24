"""Compare flat vitals with literal readings, keeping alternatives out of patient records."""
from dataclasses import dataclass, field
import re

from clinical_report import REPORT_REFERENCE, received_report
import clinical_scope
import clinical_values as values
import clinical_measurements as sources
from measurement_timeline import ambiguous_patient_context, measurement_sentence


@dataclass(frozen=True)
class Reading:
    """One source reading. Pressure is always a pair. Offsets index the unmodified source."""
    key: str
    numbers: tuple = field(repr=False)
    span: tuple = field(repr=False)
    unit: str = field(repr=False)


@dataclass(frozen=True)
class VitalReview:
    key: str
    decision: str
    reason: str
    candidate: Reading | None = None
    superseded: Reading | None = None


# A correction must name one measurement, with no intervening subject, time, other
# quantity or trailing qualification. Use a closed sentence grammar, not the last
# number in the message. A second, unrelated assertion precludes automatic filling.
_LEAD = (r"\s*(?:訂正(?:します)?[。:、,\s]+)?"
         r"(?:(?:本人|患者|利用者|本日|現在|今日|今)(?:の|は|が)?[、,\s]*){0,3}")
_LINK = (r"(?:"
         r"(?:では|で|じゃ)なく(?:て)?[、,\s]*(?:正しくは|実際は)?"
         r"|(?:は|が)?(?:誤記|誤り|間違い)(?:でした|です)?[。、,\s]+(?:正しくは|実際は)"
         r"|[、,。]\s*(?:正しくは|実際は)"
         r"|(?P<from>から))")
_END = r"\s*(?(from)(?:に|へ|と)訂正(?:しました|します)?|(?:(?:に|へ|と)訂正(?:しました|します)?|です|でした)?)[。!\s]*"
_REVIEW_MARK = re.compile(r"(?:では|で|じゃ)なく|正しくは|実際は|訂正|撤回|誤記|誤り|取り消|取消")
_QUALIFIED = re.compile(r"約|およそ|前後|程度|以上|以下|未満|超え|推定|目標|基準|見込|予定|[〜~]|(?:℃|°C|度|%)台")
_SIGNED_OR_BOUND = re.compile(r"(?:[<>](?:[ \t]*=)?|[≤≥≦≧±+−\-≈≒])\s*$")
_REFERENCE = re.compile(r"(?:これ|それ|(?:この|その|先ほどの|先程の|上記の|直前の|先の|前の)?"
                        r"(?:測定値|数値|値|結果|記録|記載|投稿))(?:は|を|が)?\s*")
_CHANGE = r"(?:訂正|撤回|取り?消)"
_ERROR = r"(?:誤り|誤記|間違い)"
_COMPLETE = rf"(?:{_CHANGE}し(?:ます|ました)|{_ERROR}(?:です|でした))"
_RETRACTED = rf"(?:{_COMPLETE}|{_CHANGE}|{_ERROR})"
_RETRACTION = re.compile(_RETRACTED + r"[。!;\s]*")
_NOTICE = rf"(?:訂正|撤回|取り?消し?|追記|修正|{_ERROR})"
_NO_CHANGE = re.compile(
    rf"{_NOTICE}(?:[ \t]*[、,・やと][ \t]*{_NOTICE}){{0,5}}[ \t]*(?:は|が|も)?[ \t]*"
    r"(?:ありません|ない|なし|無し|不要)(?:です)?[ \t]*(?=[。!;；\n]|$)")
_KEYS = {"bt": ("bt",), "bp": ("sbp", "dbp"), "hr": ("hr",), "rr": ("rr",),
         "spo2": ("spo2",), "bs": ("bs",)}


_FORM = {
    "bt": (r"体温|BT|KT", r"[0-9]{2}(?:\.[0-9])?", r"℃|°C|度"),
    "bp": (r"血圧|BP", r"[0-9]{2,3}[ \t]*/[ \t]*[0-9]{2,3}", r"(?:mmHg)?"),
    "hr": (r"脈拍|心拍数?|HR", r"[0-9]{2,3}", r"回/分|拍/分|bpm"),
    "rr": (r"呼吸数|RR", r"[0-9]{1,2}", r"回/分"),
    "spo2": (r"SpO[2₂]|酸素飽和度", r"[0-9]{2,3}", "%"),
    "bs": (r"血糖値?|BS|Glu", r"[0-9]{2,4}", r"mg/dL"),
}


def _grammar(label, number, unit):
    def token(name):
        return rf"(?P<{name}>{number})[ \t]*(?P<{name}_unit>{unit})"
    return re.compile(
        rf"{_LEAD}(?:{label})[ \t]*[はが:]?[ \t]*"
        rf"(?:{token('old')}[ \t]*{_LINK}[\s、,:]*(?:(?:{label})[はが:]?[ \t]*)?)?"
        rf"{token('new')}{_END}", re.I)


_GRAMMAR = {key: _grammar(*form) for key, form in _FORM.items()}
_MEASUREMENT_DETAIL = r"(?:の(?:測定値|実測値|数値|値|結果|記録|記載|報告))?"
_LABELS = {key: values._outside_words(label) for key, (label, _, _) in _FORM.items()}
_MEASUREMENT_CLAUSE = (rf"(?<![A-Za-z])(?:{'|'.join(_LABELS.values())})[ \t]*{_MEASUREMENT_DETAIL}"
                       rf"[はをがも][ \t]*(?:{_RETRACTED}|正しい(?:です)?が?|正しく)")
_REPORTED_CLAUSES = re.compile(
    rf"(?:[「『](?P<quote>[^「『」』]+)[」』]"
    rf"|(?P<plain>{_MEASUREMENT_CLAUSE}(?:[ \t]*[、,][ \t]*{_MEASUREMENT_CLAUSE}){{0,5}}))"
    rf"[ \t]*(?:[、,][ \t]*)?(?P<ref>{REPORT_REFERENCE.pattern})(?=(?P<tail>[^。！？!?;；\n、,]*[、,]?))", re.I)
_NEW_MEASUREMENT_CLAUSE = re.compile(
    rf"({_MEASUREMENT_CLAUSE}[ \t]*)[、,]"
    rf"(?=[ \t]*(?!{_NOTICE}|報告|確認|連絡|指摘|可能性)[一-龥々ァ-ヶーA-Za-z0-9₂]{{2,16}}"
    rf"[ \t]*{_MEASUREMENT_DETAIL}[はをがもに][ \t]*[^\s。、,;；!?！？])", re.I)
_NAMED_RETRACTION = {
    key: re.compile(rf"(?<![A-Za-z])(?P<label>{label})[ \t]*"
                    rf"{_MEASUREMENT_DETAIL}(?:は|を|が|も|の|について)?[ \t]*"
                    rf"(?:{_RETRACTED}[ \t]*(?=[。!;；\n]|$)|{_COMPLETE}[ \t]*(?=[、,]))", re.I)
    for key, label in _LABELS.items()
}
_END_UNIT = {key: re.compile(rf"[ \t]*(?:{unit})[ \t]*(?:でした|です)?(?:[。!、,;\n]|$)", re.I)
             for key, (_, _, unit) in _FORM.items()}


def _current(text, span):
    return (clinical_scope.source_axes(text, *span, axis_version=12) == ("patient", "current")
            and clinical_scope.patient_source_scope(text, *span, measurement=True) == "patient"
            and not ambiguous_patient_context(text, span[0]))


def _report_context(text):
    """Preserve source offsets and exclude receipt times from the measured values."""
    parts, start = [], 0
    for match in _REPORTED_CLAUSES.finditer(text):
        reference = REPORT_REFERENCE.match(text, match.start("ref"))
        received = received_report(text, reference, match.end("tail"))
        if not received:
            parts.extend((text[start:match.start()], " " * len(match[0])))
            start = match.end()
            continue
        # Close the assertion at the quote. Only the digits of the confirmed
        # outer predicate belong to a clock (e.g. 14:20), never the next clause.
        end = match.end("quote" if match["quote"] else "plain")
        parts.extend((text[start:end], "。", " " * (match.end() - end - 1),
                      re.sub(r"\d", " ", received[0])))
        start = received.end()
    parts.append(text[start:])
    return "".join(parts)


def _read(text, key, match, name):
    if not match[name] or not _current(text, match.span(name)):
        return None
    numbers = tuple(float(x) if "." in x else int(x) for x in match[name].split("/"))
    parsed = dict(zip(_KEYS[key], numbers, strict=True))
    if values._possible(parsed) != parsed or key == "bp" and numbers[0] <= numbers[1]:
        return None
    return Reading(key, numbers, match.span(name), match[name + "_unit"])


def _explicit(text):
    if len(text) > 512:
        return None
    for key, grammar in _GRAMMAR.items():
        match = grammar.fullmatch(text)
        if not match:
            continue
        new = _read(text, key, match, "new")
        old = _read(text, key, match, "old")
        if new is None or match["old"] and (
                old is None or old.unit.casefold() != new.unit.casefold() or old.numbers == new.numbers):
            return None
        return new, old
    return None


def _unique_match(text, matches):
    """Ignore explicitly historical or other-person readings before counting present owners."""
    if len(matches) == 1:
        return matches[0]
    found = None
    for match in matches:
        left = clinical_scope.assertion_start(text, match.start())
        owner, period = clinical_scope.source_axes(text[left:match.end()], match.start() - left, match.end() - left,
                                                   default="unknown", axis_version=12)
        if owner in ("family", "other") or period == "past":
            continue
        if owner != "patient" or found is not None:
            return None
        found = match
    return found


def _followup_denies(text, context, end, key):
    """A named retraction can refer back across sentences. A bare reference cannot."""
    boundary = sources._SENTENCE.search(context, end)
    if boundary is None:
        return False
    following = context[boundary.end():].lstrip()
    if not following:
        return False
    for match in _NAMED_RETRACTION[key].finditer(context, boundary.end()):
        owner, period = clinical_scope.source_axes(text, *match.span("label"), default="unknown", axis_version=12)
        if owner in ("patient", "unknown") and period == "current":
            return True
    sentence = measurement_sentence(following, (0, 1))
    if _RETRACTION.fullmatch(sentence):
        return True
    sentence = re.sub(r"^(?:但し|ただし|実際には|実際は|訂正)[、,: \t]*", "", sentence)
    label = _FORM[key][0]
    reference = _REFERENCE.match(sentence) or re.match(
        rf"(?:この|その|先ほどの|先程の|上記の|直前の|先の|前の)?(?:{label})(?:は|を|が)\s*", sentence, re.I)
    if reference:
        if (sources._correction_candidate(sentence, measurement_context=True)
                or re.match(r"誤|訂正|撤回|(?:では|じゃ)(?:ない|ありません|なく)", sentence[reference.end():])):
            return True
        sentence = sentence[reference.end():]
    reading = rf"(?:測定値|実測値|数値|値|結果|記録|測定(?:結果)?|もの|{label})"
    return bool(re.match(rf"(?:(?:本人|患者|利用者)(?:の{reading})?|実測値?)(?:では|じゃ)(?:ない|ありません|なく)"
                         r"|(?:(?:本人|患者|利用者)は)?(?:測定|実測)(?:は|を)?(?:していない|していません|せず|なし)",
                         sentence, re.I)
                or re.fullmatch(rf"(?:{clinical_scope.FAMILY_PERSON}|{clinical_scope.OTHER_PERSON}|別人|別の人)"
                                rf"(?:の{reading})?(?:です|でした|の間違いです)[。!;\s]*", sentence, re.I))


def _support(text, context, key, raw):
    """A contextual check may support an existing result, never supply a new number."""
    if values._possible(raw) != raw or values.grounded_vitals(text, raw) != raw:
        return "value_or_label"
    spans = []
    for side, value in raw.items():
        matches = [m for m in sources._vital_matches(text, side, value)
                   if values._written_as(text, *m.span(), side)]
        match = _unique_match(text, matches)
        if match is None:
            return "ambiguous"
        span = match.span()
        if not _current(text, span):
            return "subject_or_time"
        unit = sources._vital_unit(text, text, match, side)
        sentence = measurement_sentence(context, span) or ""
        if (_REVIEW_MARK.search(sentence) or sources.measurement_retracted(context, span, target=side, unit=unit)):
            return "possible_correction"
        if (sources._UNCERTAIN.search(sentence) or _QUALIFIED.search(sentence)
                or sources._instrument_failure(text, key)):
            return "uncertain"
        spans.append(values._reading_span(text, *span))
    if key == "bp" and (len(set(spans)) != 1 or raw["sbp"] <= raw["dbp"]):
        return "pair"
    start, end = spans[0]
    if not _END_UNIT[key].match(text, end) or not re.fullmatch(_FORM[key][1], text[start:end]):
        return "value_or_label"
    if _SIGNED_OR_BOUND.search(text, 0, start):
        return "uncertain"
    if _followup_denies(text, context, end, key):
        return "possible_correction"
    for other in values._vital_numbers(text):
        if (not start <= other.start() < end and values._nearest_vital_label(text, *other.span()) == key
                and _current(text, other.span())):
            return "ambiguous"
    return None


def review_vitals(body, vitals):
    """Review each stored vital once. Only a self-contained explicit reading can fill a gap."""
    if not isinstance(vitals, dict):
        return [VitalReview("unknown", "hold", "shape")]
    text = values.fold_width(body)
    explicit = _explicit(text)
    # Unconfirmed quotations cannot supply a reading or compete with a
    # reading outside the quote. Preserve offsets for units, owner and time.
    if vitals and ("との" in text or "という" in text):
        text = _report_context(text)
    context = text
    if vitals:
        # Split independent predicates (体温は誤り、脈拍は正しい) before
        # masking negated lists (訂正、追記はありません) in either clause.
        context = _NEW_MEASUREMENT_CLAUSE.sub(r"\1。", context)
        context = _NO_CHANGE.sub(lambda m: " " * len(m[0]), context)
    result = []
    for key, sides in _KEYS.items():
        raw = {side: vitals[side] for side in sides if side in vitals}
        new, old = explicit if explicit and explicit[0].key == key else (None, None)
        if not raw and not new:
            continue
        if raw and (len(raw) != len(sides) or any(type(n) not in (int, float) for n in raw.values())):
            result.append(VitalReview(key, "hold", "pair" if len(raw) != len(sides) else "shape"))
        elif new:
            found = tuple(raw.values())
            if not raw:
                result.append(VitalReview(key, "missing", "explicit", new, old))
            elif found == new.numbers:
                result.append(VitalReview(key, "supported", "explicit", new, old))
            elif old and found == old.numbers:
                result.append(VitalReview(key, "correction", "superseded", new, old))
            else:
                result.append(VitalReview(key, "hold", "value_or_label"))
        elif reason := _support(text, context, key, raw):
            result.append(VitalReview(key, "hold", reason))
        else:
            result.append(VitalReview(key, "supported", "context"))
    if vitals.keys() - values._VITAL_CLASS.keys():
        result.append(VitalReview("unknown", "hold", "shape"))
    return result
