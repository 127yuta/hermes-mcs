"""A refusal that concerns one row alone does not spend a limit-one local pass (all synthetic).

Each check is a plain function so a synthetic benchmark can drive the same assertions."""
import hashlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

import drug_map
import extract_llm
import extract_llm_context
import extract_llm_engine
import extract_llm_prepare
import extract_llm_provider
import extract_llm_qc
import extract_llm_resident
import extract_llm_runner
import extract_llm_selection
import extract_llm_store
import extract_schema
from extract_testkit import _ledger, _message, _seed_qc_flagged
from medications_testkit import DOCUMENT

HEAD, TAIL, QC_TAIL = 10, (1, 2, 3), (2, 3, 4)
# Long enough for two pieces, so an interrupted pass leaves one checkpoint behind.
HEAD_BODY = "【先頭】本日訪問しました。キラナを服用中です。" + "特記事項はありません。" * 320
_CONFIGURED = (extract_llm, extract_llm_context, extract_llm_prepare, extract_llm_provider, extract_llm_qc,
               extract_llm_resident, extract_llm_runner, extract_llm_selection, extract_llm_store)


def _posted(hours_ago):
    moment = datetime.now(timezone(timedelta(hours=9))) - timedelta(hours=hours_ago)
    return moment.isoformat(timespec="seconds")


def _local_backend(patch, config):
    for module in _CONFIGURED:
        patch.setattr(module, "load_config", lambda: dict(config))
    for module in (extract_llm, extract_llm_runner):
        patch.setattr(module, "_probe_format", lambda **kwargs: "plain")
        patch.setattr(module, "_llm_up", lambda **kwargs: True)


def _activate(ledger, tmp_path, config, document):
    raw = json.dumps(document, ensure_ascii=False).encode()
    path = tmp_path / (document["dict_id"] + ".json")
    path.write_bytes(raw)
    path.chmod(0o600)
    sha = hashlib.sha256(raw).hexdigest()
    dictionary = drug_map.load(path, expected_sha256=sha)
    config["drug_map"] = {"path": str(path), "sha256": sha}
    with ledger.db:
        drug_map._save_progress(ledger.db, {"dictionary": [dictionary.dict_id, dictionary.sha256, False,
                                                           drug_map.RESOLVER_VERSION], "cursor": 0})
    assert drug_map.active_dictionary(ledger.db, config)[1] == "active"


def _answer():
    required = extract_schema.SCHEMA["schema"]["required"]
    properties = extract_schema.SCHEMA["schema"]["properties"]
    doc = {}
    for key in required:
        kind = properties[key].get("type")
        kind = kind[0] if isinstance(kind, list) else kind
        doc[key] = ([] if kind == "array" else {} if kind == "object" else
                    "routine" if key == "urgency" else "合成の要約" if kind == "string" else None)
    return doc


def _followers(ledger, mids):
    ledger.save_messages([_message(mid=mid, body=f"【後続{mid}】本日訪問しました。特記事項はありません。",
                                   posted_at=_posted(3 + mid)) for mid in mids])


def _extracted(ledger):
    return {row[0] for row in ledger.db.execute(
        "SELECT DISTINCT message_id FROM artifacts WHERE kind=? AND json_extract(meta,'$.error') IS NULL",
        (extract_llm.KIND,))}


def _stored(ledger, mid):
    return [tuple(row) for row in ledger.db.execute(
        "SELECT * FROM artifacts WHERE message_id=? ORDER BY artifact_id", (mid,))]


def _claims(ledger):
    return ledger.db.execute("SELECT COUNT(*) FROM fetch_jobs WHERE kind='extract_claim'").fetchone()[0]


def _head(ledger):
    rows, _fresh = extract_llm._select_pending(ledger, 1, None, None, False, prioritize_patients=True)
    return rows[0]


def _pass(ledger, limit=1):
    # The resident's order: a flagged re-extraction leads the never-extracted rows.
    return extract_llm.run_pending(ledger, limit=limit, workers=1, budget_s=180, prioritize_patients=True)


def check_replaced_dictionary_frame_yields_the_pass(ledger, tmp_path, patch):
    """An interrupted post keeps its earlier frame when the new dictionary cannot be verified.
    The rows behind it still advance. Restoring its dictionary resumes the saved piece."""
    config = {}
    _local_backend(patch, config)
    _activate(ledger, tmp_path, config, DOCUMENT)
    ledger.save_messages([_message(mid=HEAD, body=HEAD_BODY, posted_at=_posted(0.5))])
    calls, interrupt = [], [True]

    def scripted(prompt, deadline=None, **kwargs):
        calls.append(HEAD if "特記事項はありません。特記事項" in prompt else 0)
        extract_llm_runner._CALL_NOTES.provider_response = "local"
        if interrupt[0] and calls.count(HEAD) >= 2:
            extract_llm_runner._CALL_NOTES.defer_reason = "deadline"
            return extract_llm_runner._DEFERRED
        return _answer()

    patch.setattr(extract_llm_engine, "_llm_call", scripted)
    first = _pass(ledger)
    assert first["deferred"] == 1 and first["defer_reasons"] == {"deadline": 1}
    checkpoints = ledger.db.execute("SELECT COUNT(*) FROM artifacts WHERE kind='extract_llm_chunk' "
                                    "AND message_id=?", (HEAD,)).fetchone()[0]
    assert checkpoints == 1
    interrupt[0] = False
    _followers(ledger, TAIL)
    _activate(ledger, tmp_path, config, {**DOCUMENT, "dict_id": "fictional-v2"})
    config["drug_map"]["sha256"] = "0" * 64
    assert drug_map.active_dictionary(ledger.db, config)[1] != "active"
    assert _head(ledger)["message_id"] == HEAD
    kept, sent = _stored(ledger, HEAD), len(calls)
    for done in range(1, len(TAIL) + 1):
        report = _pass(ledger)
        assert report["done"] == 1 and report["selected"] == 2
        assert report["defer_reasons"] == {"prepare_medication_changed": 1}
        assert len(_extracted(ledger)) == done
    assert _extracted(ledger) == set(TAIL) and HEAD not in calls[sent:]
    # No claim was written for the refused post: the next pass decides it again.
    idle = _pass(ledger)
    assert idle["selected"] == 1 and not idle.get("done")
    assert idle["defer_reasons"] == {"prepare_medication_changed": 1}
    assert _claims(ledger) == 0 and _stored(ledger, HEAD) == kept and HEAD not in calls[sent:]
    _activate(ledger, tmp_path, config, DOCUMENT)
    sent = len(calls)
    resumed = _pass(ledger)
    assert resumed["done"] == 1 and HEAD in _extracted(ledger)
    assert calls[sent:] == [HEAD]   # the saved piece was not requested again


def _unreadable_audit_head(ledger, patch):
    _local_backend(patch, {})
    _seed_qc_flagged(ledger)   # message 1
    _followers(ledger, QC_TAIL)
    src = ledger.db.execute("SELECT artifact_id FROM artifacts WHERE kind=? AND message_id=1",
                            (extract_llm.KIND,)).fetchone()[0]
    assert extract_llm._qc_feedback(ledger, src) is not None
    # SQLite still reads the NO_MATCH verdict; the worker cannot parse the number.
    raw = ('{"qc":"done","items":[{"verdict":"NO_MATCH","section":"meds","item":{"name":"SYNTH"}}],'
           '"synthetic_unused":' + "9" * 5000 + "}")
    with ledger.db:
        ledger.db.execute("UPDATE artifacts SET content=? WHERE kind='extract_qc' AND message_id=1", (raw,))
    assert extract_llm._qc_feedback(ledger, src) is None
    head = _head(ledger)
    assert head["message_id"] == 1 and head["qc_src"] == src
    calls = []

    def extract(body, **kwargs):
        calls.append(body)
        return {"summary": "合成の要約", "urgency": "routine"}

    patch.setattr(extract_llm, "llm_extract", extract)
    patch.setattr(extract_llm_runner, "llm_extract", extract)
    return calls


def check_unreadable_audit_row_yields_the_pass(ledger, patch):
    """A flagged audit the worker cannot read drops its row from the preparation without a
    reason. The rows behind it are extracted; the row is neither claimed, changed nor sent."""
    calls = _unreadable_audit_head(ledger, patch)
    kept, body = _stored(ledger, 1), ledger.db.execute(
        "SELECT body_text FROM messages WHERE message_id=1").fetchone()[0]
    for done in range(1, len(QC_TAIL) + 1):
        report = _pass(ledger)
        assert report["done"] == 1 and report["selected"] == 2
        assert len(_extracted(ledger) - {1}) == done
    assert _extracted(ledger) == {1, *QC_TAIL}
    idle = _pass(ledger)
    assert idle["selected"] == 1 and not idle.get("done")
    assert _claims(ledger) == 0 and _stored(ledger, 1) == kept and body not in calls


def check_pass_wide_refusal_still_ends_the_pass(ledger, patch, limit):
    """A refusal that concerns the whole pass (an unreadable database) ends it, whether it comes
    in the same page as a row-only refusal or in the page after it: the backlog is not walked."""
    calls = _unreadable_audit_head(ledger, patch)

    def unreadable(*args, **kwargs):
        raise sqlite3.OperationalError("synthetic unreadable database")

    patch.setattr(extract_llm_prepare, "_pending_context_frame", unreadable)
    report = _pass(ledger, limit)
    assert report["selected"] == 2 and not report.get("done")
    assert report["defer_reasons"] == {"prepare_database_unavailable": 1}
    assert calls == [] and _claims(ledger) == 0


@pytest.fixture
def ledger(tmp_path):
    handle = _ledger(tmp_path)
    try:
        yield handle
    finally:
        handle.close()


def test_replaced_dictionary_frame_yields_the_pass(ledger, tmp_path, monkeypatch):
    check_replaced_dictionary_frame_yields_the_pass(ledger, tmp_path, monkeypatch)


def test_unreadable_audit_row_yields_the_pass(ledger, monkeypatch):
    check_unreadable_audit_row_yields_the_pass(ledger, monkeypatch)


@pytest.mark.parametrize("limit", [1, 2], ids=["next_page", "same_page"])
def test_pass_wide_refusal_still_ends_the_pass(ledger, monkeypatch, limit):
    check_pass_wide_refusal_still_ends_the_pass(ledger, monkeypatch, limit)
