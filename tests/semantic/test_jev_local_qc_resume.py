"""Automatic QC stays with one judge, one authorized patient and one question set."""
from contextlib import closing
import json
import time

import pytest

from extract_testkit import _hash, _ledger, _message, _v2_artifact
import semantic_drain
import semantic_qc
from semantic_testkit import _FakeJev, _cfg, _patient, _seeded
from test_local_jev import _local_judge_llm


def _seed(ledger):
    _patient(ledger)
    ledger.save_messages([_message(body="合成の観察記録。")])
    _v2_artifact(ledger, 1, _hash(ledger))


def _drain(ledger, llm, external, *, recovered=False, **settings):
    cfg = _cfg("assist", extract_qc="annotate", summary_mode="off", loop_mode="off",
               max_questions_per_request=1, budget=50 if recovered else 0, **settings)
    return semantic_drain.run_due(ledger, cfg, {"errors": []}, time.monotonic() + 300,
                                  jev_client=external, llm_fn=llm, max_jobs=1)


def test_unreadable_thread_blocks_automatic_local_analysis(tmp_path):
    with closing(_seeded(tmp_path)) as ledger:
        with ledger.db:
            ledger.db.execute("UPDATE patients SET fetch_state='forbidden',fetch_reason=NULL WHERE project_id=1")
        sent = []
        external = _FakeJev()

        def answer(prompt, **kwargs):
            sent.append(1)
            return _local_judge_llm(prompt, **kwargs)

        result = semantic_drain.run_due(ledger, _cfg("assist", budget=0), {"errors": []},
                                        time.monotonic() + 300, jev_client=external, llm_fn=answer)
        assert not sent and not external.requests_made
        assert not result["done"] and not ledger.artifacts("semantic_bundle")


@pytest.mark.parametrize("when", ["before", "between"])
def test_unreadable_patient_stops_local_qc_before_next_page(tmp_path, when):
    with closing(_ledger(tmp_path)) as ledger:
        _seed(ledger)
        sent = []

        def revoke():
            with ledger.db:
                ledger.db.execute("UPDATE patients SET fetch_state='forbidden',fetch_reason=NULL WHERE project_id=1")

        def answer(prompt, **kwargs):
            sent.append(1)
            revoke()
            return _local_judge_llm(prompt, **kwargs)

        if when == "before":
            revoke()
        external = _FakeJev()
        result = _drain(ledger, answer, external)
        assert not external.requests_made and len(sent) == int(when == "between")
        assert result["done"] == 0 and not ledger.artifacts("extract_qc")
        assert not ledger.artifacts("extract_qc_skipped")


def _interrupted_local_qc(tmp_path):
    external = _FakeJev()
    pages = []
    checkpoints = []

    def interrupted(prompt, **kwargs):
        questions = json.loads(prompt.rsplit("\nquestions:\n", 1)[1])
        pages.append(list(questions))
        if pages[-1] != pages[0]:
            [checkpoint] = ledger.artifacts(semantic_qc.QC_WAIT_KIND)
            checkpoints.append(list(json.loads(checkpoint["content"])["answers"]))
            raise TimeoutError
        return _local_judge_llm(prompt, **kwargs)

    with closing(_ledger(tmp_path)) as ledger:
        _seed(ledger)
        result = _drain(ledger, interrupted, external)
        assert result["done"] == 0 and not ledger.artifacts("extract_qc")
        assert len(pages) >= 2 and pages[0] != pages[1]
        assert checkpoints == [pages[0]] * (len(pages) - 1)
        [wait] = ledger.artifacts(semantic_qc.QC_WAIT_KIND)
        assert list(json.loads(wait["content"])["answers"]) == pages[0]
        assert json.loads(wait["meta"])["fallback_from_policy"]
        with ledger.db:
            ledger.db.execute("UPDATE fetch_jobs SET next_try=0 WHERE kind='extract_qc'")
    return pages, external


def test_local_qc_finishes_only_unanswered_questions_after_jev_recovers(tmp_path):
    pages, external = _interrupted_local_qc(tmp_path)
    sent = []

    def resumed(prompt, **kwargs):
        questions = json.loads(prompt.rsplit("\nquestions:\n", 1)[1])
        sent.append(list(questions))
        return _local_judge_llm(prompt, **kwargs)

    with closing(_ledger(tmp_path)) as ledger:
        result = _drain(ledger, resumed, external, recovered=True)
        assert result["done"] == 1 and sent == [pages[1]] and not external.requests_made
        [qc] = ledger.artifacts("extract_qc")
        assert json.loads(qc["meta"])["qc"] == "done"
        assert json.loads(qc["content"])["items"][0]["noul"] == 0.9
        assert not ledger.artifacts(semantic_qc.QC_WAIT_KIND)


@pytest.mark.parametrize("change", ["judge", "questions", "answer", "model", "owner"])
def test_partial_local_qc_never_changes_owner_or_accepts_altered_wait(tmp_path, change):
    pages, external = _interrupted_local_qc(tmp_path)
    with closing(_ledger(tmp_path)) as ledger:
        [wait] = ledger.artifacts(semantic_qc.QC_WAIT_KIND)
        content, meta = json.loads(wait["content"]), json.loads(wait["meta"])
        model = wait["model"]
        if change == "answer":
            content["answers"][pages[0][0]]["noul"] = 0.01
        elif change == "questions":
            meta["questions"] = "a" * 64
        elif change == "owner":
            del meta["fallback_from_policy"]
        elif change == "model":
            model = "local-jev/other"
        with ledger.db:
            ledger.db.execute("UPDATE artifacts SET content=?,meta=?,model=? WHERE artifact_id=?",
                              (json.dumps(content), json.dumps(meta), model, wait["artifact_id"]))
        settings = {"judge": "jev"} if change == "judge" else {}
        sent = []
        result = _drain(ledger, lambda *a, **k: sent.append(1), external, recovered=True, **settings)
        assert not sent and not external.requests_made and not result["done"]
        assert not ledger.artifacts("extract_qc") and not ledger.artifacts("extract_qc_skipped")
        assert [r["artifact_id"] for r in ledger.artifacts(semantic_qc.QC_WAIT_KIND)] == [wait["artifact_id"]]
