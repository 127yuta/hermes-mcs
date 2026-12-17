"""The shared patient artifact scope selects the OR form's rows through indexed lookups."""
import pytest

from extract_testkit import _ledger, _message
from patient_artifact_scope import PATIENT_ARTIFACTS, POST_ARTIFACTS

_OR_FORM = "project_id=? OR message_id IN (SELECT message_id FROM messages WHERE project_id=?)"
_POST_FORM = "message_id IN (SELECT message_id FROM messages WHERE project_id=? AND message_id=?)"


def _rows(db, scope, project_id, message_id=None):
    return sorted(row[0] for row in db.execute(
        f"SELECT _rowid_ FROM artifacts WHERE {scope}",
        (project_id, project_id if message_id is None else message_id)))


# Without statistics (a fresh install) and with the shape a large ledger's ANALYZE records:
# many artifacts per kind, few per post.
_LARGE_LEDGER_STATS = [("artifacts", "idx_artifacts_kind_msg", "745323 501 8"),
                       ("artifacts", "idx_artifacts_project", "745323 667"),
                       ("artifacts", None, "821670"),
                       ("messages", None, "19636")]


@pytest.mark.parametrize("stats", [None, _LARGE_LEDGER_STATS])
def test_scope_selects_the_same_rows_as_the_or_form_without_scanning_artifacts(tmp_path, stats):
    ledger = _ledger(tmp_path)
    try:
        for project_id in (1, 2):
            ledger.ensure_patient(project_id)
        ledger.save_messages([_message(mid=11, body="合成の投稿A", posted_at="2026-10-03T09:00:00+09:00"),
                              _message(mid=12, body="合成の投稿B", posted_at="2026-10-03T10:00:00+09:00")])
        ledger.save_messages([_message(project_id=2, mid=21, body="合成の投稿C",
                                       posted_at="2026-10-03T11:00:00+09:00")])
        with ledger.db:
            ledger.db.executemany(
                "INSERT INTO artifacts(kind,project_id,message_id,content,meta,created_at) VALUES(?,?,?,?,?,0)",
                [("karte_summary", 1, None, "{}", "{}"),        # the room's own artifact
                 ("extract_llm", 1, 11, "{}", "{}"),           # a post's artifact naming the room
                 ("semantic_v4", None, 12, "{}", "{}"),        # a post's artifact without project_id
                 (None, None, 11, "{}", "{}"),                 # a post's artifact without a kind
                 ("extract_llm", 2, 21, "{}", "{}"),           # another patient
                 ("semantic_v4", None, 21, "{}", "{}"),
                 ("extract_llm", None, None, "{}", "{}")])
        if stats:
            ledger.db.execute("ANALYZE")
            with ledger.db:
                ledger.db.execute("DELETE FROM sqlite_stat1")
                ledger.db.executemany("INSERT INTO sqlite_stat1 VALUES (?,?,?)", stats)
            ledger.db.execute("ANALYZE sqlite_schema")
        for project_id in (1, 2, 3):
            assert _rows(ledger.db, PATIENT_ARTIFACTS, project_id) == _rows(ledger.db, _OR_FORM, project_id)
        assert len(_rows(ledger.db, PATIENT_ARTIFACTS, 1)) == 4
        for project_id, message_id in ((1, 11), (1, 12), (1, 21), (2, 21), (1, 99)):
            assert (_rows(ledger.db, POST_ARTIFACTS, project_id, message_id)
                    == _rows(ledger.db, _POST_FORM, project_id, message_id))
        assert len(_rows(ledger.db, POST_ARTIFACTS, 1, 12)) == 1

        for scope in (PATIENT_ARTIFACTS, POST_ARTIFACTS):
            plan = [row[3] for row in ledger.db.execute(
                f"EXPLAIN QUERY PLAN SELECT sum(octet_length(content)) FROM artifacts WHERE {scope}", (1, 11))]
            # A post's artifacts are searched by (kind, message_id). Only the distinct kinds are listed,
            # from the covering index, never the artifact rows themselves.
            assert not [step for step in plan if step in ("SCAN artifacts", "SCAN a")], plan
            assert [step for step in plan if step.startswith("SEARCH a USING") and "message_id=?" in step], plan
    finally:
        ledger.close()
