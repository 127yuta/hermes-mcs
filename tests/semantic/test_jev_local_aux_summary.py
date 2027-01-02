"""Patient scan inputs follow the same verified automatic judgment as notices."""
from contextlib import closing
import json
from unittest.mock import patch

from ledger import Ledger
import mcs_queries
from patient_context_plan import source_signature
import semantic_policy as policy
import semantic_render
from semantic_testkit import _cfg
import semantic_transport
from test_jev_local_read import _record, _summary, _thread


def test_patient_context_binds_verified_automatic_local_summary(tmp_path):
    cfg = {**_cfg("enforce", project_ids=[1], budget=0), "local_llm": {"model": "synthetic-judge"}}
    with closing(Ledger(str(tmp_path / "ledger.db"))) as ledger, semantic_transport.config_model_scope(cfg), \
            patch.object(policy, "runtime_key_present", return_value=False):
        db = ledger.db
        bundle = _thread(ledger)
        base, errors = policy.runtime_config(cfg)
        assert not errors
        local = policy.local_fallback_policy(cfg, base, "daily_budget")

        def source(settings=cfg, *, hydrate=True):
            return mcs_queries.patient_context_source(db, 1, 1, cfg=settings, hydrate=hydrate)

        before = source()
        _record(ledger, bundle, 1, local)
        summary = _summary(ledger, bundle, 1, local)
        assert "合成の要約" in semantic_render.semantic_summary_block(db, bundle["members"][0], cfg)
        saved = ledger.artifacts(policy.KIND_SUMMARY, message_id=1)[-1]
        text = json.dumps(summary, ensure_ascii=False, sort_keys=True)
        full = source()
        assert full["derived_summaries"] == [
            {"kind": "semantic_summary", "artifact_id": saved["artifact_id"], "text": text}]
        shallow = source(hydrate=False)
        assert shallow["derived_summaries"] == []
        assert shallow["derived_summary_chars"] == full["derived_summary_chars"] == len(text)
        assert source_signature(shallow) == source_signature(full) != source_signature(before)

        for judge in ("local", "jev"):
            pinned = {**cfg, "semantic": {**cfg["semantic"], "judge": judge}}
            assert source(pinned)["derived_summaries"] == []
        for mutation in (
            "UPDATE patients SET fetch_reason='access_revoked' WHERE project_id=1",
            "UPDATE messages SET body_text='合成の改訂',content_hash='changed' WHERE message_id=1",
            "UPDATE artifacts SET model='other' WHERE kind='semantic_audit'",
            "UPDATE artifacts SET meta=json_remove(meta,'$.fallback_from_policy') WHERE kind='semantic_assess'",
        ):
            db.execute(mutation)
            assert source()["derived_summaries"] == [], mutation
            db.rollback()
        assert source()["derived_summaries"] == full["derived_summaries"]
