"""Synthetic QC evidence survives a protected extract replacement."""
import extract_llm_engine
import extract_llm_prepare
import extract_llm_provider
import extract_llm_resident
import extract_llm_runner
import extract_llm_selection
import extract_llm_source_contract
import extract_llm_store

from contextlib import nullcontext
import json
import time

import pytest

import cloud_policy
import cloud_profile_contract
import extract_llm as worker
import cloud_inference
import extraction_context
import mcs_util
from extract_testkit import _extract_artifact, _hash, _message, _qc_artifact
from test_anthropic_runtime import _current_artifacts, _use_real_cloud_accounting, routed  # noqa: F401
from test_cloud_response_recovery import legacy_cloud_routes


def _use_legacy_frame(led, row):
    # Freeze the actual pre-medication contract, not a new frame with its
    # additional field removed after sealing. The old prompt must replay.
    attempt = {key: row.get(key) for key in ("qc_src", "human_src", "thin_src")}
    attempt["auto_retry"] = 0
    frame = extraction_context.prepare(led, row, model=row["_target"][1],
        contract=worker._context_contract(source_digest=worker._PRIOR_CONTEXT_SOURCE),
        attempt=attempt, enabled=row["_frame"]["enabled"], base_context=row["_input_context"],
        version=worker.EXTRACT_VERSION)
    assert "medication_hints" not in frame
    assert extraction_context.matches_attempt(frame, row, model=row["_target"][1],
        contract=worker._context_contract(source_digest=worker._PRIOR_CONTEXT_SOURCE),
        attempt=attempt, enabled=frame["enabled"])
    row["_frame"] = frame
    row["_context"] = frame["text"]
    return frame["text"]


@pytest.mark.parametrize("contract_kind,damage", [
    ("legacy", damage) for damage in ("none", "qc_feedback", "occurrence", "null_marker", "bool_version")
] + [("medication", damage) for damage in ("none", "qc_feedback", "null_marker")])
def test_qc_proof_replays_after_atomic_replacement(routed, monkeypatch, tmp_path, damage, contract_kind):  # noqa: F811
    """Exercise the internal checkpoint/commit contract, not cloud admission."""
    led, cfg, _, _, _ = routed
    _use_real_cloud_accounting(monkeypatch)
    cfg["cloud_llm"]["provider"] = "openai"
    monkeypatch.setattr(worker, "HOME", str(tmp_path))
    monkeypatch.setattr(extract_llm_engine, 'HOME', worker.HOME)
    monkeypatch.setattr(extract_llm_prepare, 'HOME', worker.HOME)
    monkeypatch.setattr(extract_llm_provider, 'HOME', worker.HOME)
    monkeypatch.setattr(extract_llm_resident, 'HOME', worker.HOME)
    monkeypatch.setattr(extract_llm_selection, 'HOME', worker.HOME)
    monkeypatch.setattr(extract_llm_source_contract, 'HOME', worker.HOME)
    monkeypatch.setattr(extract_llm_store, 'HOME', worker.HOME)
    monkeypatch.setattr(cloud_policy, "provider_key", lambda *_args: "synthetic-key")
    monkeypatch.setattr(worker.cloud_backlog, "request_slot", lambda *_args: nullcontext(True))
    monkeypatch.setattr(worker.cloud_backlog, "owner_alive", lambda: True)

    body = "本人に発熱と咳があります。本人の血圧120/80です。"
    led.save_messages([_message(1, body, project_id=1)])
    source_id = _extract_artifact(led, 1, {"symptoms": [{"text": "頭痛", "status": "ongoing",
        "subject": "patient", "evidence": "頭痛"}]}, _hash(led))
    qc_id = _qc_artifact(led, 1, source_id, _hash(led), {"qc": "done", "items": [
        {"section": "symptoms", "verdict": "NO_MATCH", "item": {"text": "頭痛"},
         "unused": "この項目は再生に不要"}], "unrelated": "保存しない合成値"})
    with led.db:
        led.db.execute("BEGIN IMMEDIATE")
        cloud_policy.capture_history_tx(led.db, "synthetic-qc-replay", time.time())

    rows, _ = worker._select_pending(led, 1, None, None, False)
    assert len(rows) == 1 and rows[0]["qc_src"] == source_id
    # Production admission intentionally excludes existing QC-flagged work.
    assert not worker._cloud_reextract(led, rows[0])
    jobs, _, blocked = worker._prepare_jobs(led, rows, ("", "gpt-6-luna"), False, allow_cloud=False)
    assert not blocked and len(jobs) == 1
    row, context, _, hints, qc = jobs[0]
    if contract_kind == "legacy":
        context = _use_legacy_frame(led, row)
    else:
        assert worker._frame_medications(row) is not None
    assert qc and qc["src"] == source_id and qc["qc"] == qc_id
    prior = worker._prior_identity(worker._prior_extract(led.db, row))
    selection, errors = cloud_profile_contract.resolve_profile(cfg, route="reextract", purpose="backlog")
    assert not errors and selection is not None
    row["_provider_contract"] = cloud_inference.cloud_provider_contract(selection=selection)
    row["_target"] = ("", selection["model"])
    row["_proof_vital_policy"] = None
    lease = worker._claim(led, row)
    assert lease is not None
    saved = worker._capture_checkpoint_state(led.db, row, context)

    sends = []
    real_client = worker.openai_client.OpenAIClient
    class Client(real_client):
        def request(self, method, request, timeout, **_kwargs):
            assert timeout > 0 and not led.db.in_transaction
            sends.append((request["model"], request["reasoning"]["effort"], request["input"]))
            answer = {"symptoms": [{"text": text, "status": "ongoing", "subject": "patient", "evidence": text}
                                   for text in ("発熱", "咳")]}
            if request["reasoning"]["effort"] == "high":
                answer["vitals"] = {"sbp": 120, "dbp": 80}
            return 200, {}, json.dumps({"status": "completed", "model": self.model, "service_tier": "default",
                "output": [{"type": "message", "role": "assistant", "content": [
                    {"type": "output_text", "text": json.dumps(answer, ensure_ascii=False)}]}],
                "usage": {"input_tokens": 2, "output_tokens": 1, "total_tokens": 3,
                          "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0}}}).encode()
    monkeypatch.setattr(worker.openai_client, "OpenAIClient", Client)
    deadline = time.monotonic() + 600
    provider = cloud_inference.CloudInferenceUnit(led, cfg, route="reextract", project_id=1, message_id=1,
        unit_key="1", deadline=deadline, current=lambda: worker._owns_current_source(led, row, lease),
        dispatch=lambda fn, **_kwargs: fn(), owner={"lease": lease}, selection=selection)
    chunks, meta, states = {}, {}, []

    def checkpoint(key, value):
        accepted = worker._persist_chunks(led, row, {key: value}, context, chunk_size=row["_chunk_size"],
            splits=row["_splits"], lease=lease, guard=row["_checkpoint_guard"])
        if accepted:
            states.append(value.get("_quality_status") or "completed")
            if isinstance(value, worker._EvidenceLeaf):
                identity = row["_checkpoint_identity"].get(key)
                value.quality_started_id = identity[0] if identity is not None else None
        return accepted

    with legacy_cloud_routes():
        result = worker.llm_extract(body, context=context, hints=hints, deadline=deadline, meta_out=meta,
            posted_at=row["posted_at"], chunks_in=saved, chunks_out=chunks, feedback=qc["notes"],
            quality_qc_src=source_id, on_chunk=checkpoint, chunk_size=row["_chunk_size"], provider=provider,
            medication_hints=worker._frame_medications(row))
    assert isinstance(result, dict)
    assert states == ["pending", "started", "completed"]
    assert [(model, effort) for model, effort, _ in sends] == [
        ("gpt-6-luna", "medium"), ("gpt-6.2-sol", "high")]
    assert "頭痛" in sends[0][2] and "裏付けがありません" in sends[0][2]
    for _, _, prompt in sends:
        assert ("薬剤抽出の確認:" in prompt) == (contract_kind == "medication")
    row["_provider_evidence"] = meta.pop("_provider_evidence")
    result["_model"] = selection["model"]
    outcome = worker._commit_extraction_atomic(led, row, json.dumps(result, ensure_ascii=False), context,
        meta, {"qc": qc_id, "applied": True}, None, tuple(chunks), check_current=False,
        expected_prior=prior)
    assert outcome == "written"
    assert not led.artifacts("extract_llm_chunk", message_id=1)
    assert led.db.execute("SELECT 1 FROM artifacts WHERE artifact_id=?", (source_id,)).fetchone() is None
    [final] = _current_artifacts(led)
    content, final_meta = json.loads(final["content"]), json.loads(final["meta"])
    proof = content["__mcs_internal_proof_v1"]
    assert proof["qc"]["source_id"] == source_id and proof["qc"]["audit_id"] == qc_id
    assert "unrelated" not in proof["qc"]["audit_content"]
    assert "unused" not in proof["qc"]["audit_content"]["items"][0]
    message = led.db.execute("SELECT * FROM messages WHERE message_id=1").fetchone()
    assert worker.progress_for_message(led.db, message, model=selection["model"])["state"] == "complete"
    assert worker.progress_for_message(led.db, message, model=selection["model"],
        expected_artifact_id=final["artifact_id"])["state"] == "complete"
    assert worker.progress_for_message(led.db, message, model=selection["model"],
        expected_artifact_id=final["artifact_id"] + 1000)["state"] == "attention"

    with led.db:
        if damage == "qc_feedback":
            proof["qc"]["audit_content"]["items"][0]["item"] = "別の合成項目"
            final_meta["internal_proof_hash"] = mcs_util.payload_hash(proof)
            led.db.execute("UPDATE artifacts SET content=?,meta=? WHERE artifact_id=?",
                (json.dumps(content, ensure_ascii=False), json.dumps(final_meta, ensure_ascii=False), final["artifact_id"]))
        elif damage == "occurrence":
            led.db.execute("UPDATE messages SET sender_name='別の合成送信者' WHERE message_id=1")
        elif damage == "null_marker":
            content["__mcs_internal_proof_v1"] = None
            final_meta.pop("internal_proof_version", None)
            final_meta.pop("internal_proof_hash", None)
            led.db.execute("UPDATE artifacts SET content=?,meta=? WHERE artifact_id=?",
                (json.dumps(content, ensure_ascii=False), json.dumps(final_meta, ensure_ascii=False), final["artifact_id"]))
        elif damage == "bool_version":
            final_meta["internal_proof_version"] = True
            led.db.execute("UPDATE artifacts SET meta=? WHERE artifact_id=?",
                (json.dumps(final_meta, ensure_ascii=False), final["artifact_id"]))
    message = led.db.execute("SELECT * FROM messages WHERE message_id=1").fetchone()
    assert worker.progress_for_message(led.db, message, model=selection["model"])["state"] == (
        "complete" if damage == "none" else "attention")
    if damage in ("null_marker", "bool_version"):
        import processing_route
        assert processing_route.provider_states(led.db, 1, 1, cfg=cfg)["openai"] == "unknown"
    if damage == "none":
        import processing_route
        assert processing_route.provider_states(led.db, 1, 1, cfg=cfg)["openai"] == "done"
        with led.db:
            led.db.execute("INSERT INTO artifacts(kind,project_id,message_id,content,model,meta,created_at) "
                           "VALUES(?,NULL,?,?,?,?,?)", ("extract_llm", 1, final["content"],
                           final["model"], final["meta"], final["created_at"]))
        assert worker.progress_for_message(led.db, message, model=selection["model"],
            expected_artifact_id=final["artifact_id"])["state"] == "attention"
        assert processing_route.provider_states(led.db, 1, 1, cfg=cfg)["openai"] == "unknown"
    assert len(sends) == 2


def _repair_run(routed, monkeypatch, tmp_path, repair_vitals, *, new_contract=False,  # noqa: F811
                thin=False, plain=False, prior_content=None, answer_hook=None,
                extract_extra=None, body=None, expected_sends=2, truncated=None,
                pending_only=False, crash_after_started=False):
    """Shared partial-repair run: medium pass leaves vitals gaps, the cloud
    repair improves it and returns with evidence, then stops. ``thin`` pads a
    cue-free >=300-char body around a single-vital cue and keeps the fact
    lists empty, so the marked final stays under the two-fact thin bound and
    is a scheduled thin retry rather than a completed clinical result.
    ``plain`` drops the prior extract and QC audit so the same producer
    commits a first extraction with qc_fix=None — a thin result there stays
    genuinely re-pending instead of qc-settled."""
    led, cfg, _, _, _ = routed
    _use_real_cloud_accounting(monkeypatch)
    cfg["cloud_llm"]["provider"] = "openai"
    monkeypatch.setattr(worker, "HOME", str(tmp_path))
    monkeypatch.setattr(extract_llm_engine, 'HOME', worker.HOME)
    monkeypatch.setattr(extract_llm_prepare, 'HOME', worker.HOME)
    monkeypatch.setattr(extract_llm_provider, 'HOME', worker.HOME)
    monkeypatch.setattr(extract_llm_resident, 'HOME', worker.HOME)
    monkeypatch.setattr(extract_llm_selection, 'HOME', worker.HOME)
    monkeypatch.setattr(extract_llm_source_contract, 'HOME', worker.HOME)
    monkeypatch.setattr(extract_llm_store, 'HOME', worker.HOME)
    monkeypatch.setattr(cloud_policy, "provider_key", lambda *_args: "synthetic-key")
    monkeypatch.setattr(worker.cloud_backlog, "request_slot", lambda *_args: nullcontext(True))
    monkeypatch.setattr(worker.cloud_backlog, "owner_alive", lambda: True)

    body = body or ("合成の経過記録です。" * 35 + "本人の体温は36.5度です。" if thin
                    else "本人に発熱と咳があります。本人の血圧120/80です。")
    led.save_messages([_message(1, body, project_id=1)])
    source_id = qc_id = None
    if not plain:
        source_id = _extract_artifact(led, 1, prior_content or {"symptoms": [{"text": "頭痛", "status": "ongoing",
            "subject": "patient", "evidence": "頭痛"}]}, _hash(led))
        qc_id = _qc_artifact(led, 1, source_id, _hash(led), {"qc": "done", "items": [
            {"section": "symptoms", "verdict": "NO_MATCH", "item": {"text": "頭痛"}}]})
    with led.db:
        led.db.execute("BEGIN IMMEDIATE")
        cloud_policy.capture_history_tx(led.db, "synthetic-qc-replay", time.time())

    rows, _ = worker._select_pending(led, 1, None, None, False)
    jobs, _, blocked = worker._prepare_jobs(led, rows, ("", "gpt-6-luna"), False, allow_cloud=False)
    assert not blocked and len(jobs) == 1
    row, context, _, hints, qc = jobs[0]
    if not new_contract:
        context = _use_legacy_frame(led, row)
    else:
        assert worker._frame_medications(row) is not None
    prior_row = worker._prior_extract(led.db, row)
    prior = worker._prior_identity(prior_row) if prior_row is not None else None
    selection, errors = cloud_profile_contract.resolve_profile(cfg, route="reextract", purpose="backlog")
    assert not errors and selection is not None
    row["_provider_contract"] = cloud_inference.cloud_provider_contract(selection=selection)
    row["_target"] = ("", selection["model"])
    row["_proof_vital_policy"] = None
    lease = worker._claim(led, row)
    saved = worker._capture_checkpoint_state(led.db, row, context)
    extra = dict(extract_extra or {})
    if row.get("_protected_prior") is not None and "protected_prior" not in extra:
        extra["protected_prior"] = mcs_util.loads_dict(row["_protected_prior"]["content"])
        extra["protected_prior_ref"] = row.get("_protected_prior_ref")

    sends = []
    real_client = worker.openai_client.OpenAIClient
    class Client(real_client):
        def request(self, method, request, timeout, **_kwargs):
            sends.append(request["model"])
            answer = ({"symptoms": []} if thin else
                      {"symptoms": [{"text": text, "status": "ongoing", "subject": "patient", "evidence": text}
                                    for text in ("発熱", "咳")]})
            if request["reasoning"]["effort"] == "high":
                answer["vitals"] = dict(repair_vitals)
            if answer_hook is not None:
                answer = answer_hook(request, answer)
            usage = {"input_tokens": 2, "output_tokens": 1, "total_tokens": 3,
                     "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0}}
            if truncated is not None and truncated(request):
                return 200, {}, json.dumps({"status": "incomplete",
                    "incomplete_details": {"reason": "max_output_tokens"},
                    "model": self.model, "service_tier": "default",
                    "output": [{"type": "reasoning"}], "usage": usage}).encode()
            return 200, {}, json.dumps({"status": "completed", "model": self.model, "service_tier": "default",
                "output": [{"type": "message", "role": "assistant", "content": [
                    {"type": "output_text", "text": json.dumps(answer, ensure_ascii=False)}]}],
                "usage": usage}).encode()
    monkeypatch.setattr(worker.openai_client, "OpenAIClient", Client)
    if pending_only:
        # Exhaust the repair reserve after the pending checkpoint persists:
        # the run defers with a real paid first response and no started row.
        monkeypatch.setattr(extract_llm_engine, "_MIN_REPAIR_S", 10**9)
    if crash_after_started:
        # Stop between the started checkpoint persist and the repair dispatch:
        # the started row stays at rest with its paid first-response origin.
        def _crash(*_args, **_kwargs):
            raise RuntimeError("synthetic_repair_prompt_crash")
        monkeypatch.setattr(extract_llm_engine, "_repair_prompt", _crash)
    deadline = time.monotonic() + 600
    provider = cloud_inference.CloudInferenceUnit(led, cfg, route="reextract", project_id=1, message_id=1,
        unit_key="1", deadline=deadline, current=lambda: worker._owns_current_source(led, row, lease),
        dispatch=lambda fn, **_kwargs: fn(), owner={"lease": lease}, selection=selection)
    chunks, meta = {}, {}

    def checkpoint(key, value):
        accepted = worker._persist_chunks(led, row, {key: value}, context, chunk_size=row["_chunk_size"],
            splits=row["_splits"], lease=lease, guard=row["_checkpoint_guard"])
        if accepted and isinstance(value, worker._EvidenceLeaf):
            identity = row["_checkpoint_identity"].get(key)
            value.quality_started_id = identity[0] if identity is not None else None
        return accepted

    def on_split(key, size):
        row["_splits"][key] = int(size)
        return worker._persist_chunks(led, row, {key: {}}, context,
            chunk_size=row["_chunk_size"], splits=row["_splits"], split_size=size,
            lease=lease, guard=row["_checkpoint_guard"])

    try:
        with legacy_cloud_routes():
            result = worker.llm_extract(body, context=context, hints=hints, deadline=deadline, meta_out=meta,
                posted_at=row["posted_at"], chunks_in=saved, chunks_out=chunks,
                feedback=qc["notes"] if qc else None,
                quality_qc_src=source_id, on_chunk=checkpoint, on_split=on_split,
                chunk_size=row["_chunk_size"], provider=provider,
                medication_hints=worker._frame_medications(row), **extra)
    except RuntimeError as error:
        if not crash_after_started or str(error) != "synthetic_repair_prompt_crash":
            raise
        result = None
    if crash_after_started:
        assert result is None and len(sends) == expected_sends
    elif pending_only:
        assert result is extract_llm_engine._DEFERRED and len(sends) == expected_sends
    else:
        assert isinstance(result, dict) and len(sends) == expected_sends
    row["_provider_evidence"] = meta.pop("_provider_evidence", None)
    if result is not None and not pending_only:
        result["_model"] = selection["model"]
    return led, row, context, result, meta, qc_id, prior, chunks, sends


@pytest.mark.parametrize("partial", [False, True])
@pytest.mark.parametrize("with_qc", [False, True])
def test_published_gen12_repair_replays_both_paid_answers_only_for_display(
        routed, monkeypatch, tmp_path, partial, with_qc):  # noqa: F811
    """Simulate the shipped writer, then require both settled requests under the current reader."""
    import extract_llm_context
    import extract_llm_errors
    import extract_llm_historical
    import extract_llm_progress
    import extract_llm_prompts
    import extract_llm_proofs
    import extract_llm_qc
    import extract_quality
    import extract_schema
    import extract_validation
    import mcs_queries
    import patient_context_plan

    head, schema = extract_llm_historical.published_scan_input_v12()
    validate = extract_validation.validate
    issues = extract_quality.completeness_issues

    def written(*args, **kwargs):
        kwargs["published_v12"] = True
        return validate(*args, **kwargs)

    def remaining(*args, **kwargs):
        kwargs["published_v12"] = True
        return issues(*args, **kwargs)

    def answer(_request, doc):
        # Gen 13 additionally checks the symptom label's own denial. That new
        # check must not rewrite or reclassify the old sealed answer on read.
        doc["symptoms"].append({"text": "軟便なし", "evidence": "軟便なし", "negated": False,
                                "status": "ongoing", "subject": "patient"})
        if partial:
            doc["summary"] = "合成の未確認項目を含む要約"
            doc["patient_context"] = [{"category": "observations", "subject": "patient", "details": [],
                                       "text": "本人の血圧120/80です。", "evidence": "本人の血圧120/80です。"}]
        return doc

    with monkeypatch.context() as old:
        for part in (worker, extract_llm_context, extract_llm_errors, extract_llm_prepare, extract_llm_progress,
                     extract_llm_proofs, extract_llm_provider, extract_llm_qc, extract_llm_resident,
                     extract_llm_selection, extract_llm_source_contract, extract_llm_store):
            old.setattr(part, "EXTRACT_VERSION", 12)
        old.setattr(extract_llm_context, "_PROMPT_HEAD", head)
        old.setattr(extract_llm_prompts, "_PROMPT_HEAD", head)
        old.setattr(extract_llm_prompts, "_REPAIR_HEAD", extract_llm_historical.published_repair_head_v12())
        old.setattr(extract_schema, "SCHEMA", schema)
        old.setattr(extract_validation, "validate", written)
        old.setattr(extract_quality, "completeness_issues", remaining)
        body = "本人に発熱と咳があります。軟便なし。本人の血圧120/80です。"
        if partial:
            body += "本人の脈拍72%。"
        led, row, context, result, meta, qc_id, prior, chunks, sends = _repair_run(
            routed, old, tmp_path, {"sbp": 120, "dbp": 80}, new_contract=True, plain=not with_qc, answer_hook=answer,
            body=body)
        assert (qc_id is not None) is with_qc
        fix = {"qc": qc_id, "applied": True} if with_qc else None
        assert not result["symptoms"][-1].get("unverified")
        assert worker._commit_extraction_atomic(led, row, json.dumps(result, ensure_ascii=False), context,
            meta, fix, None, tuple(chunks), check_current=False, expected_prior=prior) == "written"
        [final] = _current_artifacts(led)
        if partial:
            scanned = next(mcs_queries.patient_context_sources(led.db, 1, mid=1))
            assert scanned["extraction_partial"] == {"chunks": 1, "remaining_hint_candidates": 1}
            assert scanned["items"] and not scanned["derived_summaries"] and result["summary"]
            original = patient_context_plan.source_signature(scanned)

    source = led.db.execute("SELECT * FROM messages WHERE message_id=1").fetchone()
    assert extract_validation.validate(result, source["body_text"])["symptoms"][-1]["unverified"]
    content, stored = json.loads(final["content"]), json.loads(final["meta"])
    assert stored["extract_version"] == 12 and "__mcs_internal_proof_v1" in content

    def matches():
        writes = led.db.total_changes
        ok = extract_llm_progress.retained_scan_input_matches(led.db, 1, 1, final, content, stored)
        assert led.db.total_changes == writes and len(sends) == 2
        return ok

    assert matches()
    assert worker.progress_for_message(led.db, source, model=final["model"])["state"] == "attention"
    if with_qc:
        proof = content["__mcs_internal_proof_v1"]
        snapshot = proof["qc"]
        assert snapshot["audit_id"] == qc_id
        assert extract_llm_qc._repair_qc_snapshot_feedback(row, snapshot) is None
        for side in ("source_meta", "audit_meta"):
            assert snapshot[side]["extract_version"] == 12
            snapshot[side]["extract_version"] = 13
            stored["internal_proof_hash"] = mcs_util.payload_hash(proof)
            assert not matches()
            snapshot[side]["extract_version"] = 12
        stored["internal_proof_hash"] = mcs_util.payload_hash(proof)
        assert matches()
    if partial:
        current = next(mcs_queries.patient_context_sources(led.db, 1, mid=1))
        assert patient_context_plan.source_signature(current) != original
        assert mcs_queries.retained_scan_signature(
            led.db, current, None, scan_id=final["artifact_id"] + 1,
            input_matches=extract_llm_progress.retained_scan_input_matches) == original
        assert not mcs_queries.selected_artifact_proof_valid(
            led.db, final["artifact_id"], material=True, allow_partial=True)
    first, repair = led.db.execute(
        "SELECT artifact_id FROM artifacts WHERE kind='cloud_usage_result' ORDER BY artifact_id").fetchall()
    for entry, field in ((first, "logical_request_fp"), (first, "answer_text_sha256_v1"),
                         (repair, "logical_request_fp"), (repair, "answer_text_sha256_v1")):
        led.db.execute("SAVEPOINT damage_paid_proof")
        led.db.execute("UPDATE artifacts SET meta=json_set(meta, ?, ?) WHERE artifact_id=?",
                       ("$." + field, "a" * 64, entry[0]))
        assert not matches()
        led.db.execute("ROLLBACK TO damage_paid_proof")
        led.db.execute("RELEASE damage_paid_proof")
    assert matches()


def test_retained_split_validates_its_piece_and_whole_body_under_the_same_generation():
    import extract_validation

    piece = "軟便なし。医師へ、血圧を確認してください。"
    body = "合成記録。" + piece
    claim = {"symptoms": [{"text": "軟便なし", "evidence": "軟便なし", "negated": False,
                           "status": "ongoing", "subject": "patient"}],
             "requests": [{"to": "医師", "kind": "request", "action": "血圧を確認", "evidence": "血圧を確認してください"}]}
    old = extract_validation.validate_piece(claim, piece, body, source_offset=body.index(piece), published_v12=True)
    assert not old["symptoms"][0].get("unverified")
    assert old["requests"][0]["to"] is None and old["_evidence_dropped"] == 1 and "_details_dropped" not in old
    current = extract_validation.validate_piece(claim, piece, body, source_offset=body.index(piece))
    assert current["symptoms"][0]["unverified"] and current["requests"][0]["to"] == "医師"


def test_retained_repair_cues_keep_the_historical_unit_reading():
    from unittest.mock import patch

    import extract_quality
    import rules_message

    body = "本人の脈拍72%。"
    hints = rules_message.extract_message(body, "")
    assert hints["vitals"] == {"hr": 72}
    assert not extract_quality.completeness_issues({}, hints, body)
    previous, = extract_quality.completeness_issues({}, hints, body, published_v12=True)
    assert "hr=72" in previous
    with patch.object(extract_quality, "_thin_cue_coverage_enabled", return_value=True):
        assert not extract_quality.is_thin({}, body)
        assert extract_quality.is_thin({}, body, published_v12=True)


def test_retained_fewshot_reconstructs_selected_generation_12_examples():
    import extract_llm_historical
    import extract_llm_prompts

    head, _ = extract_llm_historical.published_scan_input_v12()
    spec, rest = head.split("例1:\n", 1)
    expected = spec + "例1:\n" + rest.split("例2:\n", 1)[0] + "例10:\n" + rest.split("例10:\n", 1)[1]
    assert extract_llm_prompts._prompt_head([1, 10], published_v12=True) == expected
    assert extract_llm_prompts._prompt_head([1, 10]) != expected
    with pytest.raises(ValueError, match="prompt_example_ids"):
        extract_llm_prompts._prompt_head([1, 1], published_v12=True)


def test_only_a_retained_repair_uses_the_original_generation_12_prefix():
    from hashlib import sha256
    import extract_llm_historical
    import extract_llm_prompts

    old = extract_llm_historical.published_repair_head_v12()
    assert sha256(old.encode()).hexdigest() == "510ba8d646b45446cfdd7cdb0864d0ea574d99e2109bfea8a367f3a580d76b77"
    args = (None, ["合成の指摘"], {"symptoms": []})
    current = extract_llm_prompts._repair_prompt(*args)
    archived = extract_llm_prompts._repair_prompt(*args, published_v12=True)
    assert current != archived and current.startswith(extract_llm_prompts._REPAIR_HEAD)
    assert archived == old + current.removeprefix(extract_llm_prompts._REPAIR_HEAD)


def test_named_threshold_replays_locally_without_sealing_the_registration(routed, monkeypatch, tmp_path):  # noqa: F811
    import extract_llm_proofs
    import extract_validation

    body = "本人に発熱と咳があります。本人の血圧120/80です。合成例甲さんの2026-09-19測定でSpO2 88%。"
    led, row, context, result, meta, _, prior, chunks, sends = _repair_run(
        routed, monkeypatch, tmp_path, {"sbp": 120, "dbp": 80, "spo2": 88}, new_contract=True,
        plain=True, body=body)
    led.ensure_patient(1)
    with led.db:
        led.db.execute("UPDATE patients SET patient_name='合成 例甲' WHERE project_id=1")
    policy = extract_validation.vital_threshold_policy({"vital_urgency": {"mode": "high"}})
    row["_proof_vital_policy"] = policy
    extract_llm_proofs._apply_bound_vital_policy(led.db, row, result, policy)
    assert result["urgency"] == "high" and result["vital_flags"][0]["key"] == "spo2"
    assert worker._commit_extraction_atomic(
        led, row, json.dumps(result, ensure_ascii=False), context, meta, None, None,
        tuple(chunks), check_current=False, expected_prior=prior) == "written"
    final, = _current_artifacts(led)
    assert "合成 例甲" not in final["content"] + final["meta"]
    inline = json.loads(final["content"])["__mcs_internal_proof_v1"]
    assert inline["vital_policy"] == policy and set(policy) == {"mode", "thresholds"}
    assert extract_llm_proofs._verify_inline_extract_proof(led.db, row, context, result, inline)
    with led.db:
        led.db.execute("UPDATE patients SET patient_name='合成例乙' WHERE project_id=1")
    assert not extract_llm_proofs._verify_inline_extract_proof(led.db, row, context, result, inline)
    assert len(sends) == 2


def test_partial_repair_still_commits_as_terminal_unresolved(routed, monkeypatch, tmp_path):  # noqa: F811
    """A won repair that leaves hint gaps is a legal terminal state: the commit
    must not be rejected, progress stays attention, and nothing reselects."""
    led, row, context, result, meta, qc_id, prior, chunks, sends = _repair_run(
        routed, monkeypatch, tmp_path, {"sbp": 120})
    assert any(entry.get("state") == "unresolved" for entry in meta["completeness"].values())
    outcome = worker._commit_extraction_atomic(led, row, json.dumps(result, ensure_ascii=False), context,
        meta, {"qc": qc_id, "applied": True}, None, tuple(chunks), check_current=False,
        expected_prior=prior)
    assert outcome == "written"
    assert not led.artifacts("extract_llm_chunk", message_id=1)
    message = led.db.execute("SELECT * FROM messages WHERE message_id=1").fetchone()
    assert worker.progress_for_message(led.db, message, model=result["_model"])["state"] == "attention"
    rows, _ = worker._select_pending(led, 1, None, None, False)
    assert not rows and len(sends) == 2


def test_marked_thin_final_material_proof_ignores_scheduled_retry(routed, monkeypatch, tmp_path):  # noqa: F811
    """A marked thin final from a plain first extraction keeps its scheduled
    thin retry: ordinary progress reports attention on the same artifact the
    material witness accepts. No qc_fix is stored, so pending_pred itself
    stays true — the retry is genuinely re-pending, not merely displayed."""
    import mcs_queries
    led, row, context, result, meta, qc_id, prior, chunks, sends = _repair_run(
        routed, monkeypatch, tmp_path, {"bt": 36.5}, thin=True, plain=True)
    assert qc_id is None and prior is None
    outcome = worker._commit_extraction_atomic(led, row, json.dumps(result, ensure_ascii=False), context,
        meta, None, None, tuple(chunks), check_current=False, expected_prior=None)
    assert outcome == "written"
    assert not led.artifacts("extract_llm_chunk", message_id=1)
    [final] = _current_artifacts(led)
    final_meta = json.loads(final["meta"])
    assert final_meta["internal_proof_version"] == 1
    assert "__mcs_internal_proof_v1" in json.loads(final["content"])
    message = led.db.execute("SELECT * FROM messages WHERE message_id=1").fetchone()

    # The thin retry is genuinely scheduled on this exact final: the thin
    # probe fires and the ordinary pending predicate includes it, while the
    # material variant (thin scheduling excluded) reports nothing pending.
    assert led.db.execute(
        "SELECT 1 FROM messages m WHERE m.message_id=1 AND EXISTS ("
        + worker._thin_pending_sql(led.db) + ")").fetchone() is not None
    assert led.db.execute(
        "SELECT 1 FROM messages m WHERE m.message_id=1 AND ("
        + worker.pending_pred(led.db) + ")").fetchone() is not None
    assert led.db.execute(
        "SELECT 1 FROM messages m WHERE m.message_id=1 AND ("
        + worker.pending_pred(led.db, include_thin=False) + ")").fetchone() is None

    # Ordinary progress keeps attention; the material witness accepts.
    assert worker.progress_for_message(led.db, message, model=result["_model"],
        expected_artifact_id=final["artifact_id"])["state"] == "attention"
    assert worker.material_proof_for_message(led.db, message, model=result["_model"],
        expected_artifact_id=final["artifact_id"])["state"] == "complete"
    assert mcs_queries.selected_artifact_proof_valid(led.db, final["artifact_id"], material=True)

    # Repeated witness reads are pure: sends and stored artifacts unchanged.
    artifact_count = led.db.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0]
    for _ in range(2):
        assert worker.progress_for_message(led.db, message, model=result["_model"],
            expected_artifact_id=final["artifact_id"])["state"] == "attention"
        assert worker.material_proof_for_message(led.db, message, model=result["_model"],
            expected_artifact_id=final["artifact_id"])["state"] == "complete"
        assert mcs_queries.selected_artifact_proof_valid(led.db, final["artifact_id"], material=True)
    assert len(sends) == 2
    assert led.db.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0] == artifact_count


@pytest.mark.parametrize("damage", ["state_resolved", "remaining_wrong", "extra_key",
                                    "chunks_wrong", "missing_leaf"])
def test_final_integrity_rejects_tampered_completeness(routed, monkeypatch, tmp_path, damage):  # noqa: F811
    """The committed completeness claim is bound to the adopted leaves'
    content: altering a single record — or the leaf count — rejects the
    write, and unresolved leaves can never mint a resolved claim."""
    led, row, context, result, meta, qc_id, prior, chunks, sends = _repair_run(
        routed, monkeypatch, tmp_path, {"sbp": 120})
    completeness = meta["completeness"]
    if damage == "chunks_wrong":
        meta["completeness_chunks"] = len(completeness) + 1
    elif damage == "missing_leaf":
        completeness.pop(next(iter(completeness)))
    else:
        key = next(k for k, v in completeness.items() if v["state"] == "unresolved")
        if damage == "state_resolved":
            completeness[key] = {"state": "hint_gaps_resolved", "remaining_hint_candidates": 0}
        elif damage == "remaining_wrong":
            completeness[key]["remaining_hint_candidates"] = 0
        elif damage == "extra_key":
            completeness[key] = {**completeness[key], "injected": True}
    outcome = worker._commit_extraction_atomic(led, row, json.dumps(result, ensure_ascii=False), context,
        meta, {"qc": qc_id, "applied": True}, None, tuple(chunks), check_current=False,
        expected_prior=prior)
    assert outcome == "rejected"
    # nothing replaced the prior artifact — the rejected write left it current
    assert [json.loads(row["content"])["symptoms"][0]["text"]
            for row in _current_artifacts(led)] == ["頭痛"]


def test_dispatch_unknown_history_leaf_commits_and_stays_attention(tmp_path, monkeypatch):
    """A leaf whose optional repair dispatch was interrupted keeps the
    dispatch-unknown execution history as a legal terminal record — the
    integrity claim binds to the persisted content, progress stays
    attention, nothing reselects, and the history is never promoted."""
    import copy
    from extract_testkit import _ledger

    db = _ledger(tmp_path)
    body = "本人に発熱と咳があります。本人の血圧120/80です。"
    db.save_messages([_message(body=body)])
    observations = {"symptoms": [
        {"text": "発熱", "status": "ongoing", "subject": "patient", "evidence": "発熱"},
        {"text": "咳", "status": "ongoing", "subject": "patient", "evidence": "咳"}]}
    calls = []

    def model(*args, **kwargs):
        calls.append(args)
        if len(calls) == 2:
            raise KeyboardInterrupt("synthetic interruption after optional dispatch reservation")
        return copy.deepcopy(observations)

    monkeypatch.setattr(worker, "_llm_call", model)
    monkeypatch.setattr(extract_llm_engine, '_llm_call', worker._llm_call)
    monkeypatch.setattr(extract_llm_runner, '_llm_call', worker._llm_call)
    try:
        with pytest.raises(KeyboardInterrupt):
            worker.run_pending(db, budget_s=300)
        result = worker.run_pending(db, budget_s=300)
        assert result["done"] == 1 and len(calls) == 2
        [row] = db.artifacts("extract_llm")
        integrity = json.loads(row["meta"])["integrity"]
        assert {entry["state"] for entry in integrity["completeness"].values()} == {
            "dispatch_unknown"}
        source = db.db.execute("SELECT * FROM messages WHERE message_id=1").fetchone()
        assert worker.progress_for_message(db.db, source, model=worker.MODEL)["state"] == "attention"
        assert worker.run_pending(db, budget_s=300)["selected"] == 0 and len(calls) == 2
    finally:
        db.close()


@pytest.mark.parametrize("damage", ["state_resolved", "remaining_wrong", "state_bogus",
                                    "remaining_bool", "extra_key", "state_pending"])
def test_inline_proof_rejects_tampered_terminal_records(routed, monkeypatch, tmp_path, damage):  # noqa: F811
    """The unresolved record must reproduce from the saved piece: flipped
    states, wrong counts, type deviations and resumption markers all fail."""
    led, row, context, result, meta, qc_id, prior, chunks, sends = _repair_run(
        routed, monkeypatch, tmp_path, {"sbp": 120})
    with led.db:
        led.db.execute("BEGIN IMMEDIATE")
        proof = worker._extract_inline_proof(led.db, row, context, tuple(chunks))
    document = json.loads(json.dumps(result, ensure_ascii=False))
    assert worker._verify_inline_extract_proof(led.db, row, context, document, proof)

    leaf = next(item for item in proof["rows"]
                if '"quality_status": "unresolved"' in item["meta"])
    damaged = json.loads(leaf["meta"])
    if damage == "state_resolved":
        damaged["quality_status"] = "hint_gaps_resolved"
        damaged["quality_remaining"] = 0
    elif damage == "remaining_wrong":
        damaged["quality_remaining"] = 0
    elif damage == "state_bogus":
        damaged["quality_status"] = "resolved"
    elif damage == "remaining_bool":
        damaged["quality_remaining"] = True
    elif damage == "state_pending":
        damaged["quality_status"] = "pending"
    leaf["meta"] = json.dumps(damaged, ensure_ascii=False)
    if damage == "extra_key":
        content = json.loads(leaf["content"])
        content["_quality_result"] = {"state": "unresolved", "remaining_hint_candidates": 1,
                                      "injected": True}
        leaf["content"] = json.dumps(content, ensure_ascii=False)
    assert not worker._verify_inline_extract_proof(led.db, row, context, document, proof)


@pytest.mark.parametrize("tamper", [False, True])
def test_medication_frame_partial_repair_preserves_terminal_proof(routed, monkeypatch, tmp_path, tamper):  # noqa: F811
    led, row, context, result, meta, qc_id, prior, chunks, sends = _repair_run(
        routed, monkeypatch, tmp_path, {"sbp": 120}, new_contract=True)
    with led.db:
        led.db.execute("BEGIN IMMEDIATE")
        proof = worker._extract_inline_proof(led.db, row, context, tuple(chunks))
    assert worker._verify_inline_extract_proof(led.db, row, context, result, proof)
    if tamper:
        leaf = next(item for item in proof["rows"]
                    if '\"quality_status\": \"unresolved\"' in item["meta"])
        damaged = json.loads(leaf["meta"])
        damaged["quality_status"] = "hint_gaps_resolved"
        damaged["quality_remaining"] = 0
        leaf["meta"] = json.dumps(damaged)
        assert not worker._verify_inline_extract_proof(led.db, row, context, result, proof)
    outcome = worker._commit_extraction_atomic(led, row, json.dumps(result, ensure_ascii=False), context,
        meta, {"qc": qc_id, "applied": True}, None, tuple(chunks), check_current=False,
        expected_prior=prior)
    assert outcome == "written"
    [final] = _current_artifacts(led)
    assert "__mcs_internal_proof_v1" in json.loads(final["content"])
    message = led.db.execute("SELECT * FROM messages WHERE message_id=1").fetchone()
    assert worker.progress_for_message(led.db, message, model=result["_model"])["state"] == "attention"
    assert worker._select_pending(led, 1, None, None, False)[0] == []
    assert len(sends) == 2
