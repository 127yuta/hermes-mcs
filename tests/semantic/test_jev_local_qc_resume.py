"""Automatic QC stays with one judge, one authorized patient and one question set."""
from contextlib import closing
import time

import pytest

from extract_testkit import _hash, _ledger, _message, _v2_artifact
import semantic_drain
from semantic_testkit import _FakeJev, _cfg, _patient, _seeded
from test_local_jev import _local_judge_llm


def _seed(ledger):
    _patient(ledger)
    ledger.save_messages([_message(body="合成の観察記録。")])
    _v2_artifact(ledger, 1, _hash(ledger))


def _drain(ledger, llm, external, *, recovered=False):
    cfg = _cfg("assist", extract_qc="annotate", summary_mode="off", loop_mode="off",
               max_questions_per_request=1, budget=50 if recovered else 0)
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
