"""Project source-bound context history without replacing facts or guessing clinical state."""
from datetime import datetime, timedelta
from itertools import product
import re
import hashlib
import json
import math

import chat_revision_receipts
import clinical_scope
import patient_medication_reports
from mcs_util import locate_quote_span
from mcs_values import payload_hash
from clinical_medication_text import medication_dose_issue

from clinical_scope import (CURRENT_MARK, FAMILY_PERSON, OTHER_PERSON, current_medication_continuation, source_axes,
                            source_medication_evidence, source_polarity, source_resolution, source_assertion_span)
from clinical_values import _is_unambiguous_bp_date_marker, written_day
from site_time import JST as _JST

_DATES = ("measured_on", "observed_on", "onset", "last_confirmed_on")
_ACTION = re.compile(r"開始|継続|変更|中止|保留|再開")
_PAIRED_DATE = re.compile(r"(?<!\d)(\d{4}[-/年]\d{1,2}[-/月]\d{1,2}日?)(?!\d)\s*[（(]\s*(本日|今日|昨日|明日|翌日)\s*[）)]")
_WEEKDAY_PAIR = re.compile(
    r"(?<!\d)(\d{4}[-/年]\d{1,2}[-/月]\d{1,2}日?)(?!\d)\s*"
    r"[（(]\s*([月火水木金土日])(?:曜(?:日)?)?\s*[）)]"
)
_RELATIVE_WEEKDAY_PAIR = re.compile(
    r"(本日|今日|昨日|明日|翌日)\s*[（(]\s*([月火水木金土日])(?:曜(?:日)?)?\s*[）)]"
)
_WRITTEN_DATE_MARKER = re.compile(
    r"(?<!\d)(?:\d{4}[-/年]\d{1,2}[-/月]\d{1,2}|\d{1,2}[/月]\d{1,2})日?(?!\d)"
)
_RELATIVE_DATE_MARKER = re.compile(r"本日|今日|昨日|明日|翌日")
_WEEKDAY_TOKEN = re.compile(r"(?P<word>[月火水木金土日]曜(?:日)?)|[（(]\s*(?P<single>[月火水木金土日])\s*[）)]")
_CORRECTION = re.compile(r"(?:投稿|記録)#(?P<mid>[1-9][0-9]*)の[「『](?P<quote>[^」』]{1,3000})[」』]を(?P<kind>訂正|撤回)")
_PRIOR_CORRECTION = re.compile(r"前回の[「『](?P<quote>[^」』]{1,3000})[」』](?:を(?P<kind>訂正|撤回)|は誤り)")
_CORRECTION_CUE = re.compile(r"訂正|撤回|誤り")
_INDIRECT_PERSON = re.compile(rf"(?:{FAMILY_PERSON}|{OTHER_PERSON})(?:さん|様)?(?:に|の)")
_DIRECT_SYMPTOM_OWNER = re.compile(
    rf"(?P<family>{FAMILY_PERSON})(?:さん|様)?(?:には|に|は|が|の|も)[ \t　]*$"
    rf"|(?P<other>{OTHER_PERSON})(?:さん|様)?(?:には|に|は|が|の|も)[ \t　]*$")
_DIRECT_SYMPTOM_STATE = re.compile(
    r"(?:が|は|も)[ \t　]*(?:(?:現在|本日|今日|今は|特に|全く)[ \t　]*)?"
    r"(?:あります|ありません|ある|ない|なし|ないです)[ \t　]*[。]?")
_FOLLOWING_RETRACTION = re.compile(
    r"^[ \t　\n]*(?:この|その|先ほどの|先程の|上記の|前記の|直前の|前の)"
    r"(?:記載|投稿|報告|内容|記録)[ \t　]*"
    r"(?:(?:は|が|も)[ \t　]*(?:(?:誤り|間違い|誤記)(?:です|でした|である)"
    r"|(?:撤回|訂正|取消|取り消し)(?:されました|されています))"
    r"|を[ \t　]*(?:撤回|訂正|取消|取り消し)(?:しました|します|いたします))"
    r"(?=[。！!、,\s]|$)")
_QUOTED_RETRACTION = re.compile(
    r"^[ \t　]*[」』][ \t　]*(?:(?:(?:との|という|の)(?:記載|投稿|報告|内容|記録))?"
    r"(?:は|が)[ \t　]*(?:(?:誤り|間違い|誤記)(?:です|でした|である)"
    r"|(?:撤回|訂正|取消|取り消し)(?:されました|されています))"
    r"|を[ \t　]*(?:撤回|訂正|取消|取り消し)(?:しました|します|いたします))"
    r"(?=[。！!、,\s]|$)")
_PATIENT_SUBJECT = re.compile(r"(?:ご本人|本人|患者(?:本人|さん|様)?|利用者(?:本人|さん|様)?)(?:は|が|の|に|も)")
_GENERAL_ALLERGY = re.compile(
    r"(?:^|[\s:：、,。]|(?:ご本人|本人|患者(?:さん|様)?|利用者(?:さん|様)?)(?:は|に|の))"
    r"(?:本日|今日|現在)?(?:全ての|すべての|食物|食品|薬剤)?アレルギー"
    r"(?:の)?(?:記録|有無|情報)?(?:は|が|も|を)?(?:本日|今日|現在)?\s*"
    r"(?:ない|ありません|なし|無し|認めず|不明|未確認|未確定|訂正|撤回|誤り)"
)
_ALLERGY_UNCERTAIN = re.compile(
    r"ない|なし|無し|ありません|認めず|否定|不明|不詳|未確認|未確定|未把握|未調査|不確か|"
    r"疑い|かもしれ|確認でき(?:ない|ず|ていない|ていません)|訂正|撤回|誤り|誤記"
)
_MISSING_REPORT = re.compile(
    r"(?:記録|報告|記載|情報|連絡)(?:は|が|も)?\s*(?:現在|今は|本日|今日)?\s*"
    r"(?:ない|ありません|なし|未確認)"
)
_VALUE_KEYS = {"actual_dose", "actual_frequency", "residual_quantity", "medication_manager", "supporter",
               "storage_place", "value", "self_management", "swallowing", "food_texture"}


def _day(posted):
    try:
        return datetime.fromtimestamp(posted, _JST).date() if type(posted) in (int, float) else None
    except (ValueError, OverflowError, OSError):
        return None


def paired_date_conflict(quote, posted_at_ts):
    """Detect contradictory or unbound weekday and relative-date references."""
    posted_day = _day(posted_at_ts)
    # "翌日" refers to an earlier event, not necessarily to the posting day.
    if "翌日" in quote:
        return True
    date_markers = [match for match in _WRITTEN_DATE_MARKER.finditer(quote)
                    if not _is_unambiguous_bp_date_marker(quote, match.start(), match.end())]
    relative_markers = list(_RELATIVE_DATE_MARKER.finditer(quote))
    paired_dates = list(_PAIRED_DATE.finditer(quote))
    if date_markers and relative_markers and not (
            len(date_markers) == len(relative_markers) == len(paired_dates) == 1
            and date_markers[0].start() == paired_dates[0].start(1)
            and relative_markers[0].start() == paired_dates[0].start(2)):
        return True
    for match in paired_dates:
        absolute = written_day(match.group(1))
        delta = -1 if match.group(2) == "昨日" else 1 if match.group(2) in ("明日", "翌日") else 0
        try:
            relative_day = posted_day + timedelta(days=delta) if posted_day is not None else None
        except OverflowError:
            relative_day = None
        if absolute is None or absolute[0] != "ymd" or absolute[1] != relative_day:
            return True
    pairs = list(_WEEKDAY_PAIR.finditer(quote))
    for match in pairs:
        day = written_day(match.group(1))
        if not day or day[0] != "ymd" or day[1].weekday() != "月火水木金土日".index(match.group(2)):
            return True
    relative_pairs = list(_RELATIVE_WEEKDAY_PAIR.finditer(quote))
    if relative_pairs and (date_markers
                           or len(_RELATIVE_DATE_MARKER.findall(quote)) != 1):
        return True  # Another written time may refer to a different assertion.
    for match in relative_pairs:
        delta = -1 if match.group(1) == "昨日" else 1 if match.group(1) in ("明日", "翌日") else 0
        try:
            day = posted_day + timedelta(days=delta) if posted_day is not None else None
        except OverflowError:
            day = None
        if day is None or day.weekday() != "月火水木金土日".index(match.group(2)):
            return True
    # An unpaired weekday alongside a date may refer to another event. A
    # standalone recurring weekday does not by itself identify any event date.
    if any(not any(token.start("word" if token.group("word") else "single") == pair.start(2)
                   and token.end() <= pair.end() for pair in (*pairs, *relative_pairs))
           for token in _WEEKDAY_TOKEN.finditer(quote)) and (
                   date_markers or _RELATIVE_DATE_MARKER.search(quote)):
        return True
    return False


def _dated_start_then_yesterday_continuation(quote, names, posted_day):
    """Recognize only the written start and later ongoing use of one drug."""
    if len(names) != 1 or posted_day is None:
        return False
    match = re.fullmatch(
        r"本人は(?P<day>\d{4}[-/年]\d{1,2}[-/月]\d{1,2}日?)に"
        + re.escape(names[0]) + r"を開始し[、,]昨日から服用しています[。]?", quote)
    day = written_day(match.group("day")) if match else None
    try:
        return bool(day and day[0] == "ymd" and day[1] <= posted_day - timedelta(days=1))
    except OverflowError:
        return False


def annotate(fact, body):
    """Record independent source time/person axes and literal relation evidence."""
    start, end = fact["evidence_span"]
    quote = body[start:end]
    details = fact.get("details") or []
    names = [d["value"] for d in details if d["key"] in ("drug_name", "observation_name", "symptom")]
    anchors = [start + quote.find(name) for name in names if quote.count(name) == 1]
    actions = list(_ACTION.finditer(quote))
    if not anchors:
        anchors = [start + m.start() for m in actions] or [max(start, end - 2)]
    axes = [source_axes(body, at, min(end, at + 1)) for at in anchors]
    subjects, periods = {a[0] for a in axes}, {a[1] for a in axes}
    subject = next(iter(subjects)) if len(subjects) == 1 else "unknown"
    period = next(iter(periods)) if len(periods) == 1 else "unknown"
    subject_ambiguous = False
    if (fact.get("category") == "symptoms"
            and len(names) == 1 and quote.count(names[0]) == 1):
        at = start + quote.index(names[0])
        sentence_start = max(body.rfind(mark, 0, at) for mark in "。！？!?;；\n、,") + 1
        prefix = body[sentence_start:at]
        owner = _DIRECT_SYMPTOM_OWNER.search(prefix)
        if owner:
            tail_start = at + len(names[0])
            sentence_tail = re.match(r"[^。！？!?;；\n]*[。]?", body[tail_start:])
            tail = sentence_tail.group() if sentence_tail else ""
            suffix = body[tail_start + len(tail):]
            quoted_report = (re.match(r"[ \t　]*[」』]", suffix)
                             or re.match(r"[）)]?[ \t　]*(?:と|って|との|という)", suffix))
            if (_PATIENT_SUBJECT.search(prefix) or quoted_report
                    or not _DIRECT_SYMPTOM_STATE.fullmatch(body[tail_start:end])
                    or not _DIRECT_SYMPTOM_STATE.fullmatch(tail)):
                subject, subject_ambiguous = "unknown", True
            else:
                subject = "family" if owner.group("family") else "other"
    if fact.get("category") == "symptoms":
        if body[end - 1] in "。！？!?;；\n":
            next_sentence = body[end:]
        else:
            boundary = re.search(r"[。！？!?;；\n]", body[end:])
            next_sentence = body[end + boundary.end():] if boundary else ""
        if (_QUOTED_RETRACTION.match(body[end:])
                or _FOLLOWING_RETRACTION.match(next_sentence)):
            subject, subject_ambiguous = "unknown", True
    if fact.get("category") not in ("medications", "symptoms") and subject == "patient":
        sentence_start = max(body.rfind(mark, 0, start) for mark in "。！？!?;；\n") + 1
        context = body[sentence_start:end]
        patient = _PATIENT_SUBJECT.search(context)
        indirect = list(_INDIRECT_PERSON.finditer(context))
        if any(not (patient and (re.match(r"(?:介助|支援|協力)(?:で|を|により|のもと)", context[m.end():])
                                or m[0].endswith("に") and patient.start() < m.start()
                                and re.search(r"報告|連絡|相談", context[m.end():])
                                and (fact.get("category") != "allergies"
                                     or _PATIENT_SUBJECT.search(context, m.end())))) for m in indirect):
            subject = "unknown"
    dates = [written_day(d["value"]) for d in details if d["key"] in _DATES]
    written = written_day(quote)
    if written:
        dates.append(written)
    dates = {d[1] for d in dates if d and d[0] == "ymd"}
    posted_day = _day(fact.get("posted_at_ts"))
    relative = set(re.findall(r"本日|今日|昨日|明日|翌日", quote))
    paired_conflict = paired_date_conflict(quote, fact.get("posted_at_ts"))
    if (paired_conflict and any(d["key"] == "drug_name" for d in details)
            and _dated_start_then_yesterday_continuation(quote, names, posted_day)):
        paired_conflict = False
    relative_overflow = False
    if not dates and posted_day is not None and len(relative) == 1:
        word = next(iter(relative))
        try:
            if word != "翌日":
                dates.add(posted_day + timedelta(days=-1 if word == "昨日" else 1 if word == "明日" else 0))
        except OverflowError:
            relative_overflow = True
    if relative == {"明日"} and period == "current":
        period = "planned"
    event_day = next(iter(dates)).isoformat() if len(dates) == 1 and not paired_conflict else None
    action = actions[0].group() if len(actions) == 1 else None
    polarity = source_polarity(body, start, end, target_end=start + actions[0].end()) if action else None
    present, resolution, use_continuation = False, None, False
    if (action in ("開始", "継続", "再開") and any(d["key"] == "drug_name" for d in details)
            and len(names) == 1 and quote.count(names[0]) == 1
            and quote.index(names[0]) < actions[0].start()
            and re.fullmatch(r"(?:を|の(?:服用|内服|使用|投与)を)",
                             quote[quote.index(names[0]) + len(names[0]):actions[0].start()].strip())
            and current_medication_continuation(quote[actions[0].end():])):
        present, polarity, use_continuation = True, False, True
    if action is None and len(names) == 1 and quote.count(names[0]) == 1:
        target_end = start + quote.index(names[0]) + len(names[0])
        medication = any(d["key"] == "drug_name" for d in details)
        polarity = source_polarity(body, start, end, target_end=target_end, medication=medication)
        if any(d["key"] == "symptom" for d in details):
            resolution = source_resolution(body, start, end, target_end=target_end)
        tail = body[target_end:end]
        present = polarity is not None and bool(re.search(r"中|あり|ある|あります|なし|ない|ありません|しています|している", tail))
    current_cue = bool(CURRENT_MARK.search(quote) or present or resolution is not None)
    ongoing = use_continuation or bool(re.search(r"続いて|持続|継続中|今も|(?:昨日|先週|先月)(?:から|より)", quote))
    symptom_state = ("resolved" if resolution is True else "not_resolved" if resolution is False
                     else "absent" if polarity is True else "present" if polarity is False else None)
    if not any(d["key"] == "symptom" for d in details):
        symptom_state = None
    use_state = None
    if any(d["key"] == "drug_name" for d in details) and polarity is False:
        use_state = ("using" if action in ("開始", "継続", "再開") or action is None and present
                     else "stopped" if action == "中止" else "held" if action == "保留" else None)
    corrections = []
    for pattern in (_CORRECTION, _PRIOR_CORRECTION):
        for match in pattern.finditer(quote):
            corrections.append({"kind": "retracts" if match.groupdict().get("kind") == "撤回" else "corrects",
                "message_id": int(match["mid"]) if "mid" in match.groupdict() else None,
                "quote": match["quote"], "span": [start + match.start(), start + match.end()],
                "affirmed": (source_polarity(body, start + match.start(), end,
                                              target_end=start + match.end()) is False
                    or pattern is _PRIOR_CORRECTION and re.match(r"(?:でした|です)[。！？!?\s]*$", quote[match.end():]) is not None)})
    reference_unknown = bool(re.search(r"同じ|同薬|その薬|これを", quote) and not any(quote.count(name) == 1 for name in names))
    unknown = bool(subject_ambiguous or corrections or _MISSING_REPORT.search(quote) or re.search(r"不明|未確認|未確定|かもしれ|疑い|どちら", quote) or reference_unknown or paired_conflict or relative_overflow or (len(dates) > 1) or len(actions) > 1
                   or _CORRECTION_CUE.search(quote) and not corrections)
    if fact.get("reported_subject") in ("patient", "family", "other") and fact["reported_subject"] != subject:
        unknown = True
    return {"subject": subject, "period": period, "event_day": event_day,
            "posted_day": posted_day.isoformat() if posted_day else None,
            "as_of_day": (posted_day.isoformat() if posted_day and current_cue and period == "current"
                          and not (paired_conflict or relative_overflow) else None),
            "ongoing": ongoing,
            "state_day": (posted_day.isoformat() if posted_day and current_cue and period == "current" and ongoing
                          and not (paired_conflict or relative_overflow) else event_day),
            "posted_at_ts": fact.get("posted_at_ts"), "action": action, "negated": polarity,
            "resolution": resolution, "symptom_state": symptom_state,
            "use_state": use_state, "current_cue": current_cue, "unknown": unknown, "corrections": corrections}


def with_temporal(fact, body):
    """Attach the read-time temporal interpretation; stored scan facts never carry it."""
    return {**fact, "temporal": annotate(fact, body)}


def _entity(fact):
    temporal = fact.get("temporal") or {}
    names = {(d["key"], d["value"]) for d in fact.get("details", [])
             if d["key"] in ("drug_name", "observation_name", "symptom")}
    if len(names) != 1 or temporal.get("subject") not in ("patient", "family", "other"):
        return None
    conditions = tuple(sorted((d["key"], d["value"]) for d in fact.get("details", []) if d["key"] in ("unit", "condition", "body_site")))
    return (fact["project_id"], temporal["subject"], fact["category"], next(iter(names)), conditions)


def _values(fact):
    values = [(d["key"], d["value"]) for d in fact.get("details", []) if d["key"] in _VALUE_KEYS]
    if (fact.get("category") == "medications" and fact.get("dose_scope") == "daily"
            and not any(key == "actual_dose" for key, _ in values)):
        # Keep the same dependency axis as the original dose. It must still
        # suppress an older dose after the new report is deleted or withdrawn.
        values.insert(0, ("actual_dose", fact["reported"]["dose"]))
    temporal = fact.get("temporal") or {}
    if temporal.get("use_state"):
        values.append(("use_state", temporal["use_state"]))
    elif temporal.get("action") and temporal.get("negated") is False:
        values.append(("action", temporal["action"]))
    if any(d["key"] == "symptom" for d in fact.get("details", [])) and temporal.get("symptom_state"):
        values.append(("symptom_presence", "absent" if temporal["symptom_state"] in ("resolved", "absent") else "present"))
    return values


def _observed_values(fact):
    """Compare explicit division counts, never infer a dose from a daily total."""
    for key, value in _values(fact):
        if key == "actual_dose" and fact.get("dose_scope") == "daily":
            value = ("daily", value)
        elif key == "actual_frequency" and fact.get("dose_scope") == "daily" and isinstance(value, str):
            division = re.fullmatch(r"分\s*([2-6２-６])", value)
            if division:
                value = f"1日{int(division[1])}回"
        yield key, value


def _unbound_target(fact):
    """Identify only one explicitly patient-bound allergy target from its source."""
    if fact.get("category") != "allergies":
        return None
    quote = fact.get("evidence")
    if not isinstance(quote, str):
        return None
    text = re.sub(r"^\s*(?:アレルギー|アレルギー歴|薬剤アレルギー)\s*[:：]\s*", "", quote)
    if text.count("アレルギー") != 1:
        return None
    match = re.search(r"(?:ご本人|本人|患者(?:さん|様)?|利用者(?:さん|様)?)(?:に|は|の)"
                      r"(?:本日|今日|現在)?\s*([一-龯々ァ-ヶーA-Za-z0-9]{1,30})(?:の)?アレルギー", text)
    target = match[1] if match else None
    # shortcut: unrecognized names remain unbound, expand only with source-grounded identity rules.
    if (not target or not re.fullmatch(r"[一-龯々ァ-ヶーA-Za-z0-9]+", target)
            or target in ("食物", "食品", "薬剤", "薬", "不明", "その他")):
        return None
    return target


def _other_allergy(fact):
    """Exclude an explicit other person's report, not an unowned report."""
    subject = (fact.get("temporal") or {}).get("subject")
    quote = fact.get("evidence") or ""
    return (subject in ("family", "other") or not _PATIENT_SUBJECT.search(quote)
            and re.search(rf"(?:{FAMILY_PERSON}|{OTHER_PERSON})(?:さん|様)?(?:に|は|が|の)"
                          r"(?:は)?(?:本日|今日|現在)?(?:(?:食物|食品|薬剤)?アレルギー|"
                          r"ありません|なし|不明|未確認)", quote) is not None)


def _general_allergy(fact):
    quote = fact.get("evidence") or ""
    if _GENERAL_ALLERGY.search(quote):
        return True
    return re.fullmatch(
        r"\s*(?:アレルギー|アレルギー歴|薬剤アレルギー)\s*[:：]\s*"
        r"(?:(?:ご本人|本人|患者(?:さん|様)?|利用者(?:さん|様)?)(?:に|は|の)(?:は)?)?"
        r"(?:本日|今日|現在)?\s*(?:ない|ありません|なし|無し|認めず|不明|未確認|未確定|訂正|撤回|誤り)"
        r"(?:です|でした|しました)?[。\s]*", quote) is not None


def _uncertain_allergy(fact):
    if _general_allergy(fact):
        return True
    if _unbound_target(fact) is not None:
        return False
    quote = re.sub(r"^\s*(?:アレルギー|アレルギー歴|薬剤アレルギー)\s*[:：]\s*", "", fact.get("evidence") or "")
    clauses = re.split(r"[。！？!?;；、,\n]", quote)
    return any(_ALLERGY_UNCERTAIN.search(clause) and ("アレルギー" in clause
               or re.search(r"詳細|有無|種類|対象|内容|原因|記録|情報", clause)
               or len(clauses) <= 2 and not any("アレルギー" in part for part in clauses))
               for clause in clauses)


def _allergy_day(fact):
    temporal = fact.get("temporal") or {}
    return temporal.get("event_day") or temporal.get("state_day") or temporal.get("as_of_day")



def dependency_entity(fact):
    """Return the versioned opaque entity identity used only for dependency invalidation."""
    entity = _entity(fact)
    return hashlib.sha256(json.dumps(['entity/v1', entity], ensure_ascii=False,
        sort_keys=True, separators=(',', ':')).encode()).hexdigest() if entity is not None else None


def dependency_axes(fact):
    """Return affected attribute names without copying clinical values."""
    return sorted({axis for axis, _ in _values(fact)})


def dependency_assertion(fact):
    """Bind a quoted occurrence across extractors without retaining its text."""
    span, quote = fact.get("evidence_span"), fact.get("evidence")
    if (not isinstance(quote, str) or not quote or not isinstance(span, (list, tuple)) or len(span) != 2
            or not all(type(i) is int for i in span) or span[0] < 0 or span[1] - span[0] != len(quote)):
        return None
    # Extractors can include the list marker, whitespace or final 。 around
    # the same assertion. Keep absolute source offsets and all clinical words.
    left = quote.lstrip()
    if left.startswith(("・", "●", "◦", "•", "◆", "◇", "▪", "■")):
        left = left[1:].lstrip()
    assertion = left.rstrip().removesuffix("。").rstrip()
    if not assertion:
        return None
    start = span[1] - len(left)
    return payload_hash([fact["project_id"], fact.get("source_key", fact["message_id"]),
                         fact["content_hash"], start, start + len(assertion)])


def dependency_values(fact):
    """Return transient comparison material; callers must not persist these values."""
    return _values(fact)


def _displaced_mentions(body):
    """Locate possible invalidations independently of the model's selected facts."""
    references = [m for pattern in (_CORRECTION, _PRIOR_CORRECTION) for m in pattern.finditer(body)]
    targets = set()
    if _CORRECTION_CUE.search(body):
        for hit in re.finditer(r"(?:投稿|記録)#([1-9][0-9]{0,18})(?![0-9])", body):
            if int(hit[1]) < 2**63:
                targets.add(int(hit[1]))
    # A direct reference without an exact quote can block a target, never resolve it.
    unmatched = any(not any(m.start() <= cue.start() < m.end() for m in references)
                    for cue in _CORRECTION_CUE.finditer(body) if targets or cue.group() == "撤回")
    stops = set()
    for clause in re.finditer(r"[^。．！!?？;；\n、，,]+", body):
        for hit in _ACTION.finditer(body, *clause.span()):
            if (hit.group() in ("中止", "保留")
                    and not any(m.start("quote") <= hit.start() < m.end("quote") for m in references)
                    and not patient_medication_reports.service_actions_only(clause.group(), _ACTION)
                    and source_polarity(body, clause.start(), clause.end(), target_end=hit.end()) is not True):
                stops.add(hit.start())
    return references, targets, unmatched, stops


def displaced_scope(body):
    """Save only the possible target ids. An unbound stop can affect any other post."""
    refs, targets, unmatched, stops = _displaced_mentions(body)
    scope = {"review_targets": sorted(targets)} if targets else {}
    if stops or any(ref.re is _PRIOR_CORRECTION for ref in refs) or (unmatched and not targets):
        scope["review_unscoped"] = True
    return scope


def _settled_revision_reference(body, ref):
    """A polarity prefix alone also matches conditions, questions and double negatives."""
    start, end = ref["span"]
    if ref["affirmed"]:
        ending = r"(?:した|しました|しています|している|済み(?:です)?|でした|です)"
    elif source_polarity(body, start, len(body), target_end=end) is True:
        ending = r"(?:しません(?:でした)?|しない|(?:し|され)て(?:いない|いません(?:でした)?))"
    else:
        return False
    # A line wrap can precede a condition or a second negation.
    return re.match(ending + r"\s*(?:[。．！!]|\Z)", body[end:]) is not None


def displaced_actions_covered(body, facts, recorded):
    """Require both the quoted relation and a stored barrier for each affirmative drug stop."""
    refs, _, unmatched, stops = _displaced_mentions(body)
    relations = {tuple(ref["span"]) for fact in facts for ref in fact["temporal"].get("corrections", ())
                 if _settled_revision_reference(body, ref)}
    if unmatched or any(ref.span() not in relations for ref in refs):
        return False
    for fact in facts:
        t = fact["temporal"]
        if (fact["id"] not in recorded or fact["category"] != "medications"
                or t["use_state"] not in ("stopped", "held")):
            continue
        name = next(d["value"] for d in fact["details"] if d["key"] == "drug_name")
        start, end = fact["evidence_span"]
        # A name earlier in the same quote need not be the object of this stop.
        if body.count(name, start, end) != 1:
            continue
        after = body.index(name, start, end) + len(name)
        for hit in _ACTION.finditer(body, after, end):
            if re.fullmatch(r"\s*(?:[をは]|の(?:服用|内服|使用|投与)を)?\s*(?:一時|一旦)?\s*",
                            body[after:hit.start()]):
                stops.discard(hit.start())
    return not stops


def _dependency_barriers(losses):
    indexed = {}
    retracted = {}
    for loss in losses:
        key = (loss.get('entity'), loss.get('axis'))
        origin = loss.get('origin') or {}
        target = loss.get('target_origin')
        if origin.get('kind') == chat_revision_receipts.KIND and target:
            # A signed quote withdraws one assertion, not another stop in the same post.
            retracted.setdefault((target['message_id'], target['content_hash']), set()).add(
                (*key, origin['target_assertion']))
            continue
        group = indexed.setdefault(key, {})
        origin_key = (origin.get('message_id'), origin.get('source_key', origin.get('message_id')))
        source = group.setdefault(origin_key, {'bindings': set(), 'revision': 0, 'latest': None, 'unknown': False})
        source['bindings'].add(origin.get('binding'))
        source['revision'] = max(source['revision'], origin.get('revision', 0))
        day = loss.get('day')
        source['unknown'] |= day is None
        if day is not None:
            source['latest'] = max(source['latest'] or day, day)
    return retracted, {key: (sources,
        sorted(((source['latest'], origin) for origin, source in sources.items() if source['latest'] is not None),
               key=lambda row: row[0], reverse=True)[:2],
        sum(source['unknown'] for source in sources.values())) for key, sources in indexed.items()}


def _withdrawn(fact, retracted):
    """Only a signed, targeted withdrawal removes a report as a witness for other facts."""
    axes = retracted.get((fact.get("message_id"), fact.get("content_hash")))
    if not axes:
        return False
    entity, assertion = dependency_entity(fact), dependency_assertion(fact)
    return any((entity, axis, assertion) in axes for axis in dependency_axes(fact))


def _dependency_blocked(fact, barriers):
    entity = dependency_entity(fact)
    temporal = fact.get('temporal') or {}
    day = temporal.get('as_of_day') or temporal.get('event_day')
    origin_key = (fact.get('message_id'), fact.get('source_key', fact.get('message_id')))
    proof = fact.get('dependency_origin') or {}
    for axis in dependency_axes(fact):
        barrier = barriers.get((entity, axis))
        if barrier is None:
            continue
        sources, latest, unknown = barrier
        own = sources.get(origin_key)
        own_restored = (own is not None and proof.get('grounded') is True
            and proof.get('source_key') == origin_key[1] and proof.get('content_hash') == fact.get('content_hash')
            and type(proof.get('revision')) is int and proof['revision'] >= own['revision']
            and isinstance(proof.get('binding'), str) and re.fullmatch('[0-9a-f]{64}', proof['binding']) is not None
            and proof['binding'] not in own['bindings'])
        # Attested new source support only overrides losses of that same
        # source. Re-extracting A cannot override a separate lost stop B.
        if own_restored and len(sources) == 1:
            continue
        latest_other = next((stamp for stamp, origin in latest if not own_restored or origin != origin_key), None)
        unknown_other = unknown - int(own_restored and own['unknown'])
        if ((own is None or own_restored) and day is not None and not unknown_other
                and latest_other is not None and day > latest_other):
            continue
        return True
    return False


def _medication_surface(fact):
    """Return the one written drug name with its dictionary-free base and form."""
    from drug_map import split_surface

    names = {d["value"] for d in fact.get("details", []) if d["key"] == "drug_name"}
    if len(names) != 1:
        return None
    name = next(iter(names))
    surface = split_surface(name)
    return name, surface["base"] or name, surface["form"]


def _contested_quotes(medications):
    """Return the quoted reports that a later post says it corrects, even when no single target was bound."""
    contested = {}
    for fact in medications:
        temporal, quote = fact.get("temporal") or {}, fact.get("evidence") or ""
        offset = (fact.get("evidence_span") or [0])[0]
        for ref in temporal.get("corrections", ()):
            if ref.get("affirmed") is True or re.match(
                    r"(?:いた|致)?し(?:ます|ました|た)(?!か)", quote[ref["span"][1] - offset:]):
                key = (fact["project_id"], ref["message_id"], ref["quote"])
                contested[key] = max(contested.get(key, temporal["posted_at_ts"]), temporal["posted_at_ts"])
    return contested


def _named_medications(medications):
    """Share all the drug names of a post only while binding its own mentions."""
    posts = {}
    for fact in medications:
        surface = _medication_surface(fact)
        if surface is not None:
            key = fact["project_id"], fact.get("message_id")
            posts.setdefault(key, []).append((fact, surface))
    for rows in posts.values():
        names = {s[0] for _, s in rows} if len(rows) > 1 else ()
        for fact, surface in rows:
            yield fact, surface, names


def _medication_reports(facts, buckets):
    """Bind the same source actions for comparisons and later-report checks.

    The generic action in a source (e.g. 中止しました) can concern a visit,
    not the named drug. Do not let a date or a second mention turn it into
    a drug action. Keep the raw temporal axes for dependency witnesses.
    """
    medications = [f for f in facts if f["category"] == "medications"
                   and type((f.get("temporal") or {}).get("posted_at_ts")) in (int, float)]
    named, unbound = {}, set()
    contested = _contested_quotes(medications)
    for fact, surface, names in _named_medications(medications):
        t, quote = fact["temporal"], fact.get("evidence") or ""
        if not quote or t.get("subject") != "patient" or any(
                contested.get((fact["project_id"], mid, quote), t["posted_at_ts"]) > t["posted_at_ts"]
                for mid in (fact.get("message_id"), None)):
            continue
        offset = (fact.get("evidence_span") or [0])[0]
        for ref in t.get("corrections", ()):
            left, right = (at - offset for at in ref["span"])
            quote = quote[:left] + "。" * (right - left) + quote[right:]
        evidence = source_medication_evidence("" if fact.get("open_medication_quote") else quote, surface[0],
                                              others=names, period=t.get("period"))
        future = t.get("posted_day") and t.get("event_day") and t["event_day"] > t["posted_day"]
        if (not t.get("corrections") and t.get("negated") is False
                and (t.get("action") in ("中止", "保留") and (future or not evidence.stopped)
                     or t.get("action") == "再開" and (future or not evidence.restarted))):
            unbound.add(fact["id"])
            if buckets[fact["id"]] == "current":
                buckets[fact["id"]] = "unknown"
        if not future and not fact.get("historical") and fact.get("reported_subject") not in ("family", "other"):
            named.setdefault((fact["project_id"], surface[1]), []).append((fact, surface, evidence))
    return named, unbound


def _name_only_use(fact):
    """A restart cannot establish that an earlier amount, route or schedule still applies."""
    return (all(d["key"] == "drug_name" for d in fact.get("details", ()))
            and not any((fact.get("reported") or {}).get(key) for key in ("dose", "freq", "route", "prn", "condition")))


def _state_day(temporal):
    """Use an explicit ongoing state before the event that began it."""
    return temporal.get("state_day") or temporal.get("event_day") or temporal.get("as_of_day")


def _questioned_medications(named, buckets, barriers, originals):
    """Yield current reports still questioned by a later stop or correction."""
    def posted(fact):
        return fact["temporal"]["posted_at_ts"]

    for rows in named.values():
        current = [(f, surface) for f, surface, _ in rows if buckets[f["id"]] == "current"]
        if not current:
            continue
        since = min(posted(f) for f, _ in current)
        latest, restarts = {}, {}
        for later, surface, evidence in rows:
            if posted(later) <= since:
                continue
            t = later["temporal"]
            if (evidence.restarted and t.get("action") == "再開" and t.get("use_state") == "using"
                    and not t.get("unknown") and t.get("period") == "current"
                    and t.get("posted_day") and t.get("event_day") in (None, t.get("posted_day"))
                    and (t.get("event_day") or not _WRITTEN_DATE_MARKER.search(later["evidence"]))
                    and buckets[later["id"]] in ("current", "unknown")
                    and not _dependency_blocked(originals[later["id"]], barriers)):
                restarts[surface[0]] = max(restarts.get(surface[0], since), posted(later))
            # A correction survives a restart. Keep dated and undated stops
            # separate: an old event posted late must not displace either.
            kinds = evidence.corrected | {"pause"} if evidence.stopped else evidence.corrected
            for kind in kinds:
                day = _state_day(t) if kind == "pause" else None
                key = kind, surface[2], day is not None
                if key not in latest or (day, posted(later)) > (latest[key][2], posted(latest[key][0])):
                    latest[key] = later, surface[0], day
        for fact, surface in current:
            stopped = fact["temporal"].get("use_state") in ("stopped", "held")
            resumed = restarts.get(surface[0]) if restarts and _name_only_use(fact) else None
            observed = _state_day(fact["temporal"])
            found = []
            for (kind, form, _), (later, name, day) in latest.items():
                if (kind == "stop") != stopped or posted(later) <= posted(fact):
                    continue
                if form is not None and surface[2] is not None and form != surface[2]:
                    continue
                if day and observed and day < observed:
                    continue
                if kind == "pause" and name == surface[0] and resumed is not None and resumed > posted(later):
                    continue
                found.append(later)
            if found:
                yield fact, max(found, key=posted)


def _clinical(fact):
    """Clinical rollup categories never enter a stored patient overview."""
    return fact["category"] in ("medications", "symptoms")


def _target_time(fact):
    """Rank undated reports after every possible backward correction target."""
    posted = (fact.get("temporal") or {}).get("posted_at_ts")
    if type(posted) is int or type(posted) is float and math.isfinite(posted):
        return posted
    return math.inf


def _correction_occurrences(facts):
    """Count matching clinical extractions of one source assertion only once."""
    quotes = {ref["quote"].removesuffix("。") for f in facts
              for ref in (f.get("temporal") or {}).get("corrections", ())}
    if not quotes:
        return
    copies = {}
    for fact in facts:
        # A clause extracted by source_assertion_span ends before 。. Group
        # the same span with or without that mark, but index only real quotes.
        text = (fact.get("evidence") or "").removesuffix("。")
        if text not in quotes:
            continue
        span = fact.get("evidence_span")
        subject = (fact.get("temporal") or {}).get("subject")
        if (not _clinical(fact) or not text or not fact.get("content_hash")
                or not isinstance(span, (list, tuple)) or len(span) != 2 or not all(type(i) is int for i in span)
                or span[1] - span[0] != len(fact["evidence"])
                or fact.get("reported_subject") not in (None, "unspecified", subject)
                or fact.get("source") not in ("extract_v1", "extract_llm", "canonical_projection", "semantic_facts_v4")):
            yield (fact,)
            continue
        details = tuple(sorted((d["key"], d["value"]) for d in fact.get("details", ())))
        key = (fact["project_id"], fact["message_id"], fact.get("source_key", fact["message_id"]),
               fact["content_hash"], span[0], text, _target_time(fact),
               fact["category"], subject, fact.get("dose_scope"), details)
        copies.setdefault(key, []).append(fact)
    for rows in copies.values():
        # Multiple assertions from the same extractor are not independent
        # readings of a single assertion. Keep the ambiguity in that case.
        if len({f["source"] for f in rows}) != len(rows):
            for fact in rows:
                yield (fact,)
        else:
            yield sorted(rows, key=lambda f: f["id"])


def _correction_scope(fact):
    """Match named targets and any specified attribute keys independently of the candidate count."""
    entity = _entity(fact)
    if entity is None:
        return None
    attrs = tuple(sorted(d["key"] for d in fact["details"] if d["key"] in _VALUE_KEYS))
    return (entity, attrs or None)


def _use_mention(fact):
    import extract_schema

    return patient_medication_reports.mention(fact, _ACTION, schema=extract_schema)


def _qualified_use_after(body, end):
    import extract_schema

    predicate, _ = patient_medication_reports.use_predicate(body[end:], extract_schema)
    return patient_medication_reports.qualified_report(predicate, clinical_scope)


def medication_use_questioned(item, body):
    """Check the named drug's original predicate even if a stored quote ends early."""
    name = item.get("name")
    if not isinstance(name, str) or not name.strip() or not isinstance(body, str):
        return False
    quote = item.get("evidence")
    outer = locate_quote_span(body, quote) if isinstance(quote, str) and quote.strip() else None
    start, end = outer or (0, len(body))
    inner = locate_quote_span(body[start:end], name, dashes=True)
    return inner is not None and _qualified_use_after(body, start + inner[1])


def _unconfirmed_use(fact, mention=None):
    """A requested, obligatory or hypothetical use establishes neither use nor a dose."""
    from extract_med_grounding import use_unconfirmed

    mention = mention or _use_mention(fact)
    if not mention:
        return False
    if fact.get("qualified_medication_quote"):
        return True
    # A separate service change does not alter the dose. Keep a genuine
    # drug action available for comparison even when it follows a request.
    t = fact["temporal"]
    has_action = not (mention.service_action or mention.instruction_changed) and (
        t.get("action") or t.get("unknown") and _ACTION.search(fact["evidence"]))
    return patient_medication_reports.unconfirmed_predicate(
        mention.predicate, scope=clinical_scope, use_unconfirmed=use_unconfirmed, has_action=has_action)


def _comparison_report(fact):
    """Keep presentation-only readings separate from the stored dependency witness."""
    if fact["category"] != "medications":
        return fact
    mention = _use_mention(fact)
    if not mention:
        return fact
    record = {**fact, "_mention": mention}
    t = fact["temporal"]
    if (mention.service_action or (mention.occasion and not t.get("action"))) and not fact.get("open_medication_quote"):
        quote = fact["evidence"]
        polarity = source_polarity(quote, 0, len(quote), target_end=len(quote) - len(mention.predicate), medication=True)
        if mention.service_action or polarity is not None:
            record["temporal"] = {**t, "action": None, "negated": polarity,
                                  "use_state": None if mention.service_action else t.get("use_state")}
    return record


def _comparison_scope(fact, axis):
    """Only a clinical per-intake dose can have a distinct named occasion."""
    if axis != "actual_dose":
        return None
    scope = fact.get("dose_scope")
    mention = fact.get("_mention")
    if scope != "daily" and fact["category"] == "medications" and mention and mention.occasion:
        return (scope, mention.occasion)
    return scope


def _correction_targets(facts):
    """Retain at most two source occurrences per exact quote and scope."""
    targets = {}
    for occurrence in _correction_occurrences(facts):
        old = occurrence[0]
        subject = (old.get("temporal") or {}).get("subject")
        base = (old["project_id"], old["category"], subject)
        specific = _correction_scope(old)
        scopes = {None, specific, (specific[0], None)} if specific else (None,)
        quotes = {row["evidence"] for row in occurrence}
        for mid, quote, scope in product({old["message_id"], None}, quotes, scopes):
            matches = targets.setdefault((*base, mid, quote, scope), [])
            # Published overviews use the first two in input order.
            if len(matches) == 2 and not _clinical(old):
                continue
            matches.append(occurrence)
            if len(matches) > 2:
                # The earliest two suffice for every strict time cutoff.
                matches.sort(key=lambda row: _target_time(row[0]))
                matches.pop()
    return targets


def _prior_occurrences(targets, fact, ref):
    """Resolve only an affirmed, backward reference within the same source scope."""
    t = fact["temporal"]
    if ref.get("affirmed") is not True or t.get("subject") not in ("patient", "family", "other"):
        return []
    key = (fact["project_id"], fact["category"], t["subject"], ref["message_id"], ref["quote"])
    scope = _correction_scope(fact)
    if _clinical(fact):
        # A future record cannot change which attribute the correction names.
        posted = _target_time(fact)
        return [rows for rows in targets.get((*key, scope), ()) if _target_time(rows[0]) < posted < math.inf]
    # Keep the overview generation's existing attribute and timestamp checks.
    candidates = targets.get((*key, (scope[0], None) if scope else None), ())
    if len(candidates) > 1 and scope and scope[1]:
        candidates = targets.get((*key, scope), ())
    posted = t.get("posted_at_ts")
    if type(posted) not in (int, float) or any(rows[0]["id"] == fact["id"] for rows in candidates):
        return []
    return [rows for rows in candidates if type((rows[0].get("temporal") or {}).get("posted_at_ts")) in (int, float)
            and rows[0]["temporal"]["posted_at_ts"] < posted]


def project(facts, *, dependency_losses=()):
    """Return all facts with non-destructive buckets and narrowly bound relations.

    Event dates order observations. Posting order never establishes an event
    date, supersession, execution of a plan or reversal of a withdrawn source.
    A later post that reports a stopped or corrected medication only moves an
    older current report to unknown; it never makes that report a stop.
    """
    by_id = {f["id"]: f for f in facts}
    buckets, relations, replaced, disputed = {}, [], set(), set()
    retracted, dependency_barriers = _dependency_barriers(dependency_losses)
    if retracted:
        for fid, fact in by_id.items():
            if _withdrawn(fact, retracted):
                buckets[fid] = "unknown"
                relations.append({"type": "source_withdrawn", "source_fact_id": fid, "target_fact_id": None})
        facts = [fact for fact in facts if fact["id"] not in buckets]
    # Keep the original set for resolving references. Withdrawing one of
    # two identical quotes cannot prove the other is the intended target.
    targets = _correction_targets(by_id.values())
    for fact in facts:
        t = fact.get("temporal") or {}
        if fact.get("historical") or t.get("subject") in ("family", "other") or t.get("period") == "past":
            bucket = "history"
        elif t.get("unknown"):
            bucket = "unknown"
        elif t.get("period") in ("planned", "conditional"):
            bucket = "plan"
        elif (t.get("subject") != "patient" or t.get("period") != "current"
              or t.get("action") and t.get("negated") is not False
              or t.get("posted_day") is None
              or t.get("event_day") is None and t.get("as_of_day") is None):
            bucket = "unknown"
        elif t.get("event_day") and t.get("posted_day") and t["event_day"] < t["posted_day"] and not t.get("ongoing"):
            bucket = "history"
        elif t.get("event_day") and t.get("posted_day") and t["event_day"] > t["posted_day"]:
            bucket = "unknown"
        else:
            bucket = "current"
        buckets[fact["id"]] = bucket
        for ref in t.get("corrections", []):
            candidates = _prior_occurrences(targets, fact, ref)
            relation = {"type": ref["kind"], "source_fact_id": fact["id"], "evidence_span": ref["span"]}
            if len(candidates) == 1:
                for old in candidates[0]:
                    relations.append({**relation, "target_fact_id": old["id"]})
                    replaced.add(old["id"])
            else:
                relations.append({**relation, "type": "unresolved", "target_fact_id": None})
                buckets[fact["id"]] = "unknown"
    # Without a bound entity, two separate reports in the same category may
    # refer to the same state or to unrelated things. Neither reading permits
    # selecting a current state merely from their posting order.
    unbound = {}
    for fact in facts:
        if (fact["id"] in replaced or _clinical(fact)
                or _entity(fact) is not None or buckets[fact["id"]] not in ("current", "unknown")):
            continue
        key = (fact["project_id"], fact["category"], _unbound_target(fact))
        unbound.setdefault(key, []).append(fact)
    for rows in unbound.values():
        identities = {(f.get("message_id"), f.get("content_hash"),
                       tuple(f.get("evidence_span") or ()), f.get("evidence")) for f in rows}
        if len(identities) > 1:
            for fact in rows:
                if buckets[fact["id"]] == "current":
                    buckets[fact["id"]] = "unknown"
    allergies = {}
    for fact in facts:
        if (fact["category"] == "allergies" and fact["id"] not in replaced
                and buckets[fact["id"]] in ("current", "unknown") and not _other_allergy(fact)):
            allergies.setdefault(fact["project_id"], []).append(fact)
    for rows in allergies.values():
        broad = [f for f in rows if _uncertain_allergy(f)]
        broad_ids = {f["id"] for f in broad}
        specific = [f for f in rows if f["id"] not in broad_ids]
        broad_days = {_allergy_day(f) for f in broad}
        specific_days = {_allergy_day(f) for f in specific}
        for fact in rows:
            other_days = specific_days if fact["id"] in broad_ids else broad_days
            day = _allergy_day(fact)
            if (buckets[fact["id"]] == "current" and other_days
                    and (day is None or None in other_days or day in other_days)):
                buckets[fact["id"]] = "unknown"
    reports = [_comparison_report(fact) for fact in facts]
    medication_reports, unbound_actions = _medication_reports(reports, buckets)
    groups = {}
    for fact in reports:
        entity = _entity(fact)
        if entity is None or fact["id"] in replaced or buckets[fact["id"]] in ("history", "plan"):
            continue
        if fact["category"] == "medications":
            # Compare a separate actual report, never the polarity of a request
            # or an unrelated service action. Keep the stored source untouched.
            mention = fact.get("_mention")
            if mention and _unconfirmed_use(fact, mention):
                import extract_schema
                polarity = patient_medication_reports.following_dose_report(
                    fact, _ACTION, scope=clinical_scope, schema=extract_schema)
                if polarity is None:
                    buckets[fact["id"]] = "unknown"
                    continue
                fact = {**fact, "temporal": {**fact["temporal"], "action": None, "negated": polarity}}
            t = fact["temporal"]
            if (buckets[fact["id"]] == "current" and not fact.get("open_medication_quote")
                    and not t.get("action") and type(t.get("negated")) is bool):
                polarity_axis = ("negated", _state_day(t), mention.occasion if mention else None)
                groups.setdefault((entity, polarity_axis), []).append((fact, t["negated"]))
        for key, value in _observed_values(fact):
            if key in ("action", "use_state") and fact["id"] in unbound_actions:
                continue
            groups.setdefault((entity, key), []).append((fact, value))
    initial_buckets = dict(buckets)
    for (_, axis), rows in groups.items():
        values = {value for _, value in rows}
        if len(values) < 2:
            continue
        # On one day only amounts of the same scope can disagree. Across
        # different days a newly reported regimen can replace either scope.
        known, by_day, uncertain = [], {}, set()
        for fact, value in rows:
            scope = _comparison_scope(fact, axis)
            if initial_buckets[fact["id"]] == "unknown":
                uncertain.add(scope)
                continue
            temporal = fact.get("temporal") or {}
            day = _state_day(temporal)
            known.append((fact["id"], day, scope))
            if day is not None:
                by_day.setdefault((day, scope), set()).add(value)
        conflicts = {slot for slot, items in by_day.items() if len(items) > 1}
        if conflicts:
            timed = any(isinstance(scope, tuple) for _, _, scope in known)
            multiple_days = len({day for _, day, _ in known}) > 1
            for fid, day, scope in known:
                # An evening report cannot be a witness to a disputed morning dose.
                if not timed or (day, scope) in conflicts:
                    disputed.add(fid)
                elif day is None or multiple_days or scope in uncertain:
                    buckets[fid] = "unknown"
        elif len(known) < len(rows):
            for fid, _, _ in known:
                buckets[fid] = "unknown"
        elif any(day is None for _, day, _ in known):
            disputed.update(fid for fid, _, _ in known)
        else:
            latest = max(day for _, day, _ in known)
            for fid, day, _ in known:
                if day != latest:
                    buckets[fid] = "history"
    for fact in reports:
        fid = fact["id"]
        if fid in replaced:
            buckets[fid] = "history"
        elif fid in disputed:
            buckets[fid] = "conflict"
        elif buckets[fid] == "current" and _dependency_blocked(by_id[fid], dependency_barriers):
            buckets[fid] = "unknown"
            relations.append({"type": "source_withdrawn", "source_fact_id": fid, "target_fact_id": None})
        elif (buckets[fid] == "current" and fact["category"] == "medications"
              and fact.get("_mention") and fact["_mention"].service_action
              and by_id[fid]["temporal"].get("use_state")):
            # Display reads the original state. Never apply a delivery or
            # visit's stopped/held/ongoing flag to this medication.
            buckets[fid] = "unknown"
    for fact, later in list(_questioned_medications(medication_reports, buckets, dependency_barriers, by_id)):
        buckets[fact["id"]] = "unknown"
        relations.append({"type": "use_questioned", "source_fact_id": later["id"], "target_fact_id": fact["id"]})
    return {"groups": {key: [fid for fid in by_id if buckets[fid] == key]
                       for key in ("current", "history", "plan", "conflict", "unknown")},
            "relations": relations}


def clinical_state_fact(message, item, category, source="extract_llm"):
    """Adapt a stored DTO to the common temporal schema, preserving its original fields."""
    from mcs_queries import item_unverified

    if category not in ("medications", "symptoms"):
        raise ValueError("clinical state mentions must be medications or symptoms")
    message = dict(message)
    name = item.get("name" if category == "medications" else "text")
    if not isinstance(name, str) or not name.strip() or name in ("処方薬", "薬"):
        return None
    body = message.get("body_text") or ""
    quote = item.get("evidence")
    explicit = item.get("evidence_span")
    if isinstance(item.get("span"), dict):
        explicit = [item["span"].get("start"), item["span"].get("end")]
    if explicit is not None:
        span = tuple(explicit) if (isinstance(explicit, (list, tuple)) and len(explicit) == 2
            and all(type(n) is int for n in explicit) and isinstance(quote, str)
            and 0 <= explicit[0] < explicit[1] <= len(body) and body[explicit[0]:explicit[1]] == quote) else None
    else:
        span = locate_quote_span(body, quote) if isinstance(quote, str) and quote else None
    if quote is None and explicit is None:
        span = source_assertion_span(body, name)
    name_span = locate_quote_span(body[span[0]:span[1]], name) if span else None
    details = [{"key": "drug_name" if category == "medications" else "symptom",
                "value": body[span[0] + name_span[0]:span[0] + name_span[1]] if name_span else name,
                "evidence": body[span[0]:span[1]] if span else ""}]
    keys = (("dose", "actual_dose"), ("freq", "actual_frequency"), ("onset", "onset"),
            ("measured_on", "measured_on"), ("condition", "condition"))
    dose_issue = medication_dose_issue(item, body) if category == "medications" else None
    if span:
        quote = body[span[0]:span[1]]
        for raw_key, key in keys:
            # An OCR scan consumes the quoted amount and its full context as
            # in 1.5.1. Only the patient display separates the daily amount.
            if raw_key == "dose" and (dose_issue == "unrecorded"
                                      or dose_issue == "daily_total" and source != "attachment_ocr"):
                continue
            value = item.get(raw_key)
            inner = locate_quote_span(quote, value) if isinstance(value, str) and value else None
            if inner is not None:
                details.append({"key": key, "value": quote[inner[0]:inner[1]], "evidence": quote})
    else:
        quote = ""  # an unbound candidate's reported fields remain below, never invented evidence
    identity = [message.get("project_id"), message.get("message_id"), message.get("content_hash"),
                category, source, {key: value for key, value in item.items() if key != "ref"}]
    fact = {"id": hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False).encode()).hexdigest(),
            "project_id": message.get("project_id"), "message_id": message.get("message_id"),
            "content_hash": message.get("content_hash"), "category": category, "details": details,
            "evidence": quote, "evidence_span": list(span) if span else None,
            "reported_subject": item.get("subject"), "posted_at_ts": message.get("posted_at_ts"),
            "posted_at": message.get("posted_at"), "source": source, "reported": dict(item)}
    temporal = (annotate(fact, body) if span else
                {"subject": item.get("subject", "unknown"), "period": "unknown", "unknown": True})
    if (source == "extract_v1" and category == "medications" or item_unverified(item) or not span
            or dose_issue == "unrecorded" or message.get("body_state") not in (None, "full")
            or span and name_span is None):
        temporal["unknown"] = True
    if dose_issue == "daily_total":
        fact["dose_scope"] = "daily"
    if category == "medications" and span and name_span and span[0]:
        # The quote may start at the medicine. Keep the occasion only
        # for comparison, never append it to the original evidence.
        before = patient_medication_reports.preceding_time(body, span[0] + name_span[0])
        if before:
            fact["preceding_intake"] = before
    # A quote can end immediately before a denial or question in the source.
    # Only close the assertion at a real boundary. Never extend stored evidence.
    if (category == "medications" and span
            and (re.match(r"[ \t　]*[」』]", body[span[1]:]) or
                 not re.search(r"[。．！!;；\n]\s*$", quote)
                 and not re.match(r"[ \t　]*(?:$|[。．！!;；\n])", body[span[1]:]))):
        fact["open_medication_quote"] = True
        if name_span and _qualified_use_after(body, span[0] + name_span[1]):
            fact["qualified_medication_quote"] = True
    fact["temporal"] = temporal
    return fact
