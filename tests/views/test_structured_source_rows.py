"""Synthetic page source rows: the same rows and summaries as the one-post reads, with one schema read."""
import json
from contextlib import closing

from extract_testkit import _hash, _ledger, _message
from inference_version import CURRENT_VERSION, VERSION_KEY
import structured_view


def _setup(tmp_path):
    ledger = _ledger(tmp_path)
    ledger.ensure_patient(1)
    ledger.ensure_patient(2)
    with ledger.db:
        ledger.db.execute("UPDATE patients SET project_type='group' WHERE project_id=2")
    ledger.save_messages([_message(mid=1, body="次回は来週火曜に訪問予定です。"),
                          _message(mid=2, body="合成の連絡。次回は月曜。", project_id=2),
                          _message(mid=3, body="", state="deleted")])
    for mid, planned in ((1, "来週火曜"), (2, "月曜"), (3, "水曜")):
        ledger.artifact_add("extract_v1", json.dumps({"next_planned": planned}, ensure_ascii=False),
                            project_id=1 if mid != 2 else 2, message_id=mid,
                            meta={VERSION_KEY: CURRENT_VERSION, "hash": _hash(ledger, mid)})
    return ledger


def test_page_rows_match_the_single_post_reads(tmp_path):
    with closing(_setup(tmp_path)) as ledger:
        db = ledger.db
        statements = []
        db.set_trace_callback(statements.append)
        rows = structured_view.source_rows(db, [1, 2, 3, 99])
        db.set_trace_callback(None)
        assert sum("table_info(patients)" in sql for sql in statements) == 1 and len(statements) == 2
        for mid in (1, 2, 3, 99):
            single, joined = structured_view._source_row(db, mid)
            row, page_joined = rows[mid]
            assert page_joined == joined is True
            assert (None if row is None else tuple(row)[:4]) == (None if single is None else tuple(single))
        for mid in (1, 2, 3):
            assert structured_view.tiered_summary(db, mid, drug_candidates=False, clarity=True,
                                                  source=rows[mid]) == structured_view.tiered_summary(
                db, mid, drug_candidates=False, clarity=True)
        assert structured_view.tiered_summary(db, 1, drug_candidates=False, clarity=True)[0]
