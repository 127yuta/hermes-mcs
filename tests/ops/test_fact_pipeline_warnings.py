"""Check fact-stage warnings and bound the work when v2 artifacts already exist."""
from contextlib import closing
import sqlite3

from setup_check_warnings import _fact_pipeline_warnings


def test_fact_warnings_keep_exact_counts_and_distinguish_publication():
    shadow = {"mode": "assist", "fact_source": "shadow"}
    canonical = {"mode": "assist", "fact_source": "canonical"}
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE artifacts(kind TEXT, meta TEXT)")
        db.executemany("INSERT INTO artifacts VALUES(?,?)", [
            ("extract_llm", None)] * 50 + [(b"extract_llm", None), ("semantic_facts_v4", None)])
        assert list(_fact_pipeline_warnings(db, shadow)) == []
        for count, meta in ((51, '{"invalidated":1}'), (52, "bad")):
            db.execute("INSERT INTO artifacts VALUES('extract_llm',?)", (meta,))
            missing_v2 = [
                "比較用の意味解析結果がありません。"
                f"{count}件のAI解析結果に対してsemantic_facts_v2は0件です。"
                "意味解析の実行が確認できません。意味解析の待機列と実行間隔を確認してください"]
            assert list(_fact_pipeline_warnings(db, shadow)) == missing_v2
            assert list(_fact_pipeline_warnings(db, canonical)) == missing_v2
        db.execute("INSERT INTO artifacts VALUES('semantic_facts_v2','bad')")
        assert list(_fact_pipeline_warnings(db, shadow)) == []
        assert list(_fact_pipeline_warnings(db, canonical)) == [
            "検証済み解析結果を採用する設定ですが、canonical_projection"
            "の生成結果が0件です。公開条件を満たしていない可能性があります。"
            "v4_diagnostic / semantic_auditで確認してください"]
        db.execute("INSERT INTO artifacts VALUES('canonical_projection',NULL)")
        assert list(_fact_pipeline_warnings(db, canonical)) == []


def test_fact_warnings_bound_the_indexed_read_and_skip_disabled_stages():
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE artifacts(kind TEXT)")
        db.execute("CREATE INDEX by_kind ON artifacts(kind)")
        db.executemany("INSERT INTO artifacts VALUES(?)", [
            ("extract_llm",), ("semantic_facts_v2",), ("canonical_projection",)] * 1000)
        db.commit()
        db.execute("PRAGMA query_only=ON")
        statements = []
        db.set_trace_callback(statements.append)
        # Allow ample room for indexed probes, but not a count of even one whole kind.
        db.set_progress_handler(lambda: 1, 1000)
        try:
            assert list(_fact_pipeline_warnings(db, {"mode": "off", "fact_source": "canonical"})) == []
            assert list(_fact_pipeline_warnings(db, {"mode": "assist", "fact_source": "legacy"})) == []
            assert not statements
            for source in ("shadow", "canonical"):
                assert list(_fact_pipeline_warnings(db, {"mode": "assist", "fact_source": source})) == []
                assert len(statements) == 1
                statements.clear()
        finally:
            db.set_progress_handler(None, 0)
            db.set_trace_callback(None)
