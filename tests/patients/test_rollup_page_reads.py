"""Synthetic page reads of the rollup source loop: same rows as the whole-patient read, bounded work."""
import sqlite3
from contextlib import closing

from common_testkit import make_ledger
from extract_testkit import _hash, _message
from inference_version import CURRENT_VERSION, VERSION_KEY
import mcs_queries
import rollup_source_pages


def _artifact(ledger, mid, project_id, kind="extract_v1", content=None):
    return ledger.artifact_add(kind, content or f'{{"note":"合成{mid}"}}', project_id=project_id, message_id=mid,
                               meta={VERSION_KEY: CURRENT_VERSION, "hash": _hash(ledger, mid)})


def _setup(tmp_path, count):
    ledger = make_ledger(tmp_path)
    ledger.ensure_patient(1)
    ledger.ensure_patient(2)
    ledger.save_messages([_message(mid=mid, body=f"合成の投稿{mid}") for mid in range(1, count + 1)]
                         + [_message(mid=count + 1, body="別の部屋の投稿", project_id=2)])
    ids = {mid: _artifact(ledger, mid, 1) for mid in range(1, count + 1)}
    # A room's artifact on another room's message never belongs to either page.
    foreign = count + 1
    ids[foreign] = _artifact(ledger, foreign, 2)
    _artifact(ledger, foreign, None)
    _artifact(ledger, 1, None, kind=rollup_source_pages.REF_KIND, content="{}")
    _artifact(ledger, foreign, 2, kind=rollup_source_pages.REF_KIND, content="{}")
    return ledger, ids


def _steps(db, read):
    count = [0]

    def tick():
        count[0] += 1
        return 0

    db.set_progress_handler(tick, 50)
    try:
        read()
    finally:
        db.set_progress_handler(None, 0)
    return count[0]


def test_page_reads_match_the_whole_patient_read(tmp_path):
    with closing(_setup(tmp_path, 6)[0]) as ledger:
        db = ledger.db
        foreign = 7
        whole = mcs_queries.current_extraction_blobs(db, 1)
        page = rollup_source_pages._current_extraction_page(db, 1, [2, 1, foreign])
        assert page == {mid: whole[mid] for mid in (1, 2)}
        assert rollup_source_pages._current_extraction_page(db, 1, [foreign]) == {}
        assert rollup_source_pages._current_extraction_page(db, 2, [1, foreign]).keys() == {foreign}
        refs = rollup_source_pages._clinical_artifact_refs(db, 1, whole)
        assert rollup_source_pages._clinical_artifact_refs(db, 1, page, [2, 1, foreign]) == {
            key: value for key, value in refs.items() if key[0] in (1, 2)}
        assert rollup_source_pages._clinical_artifact_refs(db, 1, page, [foreign]) == {}


def test_reference_marks_follow_the_page(tmp_path):
    with closing(_setup(tmp_path, 3)[0]) as ledger:
        db = ledger.db
        db.row_factory = sqlite3.Row
        cursor = db.execute("SELECT * FROM messages WHERE project_id=1 ORDER BY message_id")
        first = cursor.fetchmany(64)
        marks = {mid for *_, refs, ref_mids, _ in rollup_source_pages._rollup_source_pages(
            db, 1, cursor, first, {}, html_available=False) for mid in ref_mids}
        assert marks == {1}


def test_page_read_checks_only_the_page_artifacts(tmp_path):
    # The page filter must narrow the artifact rows before the current-row checks run on them; the
    # patient's other artifacts are still visited, so the bound is a ratio, not a constant.
    with closing(_setup(tmp_path, 300)[0]) as ledger:
        db = ledger.db
        page = _steps(db, lambda: rollup_source_pages._current_extraction_page(db, 1, [5]))
        # The baseline is the whole-patient read the page read replaces, not another helper.
        whole = _steps(db, lambda: mcs_queries.current_extraction_blobs(db, 1))
        assert page * 4 < whole, (page, whole)


def test_rollup_source_pages_reads_extractions_and_refs_in_one_query(tmp_path):
    with closing(_setup(tmp_path, 70)[0]) as ledger:
        _artifact(ledger, 1, 1, content='{"note":"合成1-更新"}')
        _artifact(ledger, 65, 1, content='{"note":"合成65-更新"}')
        db = ledger.db
        db.row_factory = sqlite3.Row
        traced = []
        db.set_trace_callback(traced.append)
        try:
            cursor = db.execute("SELECT * FROM messages WHERE project_id=1 ORDER BY message_id")
            first = cursor.fetchmany(64)
            pages_out = list(rollup_source_pages._rollup_source_pages(
                db, 1, cursor, first, {}, html_available=False))
        finally:
            db.set_trace_callback(None)
        extraction_queries = [sql for sql in traced if "'extract_v1'" in sql and "artifacts" in sql]
        assert len(extraction_queries) == 2
        assert len(pages_out) == 70
        for row, blobs, _decoded, _kind, _bound, refs, _ref_mids, _empty in pages_out:
            mid = row["message_id"]
            expected_arts = rollup_source_pages._current_extraction_page(db, 1, [mid])
            expected_refs = rollup_source_pages._clinical_artifact_refs(db, 1, expected_arts, [mid])
            assert blobs == expected_arts.get(mid, {})
            assert refs[(mid, "extract_v1")] == expected_refs[(mid, "extract_v1")]
        arts_dup, refs_dup = rollup_source_pages._current_extraction_page_with_refs(db, 1, [1, 1, 2, 1])
        arts_uniq, refs_uniq = rollup_source_pages._current_extraction_page_with_refs(db, 1, [1, 2])
        assert arts_dup == arts_uniq and refs_dup == refs_uniq
