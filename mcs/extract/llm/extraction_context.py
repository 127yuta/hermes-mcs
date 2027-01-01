"""Freeze bounded, source-grounded pharmacy references for one extraction attempt."""
from datetime import datetime
import hashlib
import itertools
import json
import re

import extract_quality
import inference_dependency_loss
from clinical_values import patient_item_scope
from llm_retry import CLOUD_MAX_RETRIES
from mcs_queries import (ELIGIBLE_MESSAGE, FACT_KINDS_SQL, JST, current_extract_pred, current_fact_pred, current_v4_id,
                         json_or_null)
from mcs_util import loads_dict
from mcs_util import payload_hash as _digest
from patient_context import reference_item
import patient_context
from stats_math import finite_number as _finite

KIND = "extract_llm_context_v1"
STATE_MAX = 600
TOTAL_MAX = 1200
_NONCURRENT = re.compile(
    r"未確認|未確定|不明|疑い|可能性|かもしれ|予定|計画|今後|以前|過去|前回|中止|否定|ありません|ではない|なし|なかった|していない|していません|しない|しません")


def _canonical_report(document, report):
    quality = document.get("canonical_quality")
    if (not isinstance(quality, dict) or quality.get("coverage_status") != "complete"
            or quality.get("open_obligation_ids") != [] or quality.get("limitations") != []):
        return False
    facts, relations = document.get("canonical_facts"), document.get("canonical_relations")
    if not isinstance(facts, list) or not isinstance(relations, list):
        return False
    disputed = set()
    for relation in relations:
        if not isinstance(relation, dict):
            return False
        if relation.get("type") in ("CONTRADICTION", "UNRESOLVED"):
            for key in ("left_fact_id", "right_fact_id"):
                value = relation.get(key)
                if isinstance(value, str):
                    disputed.add(value)
    for fact in facts:
        if not isinstance(fact, dict):
            continue
        quote = fact.get("evidence_quote")
        if (isinstance(fact.get("fact_id"), str) and fact["fact_id"] not in disputed
                and fact.get("validation_status") == "verified"
                and fact.get("subject") == f"patient:{report['project_id']}"
                and fact.get("polarity") == "affirmed"
                and fact.get("epistemic") in ("asserted", "reported")
                and fact.get("workflow_status") in ("performed", "reported", "done")
                and isinstance(quote, str) and report["evidence"] in quote):
            return True
    return False


def _clean_legacy(meta, version):
    integrity = meta.get("integrity")
    if meta.get("extract_version") != version or not isinstance(integrity, dict):
        return False
    validation = integrity.get("validation")
    if not isinstance(validation, dict) or any(
            type(validation.get(key)) is not int or validation[key] != 0
            for key in ("items_dropped", "evidence_dropped")):
        return False
    if not extract_quality.completeness_resolved(meta):
        return False
    return not any(key in meta and (not isinstance(meta[key], dict)
                   or meta[key].get("applied") is not True) for key in ("qc_fix", "human_fix"))


def _held_sql(version):
    return f"""EXISTS(SELECT 1 FROM artifacts h WHERE h.kind='extract_upgrade_v1'
        AND h.project_id=m.project_id AND h.message_id=m.message_id
        AND json_extract({json_or_null('h.content')},'$.state')='held_prior'
        AND json_extract({json_or_null('h.content')},'$.hash')=m.content_hash
        AND json_extract({json_or_null('h.content')},'$.prior_artifact_id')=a.artifact_id
        AND json_extract({json_or_null('h.content')},'$.target_version')={version})"""



def later_attempt_sql(artifact_id):
    """Reject a retained success superseded by another attempt on this source, including failures."""
    return ("EXISTS(SELECT 1 FROM artifacts later WHERE later.kind='extract_llm' "
            f"AND later.message_id=m.message_id AND later.artifact_id>{artifact_id} "
            + current_extract_pred("later", "m", content=False, error_check=False) + ")")


def _source_occurrence_sql(db):
    columns = {row[1] for row in db.execute('PRAGMA table_info(message_revisions)')}
    if not {'message_id', 'seq'}.issubset(columns):
        return 'NULL'
    return '(SELECT COALESCE(MAX(r.seq),1) FROM message_revisions r WHERE r.message_id=m.message_id)'

def history(db, target, *, version, patient_state_modules=None):
    """Read at most 200 earlier source messages, with current reader precedence."""
    target = dict(target)
    stamp = target.get("posted_at_ts")
    if (type(version) is not int or version < 1
            or not _finite(stamp) or type(target.get("project_id")) is not int
            or type(target.get("message_id")) is not int):
        return []
    occurrence = _source_occurrence_sql(db)
    rows = db.execute(f"""
        WITH earlier AS MATERIALIZED (
          SELECT * FROM messages m WHERE m.project_id=? AND m.message_id!=?
          AND {ELIGIBLE_MESSAGE} AND m.posted_at_ts < ?
          AND m.posted_at_ts > -1e308 AND m.posted_at_ts < 1e308
          ORDER BY m.posted_at_ts DESC,m.message_id DESC LIMIT 200)
        SELECT m.*,a.artifact_id,a.kind,a.content,a.meta,a.model,
          {_held_sql(version)} AS held,{occurrence} AS source_occurrence
        FROM earlier m
        LEFT JOIN artifacts a ON a.artifact_id=(
          SELECT candidate.artifact_id FROM artifacts candidate
          WHERE candidate.message_id=m.message_id
            AND candidate.kind IN ({FACT_KINDS_SQL})
            {current_fact_pred('candidate', 'm')}
          ORDER BY candidate.artifact_id DESC LIMIT 1)
        ORDER BY m.posted_at_ts DESC,m.message_id DESC
    """, (target["project_id"], target["message_id"], stamp))
    reports, seen = [], set()
    for raw in rows:
        row = dict(raw)
        if row["message_id"] in seen:
            continue
        seen.add(row["message_id"])
        reports.extend(_reports(row, version, patient_state_modules=patient_state_modules))
    return reports


def _source_json_value(value):
    if isinstance(value, (bytes, bytearray, memoryview)):
        raw = bytes(value)
        return {"binary_sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)}
    return value


def _finish_reports(row, version, reports, document, meta):
    occurrence = row.get('source_occurrence')
    source_known = type(occurrence) is int and 0 < occurrence < 2**63
    binding = _digest({'contract': 'pharmacy-reference-source/v1', 'occurrence': occurrence,
        'source': {key: _source_json_value(row.get(key)) for key in (
            'project_id', 'message_id', 'content_hash', 'body_text',
            'body_state', 'parent_id', 'sender_id', 'sender_name', 'sender_type', 'profession',
            'organization', 'posted_at', 'posted_at_ts')}})
    for report in reports:
        report['parent_fingerprint'] = _digest([report['parent_fingerprint'], binding])
        report['fingerprint'] = _digest([report['fingerprint'], binding])
        report["reference_eligible"] = (source_known and not row.get("held") and not document.get("_error")
            and ((_clean_legacy(meta, version) and isinstance(meta.get("actual_model"), str)
                  and bool(meta["actual_model"]) and meta["actual_model"] == row["model"])
                 if row["kind"] == "extract_llm" else _canonical_report(document, report)))
    return reports


def _reports(row, version, *, patient_state_modules=None):
    document, meta = loads_dict(row["content"]) or {}, loads_dict(row["meta"]) or {}
    if row["kind"] not in ("extract_llm", "canonical_projection", "semantic_facts_v4"):
        return []
    reports = patient_context.patient_state_items(document, row, modules=patient_state_modules)
    return _finish_reports(row, version, reports, document, meta)


def _reference_reports(row, version, owner, key):
    """Reproduce one frozen antecedent without letting today's enabled modules widen or narrow it."""
    document, meta = loads_dict(row["content"]) or {}, loads_dict(row["meta"]) or {}
    if row["kind"] not in ("extract_llm", "canonical_projection", "semantic_facts_v4"):
        return []
    reports = patient_context.state_items_for_reference(document, row, owner, key)
    return _finish_reports(row, version, reports, document, meta)


def reference_current(db, target, reference, *, version, published_v12=False):
    """Check the frozen antecedent itself, without replacing it or walking reference chains."""
    reference = reference_item(reference)
    target = dict(target)
    if (type(version) is not int or version < 1
            or reference is None or not _finite(target.get("posted_at_ts"))
            or reference["project_id"] != target.get("project_id")
            or reference["message_id"] == target.get("message_id")
            or reference["posted_at_ts"] >= target["posted_at_ts"]):
        return False
    occurrence = _source_occurrence_sql(db)
    if occurrence == 'NULL':
        return False
    held = _held_sql(version)
    if published_v12:
        # The fact selector excludes error rows. Do not let a new failed
        # extraction revive an older one when checking a published reference.
        held = (f"({held} OR {_held_sql(12)} OR "
                f"(a.kind='extract_llm' AND {later_attempt_sql('a.artifact_id')}))")
    row = db.execute(f"""SELECT m.*,a.artifact_id,a.kind,a.content,a.meta,a.model,
        {held} AS held,{occurrence} AS source_occurrence
        FROM messages m JOIN artifacts a ON a.message_id=m.message_id
          AND a.kind IN ({FACT_KINDS_SQL})
          {current_fact_pred()}
        WHERE m.project_id=? AND m.message_id=? AND {ELIGIBLE_MESSAGE}
        ORDER BY a.artifact_id DESC LIMIT 1""", (reference["project_id"], reference["message_id"])).fetchone()
    if row is None:
        return False
    row = dict(row)
    if row["content_hash"] != reference["content_hash"] or row["posted_at_ts"] != reference["posted_at_ts"]:
        return False
    # The identity was frozen at inference; changes to other posts or the 200-row
    # window do not invalidate this exact, still-current source.
    # Never search older rows for a match. The newest row must itself reproduce
    # the reference, whether it was already re-extracted or is still generation 12.
    if published_v12 and row["kind"] == "extract_llm" and (loads_dict(row["meta"]) or {}).get("extract_version") == 12:
        version = 12
    owner = reference.get("owner", patient_context.legacy_state_owner)
    group = [report for report in _reference_reports(row, version, owner, reference["key"])
             if report.get("owner", patient_context.legacy_state_owner) == owner
             and report["key"] == reference["key"] and report["drug_names"] == reference["drug_names"]]
    _, candidates = format_state(group)
    expected = {key: value for key, value in reference.items() if key != "token"}
    return any(candidate == expected for candidate in candidates.values())


def format_state(reports, *, budget=STATE_MAX):
    """Offer unambiguous patient reports as bounded dated references, never current facts."""
    text = "【以前の投稿の参考情報・対象本文の事実へ転記しない】\n"
    refs, blocked = {}, set()
    groups = {}
    for report in reports:
        # Other people's reports must not hide this patient's earlier report.
        if report["subject"] != "patient":
            continue
        owner = report.get("owner", patient_context.legacy_state_owner)
        key = (report["message_id"], tuple(report["drug_names"]), report["key"], owner)
        groups.setdefault(key, []).append(report)
    for (_, names, key, owner), group in groups.items():
        identity = (names, key, owner)
        if identity in blocked:
            continue
        blocked.add(identity)  # A newer ambiguous/negative report forbids older fallback.
        report = group[0]
        parent = report["parent"]
        if (len(group) != 1 or len(names) > 1 or not report.get("reference_eligible")
                or not _finite(report.get("posted_at_ts"))
                or _NONCURRENT.search(parent["text"])
                or patient_item_scope(report, parent["evidence"], default="patient",
                                      surface=names[0] if names else None) != "patient"):
            continue
        token = f"S{len(refs) + 1}"
        try:
            date = datetime.fromtimestamp(report["posted_at_ts"], JST).strftime("%Y-%m-%d")
        except (ValueError, OverflowError, OSError):
            continue
        occupation = "" if owner == patient_context.legacy_state_owner else " 職種=" + json.dumps(owner, ensure_ascii=False)
        line = (f"[{token}] {date} {key}{occupation} 薬剤=" + json.dumps(list(names), ensure_ascii=False)
                + " 値=" + json.dumps(report["value"], ensure_ascii=False) + "\n")
        if len(text) + len(line) > min(budget, STATE_MAX):
            continue
        refs[token] = {field: report[field] for field in (
            "key", "value", "drug_names", "project_id", "message_id", "content_hash",
            "fingerprint", "parent_fingerprint", "posted_at_ts")}
        if owner != patient_context.legacy_state_owner:
            refs[token]["owner"] = owner
        text += line
    return (text if refs else ""), refs


def _binding(target, model, contract, attempt, enabled, medication_hints=None, example_ids=None,
             patient_state_signature=None):
    payload = {"target": _source(target),
        "source_binding": target.get("_source_binding"),
        "model": model, "contract": contract, "attempt": attempt, "enabled": enabled}
    if medication_hints is not None:
        payload["medication_hints"] = medication_hints
    if example_ids is not None:
        payload["example_ids"] = example_ids
    if patient_state_signature is not None:
        payload["patient_state_modules"] = patient_state_signature
    return _digest(payload)


def _example_ids_valid(value):
    """A frozen few-shot selection: the exact example ids the prompt head was built from."""
    if type(value) is not list:
        return False
    try:
        import extract_llm_prompts
        extract_llm_prompts._prompt_head(value)
    except (ImportError, AttributeError, TypeError, ValueError):
        return False
    return True


def _medication_hints_valid(snapshot, body):
    if snapshot is None:
        return False
    try:
        import extraction_medications
        return extraction_medications.valid(snapshot, body) is True
    except (ImportError, AttributeError, TypeError, ValueError, KeyError, RecursionError):
        return False


def _frame_payload(frame):
    payload = {key: frame.get(key) for key in ("binding", "source", "text", "refs", "enabled")}
    if "medication_hints" in frame:
        payload["medication_hints"] = frame["medication_hints"]
    if "example_ids" in frame:
        payload["example_ids"] = frame["example_ids"]
    if "patient_state_modules" in frame:
        payload["patient_state_modules"] = frame["patient_state_modules"]
    return payload


def matches_attempt(frame, target, *, model, contract, attempt, enabled):
    """Match a frozen frame to its attempt without consulting the active dictionary."""
    return _matches_any_attempt(frame, target, model=model, contracts=(contract,),
                                attempts=(attempt,), enabled=enabled)


def _matches_any_attempt(frame, target, *, model, contracts, attempts, enabled):
    # The frame itself is checked once; only its binding varies per candidate.
    if not isinstance(frame, dict) or not isinstance(target, dict) or type(enabled) is not bool:
        return False
    snapshot = frame.get("medication_hints")
    if "medication_hints" in frame and not _medication_hints_valid(snapshot, target.get("body_text")):
        return False
    if "example_ids" in frame and not _example_ids_valid(frame["example_ids"]):
        return False
    try:
        return (frame.get("source") == _source(target) and frame.get("enabled") is enabled
                and frame.get("digest") == _digest(_frame_payload(frame))
                and any(frame.get("binding") == _binding(target, model, contract, attempt, enabled, snapshot,
                                                         frame.get("example_ids"),
                                                         patient_state_signature=frame.get("patient_state_modules"))
                        for attempt in attempts for contract in contracts))
    except (TypeError, ValueError, RecursionError):
        return False


def load(db, artifact_id, target):
    """Read an intact frozen frame without consulting today's flag or background."""
    if type(artifact_id) is not int:
        return None
    row = db.execute("SELECT a.*, " + inference_dependency_loss.SOURCE_BINDING_COLUMNS
                     + " FROM artifacts a JOIN messages m ON m.message_id=a.message_id "
                     "AND m.project_id=a.project_id WHERE a.artifact_id=? AND a.kind=? "
                     "AND a.project_id=? AND a.message_id=?",
                     (artifact_id, KIND, target["project_id"], target["message_id"])).fetchone()
    if row is None:
        return None
    doc, meta = loads_dict(row["content"]), loads_dict(row["meta"])
    if not isinstance(doc, dict) or not isinstance(meta, dict):
        return None
    current_binding = inference_dependency_loss.source_binding_from_row(row)
    if (not isinstance(current_binding, str) or meta.get("source_binding") != current_binding
            or target.get("_source_binding", current_binding) != current_binding):
        return None
    if "medication_hints" in doc and not _medication_hints_valid(doc["medication_hints"], target.get("body_text")):
        return None
    if "example_ids" in doc and not _example_ids_valid(doc["example_ids"]):
        return None
    payload = _frame_payload(doc)
    if (meta.get("hash") != target["content_hash"] or not patient_context.valid_reference_hash(doc.get("binding"))
            or not isinstance(doc.get("text"), (str, type(None))) or type(doc.get("enabled")) is not bool
            or not isinstance(doc.get("refs"), dict) or doc.get("source") != _source(target)
            or (doc["text"] is not None and len(doc["text"]) > TOTAL_MAX)):
        return None
    try:
        if _digest(payload) != doc.get("digest"):
            return None
    except (TypeError, ValueError, RecursionError):
        return None
    return {**doc, "artifact_id": artifact_id}


def _source(target):
    return {key: target.get(key) for key in (
        "project_id", "message_id", "content_hash", "posted_at", "posted_at_ts", "parent_id")}


# Values of _context_contract() in the shipped writers. They certify only
# an older source occurrence; these frames cannot resume a current request.
_RETIRED_FRAME_CONTRACTS = (
    "c1cd5098eca786d07480f74f4404004003f2926dd95f0a793aec04fdf37cbb65",  # 48b438a5^
    "2f3277d2e2c7e81393ea9de2001809b73de6f4787cd8ce17355a7f4386d3c040",  # 20ee72bc
    "5659ec26c1dbf34d07cbd876c04ae77ea67826aa9b38e862b9a1184ef38c6e46",  # d847fdd3
    "26ea6f15e4dbeb764ecab49679f5eb64d7aafd8f84cdeca1d83edcff057118fd",  # v1.1.0
    "7744b4344f53415cd51461db79f57a9c44284ac565b6a20898bf842a647043f5",  # v1.1.1
    "6afdee22b5b80a2aa7ef3a3ba5b510614db663d828743e5106bf29fe3878cd55",  # 710b1356 (v1.1.1 compatible)
    "5e0fbf99023ecc18e1d005c0d591ab1e6435aa82907da1885c011d263ee862c2",  # v1.3.0 (gen 11)
    "88b7f0dd6ac7a73e1f8185ec19108889592e60f805d41758be3ccb3476653f92",  # v1.3.1 (gen 11)
    "1319c85df396a347e8ce623129212b53cfbf71ed91095905a424a8c07c21740b",  # v1.3.2 (gen 11)
    "1319bc783559cfddf3d5d51e633ba8d00beef97cba7a02fcd9186a71793b530c",  # v1.3.3 (gen 11)
    "272d85b9a3fdc06ce05e1466526051a1000e1e59e2ba9b51821341562e1fc94b",  # v1.5.0 (gen 12)
    "1d62913a45b7b5e37dbd299d8e9bfe751a456646935015275a10f9303a14225b",  # earlier gen 13 prompt
    "b7016e4bec836bbbf97e4fdbc4d11d0b681213eca229d1262da796111f992a34",  # gen 13 before the correction and deadline prompt
)


def _prior_source_attempt(doc, meta, target, *, model, contract, attempt, compatible_contracts=()):
    # A different metadata hash alone is not proof of history. Link the stored
    # source fence back to the immutable attempt binding before ignoring it.
    if (not isinstance(doc, dict) or not isinstance(meta, dict)
            or not isinstance(model, str) or not model
            or not patient_context.valid_reference_hash(meta.get("source_binding"))
            or meta["source_binding"] == target.get("_source_binding")
            or meta.get("hash") != target.get("content_hash")
            or not isinstance(doc.get("source"), dict)
            or set(doc["source"]) != set(_source(target))
            or any(type(doc["source"].get(key)) is not int for key in ("project_id", "message_id"))
            or not isinstance(doc["source"].get("posted_at"), (str, type(None)))
            or doc["source"].get("posted_at_ts") is not None and _finite(doc["source"]["posted_at_ts"]) is None
            or any(doc["source"].get(key) != target.get(key)
                   for key in ("project_id", "message_id", "content_hash"))
            or not isinstance(doc.get("text"), (str, type(None)))
            or isinstance(doc.get("text"), str) and len(doc["text"]) > TOTAL_MAX
            or not isinstance(doc.get("refs"), dict) or type(doc.get("enabled")) is not bool):
        return False
    for token, value in doc["refs"].items():
        if not isinstance(value, dict) or reference_item({**value, "token": token}) is None:
            return False
    old_target = {**target, **doc["source"], "_source_binding": meta["source_binding"]}
    return _matches_any_attempt(doc, old_target, model=model,
                                contracts=(contract, *compatible_contracts, *_RETIRED_FRAME_CONTRACTS),
                                attempts=_earlier_attempts(attempt), enabled=doc["enabled"])


def _earlier_attempts(attempt):
    """Every attempt shape a frame of an earlier occurrence of this post can carry.

    The current attempt is no witness of the earlier one. A re-extract pin (any
    non-null value: the QC, thin or completeness source, or a human report) names
    a result made after the plain attempt, and the retry count is read from the
    body's newest error row, not from the attempt that wrote the frame.
    Recognizing only this attempt's pins and lower retry counts turned an edited
    post that later became a re-extract into a permanent context_snapshot_invalid.
    Each candidate still has to reproduce the stored binding from the stored
    source fence: a frame whose binding does not follow from it still raises."""
    if not isinstance(attempt, dict):
        return (attempt,)
    choices = []
    for key, value in attempt.items():
        if key == "auto_retry" and type(value) is int and value >= 0:
            # The revive ceiling (REVIVE_PER_INPUT) bounds every occurrence's count.
            choices.append(tuple((key, count) for count in range(max(value, CLOUD_MAX_RETRIES), -1, -1)))
        elif key != "auto_retry" and value is not None:
            choices.append(((key, value), (key, None)))
        else:
            choices.append(((key, value),))
    return tuple(dict(shape) for shape in itertools.product(*choices))


def prepare(ledger, target, *, model, contract, attempt, enabled, base_context, version, medication_hints=None,
            compatible_contracts=(), guard=None, example_ids=None, patient_state_modules=None):
    """Persist the full attempt frame before inference; retries reuse it byte for byte.

    ``guard`` optionally receives the built (or reused) frame document after
    candidate construction and before it is persisted or returned — the
    superseded migration uses it to clear the financial guard on the exact
    request this frame will serve, so a held candidate never becomes durable.
    ``example_ids`` (optional few-shot selection) is written and bound only when given."""
    if ledger.db.in_transaction:
        raise ValueError("context_transaction_owned")
    target = dict(target)
    if (type(enabled) is not bool or not isinstance(base_context, (str, type(None)))
            or not isinstance(model, str) or not model or not isinstance(contract, str) or not contract
            or not isinstance(attempt, dict) or not patient_context.valid_reference_hash(target.get("content_hash"))
            or not patient_context.valid_reference_hash(target.get("_source_binding"))
            or any(type(target.get(key)) is not int or target[key] <= 0
                   for key in ("project_id", "message_id"))):
        raise ValueError("invalid_context_options")
    if base_context is not None and len(base_context) > TOTAL_MAX:
        raise ValueError("context_budget_exceeded")
    if medication_hints is not None:
        if not _medication_hints_valid(medication_hints, target.get("body_text")):
            raise ValueError("context_medication_hints_invalid")
        medication_hints = json.loads(json.dumps(medication_hints, allow_nan=False))
    if example_ids is not None:
        example_ids = list(example_ids) if isinstance(example_ids, (list, tuple)) else example_ids
        if not _example_ids_valid(example_ids):
            raise ValueError("invalid_context_options")
    if (not isinstance(compatible_contracts, tuple)
            or any(not isinstance(known, str) or not known for known in compatible_contracts)):
        raise ValueError("invalid_context_options")
    from patient_state_configuration import extraction_signature, modules_from_config
    state_modules = modules_from_config(None, modules=patient_state_modules)
    state_signature = extraction_signature(state_modules)
    # Disabled reference input is empty under every occupation composition, so its frame is shared.
    bound_state_signature = state_signature if enabled else None
    binding = _binding(target, model, contract, attempt, enabled, medication_hints, example_ids,
                       patient_state_signature=bound_state_signature)
    bindings = {binding, *(_binding(target, model, known, attempt, enabled, medication_hints, example_ids,
                                    patient_state_signature=bound_state_signature)
                          for known in compatible_contracts)}
    # Do not include mutable history or summary text in the lookup binding.
    with ledger.db:
        if not ledger.db.in_transaction:
            ledger.db.execute("BEGIN IMMEDIATE")
        if inference_dependency_loss.source_binding(ledger.db, target["project_id"], target["message_id"]) != target["_source_binding"]:
            raise ValueError("context_source_changed")
        # A required contract-bound cloud pass or approved local rebuild still
        # needs context on a v4-sealed source; every other caller keeps the fence.
        unsealed = ("1=1" if isinstance(target, dict) and (target.get("_required_cloud_contract")
                    or target.get("_local_rebuild") is not None)
                    else f"{current_v4_id()} IS NULL")
        source = ledger.db.execute("SELECT * FROM messages m WHERE project_id=? AND message_id=? "
                                   f"AND {unsealed}",
                                   (target["project_id"], target["message_id"])).fetchone()
        if (source is None or any(source[key] != target.get(key) for key in (
                "content_hash", "posted_at", "posted_at_ts", "parent_id")) or source["body_state"] not in (None, "full")
                or not source["body_text"]):
            raise ValueError("context_source_changed")
        for row in ledger.db.execute("SELECT artifact_id,content,meta,model FROM artifacts WHERE kind=? AND project_id=? "
                                     "AND message_id=? ORDER BY artifact_id DESC",
                                     (KIND, target["project_id"], target["message_id"])):
            old = load(ledger.db, row[0], target)
            if old is not None and old["binding"] in bindings:
                references = []
                for token, value in old['refs'].items():
                    reference = reference_item({**value, 'token': token}) if isinstance(value, dict) else None
                    if reference is None:
                        raise ValueError('context_snapshot_invalid')
                    references.append(reference)
                if all(reference_current(ledger.db, target, reference, version=version) for reference in references):
                    if guard is not None:
                        guard(old)
                    return old
                # The old attempt frame remains immutable history. Only its
                # now-invalid antecedents justify reading a fresh bounded set.
                continue
            doc, meta = loads_dict(row["content"]), loads_dict(row["meta"])
            if isinstance(meta, dict) and patient_context.valid_reference_hash(meta.get("hash")) and meta["hash"] != target["content_hash"]:
                continue
            if (old is None and isinstance(doc, dict) and "medication_hints" in doc
                    and _prior_source_attempt(doc, meta, target, model=row[3], contract=contract,
                        attempt=attempt, compatible_contracts=compatible_contracts)):
                continue
            if not isinstance(doc, dict) or not isinstance(meta, dict):
                # An unreadable record is no attempt's frame: unlike the
                # refusals below, which compare this attempt's model, contract
                # and settings, no change of them can make it readable.
                raise ValueError("context_snapshot_unreadable")
            try:
                intact = doc.get("digest") == _digest(_frame_payload(doc))
            except (TypeError, ValueError, RecursionError):
                intact = False
            if intact and doc.get("patient_state_modules") != bound_state_signature:
                # A declared change of the adopted occupations supersedes the immutable frame.
                # Without that declaration mismatch, a binding mismatch stays an integrity failure.
                continue
            if doc.get("binding") in bindings or "medication_hints" in doc and old is None:
                raise ValueError("context_snapshot_invalid")
        prefix = (base_context or "") + ("\n" if base_context and not base_context.endswith("\n") else "")
        state, refs = (format_state(history(ledger.db, target, version=version,
                                            patient_state_modules=state_modules),
                                   budget=TOTAL_MAX - len(prefix)) if enabled else ("", {}))
        if state:
            text = prefix + state
        else:
            text = base_context
        payload = {"binding": binding, "source": _source(target), "text": text, "refs": refs, "enabled": enabled}
        if medication_hints is not None:
            payload["medication_hints"] = medication_hints
        if example_ids is not None:
            payload["example_ids"] = example_ids
        if bound_state_signature is not None:
            payload["patient_state_modules"] = bound_state_signature
        doc = {**payload, "digest": _digest(payload)}
        if guard is not None:
            guard(doc)
        aid = ledger.artifact_add_tx(KIND, json.dumps(doc, ensure_ascii=False),
                                    project_id=target["project_id"], message_id=target["message_id"],
                                    model=model, meta={"hash": target["content_hash"],
                                                       "source_binding": target["_source_binding"]})
    return {**doc, "artifact_id": aid}
