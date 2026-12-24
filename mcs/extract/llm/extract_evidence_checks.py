"""抽出項目の根拠引用の照合と、検証で落とした項目・引用の集計を共有する。"""
import re

import clinical_scope
import clinical_medication_text
import clinical_values
from extract_med_grounding import _med_name_spans, flat_text
from extract_request_grounding import _direct_request_covers, _listed_request_covers, addressed_visit, follows_threshold
from extract_validation_vocab import _KNOWN_SUBJECTS
from mcs_util import locate_quote_span, quote_ambiguous

# What one validated result records of its drops. A LOSS_COUNTERS count keeps the result from
# reading as complete. A descriptive attribute the source does not confirm (how a medicine is
# taken, whom a request addresses) is removed and counted as a detail instead: without it the
# item states no person, polarity or time of its own, so the result still reads as complete.
LOSS_COUNTERS = ("_items_dropped", "_evidence_dropped")
DROP_COUNTERS = (*LOSS_COUNTERS, "_details_dropped")
_DETAIL_KEYS = frozenset({"dose", "freq", "route", "prn", "to"})


def _label_span(body, start, end, label):
    """The span of the item's own label around the located term (頭痛 inside 咽頭痛 is that label's
    part), or None when the body does not hold the label there: a paraphrase is read by no rule
    that needs the words after it."""
    at = label.find(body[start:end]) if isinstance(label, str) else -1
    if at < 0 or body[start - at:start - at + len(label)] != label:
        return None
    return start - at, start - at + len(label)


class EvidenceChecks:
    """Evidence verifier + drop accounting shared by every item validator."""

    def __init__(self, body, drops, ctx=False, references=None, *, published_v12=False):
        self.body = body
        # Only replay of the embedded proof of a published generation-12 scan.
        # Scope to this validator, never the worker or an extraction being dispatched.
        self.published_v12 = published_v12
        self.drops = drops
        self.ctx = ctx
        self.references = references if isinstance(references, dict) else {}
        self.flat = flat_text(body) if body is not None else None
        self.ev_dropped = 0
        self.items_dropped = 0
        self.details_dropped = 0
        self.vital_reading_candidates = {}
        self.med_claimed_names = set()

    def grounded(self, text) -> bool:
        """True when text occurs in the body after NFKC + whitespace
        removal; with no body there is nothing to check against."""
        if self.flat is None:
            return True
        t = flat_text(text) if isinstance(text, str) else ""
        return bool(t) and t in self.flat

    def unlift(self, item: dict, keys: tuple):
        """Lift guard: with context in the prompt, drop detail keys
        whose value the target body does not contain."""
        if self.ctx and self.body is not None:
            for k in keys:
                if item.get(k) and not self.grounded(item[k]):
                    del item[k]

    def uncertain(self, item, key, *, nullable=False, conflict=False):
        """Remove a value the located quote does not confirm and keep the item
        unverified. ``conflict`` says the source states the opposite polarity,
        which a repair can be asked to follow; otherwise the value is open."""
        value = item.get(key)
        if value is not None:
            if conflict:
                self.conflict(key, value)
            else:
                self.attr(value, detail=key in _DETAIL_KEYS)
        if nullable:
            item[key] = None
        else:
            item.pop(key, None)
        item["unverified"] = True

    def request_period(self, assertion, *, question=False):
        """The period of a request's sentence. A request or question is often worded
        as a question (〜お願いできますか？); that question mark alone does not leave
        the period unknown, while a hedge or condition in the sentence still does."""
        period = clinical_scope.source_axes(self.body, assertion[1], assertion[2])[1]
        if period != "unknown":
            return period
        stop = re.search(r"[。！？!?;；\n]", self.body[assertion[2]:])
        mark = assertion[2] + stop.start() if stop else len(self.body)
        # Only an action-bound question may own the final か. Preserve earlier questions,
        # hedges and conditional phrases when checking the sentence a second time.
        tail = self.body[assertion[2]:mark]
        if question and re.search(r"(?:です|します|でしょう)か$", tail):
            end = mark + 1 if stop else mark
            statement = self.body[:mark - 1] + "。" + self.body[end:]
            return clinical_scope.source_axes(statement, assertion[1], assertion[2])[1]
        if stop is None or stop[0] not in "？?":
            return period
        return clinical_scope.source_axes(self.body[:mark] + "。" + self.body[mark + 1:], assertion[1], assertion[2])[1]

    def assertion(self, item, surfaces=(), *, request=False, sender=None, medication=False):
        """Locate one target assertion inside its exact evidence, never another item's clause."""
        quote = item.get("evidence")
        span = locate_quote_span(self.body, quote, dashes=True) if isinstance(quote, str) and self.body is not None else None
        if span is None:
            return None
        normalize = clinical_values.request_action_key if request else flat_text
        segments = [(m.start(), m.end(), m[0]) for m in re.finditer(r"[^。！？!?;；\n]+", quote) if m[0].strip()]
        if not request:
            segments = [(left + m.start(), left + m.end(), m[0])
                        for left, _, text in segments for m in re.finditer(r"[^、,]+", text) if m[0].strip()]
        elif sum(bool(re.search(r"確認|連絡|報告|中止|開始|教え|送付|調べ", text))
                 for text in re.split(r"[、,]", quote)) > 1:
            segments = [(left + m.start(), left + m.end(), m[0])
                        for left, _, text in segments for m in re.finditer(r"[^、,]+", text) if m[0].strip()]
        # A medicine no strict whole-name reading places anywhere in the quote is read as a note writes it.
        note = medication and not self.published_v12 and not any(
            _med_name_spans(quote, term) for term in surfaces if isinstance(term, str))

        def supports(term, text):
            wanted, source = normalize(term), normalize(text)
            if not request:
                return bool(_med_name_spans(text, term, claimed=note)) if medication else wanted in source
            if _listed_request_covers(term, text) or _direct_request_covers(term, text):
                return True
            # A suffix inside a different object name is not the same request.
            for match in re.finditer(re.escape(wanted), source):
                prefix = source[:match.start()]
                if not prefix or re.search(r"へ$|に$|を$|から$|より$|[:：]$|なら$|たら$|場合は$|ときは$|れば$", prefix):
                    return True
                if sender and re.search(re.escape(normalize(sender)) + r"(?:は|が)$", prefix):
                    return True
                if self.published_v12:
                    continue
                if prefix.endswith(("場合", "とき")):
                    return True
                if prefix.endswith(("で", "は", "と")) and follows_threshold(text, term):
                    return True
                if item.get("kind") == "request" and addressed_visit(prefix):
                    return True
            return False
        hits = [(left, right, text, term) for left, right, text in segments
                for term in surfaces if isinstance(term, str) and normalize(term) and supports(term, text)]
        selected = {(left, right): (text, term) for left, right, text, term in hits}
        if len(selected) != 1:
            if selected or len(segments) != 1 or request:
                return None
            left, right, text = segments[0]
            term = None
            item["unverified"] = True  # Keep an unresolved paraphrase; do not invent a semantic match.
        else:
            (left, right), (text, term) = next(iter(selected.items()))
        if medication and term is not None:
            in_segment = _med_name_spans(text, term, claimed=note)
            inner = in_segment[0] if len(in_segment) == 1 else None
            if inner is None or len(_med_name_spans(quote, term, claimed=note)) != 1:
                return None
        else:
            inner = locate_quote_span(text, term, dashes=True) if term is not None else None
        start = span[0] + left + (inner[0] if inner else 0)
        end = span[0] + left + (inner[1] if inner else len(text))
        return text, start, end, span[0] + right

    def drop_reason(self, reason):
        if self.drops is not None and len(self.drops.setdefault("reasons", [])) < 5:
            self.drops["reasons"].append(reason)

    @staticmethod
    def _clause_medications(clause, med_names):
        """Yield folded medication names from the claims and the source.

        The model may list only one of several drugs sharing a sentence;
        a medication-shaped name in subject/object position still ends
        the attribute region so a sibling's wording never attaches.
        """
        folded = flat_text(clause)
        for name in med_names:
            claimed = flat_text(name) if name else ""
            if claimed and claimed in folded:
                yield claimed
        for match in clinical_medication_text.written_medication_mentions(clause):
            yield flat_text(match[0])

    def _med_attribute_region(self, item, assertion, med_names) -> tuple[str, int]:
        """Return this drug's attribute wording and the limit for checking denied use.

        From the clause holding the drug name through the following
        clauses of the same quote, stopping before the first clause that
        names any medication — a sibling drug's timing never attaches.
        """
        quote_span = locate_quote_span(self.body, item.get("evidence"), dashes=True)
        if quote_span is None:
            return "", assertion[2]
        start = assertion[1]
        left = max(self.body.rfind(mark, 0, start)
                   for mark in "。！？!?;；\n") + 1
        left = max(left, quote_span[0])
        # An earlier 、-segment of the same sentence may belong to a
        # sibling drug (合成薬GHは朝食前、合成薬IJは就寝前…): when it
        # names another medication the region starts at this drug's own
        # segment so the sibling's wording never attaches from behind.
        seg = max(left, max(self.body.rfind(mark, left, start)
                            for mark in "、,，") + 1)
        target = flat_text(item["name"])
        if seg > left and any(name != target for name in self._clause_medications(self.body[left:seg], med_names)):
            left = seg
        right, pos, limit = min(assertion[3], quote_span[1]), assertion[3], quote_span[1]
        while pos < limit:
            stop = re.search(r"[。！？!?;；\n]", self.body[pos:limit])
            clause_end = pos + stop.start() if stop else limit
            clause = self.body[pos:clause_end]
            names = set(self._clause_medications(clause, med_names))
            if names:
                # Repeating the name or referring to 同薬 can correct the earlier
                # use, but can never grant it another dose or schedule.
                same = all(name == target or clinical_scope.MEDICATION_REFERENCE.fullmatch(name) for name in names)
                return self.body[left:right], clause_end if same else right
            right = clause_end + (1 if stop else 0)
            pos = right
        return self.body[left:right], right

    def medication_continuation(self, item, assertion):
        """Return the proven attributes and end of one complete, quoted statement of current use."""
        quote = item.get("evidence")
        span = locate_quote_span(self.body, quote, dashes=True)
        start, end = assertion[1:3]
        left = max(self.body.rfind(mark, 0, start) for mark in "。！？!?;；\n") + 1
        stop = re.search(r"[。！？!?;；\n]", self.body[end:])
        right = end + stop.start() if stop else len(self.body)
        if (self.body[right:right + 1] in ("？", "?", "！", "!")
                or self.body[left:span[0]].strip() or self.body[span[1]:right].strip()):
            return None
        prefix = flat_text(self.body[left:start])
        owner = re.fullmatch(r"(.+?)(?:は|が)", prefix)
        subject = clinical_scope.person_scope(owner[1], None) if owner else "unknown"
        if subject == "unknown":
            return None
        tail = flat_text(self.body[end:right]).casefold()
        match = re.fullmatch(r"を(?:1回|一回)?(?P<dose>[0-9]+(?:\.[0-9]+)?(?:mg|μg|mcg|g|ml|錠|包|カプセル))"
                             r"(?P<prn>頓(?:服|用)で)?[、,]"
                             r"(?P<freq>1日[1-6]回(?:まで)?|就寝前)(?:に)?"
                             r"(?:内服|服用)(?:しています|している)", tail)
        if match is None or clinical_scope.source_axes(self.body, start, end, default="unknown") != (subject, "current"):
            return None
        return {"dose": match["dose"], "freq": match["freq"], "route": "oral",
                "prn": bool(match["prn"]), "subject": subject, "status": "current", "negated": False}, right

    def identity_attributes(self, item, assertion, *, symptom=False):
        """Return the explicit owner and polarity already read while checking the item's identity."""
        text, start, end, assertion_end = assertion
        own = _label_span(self.body, start, end, item.get("text")) if symptom and not self.published_v12 else None
        if self.published_v12:
            # Generation 12's extraction validator used the default scope rules;
            # its downstream patient views independently selected their own axes.
            subject, period = clinical_scope.source_axes(self.body, start, end)
        else:
            subject, period = clinical_scope.source_axes(self.body, start, end, default=None, axis_version=13,
                                                         medication=not symptom, label=own, provider_fields=True)
        # An implicit patient is still the default for validation, but is not
        # an explicit contradiction worth asking the model to repair.
        stated = subject
        if subject is None:
            subject = "patient"
        item_subject = item.get("subject")
        if item_subject in _KNOWN_SUBJECTS and subject in _KNOWN_SUBJECTS and item_subject != subject:
            self.uncertain(item, "subject")
        elif subject == "unknown" and item_subject in _KNOWN_SUBJECTS:
            self.uncertain(item, "subject")
        elif item_subject == "unknown":
            item["unverified"] = True
        status = item.get("status")
        if status == "unknown":
            item["unverified"] = True
        else:
            incompatible = ((period == "past" and status not in (None, "past", "resolved"))
                            or period == "unknown" and status is not None
                            or period == "planned" and status is not None and (symptom or status != "planned")
                            or period == "conditional" and status is not None
                            and (symptom or status not in ("planned", "conditional")))
            if incompatible:
                self.uncertain(item, "status")
        tail = self.body[end:assertion_end]
        # The same source-bound polarity helper is also used by context views.
        polarity = clinical_scope.source_polarity(self.body, start, assertion_end,
                                                  target_end=end, medication=not symptom, listed=not self.published_v12)
        resolved = clinical_scope.source_resolution(self.body, start, assertion_end, target_end=end) if symptom else None
        if item.get("negated") is None:
            item["unverified"] = True
        elif polarity is not None and item["negated"] != polarity:
            self.uncertain(item, "negated", conflict=True)
        elif re.search(r"かもしれ|不明|疑い|ではない|ない(?:こと|わけ|訳)はない", tail) or (
                not self.published_v12 and re.match(
                    r"(?:は|が|も|を)?(?:(?:内服|服用|使用|投与)中)?(?:では|じゃ)(?:な[いく]|ありませ|ございませ)", tail)):
            self.uncertain(item, "negated")
        if own is not None and polarity is None and type(item.get("negated")) is bool:
            # The reader settled nothing. A denial claimed where the finding's own wording holds
            # none (a finding told as gone is held as one), or a presence claimed where the next
            # words deny it, stays an unconfirmed claim: the value is kept, since this reading
            # doubts it and does not refute it.
            if (resolved is not True and not clinical_scope.denial_after(self.body, *own) if item["negated"]
                    else clinical_scope.denial_bound(self.body, *own)):
                item["unverified"] = True
        if symptom:
            continuing = clinical_scope.target_continuing(self.body, end, assertion_end)
            if status in ("new", "ongoing") and resolved is True:
                self.uncertain(item, "status")
            elif (status == "past" and period == "current" and polarity is False and resolved is None
                  and clinical_scope.source_current(self.body, start, end, assertion_end)):
                # An explicitly current, present, unresolved assertion of the same owner contradicts "past".
                self.uncertain(item, "status")
            elif status == "resolved" and (continuing or resolved is not True):
                self.uncertain(item, "status")
        return stated, polarity

    def _note(self, bucket, value):
        if self.drops is not None:
            lst = self.drops.setdefault(bucket, [])
            if len(lst) < 5:
                lst.append(str(value)[:60])

    def miss(self, q):
        """Count an unlocated quote so the repair pass re-asks for it: "ev_ambiguous"
        when the body holds it more than once (a longer unique quote fixes it),
        "ev" when the body does not hold it."""
        self.ev_dropped += 1
        ambiguous = isinstance(q, str) and self.body is not None and quote_ambiguous(self.body, q, dashes=True)
        self._note("ev_ambiguous" if ambiguous else "ev", q)

    def attr(self, value, *, detail=False):
        """Count a value the located quote does not confirm: an owner, time,
        hedged polarity, dose or action the validator cannot settle from the
        source, a request's paraphrased action or unnamed recipient. It is
        noted under "attr": the value is removed or the item stays unverified,
        and no repair is asked for — a re-ask cannot make the source state it,
        and the validator's own reading of owner and time is not sure enough
        to correct the model. ``detail`` counts it as a removed descriptive
        attribute instead of an evidence drop (``_DETAIL_KEYS``)."""
        if detail and not self.published_v12:
            self.details_dropped += 1
        else:
            self.ev_dropped += 1
        self._note("attr", value)

    def conflict(self, key, value):
        """Count a polarity the located quote states the other way. Same
        evidence-drop count as before; a repair is asked to follow the source."""
        self.ev_dropped += 1
        self._note("conflict", f"{key}={value}")

    def drop_item(self, field: str, reason: str | None = None):
        self.items_dropped += 1
        if self.drops is not None:
            lst = self.drops.setdefault("items", [])
            if field not in lst and len(lst) < 5:
                lst.append(field)
            if reason:
                reasons = self.drops.setdefault("reasons", [])
                if len(reasons) < 5:
                    reasons.append(reason)

    def ev(self, item: dict, source: dict):
        if source.get("unverified") is True:
            item["unverified"] = True
        q = source.get("evidence")
        if q is None:
            # no evidence key at all — the claim is real input but
            # cannot be quote-verified: keep it, mark it (F08)
            item["unverified"] = True
            return
        span = locate_quote_span(self.body, q, dashes=True) if isinstance(q, str) \
            and q.strip() and self.body is not None else None
        if span is None:
            self.miss(q)
            item["unverified"] = True
        else:
            item["evidence"] = self.body[span[0]:span[1]]

    @staticmethod
    def enum(source: dict, key: str, allowed: set):
        """Normalized enum value, or None when absent. An invalid value
        returns False so the caller can drop the item."""
        v = source.get(key)
        if v is None:
            return None
        v = str(v).strip().lower()
        return v if v in allowed else False
