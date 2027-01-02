"""The summary meaning generation stays outside the input fingerprint (synthetic only)."""
import hashlib
import json

import pytest

import semantic_drain as drain
import semantic_jev
import semantic_llm
import semantic_policy
import semantic_runtime
import semantic_store
import semantic_summary_chunks
from inference_version import CURRENT_VERSION, VERSION_KEY
from mcs_util import payload_hash
from semantic_extraction import v2_generation
from semantic_testkit import _cfg
from test_registry_requeue import _drain, _evaluated, _job, _settle, _state
from test_registry_requeue import store as store  # noqa: F401 (fixture)

# Digests of the generation-1 literals every stored bundle fingerprint was built from.
GENERATION1_DIGESTS = {
    "_SUMMARY_PROMPT": "0b999d79e1eb7a43ebf375fa68eed093a7cc6b52e4adf7e8e4e2f59491f46bb4",
    "_REPAIR_SUFFIX": "6883151541aa3928e0fa95c9e58eddce21b886733108623c992e90d63ee06c75",
}

MEMBERS = [{"message_id": 11, "parent_id": None, "revision": "rev-a", "role": "target",
            "body_original": "合成の投稿本文。", "posted_at": "2026-01-01T09:00:00+09:00",
            "sender": {"name": "合成スタッフ"}, "attachments": []}]


def _legacy_execution_generation(scfg):
    """The execution identity recipe as shipped before the summary meaning generation."""
    identity = {VERSION_KEY: CURRENT_VERSION, "schema": semantic_policy.SCHEMA_VERSION,
                "policy": semantic_policy.policy_fingerprint({**scfg, "candidate_fingerprint": None}),
                "extraction": v2_generation(None)}
    if semantic_jev.REGISTRY_VERSION != semantic_jev.UNRECORDED_REGISTRY_VERSION:
        identity["registry"] = semantic_jev.REGISTRY_VERSION
    return payload_hash(identity)


def test_generation_one_summary_literals_are_frozen():
    for name, digest in GENERATION1_DIGESTS.items():
        assert hashlib.sha256(getattr(semantic_llm, name).encode("utf-8")).hexdigest() == digest


def test_generation_one_keeps_the_recorded_identities(monkeypatch):
    monkeypatch.setattr(semantic_summary_chunks, "SUMMARY_MEANING_GENERATION", 1)
    scfg = semantic_policy.runtime_config(_cfg("shadow"))[0]
    assert semantic_runtime.execution_generation(scfg) == _legacy_execution_generation(scfg)
    assert semantic_summary_chunks.generation_meta() == {}
    assert semantic_summary_chunks.row_current({})


def test_a_later_generation_requeues_without_touching_the_input_fingerprint(monkeypatch):
    scfg = semantic_policy.runtime_config(_cfg("shadow"))[0]
    monkeypatch.setattr(semantic_summary_chunks, "SUMMARY_MEANING_GENERATION", 1)
    fingerprint = semantic_store.bundle_fingerprint(MEMBERS)
    execution = semantic_runtime.execution_generation(scfg)
    interpretation = semantic_runtime.interpretation_generation(scfg)
    monkeypatch.setattr(semantic_summary_chunks, "SUMMARY_MEANING_GENERATION", 2)
    assert semantic_store.bundle_fingerprint(MEMBERS) == fingerprint
    assert semantic_runtime.execution_generation(scfg) != execution
    assert semantic_runtime.interpretation_generation(scfg) != interpretation
    assert semantic_summary_chunks.generation_meta() == {"summary_meaning_generation": 2}
    assert not semantic_summary_chunks.row_current({})
    assert semantic_summary_chunks.row_current({"summary_meaning_generation": 2})
    # A malformed stored value reads as generation 1, never as current.
    assert semantic_summary_chunks.row_generation({"summary_meaning_generation": True}) == 1


def _summary_rows(store):
    return [(row["artifact_id"], json.loads(row["meta"]))
            for row in store.db.execute("SELECT artifact_id,meta FROM artifacts WHERE kind='semantic_summary' "
                                        "AND message_id=1 ORDER BY artifact_id")]


def _shown(store, cfg):
    scfg = semantic_policy.runtime_config(cfg)[0]
    fp = semantic_store.thread_bundle(store.db, 1, 1, [1])["source_fingerprint"]
    policy = semantic_policy.policy_fingerprint(scfg)
    artifact = semantic_store.current_artifact(store.db, semantic_policy.KIND_SUMMARY, 1, fp, policy)
    if artifact is None:
        return None
    return {**artifact, "artifact_id": semantic_store.current_row_id(
        store.db, semantic_policy.KIND_SUMMARY, 1, fp, policy)}


def test_an_earlier_generation_summary_stays_shown_until_its_replacement_is_written(store, monkeypatch):
    cfg = _cfg(loop_mode="off")
    scfg = semantic_policy.runtime_config(cfg)[0]
    monkeypatch.setattr(semantic_summary_chunks, "SUMMARY_MEANING_GENERATION", 1)
    _evaluated(store, cfg, "history_import")
    fingerprint = semantic_store.thread_bundle(store.db, 1, 1, [1])["source_fingerprint"]
    old_id = _shown(store, cfg)["artifact_id"]
    assert semantic_summary_chunks.META_KEY not in _summary_rows(store)[-1][1]

    monkeypatch.setattr(semantic_summary_chunks, "SUMMARY_MEANING_GENERATION", 2)
    assert semantic_store.thread_bundle(store.db, 1, 1, [1])["source_fingerprint"] == fingerprint
    # still usable for readers, queued again for the new generation
    assert _state(store, cfg) == "legacy_passed"
    _settle(store, cfg)
    payload = json.loads(_job(store)["payload"])
    assert _job(store)["state"] == "pending"
    assert payload["execution_generation"] == semantic_runtime.execution_generation(scfg)
    assert payload["reprocess_reasons"] == ["legacy_summary_generation"]
    assert _shown(store, cfg)["artifact_id"] == old_id      # nothing hidden while queued

    _drain(store, cfg)
    assert _job(store)["state"] == "done" and _state(store, cfg) == "current"
    newest_id, newest = _summary_rows(store)[-1]
    assert newest_id > old_id and _shown(store, cfg)["artifact_id"] == newest_id
    assert newest[semantic_summary_chunks.META_KEY] == 2
    assert newest["fingerprint"] == fingerprint


@pytest.mark.parametrize("name", ["_FACT_PROMPT", "_SUMMARY_PROMPT", "_REPAIR_SUFFIX"])
def test_results_of_an_earlier_input_fingerprint_stay_in_use(store, monkeypatch, name):
    """An edited frozen prompt moves every fingerprint; the stored bundle proves the input is the same."""
    import semantic_send_gate
    cfg = _cfg(loop_mode="off")
    scfg = semantic_policy.runtime_config(cfg)[0]
    _evaluated(store, cfg, "history_import")
    old = _shown(store, cfg)
    monkeypatch.setattr(semantic_llm, name, getattr(semantic_llm, name) + "\n")
    bundle = semantic_store.thread_bundle(store.db, 1, 1, [1])
    assert bundle["source_fingerprint"] != old["meta"]["fingerprint"]
    assert _shown(store, cfg) is None       # nothing carries the new fingerprint
    assert _state(store, cfg) == "legacy_passed"
    revision = next(item["revision"] for item in bundle["members"] if item["message_id"] == 1)
    summary, audit = semantic_send_gate.usable_summary_verification(
        store.db, 1, 1, revision, scfg["summary_mode"], bundle=bundle, fact_source=scfg["fact_source"],
        policy=semantic_policy.policy_fingerprint(scfg), for_coverage=True)
    assert summary["artifact_id"] == old["artifact_id"] and audit["content"]["status"] == "PASS"
    # without the stored bundle nothing proves the input, so the results are redone
    with store.db:
        store.db.execute("DELETE FROM artifacts WHERE kind=?", (semantic_policy.KIND_BUNDLE,))
    assert _state(store, cfg) == "repair_required"


def test_an_earlier_generation_stub_is_replayed_first_and_only_once(store, monkeypatch):
    import semantic_reprocess
    cfg = _cfg(loop_mode="off")
    scfg = semantic_policy.runtime_config(cfg)[0]
    monkeypatch.setattr(semantic_summary_chunks, "SUMMARY_MEANING_GENERATION", 1)
    _evaluated(store, cfg, "history_import")
    with store.db:
        # a real generation-1 oversize stub has empty claims and NEEDS_REVIEW -> state == 'held'
        store.db.execute(
            "UPDATE artifacts SET content=json_set(content,'$.claims',json('[]'),'$.audit_status','NEEDS_REVIEW'), "
            "meta=json_set(meta,'$.output_overlong',1,'$.audit_status','NEEDS_REVIEW') "
            "WHERE kind='semantic_summary' AND message_id=1")
        store.db.execute(
            "UPDATE artifacts SET content=json_set(content,'$.status','NEEDS_REVIEW'), "
            "meta=json_set(meta,'$.audit_status','NEEDS_REVIEW') "
            "WHERE kind='semantic_audit' AND message_id=1")
    monkeypatch.setattr(semantic_summary_chunks, "SUMMARY_MEANING_GENERATION", 2)
    assert _state(store, cfg) == "held"
    generation = semantic_runtime.execution_generation(scfg)
    rows = semantic_reprocess._stub_reprocess_sql(store.db, 10, generation)
    assert [row["message_id"] for row in rows] == [1]
    scans = []
    for _ in range(32):
        report = drain.reprocess_step(store, cfg)
        scans.append(report.get("priority_scan") or {})
        if report.get("phase") in ("waiting", "complete"):
            break
    assert any(scan.get("stub_candidates") == 1 for scan in scans)
    payload = json.loads(_job(store)["payload"])
    assert _job(store)["state"] == "pending"
    assert payload["execution_generation"] == generation
    assert payload["reprocess_reasons"] == ["legacy_summary_generation"]
    # adopted under this generation: the stub shape no longer selects it
    assert semantic_reprocess._stub_reprocess_sql(store.db, 10, generation) == []


def _add_summary(store, mid, **meta):
    with store.db:
        store.db.execute("INSERT INTO artifacts(kind,project_id,message_id,content,meta,created_at) "
                         "VALUES('semantic_summary',1,?,'{}',?,0)", (mid, json.dumps(meta)))


def _stub_candidates(store, limit):
    import semantic_reprocess
    generation = semantic_runtime.execution_generation(semantic_policy.runtime_config(_cfg())[0])
    return [row["message_id"] for row in semantic_reprocess._stub_reprocess_sql(store.db, limit, generation)]


def test_a_stub_followed_by_a_later_summary_never_holds_a_replay_slot(store):
    """Only the latest summary is what readers see: a post whose stub was already followed by a
    full one has nothing to fix, however many such posts are newer than the fixable stubs."""
    from semantic_testkit import _message
    store.save_messages([_message(mid) for mid in range(1, 8)], project_id=1, semantic=True)
    for mid in range(1, 8):
        _add_summary(store, mid, output_overlong=1)
    for mid in range(4, 8):
        _add_summary(store, mid)
    assert _stub_candidates(store, 2) == [3, 2]
    assert _stub_candidates(store, 32) == [3, 2, 1]
    # a stub written after the full summary is the latest again
    _add_summary(store, 7, input_oversize=1)
    assert _stub_candidates(store, 2) == [7, 3]


def test_a_fixable_stub_is_selected_beside_a_settled_post_of_the_same_thread(store):
    from semantic_testkit import _message
    store.save_messages([_message(1), _message(2, parent=1)], project_id=1, semantic=True)
    for mid in (1, 2):
        _add_summary(store, mid, output_overlong=1)
    _add_summary(store, 2)
    assert _stub_candidates(store, 1) == [1]


def test_unrelated_held_needs_review_job_is_not_requeued_on_generation_bump(store, monkeypatch):
    cfg = _cfg(loop_mode="off")
    monkeypatch.setattr(semantic_summary_chunks, "SUMMARY_MEANING_GENERATION", 1)
    _evaluated(store, cfg, "history_import")
    with store.db:
        store.db.execute(
            "UPDATE artifacts SET meta=json_set(meta,'$.audit_status','NEEDS_REVIEW') "
            "WHERE kind='semantic_summary' AND message_id=1")
        store.db.execute(
            "UPDATE artifacts SET content=json_set(content,'$.status','NEEDS_REVIEW'), "
            "meta=json_set(meta,'$.audit_status','NEEDS_REVIEW') "
            "WHERE kind='semantic_audit' AND message_id=1")
    monkeypatch.setattr(semantic_summary_chunks, "SUMMARY_MEANING_GENERATION", 2)
    assert _state(store, cfg) == "held"
    _settle(store, cfg)
    assert _job(store)["state"] == "done"
    assert "execution_generation" not in json.loads(_job(store)["payload"])


def test_a_failed_replacement_keeps_the_earlier_generation_summary_shown(store, monkeypatch):
    import time
    from semantic_testkit import _FakeJev, _llm
    cfg = _cfg(loop_mode="off")
    monkeypatch.setattr(semantic_summary_chunks, "SUMMARY_MEANING_GENERATION", 1)
    _evaluated(store, cfg, "history_import")
    old_id = _shown(store, cfg)["artifact_id"]
    audits = store.db.execute("SELECT count(*) FROM artifacts WHERE kind='semantic_audit'").fetchone()[0]
    monkeypatch.setattr(semantic_summary_chunks, "SUMMARY_MEANING_GENERATION", 2)
    _settle(store, cfg)

    def summary_fails(prompt, *args, **kwargs):
        return "not json" if "要約器" in prompt else _llm(prompt)

    drain.run_due(store, cfg, {"errors": []}, time.monotonic() + 300,
                  jev_client=_FakeJev(), llm_fn=summary_fails)
    # the job is not finished on a missing summary, and nothing is recorded over the shown one
    assert _job(store)["state"] != "done"
    assert _shown(store, cfg)["artifact_id"] == old_id
    assert store.db.execute("SELECT count(*) FROM artifacts WHERE kind='semantic_audit'").fetchone()[0] == audits
    assert _state(store, cfg) == "legacy_passed"


@pytest.mark.parametrize("stop", ["unsent", "unreachable", "partial", "crash"])
def test_repair_keeps_findings_and_legacy_pass_until_resume(store, monkeypatch, stop):
    import time
    import semantic_job_audit
    import semantic_transport
    from semantic_testkit import _FakeJev, _llm

    # Isolate repair reservations from the daily cap and the outage circuit breaker.
    cfg = _cfg(loop_mode="off", budget=200)
    monkeypatch.setattr(semantic_summary_chunks, "SUMMARY_MEANING_GENERATION", 1)
    _evaluated(store, cfg, "history_import")
    old = _shown(store, cfg)
    monkeypatch.setattr(semantic_summary_chunks, "SUMMARY_MEANING_GENERATION", 2)
    _settle(store, cfg)
    monkeypatch.setattr(semantic_job_audit, "audit_code", lambda *_: [{"code": "fact_dropped"}])
    monkeypatch.setattr(semantic_transport, "summary_output_cap", lambda local_llm_chars=None: 2048)
    caps = []

    def reserved():
        return store.db.execute("SELECT 1 FROM artifacts WHERE kind=? AND message_id=1",
                                (semantic_policy.KIND_REPAIR,)).fetchone() is not None

    def pending_count():
        row = store.artifacts(semantic_policy.KIND_AUDIT, message_id=1)[-1]
        audit = json.loads(row["content"])
        assert audit["status"] == "PENDING"
        assert {"code": "fact_dropped"} in audit["findings"]
        assert _shown(store, cfg)["meta"]["audit_status"] == "PENDING"
        assert _state(store, cfg) == "legacy_passed"
        return json.loads(row["meta"])["repair_count"]

    observed = []

    def refuse_repair(prompt, max_tokens=None):
        if reserved():
            caps.append(max_tokens)
            observed.append(pending_count())
            if stop == "crash":
                raise RuntimeError("synthetic_repair_crash")
            error = semantic_runtime.LLMNotSent("llm_admission:held" if stop == "unsent" else "llm_unreachable")
            error.prior_send = stop == "partial"
            raise error
        return _llm(prompt)

    def pair_ids():
        return [row[0] for row in store.db.execute(
            "SELECT artifact_id FROM artifacts WHERE message_id=1 AND kind IN (?,?) ORDER BY artifact_id",
            (semantic_policy.KIND_SUMMARY, semantic_policy.KIND_AUDIT))]

    before = pair_ids()
    spent = stop in ("partial", "crash")
    attempts = 51 if stop == "unsent" else 1
    for attempt in range(attempts):
        if attempt:
            with store.db:
                store.db.execute("UPDATE fetch_jobs SET next_try=0 WHERE kind='semantic'")
        drain.run_due(store, cfg, {"errors": []}, time.monotonic() + 300,
                      jev_client=_FakeJev(), llm_fn=refuse_repair)
        assert reserved() == spent
        assert pending_count() == int(spent)
        if not attempt:
            pending = pair_ids()
            assert pending[:-2] == before
        assert pair_ids() == pending
    assert caps == [2048] * attempts
    assert observed == [1] * attempts
    assert _shown(store, cfg)["artifact_id"] != old["artifact_id"]
    assert _job(store)["state"] != "done"

    with store.db:
        store.db.execute("UPDATE fetch_jobs SET next_try=0 WHERE kind='semantic'")
    resumed = []

    def resume(prompt, max_tokens=None):
        if "前回の出力は監査で不合格" in prompt:
            resumed.append(max_tokens)
        return _llm(prompt)

    drain.run_due(store, cfg, {"errors": []}, time.monotonic() + 300,
                  jev_client=_FakeJev(), llm_fn=resume)
    assert resumed == ([] if spent else [2048])
    assert _shown(store, cfg)["meta"]["audit_status"] == "NEEDS_REVIEW"
    assert _state(store, cfg) != "legacy_passed"


@pytest.mark.parametrize("outside", ["archived_patient", "older_post"])
def test_an_earlier_generation_summary_outside_active_recent_posts_stays_in_use(store, monkeypatch, outside):
    """Generation 2 redoes stubs and active patients' recent posts only; any
    other earlier-generation summary stays current until new input changes it."""
    import semantic_qc
    cfg = _cfg(loop_mode="off")
    monkeypatch.setattr(semantic_summary_chunks, "SUMMARY_MEANING_GENERATION", 1)
    _evaluated(store, cfg, "history_import")
    old_id = _shown(store, cfg)["artifact_id"]
    before = json.loads(_job(store)["payload"])
    if outside == "archived_patient":
        with store.db:
            store.db.execute("UPDATE patients SET is_archived=1 WHERE project_id=1")
    else:
        # the post (one hour old) is older than a zero-length semantic QC window
        monkeypatch.setattr(semantic_qc, "QC_REALTIME_MAX_AGE_S", 0)
    monkeypatch.setattr(semantic_summary_chunks, "SUMMARY_MEANING_GENERATION", 2)
    # readers keep seeing an earlier-generation summary as before
    assert _state(store, cfg) == "legacy_passed"
    report = _settle(store, cfg)
    assert _job(store)["state"] == "done" and json.loads(_job(store)["payload"]) == before
    assert report["coverage"]["counts"].get("legacy_kept") == 1
    assert "legacy_passed" not in report["waiting_reasons"]["messages"]
    assert _shown(store, cfg)["artifact_id"] == old_id


def test_a_kept_summary_behind_a_superseded_stub_never_takes_a_priority_slot(store, monkeypatch):
    """A later accepted summary keeps the earlier stub out of priority even before the first pass."""
    import semantic_qc
    import semantic_reprocess
    from semantic_testkit import _message
    cfg = _cfg(loop_mode="off")
    scfg = semantic_policy.runtime_config(cfg)[0]
    monkeypatch.setattr(semantic_summary_chunks, "SUMMARY_MEANING_GENERATION", 1)
    store.save_messages([_message(1)], project_id=1, semantic=True)
    # written first: the summary that passes below is the newer row
    store.artifact_add("semantic_summary", json.dumps({"claims": []}), project_id=1, message_id=1,
                       meta={VERSION_KEY: CURRENT_VERSION, "fingerprint": "0" * 64, "output_overlong": 1})
    _drain(store, cfg)
    assert _job(store)["state"] == "done" and _state(store, cfg) == "current"
    original_payload = _job(store)["payload"]
    shown = _shown(store, cfg)["artifact_id"]
    monkeypatch.setattr(semantic_qc, "QC_REALTIME_MAX_AGE_S", 0)
    monkeypatch.setattr(semantic_summary_chunks, "SUMMARY_MEANING_GENERATION", 2)
    generation = semantic_runtime.execution_generation(scfg)
    row = semantic_reprocess._plan_row(store.db, 1, 1)
    assert semantic_store.reprocess_target_state(store, row, scfg, cfg=cfg, keep_earlier_summary=True) == "legacy_kept"
    assert semantic_reprocess._stub_reprocess_sql(store.db, 10, generation) == []
    for _ in range(2):
        report = drain.reprocess_step(store, cfg)
        assert report["priority_scan"]["status"] == "ok"
        assert report["priority_scan"]["candidates"] == 0
        assert semantic_reprocess._stub_reprocess_sql(store.db, 10, generation) == []
        assert _job(store)["state"] == "done" and _job(store)["payload"] == original_payload
        assert "reprocess_reasons" not in json.loads(original_payload)
        assert _shown(store, cfg)["artifact_id"] == shown


def _pair_rows(store, mid):
    return store.db.execute("SELECT artifact_id,kind,meta FROM artifacts WHERE message_id=? "
                            "AND kind IN ('semantic_summary','semantic_audit') ORDER BY artifact_id",
                            (mid,)).fetchall()


def _thread_with_an_older_parent(store, cfg, *, status="PASS"):
    """A finished generation-1 thread: a parent three hours old and two newer replies.

    Every body is the testkit's BODY, which carries the fixed evidence the
    stub extractor and summarizer return. Pin Jev without a key only when
    creating the legacy SKIPPED pairs."""
    from datetime import datetime, timedelta
    from semantic_testkit import _FakeJev, _message
    from site_time import JST
    from unittest.mock import patch
    parent_at = (datetime.now(JST) - timedelta(hours=3)).isoformat()
    store.save_messages([_message(1, posted_at=parent_at), _message(2, parent=1), _message(3, parent=1)],
                        project_id=1, semantic=True)
    if status == "SKIPPED":
        with (patch.dict(cfg["semantic"], judge="jev"),
              patch.object(_FakeJev, "api_key", "", create=True),
              patch.object(semantic_jev, "api_key", return_value=None)):
            _drain(store, cfg)
    else:
        _drain(store, cfg)
    assert _job(store)["state"] == "done"
    for mid in (1, 2, 3):
        audit = [row for row in _pair_rows(store, mid) if row["kind"] == "semantic_audit"][-1]
        assert json.loads(audit["meta"])["audit_status"] == status, mid


def _bump_with_a_two_hour_window(monkeypatch):
    """Generation 2, with the parent outside a two-hour QC window and both replies inside."""
    import semantic_qc
    monkeypatch.setattr(semantic_qc, "QC_REALTIME_MAX_AGE_S", 2 * 3600)
    monkeypatch.setattr(semantic_summary_chunks, "SUMMARY_MEANING_GENERATION", 2)


@pytest.mark.parametrize("status", ["PASS", "SKIPPED"])
def test_a_generation_only_replay_redoes_the_recent_replies_and_keeps_the_older_parent(store, monkeypatch, status):
    """#1241: the job covers the whole thread, but a generation-only replay
    redoes only the posts it names; the older parent's audited pair stays as is."""
    cfg = _cfg(loop_mode="off")
    monkeypatch.setattr(semantic_summary_chunks, "SUMMARY_MEANING_GENERATION", 1)
    _thread_with_an_older_parent(store, cfg, status=status)
    parent_pair = _pair_rows(store, 1)
    assert parent_pair and all(semantic_summary_chunks.META_KEY not in json.loads(row["meta"])
                               for row in parent_pair)
    _bump_with_a_two_hour_window(monkeypatch)
    _settle(store, cfg)
    payload = json.loads(_job(store)["payload"])
    assert _job(store)["state"] == "pending" and sorted(payload["targets"]) == [1, 2, 3]
    # listed once for the whole thread, though only one reply was adopted
    assert payload["summary_redo_targets"] == [2, 3]

    _drain(store, cfg)
    assert _job(store)["state"] == "done"
    assert _pair_rows(store, 1) == parent_pair      # nothing written over the parent
    for mid in (2, 3):
        newest = [row for row in _pair_rows(store, mid) if row["kind"] == "semantic_summary"][-1]
        assert json.loads(newest["meta"])[semantic_summary_chunks.META_KEY] == 2
    # the kept parent is not queued again
    _settle(store, cfg)
    assert _job(store)["state"] == "done"


@pytest.mark.parametrize("redone_before", [True, False])
def test_returning_to_an_earlier_model_keeps_the_older_parents_summary(store, monkeypatch, redone_before):
    """Model A -> B -> A: re-binding the waiting job redoes what the bulk pass would, not the older parent."""
    import semantic_transport
    from semantic_testkit import _FakeJev, _llm
    model, calls = ["synthetic-a"], []
    monkeypatch.setattr(semantic_transport, "llm_conf",
                        lambda cfg=None: ("http://127.0.0.1:9/v1/chat/completions", model[0]))

    def llm(prompt, *args, **kwargs):
        calls.append(prompt)
        return _llm(prompt)

    def drained():
        import time
        for _ in range(3):
            drain.run_due(store, cfg, {"errors": []}, time.monotonic() + 300, jev_client=_FakeJev(), llm_fn=llm)
        assert _job(store)["state"] == "done"

    cfg = _cfg(loop_mode="off")
    monkeypatch.setattr(semantic_summary_chunks, "SUMMARY_MEANING_GENERATION", 1)
    _thread_with_an_older_parent(store, cfg)
    parent_pair = _pair_rows(store, 1)
    _bump_with_a_two_hour_window(monkeypatch)
    _settle(store, cfg)
    if redone_before:
        drained()
        calls.clear()
    model[0] = "synthetic-b"
    _settle(store, cfg)
    assert _job(store)["state"] == "pending" and json.loads(_job(store)["payload"])["summary_redo_targets"] == [1, 2, 3]
    model[0] = "synthetic-a"
    if not redone_before:
        _settle(store, cfg)     # the bulk pass meets the waiting job first
    drained()
    assert json.loads(_job(store)["payload"])["summary_redo_targets"] == [2, 3]
    assert _pair_rows(store, 1) == parent_pair
    assert bool(calls) is not redone_before


def test_a_skipped_parent_whose_receipt_no_longer_verifies_is_regenerated(store, monkeypatch):
    """#1246: a recorded skip alone cannot authorize keeping the pair."""
    cfg = _cfg(loop_mode="off")
    monkeypatch.setattr(semantic_summary_chunks, "SUMMARY_MEANING_GENERATION", 1)
    _thread_with_an_older_parent(store, cfg, status="SKIPPED")
    _bump_with_a_two_hour_window(monkeypatch)
    _settle(store, cfg)
    assert json.loads(_job(store)["payload"])["summary_redo_targets"] == [2, 3]
    with store.db:
        store.db.execute("UPDATE artifacts SET meta=json_remove(meta,'$.code_checks') "
                         "WHERE message_id=1 AND kind='semantic_audit'")
    _drain(store, cfg)
    assert _job(store)["state"] == "done"
    parent = [r for r in _pair_rows(store, 1) if r["kind"] == "semantic_summary"]
    assert [semantic_summary_chunks.row_generation(json.loads(r["meta"])) for r in parent] == [1, 2]


def test_a_generation_only_replay_keeps_the_kept_posts_projections(store, monkeypatch):
    """The send gate needs a valid canonical projection to reuse a PASS pair:
    re-binding the job must not invalidate the projection of a post it keeps."""
    cfg = _cfg(loop_mode="off")
    monkeypatch.setattr(semantic_summary_chunks, "SUMMARY_MEANING_GENERATION", 1)
    _thread_with_an_older_parent(store, cfg)
    for mid in (1, 2, 3):
        store.artifact_add("canonical_projection", "{}", project_id=1, message_id=mid,
                           meta={VERSION_KEY: CURRENT_VERSION, "fingerprint": "synthetic"})
    _bump_with_a_two_hour_window(monkeypatch)
    _settle(store, cfg)
    assert json.loads(_job(store)["payload"])["summary_redo_targets"] == [2, 3]
    invalidated = dict(store.db.execute(
        "SELECT message_id,json_extract(meta,'$.invalidated') IS 1 FROM artifacts "
        "WHERE kind='canonical_projection' AND project_id=1").fetchall())
    assert invalidated == {1: 0, 2: 1, 3: 1}


def test_an_arrival_onto_a_narrowed_replay_redoes_every_target(store, monkeypatch):
    from semantic_testkit import _message
    cfg = _cfg(loop_mode="off")
    monkeypatch.setattr(semantic_summary_chunks, "SUMMARY_MEANING_GENERATION", 1)
    _evaluated(store, cfg, "history_import")
    monkeypatch.setattr(semantic_summary_chunks, "SUMMARY_MEANING_GENERATION", 2)
    _settle(store, cfg)
    assert json.loads(_job(store)["payload"])["summary_redo_targets"] == [1]
    store.save_messages([_message(2, parent=1, body="合成の新着返信です。")], project_id=1,
                        semantic=True, notify={"source": "unread"})
    payload = json.loads(_job(store)["payload"])
    assert "summary_redo_targets" not in payload and sorted(payload["targets"]) == [1, 2]


def test_a_later_slice_without_its_own_posts_keeps_the_narrowed_list():
    """A same-input slice whose post the thread's list already names must not
    widen the replay to every target by dropping that list."""
    from ledger_semantic_sources import _SeedIntent
    intent = _SeedIntent.from_origin(1, {"source": "inference_reprocess", "inference_generation": "g2"},
                                     ["legacy_summary_generation"])
    assert intent.summary_redo is None
    previous = {"targets": [1, 2, 3], "summary_redo_targets": [2, 3]}
    payload = dict(previous)
    intent.apply_replay(payload, previous=previous, restrict=True)
    assert payload["summary_redo_targets"] == [2, 3]
    # without restrict (an arrival or a changed input) every target is redone
    payload = dict(previous)
    intent.apply_replay(payload, previous=previous, restrict=False)
    assert "summary_redo_targets" not in payload
    # a new input (previous=None) with no list of its own redoes every target
    payload = dict(previous)
    intent.apply_replay(payload, previous=None, restrict=True)
    assert "summary_redo_targets" not in payload
