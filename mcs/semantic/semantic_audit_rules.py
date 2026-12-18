"""意味解析の決定的な監査規則: 要約・事実文書のコード検査、Jev 不在の分類、監査状態の判定木。"""
from __future__ import annotations

import json
import re
import unicodedata

import semantic_jev as jev
from semantic_quantities import _compatible, claim_quantity_findings, extract_quantities


def jev_skip_reason(error) -> str | None:
    """Classify only known Jev unavailability, never an unverified guard."""
    if not isinstance(error, jev.JevError):
        return None
    kind = getattr(error, "kind", None)
    detail = getattr(error, "detail", None)
    if kind == "no_api_key":
        return "not_configured"
    if kind == "budget_exceeded" and detail == "daily_cap":
        return "daily_budget"
    if kind == "timeout" and detail == "job_deadline_exceeded":
        return None
    if kind in ("transport", "timeout", "rate_limited", "auth_error", "payment_required"):
        return "service_unavailable"
    return None


def audit_code(bundle: dict, facts: list, summary: dict) -> list:
    """Deterministic checks: reference integrity, span equality,
    structural enums, fact->claim coverage. Returns findings list —
    [] means the code side found no blocker (model check still runs)."""
    findings = []
    if bundle.get("content_quality") != "full":
        findings.append({"code": "input_incomplete"})
    if summary.get("_input_oversize"):
        findings.append({"code": "input_oversize"})
    if summary.get("_output_overlong"):
        findings.append({"code": "output_overlong"})
    members = {m["message_id"]: m for m in bundle["members"]}
    for f in facts:
        ev = f.get("_evidence")
        if f["evidence_refs"] and not ev:
            findings.append({"code": "evidence_missing",
                             "fact": f["fact_id"]})
            continue
        if not ev:
            continue
        src = members.get(ev["message_id"])
        if src is None or ev["revision_id"] != src["revision"]:
            findings.append({"code": "evidence_revision_mismatch",
                             "fact": f["fact_id"]})
            continue
        s, e = ev["start_codepoint"], ev["end_codepoint"]
        if type(s) is not int or type(e) is not int or s < 0 or s >= e \
                or e > len(src["body_original"]) \
                or src["body_original"][s:e] != ev["quote"]:
            findings.append({"code": "evidence_span_mismatch",
                             "fact": f["fact_id"]})
        # numbers/units in a fact must trace to ITS quote — appearing
        # somewhere else in the post is not tracing (AT-025/026)
        if f.get("quantity") and not _quantity_traced(f["quantity"], ev["quote"]):
            findings.append({"code": "quantity_untraced",
                             "fact": f["fact_id"]})
    covered = set()
    for c in summary["claims"]:
        findings.extend(claim_quantity_findings(c, facts))
        for r in c["fact_refs"]:
            covered.add(r)
        if c["claim_kind"] in ("reported_fact", "limitation") and not c["evidence_refs"]:
            findings.append({"code": "claim_without_evidence",
                             "claim": c["claim_id"]})
    for i, f in enumerate(facts):
        if f["validation_status"] == "candidate" and i not in covered:
            findings.append({"code": "fact_dropped",
                             "fact": f["fact_id"],
                             "statement": f["statement"]})
    return findings


_range_mark_re = re.compile(r"[〜～∼˜~−‐‑‒–—―]")


def _preserve_scripts(text: str) -> str:
    """Keep superscript/subscript/fraction semantics distinct from adjacent digits across NFKC."""
    out = []
    for ch in text:
        decomp = unicodedata.decomposition(ch)
        if decomp.startswith("<super> "):
            out.append("^" + unicodedata.normalize("NFKC", ch))
        elif decomp.startswith("<sub> "):
            out.append("_" + unicodedata.normalize("NFKC", ch))
        elif decomp.startswith("<fraction> "):
            if out and unicodedata.normalize("NFKC", out[-1])[-1:].isdigit():
                out.append("_")
            out.append(unicodedata.normalize("NFKC", ch))
        else:
            out.append(ch)
    return "".join(out)


def _mask_scripts(text: str) -> str:
    """Blank out superscript/subscript/Unicode-fraction runs before NFKC numeric extraction."""
    out = _preserve_scripts(text)
    out = re.sub(r"[0-9０-９]*[\^_][0-9+\-]+(?:\u2044[0-9]+)?", " ", out)
    return re.sub(r"[0-9０-９]+\u2044[0-9]+", " ", out)


def _compact(text: str) -> str:
    """NFKC, case-folded spelling for a literal trace, keeping digit- and Latin-word-separating spaces."""
    folded = unicodedata.normalize("NFKC", _preserve_scripts(text)).casefold()
    folded = folded.replace("\u00b5", "\u03bc")
    folded = _range_mark_re.sub("-", folded)
    parts = []
    in_space = False
    for ch in folded:
        if ch.isspace():
            in_space = True
            continue
        if in_space and parts:
            prev = parts[-1]
            same_digits = prev.isascii() and prev.isdigit() and ch.isascii() and ch.isdigit()
            same_latin = ((prev.isascii() and prev.isalpha()) or prev == "\u03bc") \
                and ((ch.isascii() and ch.isalpha()) or ch == "\u03bc")
            if same_digits or same_latin:
                parts.append(" ")
        in_space = False
        parts.append(ch)
    return "".join(parts)


_denom_unit = (
    r"(?:[0-9]+(?:\.[0-9]+)?)?"
    r"(?:(?:[kmn\u03bcu]?g|[md\u03bcuf]?l|m\^?2|mm\^?3|cm\^?3|hr?|min|sec|s|day|d|wk|mo|yr|bw|hpf|lpf)(?![a-z0-9\u03bc])"
    r"|(?:秒|分|時間|時|日分|日(?!曜)|週間|週|か月|ヶ月|カ月|月(?!曜)|年|回分|回|錠|包|袋|本|枚|管|個|滴))"
)


def _bounded_literal_match(needle: str, haystack: str) -> bool:
    """Match *needle* in *haystack* at complete numeric and unit boundaries."""
    if not needle:
        return False
    first, last = needle[0], needle[-1]
    left = ""
    if "0" <= first <= "9" or first in "+-":
        left = r"(?<![0-9^_])(?<![0-9][.,\u2044])"
    elif "a" <= first <= "z":
        left = r"(?<![a-z])"
    right = ""
    if "0" <= last <= "9":
        right = r"(?![0-9]|[.,\u2044][0-9])"
    elif "a" <= last <= "z" or last == "\u03bc":
        right = rf"(?![a-z\u03bc])(?!/({_denom_unit}))"
    elif last == "%" or re.match(r"[一-龥々ヶ]", last):
        right = rf"(?!/({_denom_unit}))"
    return re.search(left + re.escape(needle) + right, haystack) is not None


def _quantity_traced(quantity, quote) -> bool:
    """Trace a fact's quantity to its own quote, ignoring only notation.

    A spelling difference (width, case, spaces) or the same number and unit
    written differently, as ``extract_quantities`` compares them, still
    traces. Several quantities joined by a list separator trace when each part
    does. A placeholder for an absent quantity is no quantity to trace.
    """
    if not isinstance(quantity, str):
        return False
    whole = _compact(quantity)
    # The extraction prompt asks for null when no quantity is written; these
    # are the words a model writes instead: semantic_facts.UNKNOWN and the
    # unrecorded-dose words of clinical_medication_text._DOSE_UNRECORDED.
    if whole in ("unknown", "null", "不明", "未記載", "未確認"):
        return True
    if not isinstance(quote, str):
        return False
    target = _compact(quote)
    sources = extract_quantities(_mask_scripts(quote))

    def traced(part: str) -> bool:
        compact = _compact(part)
        if not compact:
            return False
        if _bounded_literal_match(compact, target):
            return True
        wanted = extract_quantities(_mask_scripts(part))
        if not wanted or not all(any(_compatible(item, source) for source in sources)
                                 for item in wanted):
            return False
        # Words around the numbers (a drug name, a timing) must still be in the quote.
        rest = compact
        for item in wanted:
            rest = rest.replace(_compact(item.get("raw", "")), " ", 1)
        return all(_bounded_literal_match(word, target) for word in rest.split())

    if traced(quantity):
        return True
    # Keep a numeric denominator attached even across spaces (5mg / 2日).
    # A complete frequency such as 1日3回 is a separate list item, not a denominator.
    # A comma between digits is a thousands separator (1,500mL), not a list.
    normalized = unicodedata.normalize("NFKC", _preserve_scripts(quantity)).strip()
    normalized = "/".join(piece.strip() for piece in normalized.split("/"))
    parts = [part for part in re.split(
        r"(?<![0-9]),|,(?![0-9])|[、・;\s]+|/(?=[0-9]+日[0-9]+回)|/(?![0-9.])",
        normalized) if part]
    # Each part must be a quantity of its own: a bare number or a lone unit
    # (the 日 of 5mg/日, the mL of mg/mL) found anywhere in the quote proves nothing.
    return len(parts) > 1 and all(
        re.search(r"[0-9]", part) and not part.isdigit() and traced(part) for part in parts)


def _fact_audit_target(fact: dict) -> str:
    """Deterministic one-line rendering of a v2 fact for the audit
    target — the verifier judges the claim text exactly as stored."""
    fields = [f"kind:{fact.get('kind')}",
              f"polarity:{fact.get('polarity')}",
              f"epistemic:{fact.get('epistemic')}",
              f"workflow:{fact.get('workflow_status')}",
              f"event_time:{fact.get('event_time')}",
              f"valid_time:{fact.get('valid_time')}",
               f"subject:{fact.get('subject')}",
               f"quantity:{fact.get('quantity', 'unknown')}"]
    if fact.get("kind") == "medication_event":
        fields.append(f"action:{fact.get('action')}")
    if "patient_context" in fact:
        from semantic_facts import validate_patient_context
        fields.append("patient_context:" + json.dumps(
            validate_patient_context(fact), ensure_ascii=False, sort_keys=True))
    return f"{fact.get('statement')} [{' '.join(fields)}]"


def published_quantity_findings(doc: dict) -> list:
    """Check known medication quantities against only their own evidence quotes."""
    evidence = {item["evidence_id"]: item for item in doc.get("evidence", [])
                if isinstance(item, dict) and item.get("evidence_id")}
    findings = []
    for fact in doc.get("facts", []):
        if (not isinstance(fact, dict)
                or fact.get("validation_status") != "verified"
                or fact.get("kind") not in ("medication_event", "medication_exposure")
                or fact.get("quantity", "unknown") in (None, "unknown")):
            continue
        quantity = fact["quantity"]
        fid = fact.get("fact_id")
        if not extract_quantities(quantity):
            findings.append({"code": "fact_quantity_unverified", "fact": fid})
            continue
        quotes = [{"_evidence": {"quote": evidence[ref].get("quote")}}
                  for ref in fact.get("evidence_ids", []) if ref in evidence]
        checked = claim_quantity_findings(
            {"claim_id": fid, "text": f"{fact.get('statement', '')} [quantity:{quantity}]",
             "fact_refs": list(range(len(quotes)))}, quotes)
        findings.extend({"code": item["code"].replace("claim_", "fact_", 1), "fact": fid}
                        for item in checked)
    return findings


def audit_status_for(code_findings: list, jev_findings: list,
                     evaluated: bool, repaired: bool) -> str:
    if any(f["code"] in ("input_oversize", "output_overlong") for f in code_findings):
        return "NEEDS_REVIEW"
    if not evaluated or any(f["code"] == "input_incomplete"
                            for f in code_findings):
        return "PENDING"
    blocking = [f for f in code_findings
                if f["code"] in ("evidence_missing",
                                 "evidence_revision_mismatch",
                                 "evidence_span_mismatch",
                                 "source_fact_coverage_missing",
                                 "source_fact_coverage_ambiguous",
                                 "source_fact_coverage_low_confidence",
                                 # A repair rewrites only the summary, never the fact's quantity.
                                 "quantity_untraced")
                or f["code"].startswith("medication_detail_")]
    if blocking:
        return "NEEDS_REVIEW"
    repairable = [f for f in code_findings + jev_findings
                  if f["code"] in ("fact_dropped", "claim_not_supported",
                                   "claim_without_evidence")
                  or f["code"].startswith("claim_quantity_")]
    if repairable and not repaired:
        return "REPAIR_REQUIRED"
    if repairable or [f for f in jev_findings
                      if f["code"] in ("claim_contradicts",
                                       "claim_ambiguous",
                                       "claim_low_confidence")]:
        return "NEEDS_REVIEW"
    return "PASS"


def optional_audit_status(code_findings: list, jev_findings: list,
                          skip_reason: str | None, repaired: bool) -> str:
    """Keep concrete findings when Jev could not finish its evaluation."""
    if skip_reason not in jev.SKIP_REASONS:
        return audit_status_for(code_findings, jev_findings, False, repaired)
    permitted = {"support_unevaluated", "claim_not_supported", "claim_contradicts",
                 "claim_ambiguous", "claim_low_confidence"}
    if any(not isinstance(finding, dict) or finding.get("code") not in permitted
           for finding in jev_findings):
        return "NEEDS_REVIEW"
    known = [finding for finding in jev_findings
             if finding["code"] != "support_unevaluated"]
    result = audit_status_for(code_findings, known, True, repaired)
    if result == "PASS" and (code_findings or known):
        return "NEEDS_REVIEW"
    return "SKIPPED" if result == "PASS" else result
