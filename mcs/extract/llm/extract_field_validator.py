"""抽出結果の各項目（薬剤・症状・検査・依頼・バイタルなど）を本文に照らして検証する。"""
import math
import re

import clinical_allergies
import clinical_events
import clinical_scope
import clinical_labs
import clinical_medication_text
import clinical_values
import patient_context
import request_vocabulary
from extract_evidence_checks import EvidenceChecks
from extract_med_grounding import (
    _compound_medication_action,
    _compound_medication_done,
    _med_name_spans,
    flat_text,
    nonspecific_med_name,
    note_use,
    scheduled_use_end,
    use_unconfirmed,
)
from extract_request_grounding import (
    _adjacent_request_cancellation,
    _foreign_request_target,
    _request_expression_covers,
    deadline_dates,
    deadline_evidence,
    grounded_request_condition,
    join_condition_lines,
    request_lead,
    request_recipient_supported,
)
from extract_validation_vocab import (
    EVENT_CUES,
    POINT_MAX_CHARS,
    SUMMARY_MAX_CHARS,
    _KNOWN_SUBJECTS,
    _LAB_FLAGS,
    _MED_STATUSES,
    _MED_SUBJECTS,
    _REPLY_KINDS,
    _REQ_KINDS,
    _RX_ACTS,
    _RX_ROUTES,
    _SYM_SEVERITY,
    _SYM_STATUSES,
    _VITAL_KEYS,
    _cap,
    _clean_text,
    _valid_date,
)
from mcs_util import locate_quote_span
from patient_context import CATEGORIES, context_items


class Validator(EvidenceChecks):
    """Per-field schema cleaning on the shared evidence verifier and
    drop accounting, used by every item validator in validate."""

    def allergies(self, d: dict, out: dict):
        if "allergies" not in d:
            return
        if not isinstance(d["allergies"], list):
            self.drop_item("allergies")
            return
        items, dropped = clinical_allergies.validate_items(
            d["allergies"], self.body, self.drops, ctx=self.ctx)
        out["allergies"] = items
        self.items_dropped += dropped

    def patient_context(self, d: dict, out: dict):
        if "patient_context" not in d:
            return
        if not isinstance(d["patient_context"], list):
            self.drop_item("patient_context")
            return
        items = []
        for item in d["patient_context"]:
            if (not isinstance(item, dict)
                    or not isinstance(item.get("category"), str)
                    or item["category"] not in CATEGORIES
                    or item.get("subject") not in ("patient", "family", "other")):
                self.drop_item("patient_context")
                continue
            grounded = context_items({"patient_context": [item]}, self.body) \
                if isinstance(self.body, str) else []
            if not grounded:
                self.miss(item.get("evidence"))
                self.drop_item("patient_context")
                continue
            clean = grounded[0]
            if "details" in item:
                raw = item["details"]
                missing = max(0, len(raw) - len(clean.get("details", []))) if isinstance(raw, list) else 1
                for _ in range(missing):
                    self.drop_item("patient_context.details")
                names = sorted({detail["value"] for detail in clean.get("details", [])
                                if detail["key"] == "drug_name"})
                for detail in clean.get("details", []):
                    # Only the supplied S-map may turn model output into a source identity.
                    detail.pop("refers_to", None)
                    matches = [entry for entry in raw if isinstance(entry, dict)
                        and entry.get("key") == detail["key"]
                        and isinstance(entry.get("value"), str)
                        and patient_context._resolve_contained_text(entry["value"], detail["evidence"])
                        == detail["value"]
                        and locate_quote_span(self.body, entry.get("evidence"), dashes=True)
                        == locate_quote_span(self.body, detail["evidence"], dashes=True) and "refers_to" in entry] \
                        if isinstance(raw, list) else []
                    if not matches:
                        continue
                    candidate = matches[0]["refers_to"]
                    token = candidate.get("token") if isinstance(candidate, dict) else candidate
                    reference = self.references.get(token) if isinstance(token, str) else None
                    resolved = patient_context.reference_item({**reference, "token": token}) \
                        if isinstance(reference, dict) else None
                    if (len(matches) != 1 or resolved is None or clean["subject"] != "patient"
                            or resolved["key"] != detail["key"] or len(names) > 1
                            or clinical_values.patient_item_scope(detail, self.body, default="patient",
                                surface=(names or resolved["drug_names"] or [None])[0])
                            not in ("patient", "past", "planned", "conditional")
                            or (names and names != resolved["drug_names"])
                            or (isinstance(candidate, dict) and candidate != resolved)):
                        self.drop_item("patient_context.refers_to")
                    else:
                        detail["refers_to"] = resolved
            items.append({key: clean[key] for key in
                          ("category", "text", "evidence", "subject", "details") if key in clean})
        out["patient_context"] = items

    def meds(self, d: dict, out: dict):
        if "meds" not in d:
            return
        if not isinstance(d["meds"], list):
            self.drop_item("meds")
            return
        meds = []
        med_names = [x["name"] for x in d["meds"]
                     if isinstance(x, dict) and isinstance(x.get("name"), str)]
        for index, m in enumerate(d["meds"]):
            st = self.enum(m, "status", _MED_STATUSES) \
                if isinstance(m, dict) else False
            sj = self.enum(m, "subject", _MED_SUBJECTS) \
                if isinstance(m, dict) else False
            rt = self.enum(m, "route", _RX_ROUTES) \
                if isinstance(m, dict) else False
            if not (isinstance(m, dict)
                    and isinstance(m.get("name"), str)
                    and m["name"].strip()
                    and (m.get("action") is None
                         or (isinstance(m.get("action"), str)
                             and m["action"] in _RX_ACTS))
                    and ("negated" not in m
                         or m.get("negated") is None
                         or type(m.get("negated")) is bool)
                    and ("prn" not in m
                         or type(m.get("prn")) is bool)
                    and st is not False and sj is not False
                    and rt is not False):
                self.drop_item("meds")
                continue
            if nonspecific_med_name(m["name"]):
                self.drop_item("meds", f"meds[{index}].nameが薬剤を特定しない一般表現です。"
                               "本文に薬剤名がなければmedsに入れず、服薬管理情報はpatient_contextに残してください。")
                continue
            dose = m.get("dose")
            if type(dose) in (int, float) \
                    and -1e308 <= dose <= 1e308:
                dose = str(dose)
            elif not isinstance(dose, str | type(None)):
                dose = None
            item = {"name": m["name"], "dose": dose,
                    "action": m.get("action"),
                    "negated": m["negated"] if "negated" in m else False}
            if rt:
                item["route"] = rt
            freq = _clean_text(m.get("freq"), 30)
            if freq:
                item["freq"] = freq
            if m.get("prn") is True:
                item["prn"] = True
            # absent status/subject is preserved, never filled
            # with a fabricated 'current'/'patient' (F08) —
            # downstream patient-state consumers must treat the
            # item as a candidate, not confirmed current
            if st:
                item["status"] = st
            if sj:
                item["subject"] = sj
            if (st in (None, "unknown", "conditional")
                    or sj in (None, "unknown")
                    or "negated" not in m
                    or m.get("negated") is None):
                item["unverified"] = True
            self.ev(item, m)
            quote = item.get("evidence")
            if sj is None and quote is not None:
                self.drop_reason(f"meds[{index}].subjectが未記載です。本文の服用者をpatient/family/other/unknownで確認してください。")
            if quote is not None:
                flat_quote = flat_text(quote)
                mentions = list(re.finditer(re.escape(flat_text(item["name"])), flat_quote))
                if mentions and all(re.match(r"(?:さん|氏)(?:の|は|が|に|を|へ|から|と|[、。])",
                                             flat_quote[mention.end():]) for mention in mentions):
                    self.drop_item("meds", f"meds[{index}].nameは引用中で敬称付きの人物です。"
                                   "人物名と薬剤名を区別して再抽出してください。")
                    continue
                missing_name = flat_text(item["name"]) not in flat_text(quote)
                assertion = None if missing_name else self.assertion(item, (item["name"],), medication=True)
                # For a located medicine the very same span determines who received
                # it and whether the answer conflicts with that person. The older
                # quote-level check can instead pick the administering professional.
                reader = None
                if assertion is not None and not self.published_v12:
                    scope, reader = self.identity_attributes(item, assertion)
                else:
                    scope = clinical_values.patient_item_scope(item, self.body, surface=item["name"], default="unknown",
                                                               provider_fields=not self.published_v12)
                wrong_person = sj in _KNOWN_SUBJECTS and scope in _KNOWN_SUBJECTS and scope != sj
                if missing_name and sj in _KNOWN_SUBJECTS:
                    span = locate_quote_span(self.body, quote, dashes=True)
                    # A reference at the quote's start must not mask a later explicit drug owner.
                    scopes = [clinical_scope.patient_source_scope(self.body, span[0] + word.start(),
                                                           span[0] + word.end(), default="unknown",
                                                           provider_fields=not self.published_v12)
                              for word in re.finditer(r"薬(?!剤師|局)|剤(?!師)|処方", quote)]
                    if scopes:
                        wrong_person = any(s in _KNOWN_SUBJECTS and s != sj for s in scopes)
                if wrong_person:
                    if assertion is None or self.published_v12:
                        self.uncertain(item, "subject")
                    self.drop_reason(f"meds[{index}].subjectと引用の対象者が一致しません。原文の服用者を確認してください。")
                if missing_name and re.search(r"同薬|同剤|当該薬|その薬|あの薬|上記", quote):
                    # Preserve a possible stop/reference, without confirming an unproved identity.
                    self.attr(quote)
                    item["unverified"] = True
                elif missing_name:
                    self.drop_item("meds", f"meds[{index}].evidenceにnameが含まれていません。"
                                   "別の文を流用せず、薬剤名を含む本文を引用し、服用者のsubjectを確認してください。")
                    continue
                if assertion is None:
                    for key in ("dose", "freq", "route", "prn"):
                        if item.get(key) is not None:
                            self.uncertain(item, key, nullable=key == "dose")
                    item["unverified"] = True
                else:
                    if self.published_v12:
                        _, reader = self.identity_attributes(item, assertion)
                    # form/timing/days/period survive only as the source's
                    # own wording inside this drug's attribute region —
                    # its name clause plus following clauses up to the
                    # next clause naming a drug; anything else is dropped
                    # while the medication item remains.
                    region, denial_end = self._med_attribute_region(item, assertion, med_names)
                    for key in ("form", "timing", "days", "period"):
                        raw = m.get(key)
                        if raw is None:
                            continue
                        value = _clean_text(raw, 30)
                        if value and clinical_medication_text.medication_attribute_supported(
                                key, value, region, surface=item["name"]):
                            item[key] = value
                    continuation = self.medication_continuation(item, assertion)
                    at_comma = reader is None and self.body[assertion[3]:].lstrip().startswith(("、", ","))
                    report_end = continuation[1] if continuation else None
                    if not self.published_v12 and item.get("negated") is False:
                        if report_end is None and at_comma:
                            report_end = scheduled_use_end(self.body, assertion, item)
                        # A full dose/schedule proves use only up to the end of its
                        # sentence. A following correction still applies to it.
                        if clinical_scope.use_denied(self.body, report_end or assertion[2], denial_end,
                                                     name=item["name"], subject=item.get("subject"), action=item["action"],
                                                     affirmed=reader is False or report_end is not None):
                            self.uncertain(item, "negated")
                    if continuation is not None:
                        for key, supported in continuation[0].items():
                            value = m.get(key) if key == "prn" else item.get(key)
                            matches = type(value) is type(supported) and (
                                flat_text(value).casefold() == supported if isinstance(value, str) else value == supported)
                            if value is None and key in ("dose", "freq"):
                                self.uncertain(item, key, nullable=key == "dose")
                                self.drop_reason(f"meds[{index}].{key}が本文の明示値を拾えていません。薬剤を含む同じ文の用量・頻度を確認してください。")
                            elif value is not None and not matches:
                                self.uncertain(item, key, nullable=key == "dose")
                        meds.append({**item, "normalized": clinical_medication_text.medication_surface(item["name"])})
                        continue
                    attribute_source = clinical_medication_text.medication_attribute_source(
                        assertion[0], self.body[assertion[3]:])
                    for key in ("dose", "freq", "route", "prn"):
                        if item.get(key) is not None and not clinical_medication_text.medication_attribute_supported(
                                key, item[key], attribute_source if key == "dose" else assertion[0], surface=item["name"]):
                            self.uncertain(item, key, nullable=key == "dose")
                            if key == "dose" and clinical_medication_text.medication_dose_unrecorded(attribute_source, surface=item["name"]):
                                self.drop_reason(f"meds[{index}].doseは本文の用量未記載と矛盾します。製品規格を服用量へ転記しないでください。")
                    if m.get("prn") is False and not clinical_medication_text.medication_attribute_supported(
                            "prn", False, assertion[0]):
                        item["unverified"] = True
                    supported_plan = item.get("status") == "planned" and re.search(
                        r"予定|計画|検討|提案|(?:処方医|主治医|医師)(?:に|へ)相談(?:しました|した)(?=$|[が。．\s])", assertion[0])
                    if (not supported_plan and at_comma and report_end is None
                            and not _compound_medication_done(self.body, item, assertion[1], assertion[2])):
                        source_action = _compound_medication_action(self.body, item, assertion[1], assertion[2])
                        if source_action is not None and item.get("action") in ("start", "stop") \
                                and item["action"] != source_action:
                            # The target's affirmative source action is known, but
                            # the model's different action remains unverified.
                            self.attr(item["action"])
                            item["unverified"] = True
                        else:
                            self.uncertain(item, "negated")
                    if not self.published_v12 and item.get("negated") is False:
                        # The drug's own completed stop, in the closed forms the views read too
                        # (中止しません, 中止を検討 hold no completed stop).
                        stopped = "use" in clinical_scope.source_medication_doubts(
                            item["evidence"], self.body[assertion[1]:assertion[2]], others=med_names)
                        if item.get("status") == "current" and (
                                stopped and item.get("action") != "stop" or use_unconfirmed(self.body[assertion[2]:])):
                            item["unverified"] = True
                        if not _med_name_spans(item["evidence"], item["name"]) and not (
                                item.get("action") == "stop" and stopped or supported_plan
                                or item.get("status") == "current"
                                and note_use(self.body, assertion[1], assertion[2], others=med_names)):
                            # A name only the note reading places has no predicate to check: its use,
                            # completed stop or plan has to stand in the words bound to it.
                            item["unverified"] = True
            item["normalized"] = clinical_medication_text.medication_surface(item["name"])
            meds.append(item)
        for item in meds:
            self.med_claimed_names.add(clinical_medication_text.fold_surface(item["name"]))
            for key in ("surface", "base"):
                value = (item.get("normalized") or {}).get(key)
                if isinstance(value, str):
                    self.med_claimed_names.add(value)
        out["meds"] = meds

    def symptoms(self, d: dict, out: dict):
        if "symptoms" not in d:
            return
        if not isinstance(d["symptoms"], list):
            self.drop_item("symptoms")
            return
        syms = []
        for s in d["symptoms"]:
            st = self.enum(s, "status", _SYM_STATUSES) \
                if isinstance(s, dict) else False
            sj = self.enum(s, "subject", _MED_SUBJECTS) \
                if isinstance(s, dict) else False
            sv = self.enum(s, "severity", _SYM_SEVERITY) \
                if isinstance(s, dict) else False
            if not (isinstance(s, dict)
                    and isinstance(s.get("text"), str)
                    and s["text"].strip()
                    and ("negated" not in s
                         or s.get("negated") is None
                         or type(s.get("negated")) is bool)
                    and st is not False and sj is not False
                    and sv is not False):
                self.drop_item("symptoms")
                continue
            item = {"text": s["text"],
                    "negated": s["negated"] if "negated" in s else False}
            if st:
                item["status"] = st
            if sj:
                item["subject"] = sj
            if sv:
                item["severity"] = sv
            onset = _clean_text(s.get("onset"), 30)
            if onset:
                item["onset"] = onset
            duration = _clean_text(s.get("duration"), 30)
            if duration:
                item["duration"] = duration
            self.unlift(item, ("onset", "duration"))
            if (st in (None, "unknown") or sj in (None, "unknown")
                    or "negated" not in s or s.get("negated") is None):
                item["unverified"] = True
            self.ev(item, s)
            terms = [term for term in (*clinical_scope.SYMPTOMS, "頭痛", "腹痛", "胸痛", "腰痛")
                     if term in item["text"]]
            for aliases in (("吐き気", "嘔気"), ("むくみ", "浮腫")):
                if any(term in item["text"] for term in aliases):
                    terms.extend(aliases)
            assertion = self.assertion(item, terms or (item["text"],))
            if assertion is not None:
                self.identity_attributes(item, assertion, symptom=True)
            elif item.get("evidence"):
                item["unverified"] = True
            syms.append(item)
        out["symptoms"] = syms

    def labs(self, d: dict, out: dict):
        """Reported lab results — only what the body states verbatim.
        `flag` is kept only when the body itself calls the value out of
        range; the extractor never invents reference ranges."""
        if "labs" not in d:
            return
        if not isinstance(d["labs"], list):
            self.drop_item("labs")
            return
        labs = []
        for lb in d["labs"]:
            fl = self.enum(lb, "flag", _LAB_FLAGS) \
                if isinstance(lb, dict) else False
            subject = self.enum(lb, "subject", _MED_SUBJECTS) if isinstance(lb, dict) else False
            status = self.enum(lb, "status", _MED_STATUSES) if isinstance(lb, dict) else False
            if not (isinstance(lb, dict)
                    and isinstance(lb.get("name"), str)
                    and lb["name"].strip()
                    and type(lb.get("value")) in (int, float, str)
                    and fl is not False and subject is not False and status is not False):
                self.drop_item("labs")
                continue
            item = {"name": lb["name"].strip()[:40]}
            val = lb["value"]
            if type(val) in (int, float) and -1e308 <= val <= 1e308:
                item["value"] = val
            else:
                sv = _clean_text(val, 30)
                if not sv:
                    self.drop_item("labs")
                    continue
                item["value"] = sv
            unit = _clean_text(lb.get("unit"), 15)
            if unit:
                item["unit"] = unit
            if fl:
                item["flag"] = fl
            self.ev(item, lb)
            for key, value in (("subject", subject), ("status", status)):
                if value:
                    item[key] = value
            for key in ("measured_on", "condition"):
                if key not in lb:
                    continue
                value = lb[key]
                if isinstance(value, str) and value.strip() and value in (item.get("evidence") or ""):
                    item[key] = value
                else:
                    self.drop_item("labs." + key)
                    item["unverified"] = True
            if self._family_bp(item, subject):
                self.drop_item("labs")
                continue
            item["normalized"] = clinical_labs.lab_candidate(
                item["name"], item["value"], item.get("unit"),
                item.get("evidence"), unverified=(
                    item.get("unverified", False)
                    or lb.get("unverified", False) is not False
                    or clinical_medication_text.fold_surface(item["name"])
                    in self.med_claimed_names),
                flag=item.get("flag"), subject=subject, status=status,
                measured_on=item.get("measured_on"), condition=item.get("condition"), source_body=self.body)
            if item["normalized"]["confirmation"] == "unverified":
                item["unverified"] = True
                if self.drops is not None:
                    notes = self.drops.setdefault("labs", [])
                    if len(notes) < 5:
                        notes.append(f"labs.{item['name']} の値・単位・根拠を確認できません")
            labs.append(item)
        out["labs"] = labs

    def _family_bp(self, item: dict, subject) -> bool:
        """A blood-pressure reading belongs to vitals, never labs — and a
        family member's reading belongs to neither."""
        name = clinical_medication_text.fold_surface(item["name"])
        if clinical_values._VITAL_LABELS["bp"].search(name) is None:
            return False
        if subject == "family":
            return True
        return clinical_values.patient_item_scope(
            item, self.body, surface=item["name"], default="unknown") == "family"

    def events(self, d: dict, out: dict):
        if 'events' not in d and 'event_records' not in d:
            return
        events, records, dropped = clinical_events.normalize_events(
            d.get('events'), d.get('event_records'), self.body, cues=EVENT_CUES)
        for _ in range(dropped):
            self.drop_item('event_records')
        out['events'] = events
        out['event_records'] = records

    def requests(self, d: dict, out: dict):
        if "requests" not in d:
            return
        if not isinstance(d["requests"], list):
            self.drop_item("requests")
            return
        reqs = []
        for r in d["requests"]:
            if not (isinstance(r, dict)
                    and (r.get("to") is None
                         or isinstance(r.get("to"), str))
                    and (r.get("action") is None
                         or isinstance(r.get("action"), str))
                    and (r.get("from") is None
                         or isinstance(r.get("from"), str))):
                self.drop_item("requests")
                continue
            # Ungrounded free text reaches notifications — bound its
            # length (the prompt asks for 30 chars; a runaway or
            # injected string must not ride through unbounded).
            item = {"to": _cap(r.get("to"), 30),
                    "action": _cap(r.get("action"), 60)}
            kind = self.enum(r, "kind", _REQ_KINDS)
            if kind:
                item["kind"] = kind
            self.ev(item, r)
            assertion = self.assertion(item, (item.get("action"),), request=True, sender=r.get("from"))
            if assertion is None:
                item["unverified"] = True
                if item.get("evidence"):
                    self.uncertain(item, "action", nullable=True)
                    self.uncertain(item, "to", nullable=True)
            else:
                quote = assertion[0]
                recipient = item.get("to")
                if _foreign_request_target(self.body, item.get("evidence"), addressee=recipient,
                                           published_v12=self.published_v12):
                    item["unverified"] = True
                expressed = _request_expression_covers(self.body, assertion, item.get("action"), kind,
                                                       published_v12=self.published_v12)
                if not expressed:
                    item["unverified"] = True
                if (kind == "request" or kind not in _REQ_KINDS) and _adjacent_request_cancellation(self.body, assertion):
                    item["unverified"] = True
                lead = "" if self.published_v12 else request_lead(self.body, assertion)
                if recipient not in (None, "", request_vocabulary.UNKNOWN):
                    addressed = (re.search(re.escape(recipient) + r"(?:さん|様)?(?:へ|に|宛|まで|[、,])", quote)
                                 if self.published_v12 else request_recipient_supported(recipient, lead, quote, kind))
                    if not addressed:
                        self.uncertain(item, "to", nullable=True)
                sender = _clean_text(r.get("from"), 30)
                if sender and self.published_v12:
                    if re.search(re.escape(sender) + r"(?:さん|様)?(?:から|より|が|は)", quote):
                        item["from"] = sender
                    else:
                        item["unverified"] = True
                elif sender and sender != request_vocabulary.UNKNOWN:
                    # A sender line names a person: by a word for one, or with さん/様 (明日から: names a day).
                    person = r"(?:さん|様)?" if re.fullmatch(
                        rf"{clinical_scope.FAMILY_PERSON}|{clinical_scope.STAFF_PERSON}|.+(?:さん|様)", sender) else r"(?:さん|様)"
                    if (re.search(re.escape(sender) + r"(?:さん|様)?(?:から|より|が|は)", quote)
                            and not re.fullmatch(r"昨日|今日|明日|明後日|来週|来月|次回|本日|午前|午後|[0-9０-９]+(?:時|月|日)", sender)
                            or re.fullmatch(r"\s*" + re.escape(sender) + person + r"(?:より|から)[:：、,。]?\s*"
                                            r"(?:[^\s:：、,。]{1,12}(?:さん|様)?(?:(?:へ|宛)[:：、,。]?|[:：、,])\s*)?", lead)):
                        item["from"] = sender
                    else:
                        item["unverified"] = True
                due_text = _clean_text(r.get("due_text"), 60)
                cond = r.get("condition")
                cond = _clean_text(cond if self.published_v12 else join_condition_lines(cond), 60)
                condition, covered = grounded_request_condition(
                    self.body, assertion, item["evidence"], cond, due_text=due_text,
                    published_v12=self.published_v12)
                phase = (clinical_scope.source_axes(self.body, assertion[1], assertion[2])[1] if self.published_v12
                         else self.request_period(assertion, question=kind == "question" and expressed))
                if condition is not None:
                    item["condition"] = condition
                elif cond:
                    self.miss(cond)
                    item["unverified"] = True
                elif phase == "conditional":
                    item["unverified"] = True
                if phase == "unknown" or not covered:
                    item["unverified"] = True
                due = _clean_text(r.get("due"), 10)
                parts = (deadline_evidence(quote, condition, covered=covered)
                         if not self.published_v12 and (due_text or due) else (quote,))
                if due_text and any(locate_quote_span(part, due_text, dashes=True) is not None for part in parts):
                    item["due_text"] = due_text
                elif due_text:
                    item["unverified"] = True
                if due and _valid_date(due):
                    if any(due in deadline_dates(part) for part in parts):
                        item["due"] = due
                    elif parts != (quote,) and due in deadline_dates(quote):
                        item["unverified"] = True
                    else:
                        self.miss(due)
                        item["unverified"] = True
            reqs.append(item)
        out["requests"] = reqs

    def reply(self, d: dict, out: dict):
        r = d.get("reply")
        if r is None:
            return          # null = no reply (the object/plain rungs)
        kind = self.enum(r, "kind", _REPLY_KINDS) \
            if isinstance(r, dict) else False
        if not kind:
            self.drop_item("reply")
            return
        item = {"kind": kind}
        self.ev(item, r)
        # a typed reply never surfaces without its located quote — and
        # a quote-less one is a counted drop so the repair asks for it
        if "evidence" in item:
            out["reply"] = item
        else:
            self.drop_item("reply")

    def vital_readings(self, d: dict, out: dict):
        """labs-style vital readings -> the legacy vitals dict.

        Each value must sit inside its own evidence quote at a span the
        measurement axes call the patient's current reading; duplicates
        of one measurement collapse and conflicting values drop that
        key. The readings themselves are never saved and never enter
        labs."""
        if "vital_readings" not in d:
            return
        readings = d["vital_readings"]
        if not isinstance(readings, list):
            self.drop_item("vital_readings")
            return
        found, conflicts = {}, set()
        for item in readings:
            for key, val in self._vital_reading_values(item):
                if key in conflicts:
                    continue
                if key in found and found[key] != val:
                    del found[key]
                    conflicts.add(key)
                else:
                    found[key] = val
        self.vital_reading_candidates = found

    def _vital_reading_values(self, item) -> list:
        """(vital key, value) pairs one vital_readings item proves."""
        if not (isinstance(item, dict) and self.body is not None
                and isinstance(item.get("name"), str) and item["name"].strip()
                and isinstance(item.get("evidence"), str)
                and item["evidence"].strip()):
            self.drop_item("vital_readings")
            return []
        span = locate_quote_span(self.body, item["evidence"], dashes=True)
        if span is None:
            self.drop_item("vital_readings")
            return []
        quote = self.body[span[0]:span[1]]
        classes = [cls for cls, rx in clinical_values._VITAL_LABELS.items()
                   if rx.search(clinical_medication_text.fold_surface(item["name"]))]
        if len(classes) != 1:
            self.drop_item("vital_readings")
            return []
        cls = classes[0]
        raw = item.get("value")
        if type(raw) in (int, float):
            numbers = [float(raw)]
        elif isinstance(raw, str):
            numbers = [float(n.replace("．", "."))
                       for n in re.findall(r"\d+(?:[.．]\d+)?", raw)]
        else:
            numbers = []
        numbers = [n for n in numbers if math.isfinite(n)]
        if cls == "bp":
            if len(numbers) == 2 and "/" in raw.replace("／", "/"):
                pairs = [("sbp", numbers[0]), ("dbp", numbers[1])]
            elif len(numbers) == 1:
                pairs = [(None, numbers[0])]
            else:
                self.drop_item("vital_readings")
                return []
        else:
            if len(numbers) != 1:
                self.drop_item("vital_readings")
                return []
            pairs = [(cls, numbers[0])]
        # Each number must occur inside the quote at a span the
        # measurement axes call the patient's current reading.
        used = set()
        out = []
        for key_hint, val in pairs:
            hit = None
            for m in re.finditer(r"\d+(?:[.．]\d+)?", quote):
                if m.start() in used \
                        or float(m[0].replace("．", ".")) != val:
                    continue
                bs, be = span[0] + m.start(), span[0] + m.end()
                if clinical_scope.patient_source_scope(
                        self.body, bs, be, measurement=True, dated_vital=not self.published_v12) != "patient":
                    continue
                hit = (bs, be)
                break
            if hit is None:
                continue
            used.add(hit[0] - span[0])
            bs, be = hit
            if key_hint is None:
                # A lone blood-pressure number takes its side from the
                # slash position in the source, never from the values.
                if self.body[be:be + 1] in ("/", "／"):
                    key_hint = "sbp"
                elif self.body[bs - 1:bs] in ("/", "／"):
                    key_hint = "dbp"
                else:
                    continue
            out.append((key_hint, val))
        return out

    def vitals(self, d: dict, out: dict):
        if "vitals" not in d and not self.vital_reading_candidates:
            return
        v = d.get("vitals")
        if v is not None and not isinstance(v, dict):
            self.drop_item("vitals")
            v = None
        vit = {}
        if isinstance(v, dict):
            for k in _VITAL_KEYS:
                val = v.get(k)
                if val is None:
                    continue
                if type(val) not in (int, float) \
                        or not -1e308 <= val <= 1e308:
                    self.drop_item("vitals")
                    continue
                vit[k] = float(val)
        blocked = set()
        for k, val in self.vital_reading_candidates.items():
            if k in blocked:
                continue
            if k in vit:
                if vit[k] != val:
                    vit.pop(k)
                    blocked.add(k)
            else:
                vit[k] = val
        if vit and self.body is not None:
            vit = clinical_values.grounded_vitals(self.body, vit, self.drops, published_v12=self.published_v12)
        if vit:
            out["vitals"] = vit

    def current_prose(self, text: str, field: str) -> bool:
        """Account for prose rejected by the canonical source/current measurement guard."""
        if not clinical_values.prose_preserves_current_readings(text, self.body, published_v12=self.published_v12):
            self.drop_item(field, f"{field}の測定値は本文では本人の現在の値ではありません。"
                           "要約・要点でも対象者・時点・条件を保持し、未測定の値を補わないでください。")
            return False
        return True

    def scalars(self, d: dict, out: dict):
        if "summary" in d:
            s = _clean_text(d["summary"], SUMMARY_MAX_CHARS)
            if s:
                if self.current_prose(s, "summary"):
                    out["summary"] = s
            else:
                self.drop_item("summary", f"summaryは{SUMMARY_MAX_CHARS}字以内の全文で返してください。"
                               "否定・条件・主体を途中で切らず、根拠となる事実は各明細に保持してください。")
        if "urgency" in d:
            if d["urgency"] in ("high", "routine", "unclear"):
                out["urgency"] = d["urgency"]
            else:
                self.drop_item("urgency")
        # urgency_evidence: verbatim quotes grounding the verdict, same
        # locate-in-body rule as item evidence. A "high" whose quotes do
        # not locate degrades to "unclear" — never "routine": an
        # unproven alert stays unresolved (the v1 lexical net still
        # applies downstream) rather than being silently cleared.
        if isinstance(d.get("urgency_evidence"), list):
            spans = []
            for q in d["urgency_evidence"]:
                if len(spans) >= 2:
                    break
                span = locate_quote_span(self.body, q) \
                    if isinstance(q, str) and q.strip() \
                    and self.body is not None else None
                if span is None:
                    self.miss(q)
                else:
                    spans.append(self.body[span[0]:span[1]])
            if spans:
                out["urgency_evidence"] = spans
        if out.get("urgency") == "high" and not out.get("urgency_evidence") \
                and self.body is not None:
            out["urgency"] = "unclear"
        if "points" in d:
            if isinstance(d["points"], list):
                points = []
                for raw in d["points"]:
                    point = _clean_text(raw, POINT_MAX_CHARS)
                    if point is None:
                        self.drop_item("points", f"pointsは各{POINT_MAX_CHARS}字以内の全文で返してください。"
                                       "否定・条件・主体を途中で切らず、根拠となる事実は各明細に保持してください。")
                    elif self.current_prose(point, "points") and point not in points:
                        points.append(point)
                out["points"] = points
            else:
                self.drop_item("points")
