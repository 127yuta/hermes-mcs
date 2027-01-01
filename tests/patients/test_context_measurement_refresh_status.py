"""The per-state count reads each stored content once and keeps its classification."""
import json

from common_testkit import make_ledger

import patient_context_refresh_state as state
import patient_context_status
from inference_version import CURRENT_VERSION, VERSION_KEY


def _row(ledger, pid, kind, content, **meta):
    ledger.db.execute(
        "INSERT INTO artifacts(kind,project_id,content,model,meta,created_at) VALUES (?,?,?,'synthetic',?,1)",
        (kind, pid, content, json.dumps({VERSION_KEY: CURRENT_VERSION, **meta})))


def _ledger(tmp_path, patients):
    ledger = make_ledger(tmp_path)
    ledger.db.executemany("INSERT INTO patients(project_id,patient_name,is_archived) VALUES (?,'synthetic',0)",
                          [(pid,) for pid in patients])
    return ledger


def test_content_fields_are_classified_by_their_json_types(tmp_path):
    valid = [
        '{}', '{"failure":null,"held":false,"quality_state":null,"source_scope":null}',
        '{"held":true}', '{"failure":"patient_context_synthetic"}', '{"quality_state":"pending:synthetic"}',
        '{"source_scope":[1,2]}',
    ]
    invalid = [
        None, '', '[]', 'null', '{"failure":1}', '{"held":"true"}', '{"held":1}', '{"quality_state":["pending"]}',
        '{"complete":0}', '{"audited":{}}', '{"source_scope":"[1]"}', '{"source_scope":[]}',
        '{"source_scope":[1,1]}', '{"source_scope":[-1]}',
        # Longer than Python's integer conversion limit: one such row must not fail the whole count.
        '{"failure":' + "1" * 5000 + '}',
        '{"source_scope":[' + "1" * 5000 + ']}',
    ]
    ledger = _ledger(tmp_path, range(1, len(valid) + len(invalid) + 1))
    try:
        for pid, content in enumerate(valid + invalid, 1):
            _row(ledger, pid, state.PROGRESS, content)
        ledger.db.commit()
        result = patient_context_status.state_counts(ledger.db)
    finally:
        ledger.close()
    assert result["invalid_rows"] == result["partition"]["invalid"] == len(invalid)
    assert result["partition"]["held"] == 1 and result["partition"]["failed"] == 1
    assert result["partition"]["in_progress"] == len(valid) - 2
    assert result["summary_quality"]["pending"] == 1


def test_escaped_surrogate_in_one_row_does_not_fail_the_whole_count(tmp_path):
    ledger = _ledger(tmp_path, (1, 2))
    try:
        _row(ledger, 1, state.PROGRESS, '{"failure":"\\ud800"}')
        _row(ledger, 2, state.PROGRESS, '{"held":true}')
        ledger.db.commit()
        result = patient_context_status.state_counts(ledger.db)
    finally:
        ledger.close()
    assert result["summary_failed"] == {"patients": 1, "codes": {"other": 1}}
    assert result["partition"]["held"] == 1


def test_stored_content_is_extracted_once_per_row(tmp_path):
    """A large stored result must not be parsed once per checked field: that passed the read budgets."""
    ledger = _ledger(tmp_path, (1,))
    statements = []
    try:
        _row(ledger, 1, state.SCAN, '{"complete":true,"audited":true}', source_key=1)
        ledger.db.commit()
        ledger.db.set_trace_callback(statements.append)
        patient_context_status.state_counts(ledger.db)
        ledger.db.set_trace_callback(None)
    finally:
        ledger.close()
    [query] = [sql for sql in statements if sql.startswith("SELECT a.project_id, a.kind,")]
    assert query.count("json_extract(a.content") == 1
    assert "json_type(a.content,'$." not in query
