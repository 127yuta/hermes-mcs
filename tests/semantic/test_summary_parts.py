"""Generation-2 summaries are asked in bounded parts and joined by code (synthetic only)."""
import json
import re
from types import SimpleNamespace

import pytest

import semantic_job_summary
import semantic_llm
import semantic_store
import semantic_summary_chunks as chunks
import semantic_transport
from semantic_testkit import _seeded

_BRIEF = re.compile(r"^(\d+)\. \[", re.M)


@pytest.fixture(autouse=True)
def _full_slot(monkeypatch):
    """No smaller live slot reported by another test lowers the output room here."""
    import local_llm
    monkeypatch.setattr(local_llm, "_SLOT_CTX_SEEN", None)


def _facts(count, drugs=None):
    drugs = drugs or {}
    return [{"fact_id": f"f{i}", "kind": "medication_event", "status": "planned",
             "polarity": "affirmed", "statement": f"合成の事実{i}",
             "evidence_refs": [f"ev{i}"], **({"drug_ref": drugs[i]} if i in drugs else {})}
            for i in range(count)]


def _numbers(prompt):
    brief = prompt.split("事実候補(番号付き):\n", 1)[1].split("\n命題評価(参考):", 1)[0]
    return [int(n) for n in _BRIEF.findall(brief)]


def _answer(numbers, extra_ref=None):
    return json.dumps({"claims": [
        {"section": "medication", "text": f"合成の要約{n}", "claim_kind": "reported_fact",
         "fact_refs": [n] + ([extra_ref] if extra_ref is not None else []),
         "status": "planned", "polarity": "affirmed"} for n in numbers],
        "limitations": ["合成の未記載"]}, ensure_ascii=False)


def _bundle(tmp_path):
    db = _seeded(tmp_path)
    return db, semantic_store.thread_bundle(db.db, 1, 1, [1])


def _no_failure(monkeypatch):
    # every global failure write below is restored after the test
    monkeypatch.setattr(semantic_transport, "_LLM_FAILURE", None)
    monkeypatch.setattr(semantic_transport, "_LLM_FAILURE_DETAIL", None)
    monkeypatch.setattr(semantic_transport, "_LLM_FAILURE_SEQ", 0)


def test_parts_are_deterministic_cover_every_fact_once_and_keep_a_drug_together():
    drugs = {i: "合成薬A" for i in (1, 6, 13, 15)}
    facts = _facts(20, drugs)
    parts = chunks.plan_parts(facts, 14)
    assert parts == chunks.plan_parts(facts, 14)
    assert sorted(i for part in parts for i in part) == list(range(20))
    assert all(len(part) <= 14 for part in parts)
    assert sum(set(drugs) <= set(part) for part in parts) == 1
    assert chunks.plan_parts([], 14) == [[]]
    assert chunks.split_part(list(range(14))) == [list(range(7)), list(range(7, 14))]
    assert chunks.split_part(list(range(20)), 6) == [[0, 1, 2, 3, 4, 5], [6, 7, 8, 9, 10, 11],
                                                    [12, 13, 14, 15, 16, 17], [18, 19]]


def test_facts_per_part_follows_the_output_ceiling():
    assert chunks.facts_per_part(2048) == 14
    assert chunks.facts_per_part(8192) == 67
    assert chunks.facts_per_part(1) == 1


def test_part_schema_enumerates_only_its_own_numbers_with_bounded_sizes():
    schema = chunks.part_schema([3, 4], semantic_llm.CLAIM_SECTIONS, semantic_llm.CLAIM_KINDS,
                                semantic_llm.FACT_STATUSES, semantic_llm.POLARITIES)
    claims = schema["properties"]["claims"]
    item = claims["items"]["properties"]
    assert claims["maxItems"] == 2 + chunks.CLAIMS_EXTRA
    assert item["fact_refs"]["items"]["enum"] == [3, 4]
    assert item["fact_refs"]["maxItems"] == chunks.CLAIM_REFS_MAX
    assert item["text"]["maxLength"] == chunks.CLAIM_TEXT_MAX
    assert item["section"]["enum"] == list(semantic_llm.CLAIM_SECTIONS)
    assert schema["properties"]["limitations"]["maxItems"] == chunks.LIMITATIONS_MAX
    assert schema["properties"]["limitations"]["items"]["maxLength"] == chunks.LIMITATION_TEXT_MAX
    # no uniqueItems or minItems (the grammar must stay closable)
    assert "uniqueItems" not in json.dumps(schema) and "minItems" not in json.dumps(schema)
    empty = chunks.part_schema([], semantic_llm.CLAIM_SECTIONS, semantic_llm.CLAIM_KINDS,
                               semantic_llm.FACT_STATUSES, semantic_llm.POLARITIES)
    assert empty["properties"]["claims"]["items"]["properties"]["fact_refs"]["maxItems"] == 0


def test_answer_at_bound_reads_only_an_exact_bound_as_cut():
    part = [0, 1]
    claim = {"text": "短い", "fact_refs": [0]}
    assert not chunks.answer_at_bound([claim, claim], [], part)
    assert chunks.answer_at_bound([claim] * (len(part) + chunks.CLAIMS_EXTRA), [], part)
    assert chunks.answer_at_bound([{"text": "あ" * chunks.CLAIM_TEXT_MAX, "fact_refs": [0]}], [], part)
    assert chunks.answer_at_bound([{"text": "短い", "fact_refs": [0] * chunks.CLAIM_REFS_MAX}], [], part)
    assert chunks.answer_at_bound([claim], ["あ" * chunks.LIMITATION_TEXT_MAX], part)
    # a part that cannot be split keeps its whole claims at the count bound
    assert not chunks.answer_at_bound([claim] * (1 + chunks.CLAIMS_EXTRA), [], [0])
    assert not chunks.answer_at_bound([claim] * chunks.CLAIMS_EXTRA, [], [])
    assert chunks.answer_at_bound([{"text": "あ" * chunks.CLAIM_TEXT_MAX, "fact_refs": [0]}], [], [0])
    # the limitations count is exempt, and a longer value is not a grammar cut
    assert not chunks.answer_at_bound([claim], ["注記"] * chunks.LIMITATIONS_MAX, part)
    assert not chunks.answer_at_bound([{"text": "あ" * (chunks.CLAIM_TEXT_MAX + 1)}], [], part)


def test_many_facts_are_asked_in_parts_and_joined(tmp_path):
    db, bundle = _bundle(tmp_path)
    try:
        facts = _facts(30)
        sent = []

        def llm(prompt, max_tokens=None):
            numbers = _numbers(prompt)
            sent.append((prompt, max_tokens, numbers))
            # each part also cites a number of another part: it is dropped
            other = 0 if numbers[0] != 0 else 29
            return _answer(numbers, extra_ref=other)

        summary = semantic_llm.summarize(llm, bundle, 1, facts, {})
        assert [numbers for _p, _t, numbers in sent] == [list(range(14)), list(range(14, 28)), [28, 29]]
        for prompt, tokens, numbers in sent:
            assert prompt.startswith(chunks.SUMMARY_SYSTEM)
            assert 0 < tokens <= semantic_transport.LLM_SUMMARY_MAX_TOKENS
            assert "全30件の一部" in prompt
        claims = summary["claims"]
        assert [c["claim_id"] for c in claims] == [f"claim_1_{i}" for i in range(30)]
        assert [c["fact_refs"] for c in claims] == [[i] for i in range(30)]
        assert [c["evidence_refs"] for c in claims] == [[f"ev{i}"] for i in range(30)]
        assert summary["limitations"] == ["合成の未記載"]
        assert not summary.get("_output_overlong") and not summary.get("_input_oversize")
    finally:
        db.close()


@pytest.mark.parametrize("status", [400, 404, 422])
@pytest.mark.parametrize("case", [
    "split", "single", "other", "empty", "model_name", "minute", "rate_code", "length", "window", "comma",
    "quota_detail", "context_window", "model_code", "quota_prefix", "window_prefix",
])
def test_local_summary_splits_only_context_refusals(tmp_path, monkeypatch, status, case):
    import local_llm
    _no_failure(monkeypatch)
    monkeypatch.setattr(local_llm, "admission_enabled", lambda: False)
    monkeypatch.setattr(semantic_transport, "_SUMMARY_FMT_CACHE", {})
    monkeypatch.setattr(semantic_transport, "_FMT_PATH", str(tmp_path / "formats.json"))
    monkeypatch.setattr(semantic_transport, "_LONG_PATH", str(tmp_path / "long.json"))
    sent = []

    def send(endpoint, method, body, timeout, deadline=None):
        numbers = _numbers(body["messages"][-1]["content"])
        sent.append(numbers)
        if case == "empty":
            return status, {}, b""
        if case in ("rate_code", "model_code"):
            error = ({"code": "rate_limit_exceeded", "message": "rate limit for structured output"}
                     if case == "rate_code" else {"code": "model_not_found"})
            return status, {}, json.dumps({"error": error}).encode()
        if case in ("single", "other", "model_name", "minute", "quota_detail", "quota_prefix") or len(numbers) > 1:
            messages = {
                "other": "unrelated",
                "model_name": "model name is too long",
                "minute": "input token count exceeds maximum of 60000 tokens per minute",
                "length": "total input length (10000 tokens) exceeds the maximum allowed length (8192 tokens)",
                "window": "The input (10000 tokens) is too long for this context window (8192 tokens).",
                "comma": "This model's maximum context length is 8,192 tokens",
                "quota_detail": "You exceeded your current quota. The request used structured output.",
                "quota_prefix": "Your structured output request was rejected because you exceeded your current quota.",
                "window_prefix": "The request used structured output. The maximum context window is 8,192 tokens. "
                                 "However, you requested 10,000 tokens.",
                "context_window": "This model's maximum context window is 8,192 tokens. "
                                  "However, you requested 10,000 tokens.",
            }
            error = {"message": messages[case]} if case in messages else {"code": "context_length_exceeded"}
            return status, {}, json.dumps({"error": error}).encode()
        return 200, {}, json.dumps({"choices": [{
            "message": {"content": _answer(numbers)}, "finish_reason": "stop"}]}).encode()

    monkeypatch.setattr(local_llm, "bounded_request", send)
    db, bundle = _bundle(tmp_path)
    try:
        with semantic_transport.inference_targets():
            semantic_transport.set_inference_target(1, "summary")
            summary = semantic_llm.summarize(
                semantic_transport.llm_chat, bundle, 1, _facts(1 if case == "single" else 2), {})
        if case in ("model_name", "minute", "rate_code", "quota_detail", "model_code", "quota_prefix"):
            assert sent == [[0, 1]]
            assert summary is None and semantic_transport.last_llm_failure() == "http_status"
            assert not semantic_transport._format_marks()
            assert not semantic_transport._SUMMARY_FMT_CACHE
        elif case in ("other", "empty"):
            assert sent == [[0, 1]] * 3 + ([[0]] if status == 400 else [])
            if status == 400:
                assert summary["_input_oversize"] is True and summary["claims"] == []
            else:
                assert summary is None and semantic_transport.last_llm_failure() == "http_status"
            assert len(semantic_transport._format_marks()) == 1
        elif case == "single":
            assert not semantic_transport._format_marks()
            assert sent == [[0]]
            assert summary["_input_oversize"] is True and summary["claims"] == []
        else:
            assert not semantic_transport._format_marks()
            assert sent == [[0, 1], [0], [1]]
            assert [claim["fact_refs"] for claim in summary["claims"]] == [[0], [1]]
    finally:
        db.close()


def test_one_part_holding_every_fact_is_labelled_whole(tmp_path):
    db, bundle = _bundle(tmp_path)
    try:
        sent = []

        def llm(prompt, max_tokens=None):
            sent.append(prompt)
            return _answer(_numbers(prompt))

        semantic_llm.summarize(llm, bundle, 1, _facts(3), {})
        assert len(sent) == 1 and "回: 1/1\n" in sent[0]
        assert "要約器" in sent[0] and "対象投稿:\n<<<\n" in sent[0]
    finally:
        db.close()


def test_a_quantity_in_the_evidence_quote_is_shown_with_its_candidate():
    facts = _facts(2)
    facts[0]["_evidence"] = {"quote": "合成薬を5mgに変更"}
    brief = semantic_llm._facts_brief(facts, [0, 1])
    assert brief.splitlines()[0].startswith("0. [medication_event/planned/affirmed]")
    assert "   数量表記: 5mg" in brief.splitlines()
    assert len(brief.splitlines()) == 3


def test_a_cut_part_is_halved_and_only_one_overflowing_fact_fails(tmp_path, monkeypatch):
    _no_failure(monkeypatch)
    db, bundle = _bundle(tmp_path)
    try:
        sizes = []

        def llm(prompt, max_tokens=None):
            numbers = _numbers(prompt)
            sizes.append(len(numbers))
            if len(numbers) > 7:
                semantic_transport._failed("length_stop", {"backend": "local"})
                return None
            return _answer(numbers)

        summary = semantic_llm.summarize(llm, bundle, 1, _facts(14), {})
        assert sizes == [14, 7, 7]
        assert [c["fact_refs"] for c in summary["claims"]] == [[i] for i in range(14)]

        sizes.clear()

        def always_cut(prompt, max_tokens=None):
            sizes.append(len(_numbers(prompt)))
            semantic_transport._failed("length_stop", {"backend": "local"})
            return None

        error = {}
        assert semantic_llm.summarize(always_cut, bundle, 1, _facts(2), {}, return_reason=True,
                                      error_out=error) == (None, "model")
        assert sizes == [2, 1]
        # one overflowing candidate keeps the single-request contract: a model
        # failure with its length code, which _obtain_summary turns into the stub
        assert error["code"] == "json_object_invalid" and error["llm_failure"] == "length_stop"
        assert semantic_job_summary._output_overlong_failure(
            {**error, "llm_failure_detail": {"backend": "local", "length_level": 2}})
    finally:
        db.close()


def test_an_answer_at_its_schema_bound_is_split_not_taken(tmp_path):
    db, bundle = _bundle(tmp_path)
    try:
        sizes = []

        def llm(prompt, max_tokens=None):
            numbers = _numbers(prompt)
            sizes.append(len(numbers))
            if len(numbers) > 1:
                # as many claims as the bound allows: the grammar may have cut it
                return _answer(numbers + numbers[:chunks.CLAIMS_EXTRA])
            return _answer(numbers)

        summary = semantic_llm.summarize(llm, bundle, 1, _facts(2), {})
        assert sizes == [2, 1, 1]
        assert [c["fact_refs"] for c in summary["claims"]] == [[0], [1]]
    finally:
        db.close()


def test_answered_parts_are_kept_across_a_deadline(tmp_path, monkeypatch):
    db, bundle = _bundle(tmp_path)
    try:
        clock = [0.0]
        monkeypatch.setattr(semantic_llm, "time", SimpleNamespace(monotonic=lambda: clock[0]))
        store = chunks.PartStore(db, 1, 1, "synthetic-fp", "synthetic-policy",
                                 bundle["members"][0]["revision"])
        facts = _facts(20)
        sent = []

        def llm(prompt, max_tokens=None):
            sent.append(_numbers(prompt))
            semantic_transport._record_inference("local")
            clock[0] = 100.0           # the job deadline passes during the first part
            return _answer(sent[-1])

        assert semantic_llm.summarize(llm, bundle, 1, facts, {}, deadline=50.0,
                                      return_reason=True, part_store=store) == (None, "deadline")
        assert sent == [list(range(14))]
        rows = db.artifacts(chunks.KIND_SUMMARY_CHUNK, message_id=1)
        assert len(rows) == 1
        assert json.loads(rows[0]["meta"])[chunks.META_KEY] == chunks.SUMMARY_MEANING_GENERATION

        clock[0] = 0.0
        sent.clear()
        with semantic_transport.trace_inference() as observed:
            summary = semantic_llm.summarize(llm, bundle, 1, facts, {}, deadline=500.0,
                                             part_store=store)
        assert sent == [list(range(14, 20))]          # only the part not yet answered
        assert [c["fact_refs"] for c in summary["claims"]] == [[i] for i in range(20)]
        assert observed == ["local", "local"]         # the stored part's producer is kept
        # another input (fingerprint) never reuses the stored part
        other = chunks.PartStore(db, 1, 1, "other-fp", "synthetic-policy",
                                 bundle["members"][0]["revision"])
        sent.clear()
        semantic_llm.summarize(llm, bundle, 1, facts, {}, deadline=500.0, part_store=other)
        assert sent == [list(range(14)), list(range(14, 20))]
    finally:
        db.close()


def test_a_cloud_producer_sizes_parts_by_its_own_ceiling(tmp_path, monkeypatch):
    db, bundle = _bundle(tmp_path)
    try:
        provider = SimpleNamespace(selection={"provider": "anthropic", "max_tokens": 8192},
                                   model="synthetic-cloud")
        token = semantic_transport._job_model.set(provider)
        sent = []

        def llm(prompt, max_tokens=None):
            sent.append((len(_numbers(prompt)), max_tokens))
            return _answer(_numbers(prompt))

        try:
            summary = semantic_llm.summarize(llm, bundle, 1, _facts(70), {})
        finally:
            semantic_transport._job_model.reset(token)
        assert sent == [(67, 8192), (3, 8192)]
        assert len(summary["claims"]) == 70
    finally:
        db.close()


def test_the_fixed_instruction_goes_as_the_leading_system_message(monkeypatch, tmp_path):
    import local_llm
    bodies = []
    monkeypatch.setattr(local_llm, "admission_enabled", lambda: False)
    monkeypatch.setattr(semantic_transport, "_FMT_PATH", str(tmp_path / "format.json"))
    monkeypatch.setattr(semantic_transport, "_LONG_PATH", str(tmp_path / "long.json"))
    monkeypatch.setattr(semantic_transport, "_SUMMARY_FMT_CACHE", {})
    answer = '{"claims":[],"limitations":[]}'

    def send(endpoint, method, body, timeout, deadline=None):
        bodies.append(body)
        return 200, {}, json.dumps({"choices": [{"message": {"content": answer},
                                                 "finish_reason": "stop"}]}).encode()
    monkeypatch.setattr(local_llm, "bounded_request", send)
    schema = chunks.part_schema([0], semantic_llm.CLAIM_SECTIONS, semantic_llm.CLAIM_KINDS,
                                semantic_llm.FACT_STATUSES, semantic_llm.POLARITIES)
    part = "回: 1/1\n合成の可変部"

    with semantic_transport.inference_targets(generation=1):
        semantic_transport.set_inference_target(1, "summary")
        with semantic_transport.summary_request(system=chunks.SUMMARY_SYSTEM, schema=schema):
            assert semantic_transport.llm_chat(chunks.SUMMARY_SYSTEM + part, timeout=900,
                                               max_tokens=1000) == answer
    assert len(bodies) == 1
    messages = bodies[0]["messages"]
    assert messages[0] == {"role": "system", "content": chunks.SUMMARY_SYSTEM}
    assert messages[-1] == {"role": "user", "content": part}
    assert bodies[0]["response_format"]["json_schema"]["schema"] == schema
    assert bodies[0]["max_tokens"] == 1000


def test_a_format_repair_re_asks_only_the_part_that_failed(tmp_path):
    db, bundle = _bundle(tmp_path)
    try:
        store = chunks.PartStore(db, 1, 1, "synthetic-fp", "synthetic-policy",
                                 bundle["members"][0]["revision"])
        facts = _facts(20)
        sent = []

        def llm(prompt, max_tokens=None):
            numbers = _numbers(prompt)
            sent.append((numbers, "前回" in prompt))
            if numbers[0] == 14 and "前回" not in prompt:
                return '{"claims": "not a list", "limitations": []}'
            return _answer(numbers)

        error = {}
        assert semantic_llm.summarize(llm, bundle, 1, facts, {}, return_reason=True, error_out=error,
                                      part_store=store) == (None, "model")
        assert error["code"] == "claims_not_list"
        sent.clear()
        summary = semantic_llm.summarize(llm, bundle, 1, facts, {}, format_repair=error["code"],
                                         part_store=store)
        assert sent == [(list(range(14, 20)), True)]
        assert [c["fact_refs"] for c in summary["claims"]] == [[i] for i in range(20)]
    finally:
        db.close()


def test_part_store_ignores_chunks_from_other_modes_or_completed_attempts(tmp_path):
    db, bundle = _bundle(tmp_path)
    try:
        rev = bundle["members"][0]["revision"]
        shadow = chunks.PartStore(db, 1, 1, "synthetic-fp", "synthetic-policy", rev, publication_mode="shadow")
        enforce = chunks.PartStore(db, 1, 1, "synthetic-fp", "synthetic-policy", rev, publication_mode="enforce")
        shadow.save("part-1", [{"text": "合成"}], [], "local")
        assert shadow.load("part-1") is not None
        assert enforce.load("part-1") is None
        enforce.save("part-1", [{"text": "合成"}], [], "local")
        assert enforce.load("part-1") is not None
        db.artifact_add("semantic_summary", json.dumps({"claims": []}), project_id=1, message_id=1, meta={})
        assert enforce.load("part-1") is None
    finally:
        db.close()


def test_restored_cloud_parts_preserve_inference_requests_in_summary_receipt(tmp_path, monkeypatch):
    import cloud_policy
    import cloud_profile_contract
    import semantic_runtime
    from semantic_summary_stages import _summarize_observed, _summary_row_receipt
    db, bundle = _bundle(tmp_path)
    try:
        rev = bundle["members"][0]["revision"]
        store = chunks.PartStore(db, 1, 1, "synthetic-fp", "synthetic-policy", rev, publication_mode="shadow")
        facts = _facts(2)
        rid = "1" * 32
        aid = db.artifact_add("cloud_usage_reserve", "{}", project_id=1, message_id=1,
                              meta={"reservation_id": rid})
        monkeypatch.setattr(semantic_transport, "inference_generation", lambda: "generation")
        owner = chunks.summary_owner(db.db, bundle, 1, 1, "generation")
        assert owner is not None
        model = cloud_policy.PROVIDERS["anthropic"]
        reservation = dict(reservation_id=rid, project_id=1, message_id=1, owner=owner,
                           route="semantic_backlog", model=model, effort="medium")

        def evidence(conn, artifact_id):
            assert conn is db.db and artifact_id == aid
            return {"reservation": reservation}

        monkeypatch.setattr(cloud_policy, "reservation_evidence", evidence)
        expected = cloud_profile_contract.request_contract("anthropic", model, "medium")
        assert expected is not None
        monkeypatch.setattr(semantic_transport, "paid_answer_current", lambda contract: contract == expected)
        first_provider = SimpleNamespace(
            selection={"provider": "anthropic", "max_tokens": 8192},
            model="synthetic-cloud",
            completed_reservations=[{"reservation_id": rid}])
        token = semantic_transport._job_model.set(first_provider)
        try:
            def cloud_llm(prompt, max_tokens=None):
                reservation["logical_request_fp"] = chunks._request_fingerprint(prompt)
                semantic_transport._record_inference("anthropic")
                return _answer(_numbers(prompt))

            summary1, producer1 = _summarize_observed(cloud_llm, bundle, 1, facts, {}, part_store=store)
        finally:
            semantic_transport._job_model.reset(token)
        assert summary1 is not None and producer1["providers"] == ["anthropic"]
        assert _summary_row_receipt(producer1)["requests"] == [rid]

        # Next pass has a fresh provider with no new paid calls; all parts come from PartStore.
        resumed_provider = SimpleNamespace(
            selection={"provider": "anthropic", "max_tokens": 8192},
            model="synthetic-cloud",
            completed_reservations=[])
        token = semantic_transport._job_model.set(resumed_provider)
        try:
            def must_not_call(*_args, **_kwargs):
                raise AssertionError("cached part should have been restored")

            summary2, producer2 = _summarize_observed(must_not_call, bundle, 1, facts, {}, part_store=store)
            monkeypatch.setattr(semantic_transport, "paid_answer_current", lambda contract: None)
            with pytest.raises(semantic_runtime.LLMNotSent):
                _summarize_observed(must_not_call, bundle, 1, facts, {}, part_store=store)

            def unavailable(*args):
                raise ValueError("cloud_receipt_invalid")

            with monkeypatch.context() as held:
                held.setattr(cloud_policy, "reservation_evidence", unavailable)
                held.setattr(semantic_transport, "paid_answer_current", lambda contract: True)
                with pytest.raises(semantic_runtime.LLMNotSent):
                    _summarize_observed(must_not_call, bundle, 1, facts, {}, part_store=store)

            with monkeypatch.context() as held:
                held.setattr(semantic_transport, "paid_answer_current", lambda contract: True)
                held.setitem(reservation, "logical_request_fp", "f" * 64)
                with pytest.raises(semantic_runtime.LLMNotSent):
                    _summarize_observed(must_not_call, bundle, 1, facts, {}, part_store=store)

            changed = cloud_profile_contract.request_contract("anthropic", model, None)
            assert changed and changed != expected
            monkeypatch.setattr(semantic_transport, "paid_answer_current", lambda contract: contract == changed)
            for field in ("semantic_source", "semantic_generation", "semantic_phase", "semantic_target_id"):
                reservation["owner"] = {**owner, field: "other"}
                with pytest.raises(semantic_runtime.LLMNotSent):
                    _summarize_observed(must_not_call, bundle, 1, facts, {}, part_store=store)
            reservation["owner"] = owner
            calls = []

            def replacement(prompt, **kwargs):
                calls.append(prompt)
                return cloud_llm(prompt, **kwargs)

            _summarize_observed(replacement, bundle, 1, facts, {}, part_store=store)
            assert len(calls) == 1
        finally:
            semantic_transport._job_model.reset(token)
        assert summary2 is not None and producer2["providers"] == ["anthropic"]
        assert _summary_row_receipt(producer2)["requests"] == [rid]
    finally:
        db.close()


def test_recovered_length_split_does_not_leak_llm_failure_into_later_part_error(tmp_path, monkeypatch):
    _no_failure(monkeypatch)
    db, bundle = _bundle(tmp_path)
    try:
        seen = []

        def llm(prompt, max_tokens=None):
            numbers = _numbers(prompt)
            seen.append(len(numbers))
            if len(seen) == 1:
                semantic_transport._failed("length_stop", {"backend": "local", "length_level": 2})
                return None
            if len(seen) == 2:
                return _answer(numbers)
            return "not json"

        error = {}
        assert semantic_llm.summarize(
            llm, bundle, 1, _facts(14), {}, return_reason=True, error_out=error) == (None, "model")
        assert seen == [14, 7, 7]
        assert error["code"] == "json_object_invalid"
        assert "llm_failure" not in error and "llm_failure_detail" not in error
        assert not semantic_job_summary._output_overlong_failure(error)
    finally:
        db.close()
