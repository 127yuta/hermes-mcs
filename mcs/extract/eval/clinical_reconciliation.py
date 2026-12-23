"""Independently check assertions and compare two extractions bound to the same message."""
from dataclasses import dataclass, field, replace
from decimal import Decimal
import json
import re
import unicodedata

import clinical_allergies
import clinical_events
import clinical_medication_text
from clinical_measurement_review import review_vitals
import clinical_report as reports
import clinical_scope
import clinical_values
import extract_quality
import extract_request_cues as requests
import extract_rx_actions as rx
import extract_schema
import extract_validation
from mcs_util import locate_quote_span
import measurement_sources
import patient_context_projection as projection
import semantic_audit_rules
from semantic_quantities import extract_quantities


# Only these vocabulary keys can enter aggregate diagnostics. Item numbers and
# spans are for a caller holding the original documents in the same process.
_LABELS = {"meds": "name", "labs": "name", "symptoms": "text", "requests": "action",
           "allergies": "allergen", "event_records": "kind", "patient_context": "text", "reply": "kind"}
_QUALIFIERS = ("subject", "status", "negated", "action", "dose", "route", "freq", "prn",
               "form", "timing", "days", "period", "condition",
               "due", "due_text", "to", "from", "kind", "value", "unit", "measured_on", "flag", "severity",
               "onset", "duration", "category", "details", "reaction", "certainty", "care_detail")
_BACK_REFERENCE = re.compile(rf"(?:それ|これ|上記|{reports.REFERENCE_PREFIX}{reports.RECORD})")
_REPORT_DISPUTE = re.compile(
    r"(?:は|が)(?:誤り|誤記|間違い)(?:(?:では|じゃ)(?:ない|ありません)|(?:です|でした)か[?？]?)\s*$")
_INLINE_REFERENCE = re.compile(rf"{reports.CLAUSE_BREAK}\s*(?:{_BACK_REFERENCE.pattern}|{reports.REPORT_REFERENCE.pattern})$")
_MED_REFERENCE = re.compile(rf"(?:薬|内服|服用|投与|用量|処方|{rx._RX_ANY})(?:の{reports.RECORD})?")
_SYMPTOM_PREDICATE = re.compile(
    r"(?:は|が|も)?(?:あり(?:ます|ました)?|なし|ありません(?:でした)?|ない|してい(?:る|た|ます|ました)|した|しました)")
_STATED_RECORD = re.compile(rf"(?:{_SYMPTOM_PREDICATE.pattern})?(?:(?:の|との|という){reports.RECORD})?")
_CONJUNCTION = re.compile(reports.CONJUNCTION)
_COMMA = re.compile(r"[、,，]")
_CHANGE_CONDITION = re.compile(
    r"[ \t　]*(?:今後|その後|もし)?(?:(?:状態|症状|体調)(?:に|の|が))?"
    r"(?:(?:変化|異変)(?:が|は)?(?:あれば|あったら|あった(?:場合|とき|時)(?:は|には)?)"
    r"|(?:変わっ|悪化し|急変し)(?:たら|た(?:場合|とき|時)(?:は|には)?))"
    r"[、, \t　]*(?:至急|すぐに?)?ご?")
# Only separate a completed finding from the next requested action here.
# Do not add telephone calls to extraction hints or count a missed request.
_CHANGE_REQUESTS = (*requests._REQUEST_CUES.values(), re.compile(rf"お?電話{requests._REQUEST_DIRECT}"))
_CONFIRMED_RESOLUTION = re.compile(
    rf"\s*(?:を|が|は)?確認(?:しました|した|できました|できた|済み(?:です)?)\s*"
    rf"(?=$|{reports.CLAUSE_BREAK}|(?:[」』]\s*)?{reports.REPORT_REFERENCE.pattern})")
_SYMPTOM_INQUIRY = re.compile(
    r"[ \t　]*(?:時(?:のみ|に限り)|(?:は|が|も)?(?:あります|ありました|ありません)か(?!ら)"
    r"|(?:の有無|(?:が|は)?(?:ある|ない|あった)か(?:どうか)?)(?:を)?(?:確認|教え)"
    r"|(?:との|という|の)(?:報告|連絡)(?:を待|待ち|をお願い|は未着))")
_DIGIT_COMMA = re.compile(r"(?<=\d)\s*,\s*(?=\d)")
_DOSE_BOUNDARY = re.compile(rf"(?<![\d.\s])(?<!\d,)(?:\s*\d+,)*{extract_schema.RX_DOSE_ONE}", re.I)
_DOSE_MODIFIER = re.compile(rf"{_DOSE_BOUNDARY.pattern}\s*の\s*\Z", re.I)
_OTHER_DOSE_CONTEXT = re.compile(r"(?:[A-Za-zァ-ヶー薬剤錠](?:の)?|[+\-−/]|(?:規格|含有量|[1一]日量?)(?:は|:)?)$")
_DOSAGE_FORM = re.compile(rf"(?:錠剤|{clinical_medication_text.MED_FORMS})", re.I)
_SENTENCE = re.compile(rf"[{reports.STOPS}]")
_OTHER_OWNER = re.compile(rf"(?:これ|それ|上記|先ほどの記載|先程の記載)(?:は|が)\s*"
                          rf"(?:{clinical_scope.FAMILY_PERSON}|{clinical_scope.OTHER_PERSON}|別人|別の人)"
                          r"の(?:話|こと|記録|記載|情報|分)(?:です|でした)?\s*$")
_LIMIT = 128


@dataclass(frozen=True)
class Finding:
    section: str
    decision: str
    reasons: tuple = ()
    index: int | None = field(default=None, repr=False)
    span: tuple | None = field(default=None, repr=False)
    prior_index: int | None = field(default=None, repr=False)


@dataclass(frozen=True)
class Comparison:
    vitals: tuple
    assertions: tuple
    differences: tuple | None


@dataclass(frozen=True)
class _Claim:
    section: str
    index: int
    item: dict = field(repr=False)
    span: tuple | None = field(repr=False)
    anchor: tuple | None = field(repr=False)
    label: str | None = field(repr=False)


def _claims(body, document):
    if not isinstance(document, dict):
        raise ValueError("document_shape")
    claims = []
    for section, identity in _LABELS.items():
        items = document.get(section, [])
        if section == "reply":
            items = [items] if items is not None and section in document else []
        if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
            raise ValueError("assertion_shape")
        if len(items) + len(claims) > _LIMIT:
            raise ValueError("assertion_limit")
        for i, item in enumerate(items):
            quote, label = item.get("evidence"), item.get(identity)
            span = locate_quote_span(body, quote) if isinstance(quote, str) else None
            label = label if isinstance(label, str) and 0 < len(label) <= 256 else None
            anchor = span
            if span and label and section not in ("event_records", "reply"):
                hit = locate_quote_span(body[slice(*span)], label)
                if hit:
                    anchor = tuple(span[0] + n for n in hit)
                elif section in ("meds", "labs", "symptoms", "allergies"):
                    anchor = None
            claims.append(_Claim(section, i, item, span, anchor, label))
    return claims


def _qualifiers(old, new):
    """Keys whose stated information is absent or contradicted, including False and zero."""
    return tuple(key for key in _QUALIFIERS if old.get(key) is not None
                 and not extract_quality.retains_assertion(old[key], new.get(key)))


def _dose_transition(text, item):
    """Check both ends of an explicit dose change, never converting between units."""
    amounts = [x for x in extract_quantities(text) if x["kind"] == "amount"]
    if len(amounts) < 2:
        # The full evidence may include another drug, even if the model
        # extracted only this one. Require its dose within this region too.
        dose = item.get("dose")
        if dose and not clinical_medication_text.medication_attribute_supported("dose", dose, text, surface=item["name"]):
            yield "dose"
        elif dose and _DIGIT_COMMA.search(text) and not semantic_audit_rules._quantity_traced(dose, text):
            # A grouped number requires a complete match. Never infer a value
            # by discarding the separator or treating it as a clause break.
            yield "dose"
        return
    if len(amounts) != 2 or item.get("action") not in ("increase", "decrease", "change"):
        yield "dose"
        return
    old, new = amounts
    written = re.escape(old["raw"]) + r"\s*(?:から|→)\s*" + re.escape(new["raw"])
    if (not re.search(written + r"\s*(?:へ|に)?\s*(?:増量|減量|変更)", text)
            or old["unit"] != new["unit"] or old.get("scope") != new.get("scope")
            or not old.get("recognized", True) or not new.get("recognized", True)):
        yield "dose"
        return
    stated = extract_quantities(item.get("dose"))
    if len(stated) != 1 or any(stated[0].get(k) != new.get(k) for k in ("kind", "value", "unit")):
        yield "dose"
    a, b = Decimal(old["value"]), Decimal(new["value"])
    if (a >= b and item["action"] == "increase") or (a <= b and item["action"] == "decrease"):
        yield "direction"


def _sentence_start(body, at):
    return max(body.rfind(mark, 0, at) for mark in reports.STOPS) + 1


def _observation_axes(body, start, end):
    """Keep a question or plan about the next action out of a completed observation."""
    axes = clinical_scope.source_axes(body, start, end, axis_version=12)
    # The first が in 発熱が続いていますが is a particle. Split only after
    # a complete predicate, retaining the original owner, time and conditions.
    limit = _assertion_end(body, end)
    comma = _COMMA.search(body, end, limit)
    clause_end = comma.start() if comma else limit
    for link in _CONJUNCTION.finditer(body, end, clause_end):
        stop = link.start()
        if not (clinical_scope._TARGET_PREDICATE.fullmatch(body, end, stop)
                or _SYMPTOM_PREDICATE.fullmatch(body, end, stop)):
            continue
        if axes[1] == "conditional" or clinical_scope._has_condition(body, link.end(), clause_end):
            # A condition can govern both findings (発熱があるが咳はない場合).
            # Split only an independent change trigger directly tied to a request.
            condition = _CHANGE_CONDITION.match(body, link.end(), limit)
            if not condition or not any(cue.match(body, condition.end(), limit) for cue in _CHANGE_REQUESTS):
                return axes[0], "conditional"
        if axes[1] in ("current", "past"):
            return axes
        return clinical_scope.source_axes(body[:stop], start, end, axis_version=12)
    return axes


def _symptom_reference(body, claim, position, owner, period):
    """Resolve the closest compatible mention. The default 'current' is not a time cue."""
    start, end = position
    if start < claim.anchor[1]:
        return False
    timed = period != "current" or clinical_scope.source_current(body, start, end, _assertion_end(body, end))
    if not timed:
        # In 本日の本人の発熱 the time qualifies the whole owner phrase.
        left = _sentence_start(body, start)
        subject = clinical_scope._DIRECT_OWNER.search(body, left, start)
        timed = subject is not None and clinical_scope._LEADING_CURRENT.search(body, left, subject.start()) is not None
    if timed and _observation_axes(body, *claim.anchor)[1] != period:
        return False
    # A condition, question or plan is not a newer observation. Keep past
    # and negative findings even when their polarity is not explicit.
    while (start := body.rfind(claim.label, claim.anchor[1], start)) >= 0:
        end = start + len(claim.label)
        person, when = _observation_axes(body, start, end)
        if when not in ("current", "past") or _SYMPTOM_INQUIRY.match(body, end):
            continue
        if (owner == "unknown" or owner == person) and (not timed or period == when):
            return False
    return True


def _named_target(body, claim, text, offset, *, inline=False):
    """Resolve the target at its source position, retaining the owner and time before a comma."""
    at = text.rfind(claim.label)
    if at < 0:
        return False
    end = at + len(claim.label)
    position = (offset + at, offset + end)
    if inline and position != claim.anchor:
        return False
    suffix = text[end:]
    if not (_STATED_RECORD.fullmatch(suffix)
            or claim.section == "meds" and _MED_REFERENCE.fullmatch(suffix.lstrip("のをは"))):
        return False
    if position == claim.anchor:
        return True
    owner, period = clinical_scope.source_axes(body, *position, default="unknown", axis_version=12)
    if owner != "unknown" and claim.item.get("subject") not in (None, "unknown", owner):
        return False
    return claim.section != "symptoms" or _symptom_reference(body, claim, position, owner, period)


def _withdrawal_matches(body, claim, match, *, adjacent):
    """A named object takes precedence over mere proximity to a cancellation."""
    sentence, offset = match[0].rstrip(), match.start()
    if adjacent and claim.item.get("subject") == "patient" and _OTHER_OWNER.fullmatch(sentence):
        return True
    following = adjacent and projection._FOLLOWING_RETRACTION.match(sentence)
    for target, after in reports.withdrawal_targets(sentence):
        if following and after <= following.end():
            return True
        reference = _INLINE_REFERENCE.search(target)
        if reference:
            if _named_target(body, claim, target[:reference.start()].rstrip(), offset, inline=True):
                return True
            continue
        if _named_target(body, claim, target, offset):
            return True
        if not target:
            tail = sentence[after:].lstrip("、,：: ")
            at = offset + len(sentence) - len(tail)
            if (_named_target(body, claim, tail.removesuffix("です"), at)
                    or adjacent and reports.implicit_withdrawal(tail)):
                return True
            if adjacent and claim.section == "meds" and re.match(r"内服|服用|投与|継続|中止|用量", tail):
                return True
        elif adjacent and (_BACK_REFERENCE.fullmatch(target)
                           or claim.section == "meds" and _MED_REFERENCE.fullmatch(target)
                           or claim.section == "requests" and target in ("その依頼", "そのお願い", "上記の依頼", "先ほどの依頼")):
            return True
    return False


def _withdrawn(body, claim):
    """A retraction in context cannot be hidden by cropping the quote."""
    if projection._QUOTED_RETRACTION.match(body[claim.span[1]:]):
        return True
    statements = reports.STATEMENT.finditer(body, _sentence_start(body, claim.anchor[0]))
    return any(_withdrawal_matches(body, claim, match, adjacent=i == 1)
               for i, match in enumerate(statements))


def _report_disclaimed(body, claim, mention, limit):
    """A quoted event requires an affirmed report, which can itself be withdrawn."""
    tail = body[mention.end():limit]
    boundary = re.search(r"[、,，]|(?=との|という)", tail)
    assertion = replace(claim, label=mention[0], anchor=mention.span())
    adjacent = True
    if boundary:
        start = limit - len(tail[boundary.end():].lstrip())
        reference = reports.REPORT_REFERENCE.match(body, start, limit)
        if reference and not _REPORT_DISPUTE.match(body, reference.end(), limit):
            # 確認した is inside the quotation. Only the outer predicate can
            # establish receipt. A request or an awaited report is not evidence.
            received = reports.received_report(body, reference, limit)
            if not received:
                return True
            start = received.end()
        if start < limit:
            clause = reports.STATEMENT.match(body, start, limit)
            if clause and _withdrawal_matches(body, assertion, clause, adjacent=True):
                return True
            adjacent = False
    if limit >= len(body) or (body[limit] not in reports.STOPS and body[limit - 1] not in "?？"):
        return False
    following = reports.STATEMENT.search(body, limit)
    return bool(following and _withdrawal_matches(body, assertion, following, adjacent=adjacent))


def _later_conflict(body, claim, bindings):
    """Check a present-tense assertion against subsequent mentions of the same target."""
    item = claim.item
    if item.get("status") not in ("current", "new", "ongoing"):
        return False
    medication = claim.section == "meds"
    if medication and item.get("negated") is False and item.get("subject") == "patient":
        for name, allowed, (_, _, planned, _, word) in bindings:
            if (name == claim.label and word >= claim.span[1] and not planned and "stop" in allowed
                    and clinical_scope.source_axes(body, word, word + 1, axis_version=12) == ("patient", "current")):
                return True
    target = re.escape(claim.label)
    if not medication and claim.label == "発熱":
        target += r"|解熱(?!剤|薬)"
    for n, match in enumerate(re.compile(target).finditer(body, claim.anchor[1])):
        if n >= 16:  # Repeated targets cannot be resolved reliably in this bounded review.
            return True
        start, end = match.span()
        if clinical_scope.source_axes(body, start, end, axis_version=12) != (item.get("subject"), "current"):
            continue
        limit = _assertion_end(body, end)
        negative = clinical_scope.source_polarity(body, start, limit, target_end=end, medication=medication)
        if match[0] != claim.label:
            # 解熱を確認した is affirmative only when the check was completed.
            conflict = item.get("negated") is False and (
                negative is False or _CONFIRMED_RESOLUTION.match(body, end, limit))
        else:
            conflict = (negative is not None and negative != item.get("negated")
                        or not medication and item.get("negated") is False and _resolved(body, start, end, limit))
        if conflict and not _report_disclaimed(body, claim, match, limit):
            return True
    return False


def _assertion_end(body, end):
    limit = clinical_scope.assertion_stop(body, end, len(body))
    stop = _SENTENCE.search(body, end, limit)
    if not stop:
        return limit
    return stop.end() if stop[0] in "?？" else stop.start()


def _resolved(body, start, end, limit):
    """Respect explicit denial of resolution, including when evidence ends at the symptom."""
    resolved = clinical_scope.source_resolution(body, start, limit, target_end=end)
    if resolved is not None:
        return resolved
    # Only complete additional affirmative forms, never a stem like 治ま or 消失.
    return bool(re.fullmatch(r"(?:は|が|も)?(?:すでに|既に|現在は|今は)?"
                             r"(?:消失|解消|消え(?:た|ました|ています)|治ま(?:りました|った))\s*",
                             body[end:limit]))


def _dose_text(text):
    """Keep digits separated by a comma together, including full-width and spaced forms."""
    return _DIGIT_COMMA.sub(",", unicodedata.normalize("NFKC", text))


def _dose_modifier_start(text, end):
    """Start of the adjacent amount in 5mgの薬, or the name itself if absent."""
    modifier = _DOSE_MODIFIER.search(text, 0, end)
    return modifier.start() if modifier else end


def _next_drug_start(region, label):
    """Find the next drug, including a dose that directly modifies its name."""
    # For name detection only, give 薬B 20mg the same boundary as 薬Bを. Masking
    # prevents 20mgを itself looking like a Latin name and keeps offsets intact.
    names = _DOSE_BOUNDARY.sub(lambda m: "を".ljust(len(m[0])), region)
    end = len(region)
    for mention in clinical_medication_text.written_medication_mentions(names):
        word = mention[0]
        if mention.start() >= end or word.endswith((label, "同薬", "同剤", "当該薬")):
            continue
        if ((_DOSAGE_FORM.fullmatch(word) or clinical_medication_text.GENERIC_MEDICATION_FORM.fullmatch(word))
                and region[:mention.start()].strip() in ("", "の")):
            continue
        end = mention.start()
    return _dose_modifier_start(region, end) if end < len(region) else end


def _dose_region(body, claim):
    """Include this drug's dose modifier and stop before the next drug's modifier."""
    start, end = claim.anchor
    stop = _SENTENCE.search(body, end)
    region = _dose_text(body[end:stop.start() if stop else len(body)])
    name = unicodedata.normalize("NFKC", body[start:end])
    region = region[:_next_drug_start(region, name)]
    # An explicit administration amount (5mgの薬を1錠) takes precedence over
    # the strength before the name. Never attach an earlier drug's trailing dose.
    if _DOSE_BOUNDARY.search(region):
        return region
    # The quote can start inside a number. Recover the modifier from the
    # source sentence, still requiring the extracted value in the quote.
    before = _dose_text(body[_sentence_start(body, start):start])
    left = _dose_modifier_start(before, len(before))
    if left == len(before) or _OTHER_DOSE_CONTEXT.search(before[:left].rstrip()):
        return region
    return before[left:] + name + region


def _med_check(body, claim, bindings):
    item, action = claim.item, claim.item.get("action")
    start, end = claim.span
    own = [(allowed, planned) for name, allowed, (left, right, planned, _, word) in bindings
           if name == claim.label and left <= claim.anchor[0] < right and start <= word < end]
    if action in rx._RX_CONFLICT:
        if (len(own) != 1 or action not in own[0][0]
                or item.get("negated") is not False or item.get("subject") != "patient"):
            yield "action"
        elif (item.get("status") == "planned") != bool(own[0][1]):
            yield "status"
        elif action == "stop" and not own[0][1] and item.get("status") != "past":
            # A completed stop is not an active medication (same convention as _rx_grounded).
            yield "status"
    elif any(allowed & rx._RX_CONFLICT for allowed, _ in own):
        yield "action"
    if clinical_medication_text.medication_dose_issue(item, body) == "daily_total":
        yield "dose"
    elif action in ("increase", "decrease", "change") or item.get("dose"):
        yield from _dose_transition(_dose_region(body, claim), item)


def _condition_supported(body, claim, condition):
    """Require the qualifier in its source clause, allowing the final particle outside the quote."""
    left, right = claim.span
    inner = locate_quote_span(body[left:right], condition) if condition else None
    if not inner:
        return False
    start, end = (left + n for n in inner)
    lead = _SENTENCE.split(body[:start])[-1]
    # A named measurement may precede the condition. Never start inside
    # its number, decimal fraction, unit, negation or a preceding condition.
    if re.match(r"[0-9０-９]", condition):
        lead = re.sub(r"(?:体温|血圧|脈拍|呼吸数|血糖値?|SpO[2₂]|酸素飽和度)(?:が|は)?\s*$", "", lead, flags=re.I)
    if (end > claim.anchor[0] or _SENTENCE.search(body, start, claim.anchor[0])
            or not re.fullmatch(r"\s*(?:(?:もし|万一|万が一|本人|患者|利用者)(?:の|に|が|は)?[、,\s]*){0,3}", lead)
            or re.fullmatch(r"(?:場合|とき|時|なら|たら|れば)(?:には|に|は)?", condition)
            or clinical_scope._has_condition(body, end, claim.anchor[0])):
        return False
    particle = re.match(r"には|に|は", body[end:right])
    return clinical_scope._has_condition(body, start, end + (particle.end() if particle else 0))


def _check(body, claim, bindings):
    section, item, span = claim.section, claim.item, claim.span
    if not span or not claim.anchor or not claim.label and section != "allergies":
        yield "evidence"
        return
    if item.get("unverified") is not None and item.get("unverified") is not False:
        yield "unverified"
    raw = item if section == "reply" else [item]
    clean = extract_validation.validate({section: raw}, body, ctx=True) or {}
    checked = clean.get(section)
    if section != "reply":
        checked = checked[0] if isinstance(checked, list) and len(checked) == 1 else None
    if not checked:
        yield "validation"
        return
    yield from _qualifiers(item, checked)
    if checked.get("unverified") or section == "allergies":
        yield "unverified"
    if section in ("meds", "symptoms", "labs", "requests"):
        subject, period = clinical_scope.source_axes(body, *claim.anchor, axis_version=12)
        if section in ("meds", "symptoms", "requests") and _withdrawn(body, claim):
            yield "action" if section == "meds" and item.get("action") in rx._RX_CONFLICT else "withdrawal"
        if section == "requests":
            if period == "conditional":
                condition = checked.get("condition") or ""
                if not _condition_supported(body, claim, condition):
                    yield "condition"
            return
        if subject == "unknown" or item.get("subject") != subject:
            yield "subject"
        status = item.get("status")
        if (period == "unknown" or status in (None, "unknown")
                or period != "current" and status != period and not (period == "past" and status == "resolved")):
            yield "status"
        if section in ("meds", "symptoms") and _later_conflict(body, claim, bindings):
            yield "status"
        if section == "meds":
            yield from _med_check(body, claim, bindings)
        elif section == "symptoms" and status in ("new", "ongoing"):
            start, end = claim.anchor
            if _resolved(body, start, end, _assertion_end(body, end)):
                yield "status"
        elif section == "labs":
            if not item.get("unit"):
                yield "unit"
            if ((checked.get("normalized") or {}).get("confirmation") != "quote_supported"
                    or measurement_sources.measurement_retracted(
                        body, claim.anchor, target=claim.label, unit=item.get("unit"))):
                yield "measurement"
    elif section == "event_records":
        record = clinical_events.validate_record(item, body, axis_version=12)
        if not record or record.get("unverified") or not clinical_events.context_clean(
                body, *span, kind=item.get("kind"), subject=item.get("subject"),
                status=item.get("status"), negated=item.get("negated"), axis_version=12):
            yield "context"
    elif section == "reply":
        # A body alone cannot establish which earlier request this is answering.
        yield "thread_required"


def _coverage(body, claims, bindings):
    """Cues indicate possible omissions, never new assertions."""
    for hint in requests._request_cues(body):
        if not any(c.section == "requests" and c.span and requests._request_covers(c.item, hint)
                   for c in claims):
            yield Finding("requests", "gap", ("request_cue",), span=locate_quote_span(body, hint["ctx"]))
    for name, allowed, (_, _, _, _, word) in bindings:
        if (name not in (None, "?") and allowed & rx._RX_CONFLICT and not any(
                c.section == "meds" and c.label == name and c.span and c.span[0] <= word < c.span[1]
                and isinstance(c.item.get("action"), str) and c.item.get("action") in allowed for c in claims)):
            yield Finding("meds", "gap", ("action",))
    for start, end, _ in clinical_allergies.cue_spans(body):
        if not any(c.section == "allergies" and c.span and c.span[0] <= start and end <= c.span[1]
                   for c in claims):
            yield Finding("allergies", "gap", ("allergy_cue",), span=(start, end))


def _content(item):
    """What an item states and whether it is verified, apart from its quote, as one order-free key."""
    return json.dumps({key: value for key, value in item.items() if value is not None
                       and key not in ("evidence", "normalized") and not key.startswith("_")
                       and not (key == "unverified" and value is False)}, sort_keys=True)


def _compare(prior, current, checks, body, bindings):
    """Maximum one-to-one retention before diagnosing changes. Depth is capped by _LIMIT.

    A change is attributed only when one distinct old item and one new item are left for each
    other. An old item that no new one retains is still a confirmed loss without that pair.
    No result depends on the order of either list."""
    def order(item):
        return _content(item), json.dumps(item, sort_keys=True)

    def added(j, i):
        """Problems of a new item that the old one it retains did not have."""
        if not checks[i].reasons or prior[j].item == current[i].item:
            return ()
        if j not in before:
            before[j] = set(_check(body, prior[j], bindings))
        return tuple(reason for reason in checks[i].reasons if reason not in before[j])

    matches, exact, owners, before = {}, {}, {}, {}
    for j, old in enumerate(prior):
        if not old.anchor or not old.label and old.section != "allergies":
            yield Finding(old.section, "unbound", ("evidence",), prior_index=old.index)
            continue
        matches[j] = [i for i, new in enumerate(current)
                      if (old.section, old.label, old.anchor) == (new.section, new.label, new.anchor)]
        exact[j] = sorted((i for i in matches[j] if not _qualifiers(old.item, current[i].item)),
                          key=lambda i: (len(added(j, i)), current[i].item != old.item, order(current[i].item)))

    def assign(j, seen):
        for i in exact[j]:
            if i in seen:
                continue
            seen.add(i)
            if i not in owners or assign(owners[i], seen):
                owners[i] = j
                return True
        return False

    # Match every distinct statement before a repeated one, so a copy never displaces another.
    content = {j: (prior[j].section, prior[j].anchor, _content(prior[j].item)) for j in matches}
    ranked, copies = {}, []
    for j in sorted(exact, key=lambda n: (len(exact[n]), -len(_qualifiers(prior[n].item, {})), order(prior[n].item))):
        if ranked.setdefault(content[j], j) != j:
            copies.append(j)
    for j in (*ranked.values(), *copies):
        assign(j, set())
    for i, j in owners.items():
        if reasons := added(j, i):
            yield Finding(prior[j].section, "weakened", reasons, current[i].index, prior[j].span, prior[j].index)
    matched = set(owners.values())
    left = [j for j in ranked.values() if j not in matched]
    # A new item is free only if no old item it retains could take it in place of a different one.
    contested = {i for own, j in owners.items() for i in exact[j]
                 if i not in owners and _content(current[own].item) != _content(prior[j].item)}
    for j in sorted(matches.keys() - matched):
        old = prior[j]
        if j not in left:
            yield Finding(old.section, "duplicate", prior_index=old.index, span=old.span)
            continue
        remaining = [i for i in matches[j] if i not in owners]
        rivals = [n for n in left if remaining and remaining[0] in matches[n]]
        if len(remaining) == 1 and rivals == [j] and not exact[j] and remaining[0] not in contested:
            new = current[remaining[0]]
            yield Finding(old.section, "changed", _qualifiers(old.item, new.item), new.index, old.span, old.index)
        else:
            yield Finding(old.section, "missing" if not remaining else "ambiguous" if exact[j] else "unretained",
                          prior_index=old.index, span=old.span)


def compare(body, current, *, prior=None):
    """Compare one already source-bound pair in memory. No treatment or approval decisions."""
    if not isinstance(body, str) or not body.strip() or len(body.encode()) > 20000:
        raise ValueError("source_size")
    claims = _claims(body, current)
    previous = _claims(body, prior) if prior is not None else []
    names = {c.label for c in claims + previous if c.section == "meds" and c.label and c.anchor}
    bindings = list(rx._rx_bindings({}, names, body, ground=True)) if names else []
    checks = []
    for claim in claims:
        reasons = tuple(dict.fromkeys(_check(body, claim, bindings)))
        checks.append(Finding(claim.section, "hold" if reasons else "supported", reasons, claim.index, claim.span))
    checks.extend(_coverage(body, claims, bindings))
    differences = None
    if prior is not None:
        changes = list(_compare(previous, claims, checks, body, bindings))
        before, after = prior.get("vitals", {}), current.get("vitals", {})
        if isinstance(before, dict) and isinstance(after, dict):
            for key in clinical_values._VITAL_CLASS:
                if key in before and (type(after.get(key)) not in (int, float) or before[key] != after[key]):
                    changes.append(Finding("vitals", "changed" if key in after else "missing", (key,)))
        else:
            changes.append(Finding("vitals", "unbound", ("shape",)))
        differences = tuple(changes)
    return Comparison(tuple(review_vitals(body, current.get("vitals", {}))), tuple(checks), differences)
