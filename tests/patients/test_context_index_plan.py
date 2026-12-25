"""Verify SQLite index selection and result equivalence for context-selection queries."""
import json

import extract_llm_context
import karte_summary_queries
import mcs_queries
import patient_context_plan as context_plan
import patient_context_refresh_sources as refresh_sources
import patient_context_refresh_state as refresh_state
from inference_version import CURRENT_VERSION, VERSION_KEY
from ledger import Ledger
from mcs_contract import Message, UnreadPatient


class _PlanCaptureDB:
    """Delegate sqlite3.Connection reads while recording EXPLAIN QUERY PLAN for SELECT queries."""

    def __init__(self, conn):
        self._conn = conn
        self.plans = []

    def execute(self, sql, parameters=()):
        stripped = sql.lstrip()
        if stripped.upper().startswith("SELECT"):
            plan = [r[3] for r in self._conn.execute("EXPLAIN QUERY PLAN " + sql, parameters).fetchall()]
            self.plans.append((sql, plan))
        return self._conn.execute(sql, parameters)

    def __getattr__(self, name):
        return getattr(self._conn, name)


def _seed_ledger(tmp_path):
    led = Ledger(str(tmp_path / "ledger.db"))
    led.save_patient(UnreadPatient(
        project_id=1, project_type="patient", patient_name="合成 患者A",
        disease="", station_name="", url="https://example.invalid/projects/1",
        karte_id=101,
    ))
    led.save_messages([
        Message(message_id=1, project_id=1, parent_id=None, sender_id=1, sender_name="合成 看護",
                sender_type="nurse", profession="看護師", organization="合成訪問看護",
                posted_at="2026-09-19T00:00:00+09:00", body_html="合成の親投稿",
                body_state="full", is_unread=False, reply_count=2),
        Message(message_id=2, project_id=1, parent_id=1, sender_id=2, sender_name="合成 医師",
                sender_type="doctor", profession="医師", organization="合成診療所",
                posted_at="2026-09-19T01:00:00+09:00", body_html="合成の返信1",
                body_state="full", is_unread=False, reply_count=0),
        Message(message_id=3, project_id=1, parent_id=1, sender_id=1, sender_name="合成 看護",
                sender_type="nurse", profession="看護師", organization="合成訪問看護",
                posted_at="2026-09-19T02:00:00+09:00", body_html="合成の返信2",
                body_state="full", is_unread=False, reply_count=0),
    ])
    # Populate unrelated artifact kinds for the same project so idx_artifacts_project
    # would scan many rows if misselected.
    with led.db:
        led.db.executemany(
            "INSERT INTO artifacts(kind,project_id,message_id,content,model,meta,created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (("semantic_assess", 1, None, "{}", "synthetic", "{}", 1789750000.0) for _ in range(50)),
        )
    return led


def _plans_for(capture, needle):
    return [plan for sql, plan in capture.plans if needle in sql]


def test_artifacts_queries_select_lookup_index_and_match_cardinality(tmp_path):
    led = _seed_ledger(tmp_path)
    try:
        cap = _PlanCaptureDB(led.db)

        # 0-row case
        assert karte_summary_queries.karte_summary_row(cap, 1) is None
        assert mcs_queries.paused(cap, 1) is False
        assert refresh_state._latest(cap, refresh_state.KIND, 1) == ({}, {})
        assert refresh_state._latest(cap, refresh_state.PROGRESS, 1) == ({}, {})
        assert refresh_state._overview_rows(cap, 1) == []
        assert refresh_state._published_version(cap, 1) is None
        assert list(mcs_queries.patient_context_sources(cap, 1, mid=0, hydrate=False)) == []

        # 1-row case
        k1 = led.artifact_add(
            "karte_summary",
            json.dumps({"comment": "サマリー1", "updated_at": "2026-09-19T00:00:00+09:00"}),
            project_id=1,
            meta={"karte_id": 101, "fetched_at": 100},
        )
        led.artifact_add(mcs_queries.SEMANTIC_CONTROL_KIND, "paused", project_id=1)
        p1 = led.artifact_add(
            refresh_state.PROGRESS,
            json.dumps({"step": 1}),
            project_id=1,
            meta={VERSION_KEY: CURRENT_VERSION},
        )
        o1 = led.artifact_add(
            refresh_state.KIND,
            json.dumps({"v": 1}),
            project_id=1,
            meta={VERSION_KEY: CURRENT_VERSION, "published": True},
        )
        assert karte_summary_queries.karte_summary_row(cap, 1)["artifact_id"] == k1
        assert mcs_queries.paused(cap, 1) is True
        assert refresh_state._latest(cap, refresh_state.KIND, 1)[0] == {"v": 1}
        assert refresh_state._latest(cap, refresh_state.PROGRESS, 1)[0] == {"step": 1}
        assert [row[0] for row in refresh_state._overview_rows(cap, 1)] == [o1]
        assert refresh_state._published_version(cap, 1) == max(p1, o1)
        karte_sources_1 = list(mcs_queries.patient_context_sources(cap, 1, mid=0, hydrate=False))
        assert [(s["source_artifact_id"], s["historical"]) for s in karte_sources_1] == [(k1, False)]

        # Multi-row case
        k2 = led.artifact_add(
            "karte_summary",
            json.dumps({"comment": "サマリー2", "updated_at": "2026-09-19T01:00:00+09:00"}),
            project_id=1,
            meta={"karte_id": 101, "fetched_at": 200},
        )
        k3 = led.artifact_add(
            "karte_summary",
            json.dumps({"comment": "サマリー3", "updated_at": "2026-09-19T02:00:00+09:00"}),
            project_id=1,
            meta={"karte_id": 101, "fetched_at": 300},
        )
        led.artifact_add(mcs_queries.SEMANTIC_CONTROL_KIND, "running", project_id=1)
        o2 = led.artifact_add(
            refresh_state.KIND,
            json.dumps({"v": 2}),
            project_id=1,
            meta={VERSION_KEY: CURRENT_VERSION, "published": False},
        )
        p2 = led.artifact_add(
            refresh_state.PROGRESS,
            json.dumps({"step": 2}),
            project_id=1,
            meta={VERSION_KEY: CURRENT_VERSION},
        )
        assert karte_summary_queries.karte_summary_row(cap, 1)["artifact_id"] == k3
        assert mcs_queries.paused(cap, 1) is False
        assert refresh_state._latest(cap, refresh_state.KIND, 1)[0] == {"v": 2}
        assert refresh_state._latest(cap, refresh_state.PROGRESS, 1)[0] == {"step": 2}
        assert [row[0] for row in refresh_state._overview_rows(cap, 1)] == [o2, o1]
        assert refresh_state._published_version(cap, 1) == p2
        karte_sources_3 = list(mcs_queries.patient_context_sources(cap, 1, mid=0, hydrate=False))
        assert [(s["source_artifact_id"], s["historical"]) for s in karte_sources_3] == [
            (k3, False), (k2, True), (k1, True),
        ]

        # _current_scans_snapshot plan check
        route = {"contract": refresh_state._contract(), "provider": None,
                 "local_model": "synthetic-local", "local_model_pinned": True}
        sources = list(mcs_queries.patient_context_sources(led.db, 1, hydrate=False))
        src0 = sources[0]
        led.artifact_add(
            refresh_state.SCAN,
            json.dumps({"complete": True, "audited": False, "cursor": 0}),
            project_id=1,
            message_id=src0["message_id"],
            model="synthetic-local",
            meta={
                VERSION_KEY: CURRENT_VERSION,
                "source_key": context_plan.source_key(src0),
                "source_sig": refresh_state._source_sig(src0),
                "contract": route["contract"],
                "model": "synthetic-local",
                "provenance": {"backend": "local", "model": "synthetic-local", "profile": None},
            },
        )
        cap.plans.clear()
        scans = refresh_sources._current_scans_snapshot(cap, 1, sources, route, check_quality=False)
        assert context_plan.source_key(src0) in scans
        scan_plans = _plans_for(cap, "FROM artifacts WHERE kind=? AND project_id=?")
        assert scan_plans
        for plan in scan_plans:
            joined = " ".join(plan)
            assert "idx_artifacts_lookup" in joined
            assert "idx_artifacts_project" not in joined

        # Verify all targeted artifacts queries use idx_artifacts_lookup, never idx_artifacts_project
        cap.plans.clear()
        karte_summary_queries.karte_summary_row(cap, 1)
        mcs_queries.paused(cap, 1)
        refresh_state._latest(cap, refresh_state.KIND, 1)
        refresh_state._overview_rows(cap, 1)
        refresh_state._published_version(cap, 1)
        list(mcs_queries.patient_context_sources(cap, 1, mid=0, hydrate=False))
        artifact_plans = [plan for sql, plan in cap.plans if "FROM artifacts" in sql]
        assert len(artifact_plans) >= 6
        for plan in artifact_plans:
            joined = " ".join(plan)
            assert "idx_artifacts_lookup" in joined, plan
            assert "idx_artifacts_project" not in joined, plan
    finally:
        led.close()


def test_thread_context_uses_thread_time_index(tmp_path):
    led = _seed_ledger(tmp_path)
    try:
        cap = _PlanCaptureDB(led.db)
        row = led.db.execute("SELECT * FROM messages WHERE message_id=3").fetchone()
        ctx = extract_llm_context._thread_context(cap, row)
        assert ctx is not None
        assert "合成の親投稿" in ctx and "合成の返信1" in ctx and "合成の返信2" not in ctx
        msg_plans = _plans_for(cap, "FROM messages")
        assert msg_plans
        joined = " ".join(msg_plans[0])
        assert "idx_messages_thread_time" in joined, msg_plans[0]
        assert "idx_messages_project_time" not in joined, msg_plans[0]
    finally:
        led.close()


def test_index_plan_and_equivalence_with_analyze_and_many_karte_summaries(tmp_path):
    """Both with and without ANALYZE (sqlite_stat1), queries select the composite indexes
    and match legacy SQL results 100% even with 500 karte_summary rows."""
    led = _seed_ledger(tmp_path)
    try:
        # Seed 500 karte_summary rows plus extra unrelated artifacts and multiple threads.
        with led.db:
            led.db.executemany(
                "INSERT INTO artifacts(kind,project_id,message_id,content,model,meta,created_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (
                    (
                        "karte_summary",
                        1,
                        None,
                        json.dumps(
                            {
                                "comment": f"合成サマリー{i}",
                                "updated_at": f"2026-09-19T{i // 60:02d}:{i % 60:02d}:00+09:00",
                            },
                            ensure_ascii=False,
                        ),
                        "synthetic",
                        json.dumps({"karte_id": 101, "fetched_at": 1000 + i}),
                        1789750000.0 + i,
                    )
                    for i in range(500)
                ),
            )
            led.db.executemany(
                "INSERT INTO artifacts(kind,project_id,message_id,content,model,meta,created_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (("semantic_assess", 1, None, "{}", "synthetic", "{}", 1789750000.0) for _ in range(500)),
            )
        led.artifact_add(mcs_queries.SEMANTIC_CONTROL_KIND, "running", project_id=1)
        led.artifact_add(
            refresh_state.PROGRESS,
            json.dumps({"step": 10}),
            project_id=1,
            meta={VERSION_KEY: CURRENT_VERSION},
        )
        led.artifact_add(
            refresh_state.KIND,
            json.dumps({"v": 10}),
            project_id=1,
            meta={VERSION_KEY: CURRENT_VERSION, "published": True},
        )
        # Add extra threads so idx_messages_thread_time selectivity is visible to ANALYZE.
        led.save_messages([
            Message(message_id=10 + i, project_id=1, parent_id=None, sender_id=1, sender_name="合成 看護",
                    sender_type="nurse", profession="看護師", organization="合成訪問看護",
                    posted_at=f"2026-09-19T03:{i:02d}:00+09:00", body_html=f"別スレッド{i}",
                    body_state="full", is_unread=False, reply_count=0)
            for i in range(20)
        ])

        route = {"contract": refresh_state._contract(), "provider": None,
                 "local_model": "synthetic-local", "local_model_pinned": True}
        sources = list(mcs_queries.patient_context_sources(led.db, 1, hydrate=False))
        chat_src = next(s for s in sources if s["source"] == "chat")
        led.artifact_add(
            refresh_state.SCAN,
            json.dumps({"complete": True, "audited": False, "cursor": 0}),
            project_id=1,
            message_id=chat_src["message_id"],
            model="synthetic-local",
            meta={
                VERSION_KEY: CURRENT_VERSION,
                "source_key": context_plan.source_key(chat_src),
                "source_sig": refresh_state._source_sig(chat_src),
                "contract": route["contract"],
                "model": "synthetic-local",
                "provenance": {"backend": "local", "model": "synthetic-local", "profile": None},
            },
        )

        # Capture legacy-SQL reference outputs before ANALYZE.
        legacy_latest_karte = led.db.execute(
            "SELECT artifact_id,content,meta FROM artifacts "
            "WHERE kind='karte_summary' AND project_id=? ORDER BY artifact_id DESC LIMIT 1",
            (1,),
        ).fetchone()
        legacy_all_karte_ids = [
            r[0]
            for r in led.db.execute(
                "SELECT artifact_id FROM artifacts "
                "WHERE kind='karte_summary' AND project_id=? ORDER BY artifact_id DESC",
                (1,),
            ).fetchall()
        ]
        assert len(legacy_all_karte_ids) == 500

        for run_analyze in (False, True):
            if run_analyze:
                led.db.execute("ANALYZE")
                stat_rows = led.db.execute("SELECT COUNT(*) FROM sqlite_stat1").fetchone()[0]
                assert stat_rows > 0

            cap = _PlanCaptureDB(led.db)

            # 1) karte_summary_row equivalence & plan
            row = karte_summary_queries.karte_summary_row(cap, 1)
            assert row is not None and tuple(row) == tuple(legacy_latest_karte)

            # 2) patient_context_sources(mid=0) 500-row equivalence & plan
            karte_sources = list(mcs_queries.patient_context_sources(cap, 1, mid=0, hydrate=False))
            assert [s["source_artifact_id"] for s in karte_sources] == legacy_all_karte_ids
            assert karte_sources[0]["historical"] is False
            assert all(s["historical"] is True for s in karte_sources[1:])

            # 3) Other targeted artifacts queries
            assert mcs_queries.paused(cap, 1) is False
            assert refresh_state._latest(cap, refresh_state.KIND, 1)[0] == {"v": 10}
            assert len(refresh_state._overview_rows(cap, 1)) == 1
            assert refresh_state._published_version(cap, 1) is not None
            scans = refresh_sources._current_scans_snapshot(cap, 1, sources, route, check_quality=False)
            assert context_plan.source_key(chat_src) in scans

            artifact_plans = [plan for sql, plan in cap.plans if "FROM artifacts" in sql]
            assert len(artifact_plans) >= 7
            for plan in artifact_plans:
                joined = " ".join(plan)
                assert "idx_artifacts_lookup" in joined, (run_analyze, plan)
                assert "idx_artifacts_project" not in joined, (run_analyze, plan)

            # 4) _thread_context plan
            cap.plans.clear()
            msg_row = led.db.execute("SELECT * FROM messages WHERE message_id=3").fetchone()
            ctx = extract_llm_context._thread_context(cap, msg_row)
            assert ctx is not None and "合成の親投稿" in ctx and "合成の返信1" in ctx
            msg_plans = _plans_for(cap, "FROM messages")
            assert msg_plans
            joined = " ".join(msg_plans[0])
            assert "idx_messages_thread_time" in joined, (run_analyze, msg_plans[0])
            assert "idx_messages_project_time" not in joined, (run_analyze, msg_plans[0])
    finally:
        led.close()
