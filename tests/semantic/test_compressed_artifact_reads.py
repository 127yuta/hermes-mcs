"""Stored analysis results read the same whether TEXT or compressed: no reanalysis, same hashes (fully synthetic)."""
import json
import time

import artifact_content
import mcs_util
import semantic_drain
import semantic_store
from semantic_testkit import _FakeJev, _cfg, _ledger, _llm, _message, _patient

COMPRESSED = ("semantic_facts", "semantic_extraction_chunk", "semantic_summary", "semantic_candidate",
              "semantic_drain_run")


def _scenario(tmp_path, monkeypatch, compressed):
    """A deferred job then its rerun, which must reuse every stored result (the deferral test's corpus)."""
    with monkeypatch.context() as patch:
        if compressed:
            # Every row of the five kinds is stored compressed, however small.
            patch.setattr(artifact_content, "ENCODE_KINDS", frozenset(COMPRESSED))
            patch.setattr(artifact_content, "MIN_TEXT_BYTES", 1)
            patch.setattr(artifact_content, "MAX_RATIO", float("inf"))
        else:
            # The baseline stores every row as TEXT whatever this version compresses by default.
            patch.setattr(artifact_content, "ENCODE_KINDS", frozenset())
        tmp_path.mkdir()
        db = _ledger(tmp_path)
        p = _patient(db)
        p.messages = [_message(1)]
        p.messages[0].replies = [_message(2, parent=1, body="別の本文")]
        db.save_patient(p, notify={"source": "unread"}, semantic=True)
        fixed = {"v": False}
        calls = {"bad": 0, "good": 0, "facts": 0}

        def llm(prompt):
            if "要約器" in prompt:
                target = prompt.split("対象投稿:\n<<<\n")[1].split("\n>>>")[0]
                if "別の本文" in target:
                    if not fixed["v"]:
                        return None
                    calls["good"] += 1
                    return _llm(prompt)
                calls["bad"] += 1
                return json.dumps({"claims": [{"section": "medication", "text": "無根拠の断定",
                                               "claim_kind": "reported_fact", "fact_refs": []}],
                                   "limitations": []})
            calls["facts"] += 1
            return _llm(prompt)

        outs = [semantic_drain.run_due(db, _cfg("enforce"), {"errors": []}, time.monotonic() + 300,
                                       jev_client=_FakeJev(), llm_fn=llm)]
        fixed["v"] = True
        db.db.execute("UPDATE fetch_jobs SET next_try=0 WHERE kind='semantic'")
        db.db.commit()
        outs.append(semantic_drain.run_due(db, _cfg("enforce"), {"errors": []}, time.monotonic() + 300,
                                           jev_client=_FakeJev(), llm_fn=llm))
        rows = db.db.execute("SELECT artifact_id,kind,message_id,typeof(content),content,meta FROM artifacts "
                             "ORDER BY artifact_id").fetchall()
        reads = {}
        summary_meta = json.loads(next(r["meta"] for r in reversed(rows) if r["kind"] == "semantic_summary"))
        fp, policy = summary_meta["fingerprint"], summary_meta["policy_fingerprint"]
        for kind in ("semantic_facts", "semantic_summary"):
            for mid in (1, 2):
                current = semantic_store.current_artifact(db.db, kind, mid, fp, None if kind == "semantic_facts"
                                                          else policy)
                reads[(kind, mid)] = None if current is None else mcs_util.payload_hash(current["content"])
        db.close()
    return outs, calls, rows, reads


def test_compressed_results_are_reused_exactly_like_text(tmp_path, monkeypatch):
    text = _scenario(tmp_path / "text", monkeypatch, False)
    packed = _scenario(tmp_path / "packed", monkeypatch, True)
    text_outs, text_calls, text_rows, text_reads = text
    outs, calls, rows, reads = packed
    # The rerun reuses the stored facts, summary and repair budget instead of asking the model again.
    assert calls == text_calls and calls["bad"] == 2
    assert [(o["done"], o["deferred"]) for o in outs] == [(o["done"], o["deferred"]) for o in text_outs]
    assert [(r["kind"], r["message_id"]) for r in rows] == [(r["kind"], r["message_id"]) for r in text_rows]
    assert reads == text_reads and any(value is not None for value in reads.values())
    stored = {r["kind"] for r in rows if r["typeof(content)"] == "blob"}
    assert {"semantic_facts", "semantic_summary", "semantic_drain_run"} <= stored
    assert all(r["typeof(content)"] == "blob" for r in rows if r["kind"] in COMPRESSED)
    assert not any(r["typeof(content)"] == "blob" for r in rows if r["kind"] not in COMPRESSED)
    for row, text_row in zip(rows, text_rows, strict=True):
        if row["kind"] in COMPRESSED:
            decoded = artifact_content.text(row["content"])
            assert isinstance(json.loads(decoded), dict)
            if row["kind"] != "semantic_drain_run":  # a run record holds its own timings
                assert decoded == text_row["content"]
    # Hashes recorded at write time still bind the decoded text.
    for row in rows:
        meta = json.loads(row["meta"])
        if row["kind"] == "semantic_audit" and meta.get("summary_artifact_id"):
            summary = next(r for r in rows if r["artifact_id"] == meta["summary_artifact_id"])
            assert meta["summary_hash"] == mcs_util.payload_hash(json.loads(artifact_content.text(summary["content"])))
