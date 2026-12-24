"""Bind measurements, their owners and corrections to the original text without reading a ledger."""
import itertools
import re

import clinical_dates
import clinical_labs
import clinical_medication_text
import clinical_values
from clinical_scope import (CONDITION_AFTER_READING, CONDITION_LINK, DATED_MEASUREMENT, FAMILY_PERSON,
                            MEASUREMENT_LINK, OTHER_PERSON, assertion_start, patient_source_scope, source_axes)

_MAX_BODY_BYTES = 20000


def _bounded_text(value, limit):
    """Return UTF-8 size without encoding a value already over the limit."""
    if value is None:
        return 0
    if type(value) is not str or len(value) > limit or "\0" in value:
        return None
    try:
        size = len(value.encode("utf-8"))
    except UnicodeEncodeError:
        return None
    return size if size <= limit else None


_MEASUREMENT_DOUBT = (
    r"未確認|不明|未確定|未定|疑い|かもしれ|可能性|未実施|未測定|"
    r"(?:採血|測定|検査)(?:は|が|を)?(?:していない|していません|されていない|せず|しない|なし|ありません)|[?？]")
_UNCERTAIN = re.compile(rf"(?:では|じゃ|で)?(?:ない|ありません)|認めず|{_MEASUREMENT_DOUBT}")
_SENTENCE_ENDS = "。！？!?;；\n"
_SENTENCE = re.compile(f"[{_SENTENCE_ENDS}]")
_UNIT = re.compile(r"^(℃|mmHg|mg/dL|回/分|回／分|%|％)", re.I)
_VALUE_CORRECTION = re.compile(
    r"正しくは(?:ない|ありません|なく)|"
    r"(?:誤入力|入力ミス|転記ミス)(?!(?:では|じゃ)(?:ない|ありません|なく)|して(?:いない|いません))")
_REPLACEMENT_NUMBER = re.compile(r"[+＋−-]?\d+(?:[.．]\d+)?(?:\s*[/／]\s*\d+)?")
# Read source units independently of extraction metadata. No value is inferred or converted.
_WRITTEN_UNIT = rf"(?:℃|°C|度|mmHg|(?:(?:回|拍)\s*)?/\s*分|bpm|{clinical_labs._READING_UNIT})"
_SOURCE_UNIT = re.compile(rf"(?<=\d)\s*{_WRITTEN_UNIT}$", re.I)
_FOLLOWUP_ITEM = r"(?:体温|脈拍|呼吸数|血圧|血糖|SpO2|酸素飽和度|酸素飽和|[A-Za-z]+)"
# A correction to an instruction (訂正、体温は37℃以上なら連絡) leaves the
# measured value intact. Bind the condition to this number, never a later clause.
_TRIGGER_TAIL = re.compile(
    rf"(?:[ \t　]*+{_WRITTEN_UNIT})?(?:{CONDITION_AFTER_READING}|"
    r"[ \t　]*(?:の?場合|の?とき|(?:(?:以上|以下|未満|超)?(?:だっ|であ|になっ)"
    rf"|を超え|を下回っ?|を切っ?)?(?!ならびに)(?:{CONDITION_LINK})))", re.I)
_TRIGGER_LABEL = rf"(?:{_FOLLOWUP_ITEM}|{clinical_labs._LAB_SPELLINGS})値?[ \t　]*+(?:[はが:：][ \t　]*+)?"
_TRIGGER_START = re.compile(rf"[\s:：、,，]*+(?:{_TRIGGER_LABEL})?{_REPLACEMENT_NUMBER.pattern}{_TRIGGER_TAIL.pattern}", re.I)
_NOT_TRIGGER = rf"(?!(?i:{_TRIGGER_START.pattern}))"
# Declining a change preserves the reading. The proposed number itself is
# not evidence, and an obligation such as 訂正しないといけません is not a refusal.
_NO_CHANGE = (
    r"[ \t　]*+(?:[はがもを][ \t　]*+)?"
    r"(?:不要|(?:(?:する|の)?必要[はがも]?)?(?:ない|なし|無し|ありません|ございません)"
    r"|(?:し|いたし|してい)(?:ません|ない)|しておりません)"
    r"(?:です|でした|で(?:ください|下さい))?(?=$|[\s、，,。！!;；]|ので|から|が)")
_CORRECTION_VERB = rf"訂正(?!{_NO_CHANGE})"
# Only a completed denial preserves the reading. 「誤りではありませんか」
# and 「誤りではないかもしれません」 still put it in doubt.
_DENIED_ERROR = re.compile(
    r"(?:誤り|誤記)(?:では|じゃ)(?:(?:ない|ありません)(?:です)?|"
    r"なく[ \t　]*+[、，,]?[ \t　]*+(?:実測値|実際の測定値|測定結果)(?:です|でした|で間違いありません)?)"
    r"(?=$|[、，,。！!;；]|ので|から|が)")
_READING_ERROR = rf"(?!{_DENIED_ERROR.pattern})(?:誤り|誤記)"
_REPLACEMENT_START = re.compile(rf"(?:正しくは|実際は|{_CORRECTION_VERB}(?=[\s:：、,，])){_NOT_TRIGGER}[\s:：、,，]*")
# A verb closing a replacement (37℃に訂正、…) belongs to the preceding
# value even when the next clause opens with a contact threshold.
_CHANGE_TO = rf"(?:[ \t　]*+{_WRITTEN_UNIT})?[ \t　]*+[にへと][ \t　]*+"
_REPLACEMENT_END = re.compile(rf"(?<!\d){_REPLACEMENT_NUMBER.pattern}{_CHANGE_TO}{_CORRECTION_VERB}", re.I)
_DECLINED_REPLACEMENT = re.compile(rf"(?<=\d){_CHANGE_TO}訂正{_NO_CHANGE}", re.I)
_UNCONFIRMED_READING = rf"(?:まだ)?(?:未確認|未確定|不明|未実施|{clinical_values._VITAL_UNMEASURED.pattern})"
_VITAL_RECORD = r"(?:測定値|数値|値|結果|記録|記載|入力|測定)"
_PAUSED_DOUBT = re.compile(
    rf"(?<=[、,，も])[ \t　]*+{_UNCONFIRMED_READING}"
    r"(?=です|でした|のまま|[、,，。！？!?;；\s]|$)")
_VITAL_UNCERTAIN_TAIL = re.compile(
    rf"(?:[ \t　]*+{_WRITTEN_UNIT})?[ \t　]*+(?:(?:(?:は|が|も)(?:現在|本日)?|現在|本日)[ \t　]*+(?:[、,][ \t　]*+)?)?"
    rf"(?:(?:の?{_VITAL_RECORD}[はがも]?)?(?:では|じゃ|で)?(?:ありません|ない|なかった|なく|なし)|"
    rf"(?:の?{_VITAL_RECORD})?(?:は|が|で|と)?{_UNCONFIRMED_READING}|"
    r"(?:かもしれ|の可能性|と推測|と思われ|と推定)|"
    rf"(?:です|でした)?(?:という|との)?(?:の?{_VITAL_RECORD})?[はがもを]?(?:{_READING_ERROR}|{_CORRECTION_VERB}{_NOT_TRIGGER}|撤回)|"
    r"(?:の)?測定(?:は|を)?(?:していない|していません|せず|しない|予定))", re.I)
# In '132/80、正しくは120/75に訂正', the explicit replacement already identifies
# an item. Do not also read its final verb as a retraction of every item in the sentence.
_SCOPED_CORRECTION = re.compile(
    rf"(?<=\d)((?:\s*{_WRITTEN_UNIT})?(?:\s*[、,])?\s*{_REPLACEMENT_START.pattern}"
    rf"{_REPLACEMENT_NUMBER.pattern}(?:\s*(?:{_WRITTEN_UNIT}|時(?:\d+分)?|:\d{{2}}))?\s*[にへと])訂正", re.I)
_CORRECTION = re.compile(
    rf"{_READING_ERROR}|正しく(?:ない|ありません|なく)|"
    r"間違(?!いでは(?:ない|ありません|なく)|って(?:いない|いません))|"
    rf"{_CORRECTION_VERB}{_NOT_TRIGGER}|撤回|取り消|取消|"
    r"(?:数値|値|結果|記録|記載|投稿|件|内容|測定|検査|採血)"
    r"[^。！？!?;；\n]{0,60}(?:違(?:う|います|いました|った)|異な(?:る|ります|りました|った)|"
    r"誤っ(?:た|て(?:いました|いた|います|いる)))|"
    r"(?:実際(?:には|は)?|事実(?:は|としては)?)\s*(?:違(?:う|います|いました|った)|異な(?:る|ります|りました|った))")
# A reference to the reading can stand alone. The 値 in a notification
# threshold (連絡の基準値) is part of a different noun.
_MEASUREMENT_REFERENCE = re.compile(r"(?:検査|測定|実測)(?:値|結果)|数値|(?<![一-龥])(?:値|結果)")
_PREVIOUS_RECORD = r"(?:先ほど|先程|上記|直前|その|この)(?:の)?"
_RECORD_REFERENCE = re.compile(rf"{_PREVIOUS_RECORD}(?:記録|記載)[はがもをに]")
# A reference to a temperature reading can retract it without itself
# supplying a new measured value or qualifying another vital.
_CORRECTION_LABELS = {**clinical_values._VITAL_LABELS,
                      "bt": re.compile(rf"{clinical_values._VITAL_LABELS['bt'].pattern}|検温の?(?:結果|値)")}
_WRITTEN_READING = rf"{_REPLACEMENT_NUMBER.pattern}(?:\s*+{_WRITTEN_UNIT})?"
_VITAL_SUBJECT_TAIL = re.compile(
    rf"(?:数|値|飽和度)?\s*+(?:[はが:=]\s*+)?(?:{_WRITTEN_READING}\s*+)?"
    rf"(?:の?{_VITAL_RECORD})?(?:のみ|だけ)?"
    rf"(?:(?:を|から)\s*+{_WRITTEN_READING}\s*+[にへと]|[はがをのにへ])?", re.I)
_ADMIN_SUBJECT = re.compile(
    rf"(?:(?:本日|今日|明日|午前|午後|次回|{FAMILY_PERSON})の){{0,2}}"
    r"(?:面会|同意|予約|書類|日程)(?:の(?:有無|予定|日時))?[はがをも]?")
_READING_LINKS = ("と", "や", "及び", "および", "並びに", "ならびに", "・")
_LIMIT_AFTER_LABEL = re.compile(
    r"(?:数|度|値)?\s*+(?:の\s*+)?(?:(?:連絡|報告|受診|通知)の?)?(?:基準値?|閾値|しきい値|目標値)")
_OTHER_MEASUREMENT = re.compile(rf"(?:{FAMILY_PERSON}|{OTHER_PERSON})の(?:数値|値|結果|記録|測定|検査|採血)")
_OTHER_VITAL_OWNER = re.compile(rf"(?:^|[ \t　])(?:{FAMILY_PERSON}|{OTHER_PERSON})の[ \t　]*")
_ADJACENT_UNCERTAIN = re.compile(
    rf"{_MEASUREMENT_DOUBT}|確認(?:中|が必要|します|する)|"
    r"(?:です|ません|ない|でしょう)か(?:$|[、,。！？!?;；\n])"
)
_DOUBT_PREDICATE = (rf"(?:まだ|やはり)?(?:{_ADJACENT_UNCERTAIN.pattern}|"
                    rf"{_CORRECTION.pattern}|{_VALUE_CORRECTION.pattern})")
# Additive 「も誤記」 can withdraw both readings, even across a change of time.
_REFERS_BACK = re.compile(
    r"先ほど|先程|上記|直前|前述|その(?:数値|値|結果)|この(?:数値|値|結果)|同じ|ではなく"
    rf"|両方|双方|どちらも|いずれも|ともに|共に|すべて|全て|も[ \t　]*+[、，,]?[ \t　]*+{_DOUBT_PREDICATE}")
# A pause after a day (昨日は、体温…) or before a predicate (体温は、まだ未確認) keeps its subject.
_READING_CLAUSE_BREAK = re.compile(rf"(?<!昨日)(?<!昨日は)[、，,](?!\s*+{_DOUBT_PREDICATE})")
_READING_DAY_LINK = rf"(?:は|の|に)?[ \t　]*+[、，,]?[ \t　]*+(?:{MEASUREMENT_LINK}(?:は|の)?[ \t　]*+)?"
_READING_TODAY = re.compile(rf"(?:本日|今日){_READING_DAY_LINK}")
_READING_YESTERDAY = re.compile(rf"昨日{_READING_DAY_LINK}")
_READING_PERIOD = re.compile(rf"(?:(?P<am>今朝|早朝|朝|午前)|(?P<pm>午後|夕方|夕|今夜|夜)){_READING_DAY_LINK}")
_BARE_RETRACTION = re.compile(
    rf"(?:(?:これ|それ)[はもを])?(?:{_CORRECTION_VERB}(?:します|しました)?|"
    rf"(?:{_READING_ERROR}|未確認|撤回)(?:です|でした)?)[。！!;；\s]*$")
_FUTURE_FOLLOWUP = re.compile(
    rf"\s*(?:(?:明日|次回)(?:も|に)?\s*(?P<before>{_FOLLOWUP_ITEM})(?:を|の値を)"
    rf"|(?P<after>{_FOLLOWUP_ITEM})(?:を|の値を)(?:明日|次回)(?:も|に)?)"
    r"(?:確認します|確認する予定です)[。！!]?\s*", re.I
)
_STABLE_FOLLOWUP = re.compile(
    rf"\s*(?P<item>{_FOLLOWUP_ITEM})(?:は|が)(?:安定している|安定した|安定しております)"
    r"(?:ので|ため|ことから)経過を(?:確認|観察)(?:します|しています|する予定です)[。！!]?\s*", re.I
)
_INSTRUMENT_FAILURE = re.compile(
    r"(?P<device>体温計|血圧計|血糖測定器|パルスオキシメーター|"
    r"測定器|測定機器|測定機|センサー)"
    r"[^。！？!?;；\n]{0,40}?(?P<failure>故障|不良|エラー|壊れ|壊れて)"
)
_DEVICE_CLASS = {"体温計": "bt", "血圧計": "bp", "血糖測定器": "bs",
                 "パルスオキシメーター": "spo2"}


def _clearly_separate_followup(sentence, target_label):
    if target_label is None:
        return False
    for pattern in (_FUTURE_FOLLOWUP, _STABLE_FOLLOWUP):
        match = pattern.fullmatch(sentence)
        if match:
            item = next(value for value in match.groupdict().values() if value is not None)
            return target_label.fullmatch(item) is not None
    return False


def _family_fault_is_separate(sentence, match):
    device = match.group("device")
    before, separator, after = sentence.rpartition("、")
    if not separator:
        before, separator, after = sentence.rpartition(",")
    if separator and not re.search(
            r"本人|患者|利用者|私|自分|共有|共用|一緒|同じ|両方|二人|使用|使",
            before[:match.start()] + before[match.start() + len(device):]):
        owner_only = re.fullmatch(
            rf"\s*(?:{FAMILY_PERSON})(?:だけ|のみ)(?:が|は)(?:その|同じ)?"
            rf"{re.escape(device)}を(?:使いました|使用しました)[。！!]?\s*", after)
        separate_device = re.fullmatch(
            rf"\s*(?:本人|患者|利用者)(?:は|が)別の{re.escape(device)}(?:を(?:使いました|使用しました)"
            r"|で測定しました)[。！!]?\s*", after)
        if owner_only or separate_device:
            return True
    outside_device = sentence[:match.start()] + sentence[match.start() + len(device):]
    return not re.search(
        r"本人|患者|利用者|私|自分|共有|共用|一緒|同じ|両方|二人|それ|これ|使用|使|測定", outside_device)


def _instrument_failure(sentence, target_class):
    for match in _INSTRUMENT_FAILURE.finditer(sentence):
        device = match.group('device')
        device_class = _DEVICE_CLASS.get(device)
        if device_class is not None and target_class is not None and device_class != target_class:
            continue
        subject, _ = source_axes(sentence, match.start(), match.start() + len(device), default="unknown")
        if subject in ("family", "other") and _family_fault_is_separate(sentence, match):
            continue
        tail = sentence[match.end():]
        negated = re.match(r"(?:し(?:て)?|て)?(?:いなかった|いない|いません|なかった|なく|ではなかった|ではない|ではありません|はない|はありません|なし)", tail)
        remainder = tail[negated.end():] if negated else tail
        if negated and re.fullmatch(r"(?:です|でした)?[。！!]?\s*", remainder):
            continue
        return True
    return False


def _has_independent_subject(sentence, match, target_class):
    """Read only an explicit, single subject of a correction or doubt. Lists stay ambiguous."""
    start = max(0, match.start() - 192)
    before = sentence[start:match.start()].rstrip()
    if before.endswith(("、", ",", "，")):
        # 「血圧は、誤記」 binds the predicate. A bare pause after a
        # list of readings (SpO2 88%、血圧120/80、訂正) leaves it open.
        before = before[:-1].rstrip()
        if not before.endswith(("は", "が", "を", "も", "だけ", "のみ")):
            return False
    boundary = max(before.rfind(mark) for mark in "、,，")
    if ((boundary < 0 and start > 0)
            or (boundary >= 0 and before[:boundary].rstrip().endswith(_READING_LINKS))):
        return False
    subject = clinical_values.fold_width(before[boundary + 1:].strip())
    subject = re.sub(r"^(?:本人|患者|利用者)の\s*", "", subject)
    if not subject or _CORRECTION_LABELS[target_class].search(match[0]):
        return False
    # A separate administrative subject cannot withdraw a measurement.
    # An ambiguous 「も」 or an additional reading can withdraw both.
    if boundary >= 0 and _ADMIN_SUBJECT.fullmatch(subject):
        return True
    # An explicit relative's own reading can name the same vital. Require
    # its complete subject and a separate predicate, never a joint list.
    other = _OTHER_VITAL_OWNER.search(subject)
    if other and not subject[:other.start()].rstrip().endswith(_READING_LINKS):
        marker = DATED_MEASUREMENT.match(subject, other.end())
        own = subject[marker.end() if marker else other.end():].lstrip()
        if ((label := _CORRECTION_LABELS[target_class].match(own))
                and _VITAL_SUBJECT_TAIL.fullmatch(own, label.end())):
            return True
    return any(kind != target_class and (named := label.match(subject))
               and _VITAL_SUBJECT_TAIL.fullmatch(subject, named.end())
               for kind, label in _CORRECTION_LABELS.items())


def vital_asserted(quote, key):
    """A declined correction negates the change. Doubt about a named different vital stays with it."""
    wording = _DECLINED_REPLACEMENT.sub(" ", quote) if "訂正" in quote else quote
    if "誤" in wording:
        wording = _DENIED_ERROR.sub(" ", wording)
    target_class = clinical_values._VITAL_CLASS[key]
    for i, match in enumerate(_UNCERTAIN.finditer(wording)):
        if (i >= 64 or match[0] in ("?", "？") or not _has_independent_subject(wording, match, target_class)):
            return False
    return True


def _correction_candidate(body, *, measurement_context=False, target_class=None):
    if not isinstance(body, str):
        return False
    for sentence in _SENTENCE.split(body):
        matches = list(_CORRECTION.finditer(sentence))
        if "訂正" in sentence:
            # Only the markers excluded by _NOT_TRIGGER need a look back.
            matches.extend(m for m in _REPLACEMENT_END.finditer(sentence) if _TRIGGER_START.match(sentence, m.end()))
        if measurement_context:
            matches.extend(_VALUE_CORRECTION.finditer(sentence))
        other = _OTHER_MEASUREMENT.search(sentence)
        if not matches:
            continue
        if (target_class in _CORRECTION_LABELS and len(matches) <= 64
                and all(_has_independent_subject(sentence, match, target_class) for match in matches)):
            continue
        if (len(matches) == 1 and other and other.start() <= matches[0].start()
                and not re.search(r"本人|患者|利用者", sentence[:other.start()] + sentence[other.end():])
                and not re.search(r"[、,]", sentence[other.end():matches[0].end()])):
            continue
        return True
    return False


def _target_label(target, target_class):
    pattern = _CORRECTION_LABELS.get(target_class)
    if pattern is None and isinstance(target, str) and 0 < len(target) <= 120:
        left = r"(?<![A-Za-z])" if target[0].isascii() and target[0].isalpha() else ""
        right = r"(?![A-Za-z])" if target[-1].isascii() and target[-1].isalpha() else ""
        pattern = re.compile(left + re.escape(target) + right, re.I)
    return pattern


def _immediate_reading(before, label, target, unit):
    """Identify the last reading, or return None if its name cannot be resolved."""
    text = clinical_values.fold_width(before).rstrip(" \t\n。、,;!?")
    text = re.sub(r"(?:でした|です|であり|と記載)$", "", text).rstrip()
    if unit and text.casefold().endswith(unit):
        text = text[:-len(unit)].rstrip()
    else:
        text = _SOURCE_UNIT.sub("", text)
    kind = clinical_values._VITAL_CLASS.get(target)
    numbers = clinical_values._vital_numbers(text) if kind else _REPLACEMENT_NUMBER.finditer(text)
    number = next((m for m in numbers if m.end() == len(text)), None)
    if not number:
        return None
    if kind:
        source_kind = clinical_values._nearest_vital_label(text, *number.span())
        return source_kind == kind if source_kind else None
    if label and any(not text[m.end():number.start()].strip(" \t:は=値")
                     for m in label.finditer(text, 0, number.start())):
        return True
    prefix = clinical_medication_text.fold_surface(text[:number.start()]).rstrip("値ハ:=")
    return False if re.search(rf"(?:{clinical_labs._LAB_SPELLINGS})$", prefix) else None


def _replacement_unit_matches(tail, value, kind, target):
    """Check an explicit replacement unit when the original omitted it."""
    if kind == "bt" and tail[value.end():].lstrip().startswith("度"):
        return True
    written = clinical_values._UNIT_AFTER.match(tail, value.end())
    if written and kind:
        return kind in clinical_values._UNIT_CLASSES[written.lastgroup]
    suffix = tail[value.end():].lstrip().casefold()
    analyte = "blood_glucose" if kind == "bs" else clinical_labs.lab_analyte(target)
    if analyte is None:
        return False
    return any(suffix.startswith(u) and not re.match(r"[a-z/]", suffix[len(u):])
               for u in clinical_labs._LAB_ITEM_UNITS.get(analyte, ()))


def _replacement_for(sentence, start, label, unit, *, target, before):
    """A named correction identifies the item. A bare number needs a matching source reading."""
    if not isinstance(target, str):
        return False
    if not start and not _REPLACEMENT_END.match(sentence):
        return False
    pos = start.end() if start else 0
    named = label.match(sentence, pos) if label else None
    if named:
        pos = named.end()
    tail = clinical_values.fold_width(sentence[pos:pos + 128]).lstrip("は: \t")
    value = _REPLACEMENT_NUMBER.match(tail)
    if not value:
        return False
    if named:
        return True
    kind = clinical_values._VITAL_CLASS.get(target)
    if "/" in value[0] and kind != "bp":
        return False
    expected = clinical_values.fold_width(unit).strip().casefold() if isinstance(unit, str) and len(unit) <= 40 else ""
    suffix = tail[value.end():].lstrip().casefold()
    direct = _immediate_reading(before, label, target, expected)
    if expected and suffix.startswith(expected) and not re.match(r"[a-z/]", suffix[len(expected):]):
        return direct is not False
    if not direct:
        return False
    if re.match(r"(?:[でにへとをがはの。、!?;,）)]|$)", suffix):
        return True
    return _replacement_unit_matches(tail, value, kind, target)


def measurement_retracted(body, span, *, target, unit=None, located=False):
    """Hold corrected readings in summary, rollup and timeline, without inferring a new value."""
    if not span or not isinstance(body, str):
        return False
    left, right = _measurement_bounds(body, span)
    context = body[left:right]
    if not context:
        return False
    target_class = clinical_values._VITAL_CLASS.get(target)
    label = _target_label(target, target_class)
    if located and label and _READING_PERIOD.search(context):
        context = _located_reading_context(context, span[0] - left, label)
    whole = context
    if "訂正" in context:
        whole = _SCOPED_CORRECTION.sub(r"\1", clinical_values.fold_width(context))
    if _correction_candidate(whole, measurement_context=True, target_class=target_class):
        return True
    if target_class in _CORRECTION_LABELS:
        for doubt in _PAUSED_DOUBT.finditer(context, span[1] - left):
            if not _has_independent_subject(context, doubt, target_class):
                return True
    for start in _REPLACEMENT_START.finditer(context):
        if _replacement_for(context, start, label, unit, target=target,
                            before=context[max(0, start.start() - 192):start.start()]):
            return True
    if _adjacent_measurement_retraction(body, span, target=target, unit=unit, reading=context):
        return True
    # Another measurement may intervene before 「先ほどのSpO2は誤記」.
    # Only the next mention of this item can refer directly back to it.
    if target_class in _CORRECTION_LABELS and label and (mention := label.search(body, right)):
        before, after = _measurement_bounds(body, mention.span())
        if _REFERS_BACK.search(body, before, mention.start()):
            if before > right and _questions_target(body[before:after], label, reading=context):
                return True
            # A confirmation may itself be qualified in the very next sentence.
            if _DENIED_ERROR.search(body, mention.end(), after) and after < len(body):
                followup = _SENTENCE.search(body, after)
                return _questions_target(body[after:followup.end() if followup else len(body)],
                                         label, reading=context, allow_reference=True)
    return False


def _measurement_owner(clause, start, end, *, patient_name=None):
    """A date between the owner and the vital can carry the only explicit subject."""
    subject, _ = source_axes(clause, start, end, default="unknown", patient_name=patient_name, dated_vital=True)
    return subject


def _may_correct_patient(clause, pattern):
    """Check a bounded set of references, withholding an excessively ambiguous reading."""
    matches = list(itertools.islice(pattern.finditer(clause), 65))
    if len(matches) > 64:
        return True
    if (len(matches) == 1 and re.match(r"\s*別の日の", clause)
            and not re.search(r"ではなく|ではない|ではありません|この(?:数値|値|結果)|同じ|本人|患者|利用者", clause)):
        return False
    return any(not _LIMIT_AFTER_LABEL.match(clause, match.end())
               and _measurement_owner(clause, *match.span()) not in ("family", "other") for match in matches)


def _questions_reading(text):
    return bool(_correction_candidate(text, measurement_context=True) or _REPLACEMENT_START.search(text)
                or _ADJACENT_UNCERTAIN.search(text))


def _measurement_period(text, label):
    """A single time explicitly attached to this reading, never the time of a later report."""
    marker = _READING_PERIOD.search(text)
    if not marker:
        return None
    named = label.match(text, marker.end())
    if (named and not _READING_PERIOD.search(text, marker.end())
            and not label.search(text, 0, marker.start()) and not label.search(text, named.end())
            and not _REFERS_BACK.search(text)):
        return marker.lastgroup
    return None


def _located_reading_context(text, offset, label):
    """Ignore another explicitly timed reading in this sentence, preserving the selected offset."""
    if _REFERS_BACK.search(text):
        return text
    clauses = _READING_CLAUSE_BREAK.split(text)
    if len(clauses) < 2 or any(part.rstrip().endswith(_READING_LINKS) for part in clauses[:-1]):
        return text
    start = 0
    for clause in clauses:
        if start <= offset < start + len(clause):
            break
        start += len(clause) + 1
    else:
        return text
    period = _measurement_period(clause, label)
    if not period:
        return text
    for i, other in enumerate(clauses):
        if (not re.search(r"(?<![はがを])[、，,]", other)
                and (different := _measurement_period(other, label)) and different != period):
            clauses[i] = " " * len(other)
    return "、".join(clauses)


def _separate_measurement_time(reading, clause, target_label):
    """Separate explicit measurement times only. Reporting dates and back references cannot do so."""
    if not reading or _REFERS_BACK.search(clause):
        return False
    if (marker := DATED_MEASUREMENT.search(clause)) and DATED_MEASUREMENT.search(reading):
        first = clinical_dates.measurement_day(reading)
        other = clinical_dates.measurement_day(clause)
        if not (first and other and first[0] == other[0] == "ymd" and first != other):
            return False
    elif (marker := _READING_YESTERDAY.search(clause)) and not _READING_TODAY.search(clause):
        today = _READING_TODAY.search(reading)
        if not today or "昨日" in reading or not target_label.match(reading, today.end()):
            return False
    else:
        first_period = _measurement_period(reading, target_label)
        other_period = _measurement_period(clause, target_label)
        return bool(first_period and other_period and first_period != other_period)
    # 「昨日の記録によると体温は誤り」 dates the report, not the reading.
    return target_label.match(clause[marker.end():].lstrip()) is not None


def _questions_target(sentence, target_label, *, reading=None, allow_reference=False):
    """Keep a correction or doubt with its own subject and measurement, even across a family reading."""
    # Resolve 「誤りではなく、実測値です」 before splitting on that comma.
    if "誤" in sentence:
        sentence = _DENIED_ERROR.sub(" ", sentence)
    for clause in _READING_CLAUSE_BREAK.split(sentence):
        if not _questions_reading(clause) or _separate_measurement_time(reading, clause, target_label):
            continue
        if _may_correct_patient(clause, target_label):
            return True
        # 「本人の値」 can refer back to the patient, but 「本人の脈拍の値」
        # must never withdraw an earlier temperature.
        if (allow_reference and not any(rx.search(clause) for rx in _CORRECTION_LABELS.values())
                and _may_correct_patient(clause, _MEASUREMENT_REFERENCE)):
            return True
    return False


def _refers_to_reading(sentence, reading, label, value, unit):
    """Recognize a direct follow-up without borrowing a different number, unit or time."""
    if _BARE_RETRACTION.fullmatch(sentence):
        return True
    marker = _READING_PERIOD.match(sentence)
    if marker and sentence.startswith(("分は", "分を", "分も", "分が"), marker.end()):
        return bool(reading and label and _measurement_period(reading, label) == marker.lastgroup
                    and _questions_reading(_READING_CLAUSE_BREAK.split(sentence, maxsplit=1)[0]))
    number = _REPLACEMENT_NUMBER.match(sentence)
    if number and isinstance(unit, str) and unit and number[0] == value:
        suffix = sentence[number.end():].lstrip()
        if (suffix.casefold().startswith(unit.casefold())
                and suffix[len(unit):].lstrip().startswith(("は", "が", "も", "を"))):
            return _questions_reading(_READING_CLAUSE_BREAK.split(sentence, maxsplit=1)[0])
    return False


def _following_sentence(body, span):
    """Return the boundary and next sentence. None means the scope exceeded the input limit."""
    boundary = _SENTENCE.search(body, span[0], min(len(body), span[0] + _MAX_BODY_BYTES + 1))
    if boundary is None:
        return None if len(body) - span[0] > _MAX_BODY_BYTES else (len(body), "")
    start = boundary.end()
    while start < len(body) and body[start].isspace() and start - boundary.end() <= _MAX_BODY_BYTES:
        start += 1
    if start - boundary.end() > _MAX_BODY_BYTES:
        return None
    end = _SENTENCE.search(body, start, min(len(body), start + _MAX_BODY_BYTES + 1))
    if end is None and len(body) - start > _MAX_BODY_BYTES:
        return None
    sentence = body[start:end.end() if end else len(body)]
    if _bounded_text(sentence, _MAX_BODY_BYTES) is None:
        return None
    return boundary.start(), sentence


def observation_retracted(body, span, label, *, target_class):
    """Check a nonnumeric observation for a correction, without borrowing doubts about a count."""
    following = _following_sentence(body, span)
    if following is None:
        return True
    end, sentence = following
    if _correction_candidate(body[span[1]:end], target_class=target_class):
        return True
    return bool(_BARE_RETRACTION.fullmatch(sentence)
                or (_RECORD_REFERENCE.match(sentence) and _questions_reading(sentence))
                or _questions_target(sentence, label))


def _adjacent_measurement_retraction(body, span, *, target=None, unit=None, reading=None):
    """Hold a measurement when the next sentence questions that value."""
    if not isinstance(body, str) or not span:
        return False
    adjacent = _following_sentence(body, span)
    if adjacent is None:
        return True
    boundary, sentence = adjacent
    if not sentence:
        return False
    following = sentence
    labels = {"体温": "bt", "脈拍": "hr", "呼吸数": "rr", "血圧": "bp", "血糖": "bs",
              "spo2": "spo2", "酸素飽和度": "spo2", "酸素飽和": "spo2"}
    label = r"(?:体温|脈拍|呼吸数|血圧|血糖|SpO2|酸素飽和度|酸素飽和)"
    target_class = clinical_values._VITAL_CLASS.get(target)
    if target_class is None and isinstance(target, str):
        analyte = clinical_labs.lab_analyte(target)
        if analyte is not None:
            target_class = "bs" if analyte == "blood_glucose" else "lab_other"
    if _instrument_failure(sentence, target_class):
        return True
    target_label = _target_label(target, target_class)
    if _clearly_separate_followup(sentence, target_label):
        return False
    if _replacement_for(sentence, _REPLACEMENT_START.match(sentence), target_label, unit, target=target,
                        before=body[max(0, boundary - 192):boundary]):
        return True
    if target_label and _questions_target(sentence, target_label, reading=reading):
        return True
    if target_class in _CORRECTION_LABELS and _refers_to_reading(
            sentence, reading, target_label, body[slice(*span)], unit):
        return True
    named_vital = re.match(rf"(?:その|先ほどの|上記の|直前の)?({label}(?:と{label})*)"
                           r"(?:の(?:測定値|数値|値|結果))?(?:は|が)", following, re.I)
    named = named_vital
    if named is None and isinstance(target, str) and 0 < len(target) <= 120:
        named = re.match(rf"(?:その|先ほどの|上記の|直前の)?({re.escape(target)})"
                         r"(?:の(?:測定値|数値|値|結果))?(?:は|が)", following, re.I)
    if named_vital and target_class is not None:
        classes = {labels[x.casefold()] for x in re.findall(label, named_vital.group(1), re.I)}
        trailing = following[named_vital.end():]
        if (target_class not in classes and target_label and not target_label.search(trailing)
                and not re.search(r"本人|患者|利用者|その(?:数値|値|結果)", trailing)):
            return False
    reference = named or _RECORD_REFERENCE.match(following) or re.match(
        rf"{_PREVIOUS_RECORD}(?:{_MEASUREMENT_REFERENCE.pattern})[はがもをに]", following)
    if reference is None:
        return False
    first, *rest = re.split(r"[、,]", sentence, maxsplit=1)
    other = re.match(rf"\s*(家族|他者|他の患者|別の日|{label})", rest[0], re.I) if rest else None
    other_name = other.group(1).casefold() if other else None
    distinct = (other_name in ("家族", "他者", "他の患者", "別の日")
                or other_name in labels and target_class is not None and labels[other_name] != target_class)
    if other_name == "別の日" and re.search(r"ではなく|ではない|ではありません|この(?:数値|値|結果)|同じ", rest[0]):
        distinct = False
    if (distinct and other_name != "別の日" and
            ((target_label and target_label.search(rest[0])) or re.search(r"本人|患者|利用者", rest[0]))):
        distinct = False
    if (distinct and re.fullmatch(r"(?:正しい(?:です|でした|ですが)|誤りでは(?:ない|ありません)(?:が)?|"
                                  r"間違って(?:いない|いません)(?:が)?)", first[reference.end():].strip())):
        sentence = first
    return _questions_reading(sentence)


def _measurement_bounds(body, span):
    start, end = span
    left = max(body.rfind(mark, 0, start) for mark in _SENTENCE_ENDS) + 1
    right = _SENTENCE.search(body, max(start, end - 1))
    return left, right.end() if right else len(body)


def measurement_sentence(body, span):
    """Expand a located measurement to its source sentence, including any trailing qualifier."""
    if not span or not isinstance(body, str):
        return None
    left, right = _measurement_bounds(body, span)
    return body[left:right]


def vital_unit_tail(text, token, key):
    """An explicit mmHg after a BP pair belongs to both numbers, never to a nearby reading."""
    if key == "sbp":
        pair = clinical_values._BP_PAIR.match(text, token.start())
        if pair and pair.end(1) == token.end():
            suffix = text[pair.end():].lstrip()
            if re.match(r"mmHg(?![A-Za-z])", suffix, re.I):
                return suffix
    return text[token.end():].lstrip()


def _vital_matches(folded, key, value):
    return [m for m in clinical_values._vital_numbers(folded)
            if clinical_values._bp_number(m[0]) == value
            and clinical_values._nearest_vital_label(folded, *m.span()) == clinical_values._VITAL_CLASS[key]]


def uncertain_vital_tail(body, end):
    """Whether the predicate immediately after a measurement casts doubt on the reading."""
    return _VITAL_UNCERTAIN_TAIL.match(body, end) is not None


_NON_VITAL_UNIT = re.compile(clinical_values._OTHER_UNIT, re.I)
_GLUCOSE_UNIT = re.compile(r"[ \t]*mg/dL(?![a-z])", re.I)


def _patient_readings(body, key, readings, *, patient_name):
    """Select the current occurrence before applying doubt or looking across a relative's reading."""
    scopes = [patient_source_scope(body, *match.span(), patient_name=patient_name, measurement=True, dated_vital=True)
              for match, _ in readings]
    has_current = "patient" in scopes
    selected = []
    owners = []
    last = 0
    for (match, end), scope in zip(readings, scopes):
        # Do not carry an owner across a repeated value or a sentence boundary.
        clause = body[last:match.end()]
        start = match.start() - last
        last = match.end()
        if scope == "past" and has_current:
            continue
        left = assertion_start(clause, start)
        owner = _measurement_owner(clause[left:], start - left, len(clause) - left, patient_name=patient_name)
        # An explicit name that does not match the registration is distinct
        # from an omitted owner. Neither can establish a patient reading.
        if patient_name and owner == scope == "unknown":
            subject, _ = source_axes(clause, start, len(clause), patient_name=patient_name, dated_vital=True)
            if subject == "unknown":
                owner = "unmatched"
        owners.append(owner)
        selected.append((match, end))
    if any(owner in ("family", "other", "unmatched") for owner in owners):
        if "unknown" in owners or owners.count("patient") != 1:
            return []
        patient = selected[owners.index("patient")]
    elif len(selected) == 1:
        patient = selected[0]
    else:
        return selected
    # A relative's or a past reading can separate a patient correction
    # from the number, beyond the normal adjacent-sentence check.
    label = _CORRECTION_LABELS[clinical_values._VITAL_CLASS[key]]
    reading = measurement_sentence(body, patient[0].span())
    for sentence in re.split(rf"(?<=[{_SENTENCE_ENDS}])", body[patient[1]:]):
        if (not _clearly_separate_followup(sentence, label)
                and _questions_target(sentence, label, reading=reading, allow_reference=True)):
            return []
    return [patient]


def _readings(folded, key, matches, *, patient_name=None):
    """Keep the uncertainty of each eligible occurrence attached to its own position."""
    readings = []
    for match in matches:
        # A different unit may accompany the same number (体温38℃、体重38kg).
        if clinical_values._FLOW_AFTER.match(folded, match.end()):
            continue
        if _NON_VITAL_UNIT.match(folded, match.end()):
            if key != "bs" or not _GLUCOSE_UNIT.match(folded, match.end()):
                continue
        # Both numbers of a pressure pair share the same condition or correction.
        end = clinical_values._reading_span(folded, *match.span())[1]
        if _TRIGGER_TAIL.match(folded, end) or _DECLINED_REPLACEMENT.match(folded, end):
            continue
        readings.append((match, end))
    if len(readings) > 1:
        readings = _patient_readings(folded, key, readings, patient_name=patient_name)
    return [(match, uncertain_vital_tail(folded, end)) for match, end in readings]


def _vital_unit(body, folded, match, key):
    suffix = _UNIT.match(vital_unit_tail(folded if key in ("sbp", "dbp") else body, match, key))
    return suffix[0] if suffix else None


def _vital_source_span(folded, key, matches):
    """Locate a single labelled reading, keeping the offsets of the original text."""
    found = None
    for match in matches:
        start, end = match.span()
        # The broad label search can reach across a sentence boundary. Recheck
        # the actual sentence, including which side of a blood pressure is cited.
        left = max(folded.rfind(mark, 0, start) for mark in _SENTENCE_ENDS) + 1
        right = _SENTENCE.search(folded, end)
        sentence = folded[left:right.start() if right else len(folded)]
        if not clinical_values._written_as(sentence, start - left, end - left, key):
            continue
        if found is not None:
            return None
        found = (start, end)
    return found


def _checked_readings(body, folded, key, value, patient_name, *, located=False):
    """Only a uniquely located quote can separate supported occurrences from rejected ones."""
    candidates = _vital_matches(folded, key, value)
    readings = _readings(folded, key, candidates, patient_name=patient_name)
    if candidates and not readings:
        return None
    supported = []
    for match, uncertain in readings:
        if uncertain or measurement_retracted(folded, match.span(), target=key, located=located,
                                              unit=_vital_unit(body, folded, match, key)):
            if not located:
                return None
        else:
            supported.append(match)
    return supported


def confirmed_vital_at(folded, span: tuple[int, int], checked, *, patient_name=None):
    """Check the exact occurrence. Share results only within one quote of this post."""
    start, end = span
    key = clinical_values._nearest_vital_label(folded, start, end)
    if key == "bp":
        key = clinical_values._bp_side(folded, start, end) or "sbp"
    if key not in clinical_values._VITAL_CLASS or not clinical_values._written_as(folded, start, end, key):
        return False
    value = clinical_values._bp_number(folded[start:end])
    name = clinical_values.fold_width(patient_name)
    if (key, value) not in checked:
        matches = _checked_readings(folded, folded, key, value, name, located=True)
        checked[key, value] = {match.span() for match in matches or ()}
    return (span in checked[key, value]
            and patient_source_scope(folded, *span, patient_name=name, measurement=True, dated_vital=True) == "patient")


def unretracted_vitals(body, values, *, patient_name=None, source_spans=None):
    """Keep validated readings, optionally locating them during the same correction check."""
    if not values or not isinstance(body, str):
        return values
    folded = clinical_values.fold_width(body)
    patient_name = clinical_values.fold_width(patient_name)
    kept = dict(values)
    for key, value in values.items():
        if key not in clinical_values._VITAL_CLASS or type(value) not in (int, float):
            continue
        matches = _checked_readings(body, folded, key, value, patient_name)
        if matches is None:
            kept.pop(key)
        elif source_spans is not None and (span := _vital_source_span(folded, key, matches)) is not None:
            source_spans[key] = span
    return kept
