"""A confirmed report authorizes one re-extraction, without certifying the model's answer."""
import json

from adapters.common import envelopes
import extract_llm_runner as runner
from extract_testkit import _extract_artifact, _hash, _ledger, _message
import mcs_requests


def test_generation_upgrade_preserves_report_and_receipt_without_replaying_them(tmp_path, monkeypatch):
    ledger = _ledger(tmp_path)
    try:
        ledger.save_messages([_message(body="服薬管理: 家族が薬を保管しています。咳あり。")])
        original = _extract_artifact(ledger, 1, {"summary": "初回の合成要約"}, _hash(ledger))
        ref = {"project_id": 1, "extract_ref": {"message_id": 1, "artifact_id": original}}
        request = envelopes.extract_feedback("synthetic-operator", ref, "summary", "要約の誤りを報告")
        assert mcs_requests.validate({**request, "summary": "手入力の合成要約"}) == "unknown_field"
        receipt = mcs_requests.apply_command(ledger, request, cfg={})
        assert receipt["outcome"] == "applied"
        report, = ledger.artifacts("extract_feedback_v1", message_id=1)
        answers = iter(("報告後の合成回答", "世代更新後の合成回答"))
        monkeypatch.setattr(runner, "llm_extract", lambda *args, **kwargs: {"summary": next(answers)})

        def run():
            return runner.run_pending(ledger, limit=1, budget_s=15, allow_cloud=False)

        assert run()["done"] == 1
        fixed, = ledger.artifacts("extract_llm", message_id=1)
        meta = json.loads(fixed["meta"])
        assert meta["human_fix"] == {"feedback_id": report["artifact_id"], "applied": True}
        assert run()["selected"] == 0
        with ledger.db:
            ledger.db.execute("UPDATE artifacts SET meta=json_set(meta,'$.extract_version',?) "
                              "WHERE artifact_id=?", (meta["extract_version"] - 1, fixed["artifact_id"]))

        assert run()["done"] == 1
        upgraded, = ledger.artifacts("extract_llm", message_id=1)
        assert json.loads(upgraded["content"])["summary"] == "世代更新後の合成回答"
        assert "human_fix" not in json.loads(upgraded["meta"])
        assert mcs_requests.apply_command(ledger, request, cfg={}) == receipt
        assert ledger.artifacts("extract_feedback_v1", message_id=1) == [report]
        assert run()["selected"] == 0
    finally:
        ledger.close()
