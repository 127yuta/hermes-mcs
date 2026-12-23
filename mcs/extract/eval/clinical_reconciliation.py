"""Independently check assertions and compare two extractions bound to the same message."""
from dataclasses import dataclass, field
from decimal import Decimal
import re
import unicodedata

import clinical_allergies
import clinical_events
from clinical_measurement_review import review_vitals
import clinical_scope
import clinical_values
import extract_quality
import extract_request_cues as requests
import extract_rx_actions as rx
import extract_validation
from mcs_util import locate_quote_span
import measurement_sources
from semantic_quantities import extract_quantities


# Only these vocabulary keys can enter aggregate diagnostics. Item numbers and
# spans are for a caller holding the original documents in the same process.
_LABELS = {"meds": "name", "labs": "name", "symptoms": "text", "requests": "action",
           "allergies": "allergen", "event_records": "kind", "patient_context": "text", "reply": "kind"}
_QUALIFIERS = ("subject", "status", "negated", "action", "dose", "route", "freq", "prn", "condition",
               "due", "due_text", "to", "from", "kind", "value", "unit", "measured_on", "flag", "severity",
               "onset", "duration", "category", "details", "reaction", "certainty", "care_detail")
_WITHDRAWN = re.compile(r"取り?消|取消|とりけ|撤回|白紙|見送|取り?やめ|とりやめ|誤記|訂正|誤り|間違|実際に?は")
_SENTENCE = re.compile(r"[。!?！？;；\n]")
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
    text = unicodedata.normalize("NFKC", text)
    amounts = [x for x in extract_quantities(text) if x["kind"] == "amount"]
    if len(amounts) < 2:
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


def _withdrawn(body, claim):
    """A retraction in context cannot be hidden by cropping the quote."""
    sentence = measurement_sources.measurement_sentence(body, claim.anchor)
    if _WITHDRAWN.search(sentence):
        return True
    stop = _SENTENCE.search(body, claim.anchor[1])
    if not stop:
        return False
    for i, other in enumerate(filter(None, map(str.strip, _SENTENCE.split(body[stop.end():])))):
        if i == 0 and claim.item.get("subject") == "patient" and _OTHER_OWNER.fullmatch(other):
            return True
        if not _WITHDRAWN.search(other):
            continue
        if claim.label in other:
            at = other.index(claim.label)
            owner, _ = clinical_scope.source_axes(other, at, at + len(claim.label), axis_version=12)
            if claim.item.get("subject") == "patient" and owner in ("family", "other"):
                continue
            return True
        if re.match(r"\s*(?:体温|血圧|血糖|脈拍|呼吸数|SpO2|検査値)(?:の|は|を|が)", other, re.I):
            continue
        if i == 0 or re.search(r"先ほど|先の|上記|直前|先程", other):
            return True
    return False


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
        limit = clinical_scope.assertion_stop(body, end, len(body))
        stop = _SENTENCE.search(body, end, limit)
        limit = stop.start() if stop else limit
        negative = clinical_scope.source_polarity(body, start, limit, target_end=end, medication=medication)
        if match[0] != claim.label:
            if negative is False and item.get("negated") is False:
                return True
        elif negative is not None and negative != item.get("negated"):
            return True
        elif (not medication and item.get("negated") is False and
              clinical_scope.source_resolution(body, start, limit, target_end=end) is True):
            return True
    return False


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
    if action in ("increase", "decrease", "change") or item.get("dose"):
        sentence = measurement_sources.measurement_sentence(body, claim.anchor)
        yield from _dose_transition(sentence, item)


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
            end = claim.anchor[1]
            tail = _SENTENCE.split(body[end:clinical_scope.assertion_stop(body, end, len(body))], maxsplit=1)[0]
            if (re.match(r"(?:は|が|も)?(?:すでに|既に|現在は|今は)?(?:消失|治ま|消え|解消)", tail)
                    or claim.label == "発熱" and re.search(r"解熱(?!剤|薬)", tail)):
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


def _compare(prior, current, checks, body, bindings):
    """Maximum one-to-one retention before diagnosing changes. Depth is capped by _LIMIT."""
    matches, exact, owners = {}, {}, {}
    for j, old in enumerate(prior):
        if not old.anchor or not old.label and old.section != "allergies":
            yield Finding(old.section, "unbound", ("evidence",), prior_index=old.index)
            continue
        matches[j] = [i for i, new in enumerate(current)
                      if (old.section, old.label, old.anchor) == (new.section, new.label, new.anchor)]
        exact[j] = sorted((i for i in matches[j] if not _qualifiers(old.item, current[i].item)),
                          key=lambda i: (bool(checks[i].reasons), current[i].item != old.item))

    def assign(j, seen):
        for i in exact[j]:
            if i in seen:
                continue
            seen.add(i)
            if i not in owners or assign(owners[i], seen):
                owners[i] = j
                return True
        return False

    for j in sorted(exact, key=lambda n: (len(exact[n]), -len(_qualifiers(prior[n].item, {})))):
        assign(j, set())
    for i, j in owners.items():
        old = prior[j]
        if checks[i].reasons and old.item != current[i].item:
            before = set(_check(body, old, bindings))
            added = tuple(reason for reason in checks[i].reasons if reason not in before)
            if added:
                yield Finding(old.section, "weakened", added, current[i].index, old.span, old.index)
    available = set(range(len(current))) - owners.keys()
    for j in sorted(matches.keys() - set(owners.values())):
        old = prior[j]
        remaining = [i for i in matches[j] if i in available]
        if len(remaining) == 1:
            i, = remaining
            available.remove(i)
            new = current[i]
            yield Finding(old.section, "changed", _qualifiers(old.item, new.item), new.index, old.span, old.index)
        else:
            yield Finding(old.section, "ambiguous" if remaining else "missing",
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
