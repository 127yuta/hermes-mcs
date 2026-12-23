"""Fail when a change makes stored inference results stop being current without saying so.

``meaning_contract_gate`` watches the candidate fingerprint, which an installation on
``fact_source=legacy`` never reads. What keeps its stored extractions, summaries, audits
and patient contexts in use is a set of other identities: the input and policy fingerprints
of the semantic analysis, the hand-raised generations, the scan and summary contracts, the
cloud provider contract and the code of the quality checks. This gate computes them from
synthetic input for the merge base and for ``HEAD`` and compares them name by name.

A change that moves one needs ``"stored_results": "invalidated"``, newly written in a
``changes/*.json`` fragment. A value ``HEAD`` cannot compute always fails: a comparison of
nothing would pass for ever. The probe below then has to follow the renamed code.
"""
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

import meaning_contract_gate as meaning

DECLARATION_KEY, DECLARATION = "stored_results", "invalidated"
_CLOUD = {"mode": "on", "provider": "auto", "provider_order": ["anthropic", "openai"], "project_ids": None,
          "routes": ["patient_context", "reextract", "semantic_backlog"]}
_SEMANTIC = {"mode": "assist", "fact_source": "legacy", "summary_mode": "assist", "loop_mode": "assist",
             "extract_qc": "annotate", "project_ids": None}
_LOCAL = {"model": "synthetic-local"}
# The defaults, and the shape of an installation in use: values here are synthetic.
_CONFIGS = {
    "default": {},
    "production": {"semantic": _SEMANTIC, "cloud_llm": _CLOUD, "local_llm": _LOCAL},
    "local_judge": {"semantic": {**_SEMANTIC, "judge": "local"}, "cloud_llm": _CLOUD, "local_llm": _LOCAL},
    "cloud_off": {"semantic": _SEMANTIC, "cloud_llm": {**_CLOUD, "mode": "off"}, "local_llm": _LOCAL},
    "openai": {"semantic": _SEMANTIC, "cloud_llm": {**_CLOUD, "provider": "openai"}, "local_llm": _LOCAL},
}
# Runs in its own process per tree: the flat import path can hold only one copy. Every value is
# computed on its own, so one that cannot be computed is named instead of hiding the others.
_PROBE = """
import hashlib, importlib, json, os, sys
sys.path[:0] = [sys.argv[1], sys.argv[1] + "/mcs"]
import _mcs_path
configs = json.loads(sys.argv[2])
values, errors = {}, {}


def record(name, compute):
    try:
        value = json.loads(json.dumps(compute()))
        if value is None or value == "" or value == [] or value == {}:
            raise ValueError("empty value")
        values[name] = value
    except Exception as error:
        errors[name] = f"{type(error).__name__}: {error}"


def module(name):
    return importlib.import_module(name)


def constant(owner, name):
    return lambda: getattr(module(owner), name)


def digest(owner, name):
    return lambda: hashlib.sha256(json.dumps(getattr(module(owner), name), ensure_ascii=False,
                                             sort_keys=True).encode()).hexdigest()


def semantic_settings(name):
    settings, problems = module("semantic_policy").semantic_config(configs[name], key_present=True)
    if problems or settings["mode"] != "assist" or settings["fact_source"] != "legacy":
        raise ValueError(f"synthetic semantic settings refused: {problems}")
    return settings


ROW = {"project_id": 1, "message_id": 11, "parent_id": None, "sender_id": 5, "sender_name": "synthetic sender",
       "organization": "synthetic organization", "sender_type": "user", "profession": "synthetic profession",
       "posted_at": "2026-01-01T09:00:00+09:00", "body_text": "synthetic body", "body_state": "full",
       "content_hash": "a" * 64, "reply_count": 1}
REPLY = {**ROW, "message_id": 12, "parent_id": 11, "body_text": "synthetic reply", "content_hash": "b" * 64,
         "reply_count": 0}
ATTACHMENT = {"attachment_id": 3, "message_id": 11, "file_id": "synthetic-file", "name": "synthetic.pdf",
              "bytes": 10, "sha256": "c" * 64, "state": "done"}


def stored_bundle():
    # The rows go through the ledger of this tree, so a field added while reading them is seen too.
    ledger = module("ledger").Ledger(os.path.join(os.environ["MCS_ROOT"], "synthetic.db"))
    try:
        with ledger.db:
            for table, row in (("messages", ROW), ("messages", REPLY), ("attachments", ATTACHMENT)):
                ledger.db.execute(f"INSERT INTO {table}({','.join(row)}) VALUES({','.join('?' * len(row))})",
                                  tuple(row.values()))
        return module("semantic_store").thread_bundle(ledger.db, 1, 11, [11])
    finally:
        ledger.close()


bundle = {}
record("semantic.bundle.source_fingerprint", lambda: bundle.update(stored_bundle()) or bundle["source_fingerprint"])
record("semantic.bundle.member_keys", lambda: sorted({key for item in bundle["members"] for key in item}))
record("semantic.bundle.attachment_keys", lambda: sorted(bundle["members"][0]["attachments"][0]))
record("semantic.member_keys", lambda: sorted(module("semantic_store")._member(ROW)))
record("semantic.bundle_fingerprint", lambda: module("semantic_store").bundle_fingerprint(
    [{**module("semantic_store")._member(ROW), "attachments": [], "role": "target"}]))
record("semantic.input_generation", lambda: module("semantic_store").semantic_input_generation_from_members(
    bundle["members"]))
for name in ("default", "production", "local_judge"):
    record(f"semantic.policy_fingerprint.{name}",
           lambda name=name: module("semantic_policy").policy_fingerprint(semantic_settings(name)))
    record(f"semantic.execution_generation.{name}",
           lambda name=name: module("semantic_runtime").execution_generation(
               semantic_settings(name), local_model="synthetic-local"))
# What a stored judgment of the local judge is matched by, besides the policy above.
record("semantic.local_judge.model", lambda: module("semantic_jev").model_in_use(semantic_settings("local_judge")))
record("semantic.local_judge.meta", lambda: module("semantic_policy").judge_meta(semantic_settings("local_judge")))
record("semantic.local_judge.assessment_input", lambda: module("semantic_store").assessment_input(
    bundle, 11, semantic_settings("local_judge")))
record("semantic.v1_chunk_generation", lambda: module("semantic_extraction")._chunk_generation(
    "synthetic-local", module("semantic_llm")._FACT_PROMPT))
record("semantic.v2_generation", lambda: module("semantic_extraction").v2_generation("synthetic-local"))
record("semantic.local_model_gated_kinds", lambda: sorted(module("semantic_policy").LOCAL_MODEL_GATED_KINDS))
for name in ("_FACT_PROMPT", "_SUMMARY_PROMPT", "_REPAIR_SUFFIX", "_FACT_V2_PROMPT_GENERATION1",
             "_FACT_V2_REPAIR_SUFFIX_GENERATION1"):
    record(f"semantic_llm.{name}", digest("semantic_llm", name))
for owner, name in (
        ("semantic_policy", "SCHEMA_VERSION"), ("semantic_policy", "POLICY_VERSION"),
        ("semantic_jev", "JEV_MODEL"), ("semantic_jev", "REGISTRY_VERSION"),
        ("semantic_local_jev", "PROMPT_VERSION"),
        ("semantic_jev", "MATCH_THRESHOLD"), ("semantic_jev", "NOMATCH_THRESHOLD"),
        ("semantic_store", "_LEGACY_FINGERPRINT_LOCAL_MODEL"),
        ("semantic_summary_chunks", "SUMMARY_MEANING_GENERATION"),
        ("semantic_projection", "PROJECTION_VERSION"), ("clinical_chunking", "PLAN_VERSION"),
        ("inference_version", "CURRENT_VERSION"), ("inference_version", "LEGACY_VERSION"),
        ("extract_llm_source_contract", "EXTRACT_VERSION"),
        ("extract_llm_source_contract", "PATIENT_CONTEXT_VERSION"),
        ("extract_llm_source_contract", "HOLD_EPOCH"),
        ("attachment_extraction", "SCHEMA"), ("attachment_extraction", "GENERATION"),
        ("ocr_model_contract", "RUNTIME_CONTRACT"),
        ("patient_context_refresh_state", "SCAN_GENERATION"),
        ("patient_context_refresh_state", "SUMMARY_GENERATION"),
        ("patient_context_quality_identity", "QA_VERSION")):
    record(f"{owner}.{name}", constant(owner, name))
record("local_llm.default_model", lambda: module("local_llm").resolve({})[1])

record("extraction.upgrade_contract", lambda: module("extract_llm_qc")._upgrade_contract())
record("extraction.context_contract", lambda: module("extract_llm_context")._context_contract())
record("extraction.attachment_contract", lambda: module("attachment_extraction").contract())


def route(name, backend):
    # A synthetic key: the choice of the provider is compared, and no key store is ever read.
    module("cloud_policy").provider_key = lambda provider, root=None: "synthetic-key"
    settings, problems = module("cloud_policy").resolve_settings(configs[name], os.environ["MCS_ROOT"])
    found = module("patient_context_refresh_state")._route(configs[name], 1)
    if problems or (found["provider"] or {}).get("backend") != backend:
        raise ValueError(f"synthetic cloud settings refused: {problems} {found['provider']}")
    return found


record("patient_context.contract", lambda: module("patient_context_refresh_state")._contract())
record("patient_context.summary_contract", lambda: module("patient_context_refresh_state")._summary_contract())
record("patient_context.route.cloud_off", lambda: route("cloud_off", None))
record("patient_context.route.anthropic", lambda: route("production", "anthropic"))
record("patient_context.route.openai", lambda: route("openai", "openai"))
record("patient_context.source_signature", lambda: module("patient_context_plan").source_signature({
    **ROW, "source": "chat", "body_length": 14, "posted_at_ts": 1767225600, "source_key": 11, "empty": False,
    "extraction_sig": "d" * 64, "canonical_context": None, "derived_summary_sig": "e" * 64,
    "extraction_ready": True}))
record("patient_context.quality.code", lambda: module("patient_context_quality_identity").patient_quality_code())
record("patient_context.quality.assessment_code",
       lambda: module("patient_context_quality_identity").patient_quality_assessment_code(
           semantic_settings("production")))
record("patient_context.quality.local_judge_code",
       lambda: module("patient_context_quality_identity").local_judge_quality_code())
record("patient_context.quality.assessment_code.local_judge",
       lambda: module("patient_context_quality_identity").patient_quality_assessment_code(
           semantic_settings("local_judge")))
functions = []
record("patient_context.quality.functions", lambda: functions.extend(sorted(
    ".".join(pair) for pair in module("patient_context_quality_identity").QUALITY_FUNCTIONS)) or functions)
for name in functions:
    record(f"patient_context.quality.function.{name}", lambda name=name: module(
        "semantic_candidate").code_identity(getattr(module(name.split(".")[0]), name.split(".")[1])))
print(json.dumps({"values": values, "errors": errors}))
"""


def _identities(tree, home):
    """Compute the values and errors of the code in ``tree``; ``home`` is an empty directory, never real data."""
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(home), "MCS_ROOT": str(home),
           "PYTHONDONTWRITEBYTECODE": "1"}
    result = subprocess.run([sys.executable, "-c", _PROBE, str(tree), json.dumps(_CONFIGS)], cwd=home, env=env,
                            capture_output=True, text=True, timeout=120)
    if result.returncode:
        raise RuntimeError(f"cannot compute the stored-result identities:\n{result.stderr[-2000:]}")
    return json.loads(result.stdout.splitlines()[-1])


def _revision_identities(revision, workspace):
    """:func:`_identities` of one committed tree. Every revision is computed at the same place."""
    archive = subprocess.run(["git", "-C", str(meaning.ROOT), "archive", "--format=tar", revision, "mcs"],
                             check=True, capture_output=True, timeout=60).stdout
    tree, home = Path(workspace, "tree"), Path(workspace, "home")
    for directory in (tree, home):
        shutil.rmtree(directory, ignore_errors=True)
        directory.mkdir()
    with tarfile.open(fileobj=io.BytesIO(archive)) as files:
        files.extractall(tree, filter="data")
    return _identities(tree, home)


def _declared(base):
    """Return the fragment in which this change newly declares the invalidation, or None."""
    for path in meaning._git("diff", "--name-only", "-z", "--diff-filter=AM", base, "HEAD", "--",
                             "changes").split("\0"):
        # changes/archive/ is the record of released versions, never a decision about this change.
        if not path.endswith(".json") or Path(path).parent.as_posix() != "changes":
            continue
        try:
            fragment = json.loads(meaning._git("show", f"HEAD:{path}"))
        except json.JSONDecodeError:
            continue
        if not isinstance(fragment, dict) or fragment.get(DECLARATION_KEY) != DECLARATION:
            continue
        if meaning._git("ls-tree", base, "--", path):
            old = json.loads(meaning._git("show", f"{base}:{path}"))
            if isinstance(old, dict) and old.get(DECLARATION_KEY) == DECLARATION:
                continue
        return path
    return None


def _moved(before, head):
    """Name every value that differs; one that only a single tree has differs too."""
    old, new = before["values"], head["values"]
    return sorted(name for name in old.keys() | new.keys() if name not in old or name not in new
                  or old[name] != new[name])


def _short(values, name):
    text = json.dumps(values[name], ensure_ascii=False) if name in values else "(not computed)"
    return text if len(text) <= 90 else text[:87] + "..."


def main(argv):
    base = argv[1] if len(argv) > 1 else None
    if not base:
        print("stored-result gate: no merge base given, skipped")
        return 0
    with tempfile.TemporaryDirectory() as workspace:
        head, before = (_revision_identities(revision, workspace) for revision in ("HEAD", base))
        if head["errors"] or not head["values"]:
            print("::error::stored-result gate: values of HEAD that cannot be computed, so nothing guards them:")
            for name, error in sorted(head["errors"].items()):
                print(f"  - {name}: {error}")
            print("If the code was renamed or moved, make _PROBE in ci/stored_result_identity.py follow it.")
            return 1
        moved = _moved(before, head)
        if not moved:
            print(f"stored-result gate: {len(head['values'])} values unchanged")
            for name in sorted(head["values"]):
                print(f"  {name} = {_short(head['values'], name)}")
            return 0
        release = meaning._latest_release(base)
        reverted = release and not _moved(_revision_identities(release, workspace), head)
    declared = _declared(base)
    accepted = reverted or declared
    print(f"::{'notice' if accepted else 'error'}::stored-result gate: "
          "this change makes stored inference results stop being current; moved:")
    for name in moved:
        print(f"  - {name}: {_short(before['values'], name)} -> {_short(head['values'], name)}")
    if reverted:
        print(f"stored-result gate: every value is back to {release}")
        return 0
    if declared:
        print(f"stored-result gate: declared in {declared}")
        return 0
    print("Keep the value, so that results already stored stay in use. Only if the owner accepts redoing them, "
          f'declare "{DECLARATION_KEY}": "{DECLARATION}" in a changes/*.json fragment and describe '
          "what is processed again in its upgrade text.")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
