"""既存処方への照合・保留の確認、保存、再送、履歴を完全合成の2接続で確かめる。"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import sqlite3
from threading import Barrier

import pytest

import homecare_api
import homecare_catalog
import homecare_links as links
from homecare_records import InvalidFields
import homecare_registry as routes
from homecare_store import Conflict
import homecare_testkit as kit
import homecare_write_requests as receipts
import pharmacy_api
import pharmacy_dispensing_api as api
import pharmacy_prescriptions as prescriptions
import pharmacy_read_session as session
import rx_origin_cases as origin
from rx_testkit import line
from techo_testkit import encode, oral_rp
import test_pharmacy_dispensing_sources as data
from test_pharmacy_jahis_rx import raw
from test_pharmacy_read_register import key
from test_pharmacy_read_session import scan, setting

_PREVIEW = "prescription.reconcile-preview"
_SAVE = "prescription.reconcile"
_HISTORY = "dispensing-sources"
_ALL = (*data._TABLES, *data._BUSINESS, "pharmacy_read_sources", "audit_events", "write_requests")


@pytest.fixture
def w(tmp_path, monkeypatch):
    # Until Q18 these declarations are local to the synthetic ledger. Build dated_ops from the real registry.
    monkeypatch.setitem(pharmacy_api.READS, _HISTORY, routes.read(api.read, subject="patient"))
    monkeypatch.setitem(pharmacy_api.WRITES, _PREVIEW, routes.write(
        api.preview, transactional=False, idempotent=True, level="nonclinical_write"))
    monkeypatch.setitem(pharmacy_api.WRITES, _SAVE, routes.write(
        api.reconcile, level="nonclinical_write", dated_request_key=True))
    for op in (_PREVIEW, _SAVE):
        monkeypatch.setitem(pharmacy_api._WRITE_ROW_REFS, op, pharmacy_api._RECONCILE_REFS)
    registry = homecare_catalog.registry(["pharmacy"])
    path = tmp_path / "ledger.db"
    with closing(kit.connect(path)) as db, data.synthetic_ledger(db, monkeypatch) as world:
        monkeypatch.setattr(session, "STORE", world["store"])
        yield {**world, "registry": registry, "path": path}


def _context(w):
    return {"staff_id": w["actor"], "resident": True, "auth_method": "session"}


def _post(w, body, *, saving=False, signed=True):
    return homecare_api.write(w["db"], "pharmacy/" + (_SAVE if saving else _PREVIEW),
                              {"actor": w["actor"], **body}, registry=w["registry"], allowed=w.get("allowed"),
                              actor_context=_context(w) if signed else None)


def _get(w, **params):
    return homecare_api.read(w["db"], "pharmacy/" + _HISTORY, {"patient": str(w["patient"]), **params},
                             registry=w["registry"], allowed=w.get("allowed"), actor_context=_context(w))


def _confirm(w, body):
    before = w["db"].total_changes
    shown = _post(w, body)
    assert before == w["db"].total_changes and len(shown["digest"]) == 64
    return {**body, "request_key": key(), "expected_digest": shown["digest"]}


def _save(w, body):
    return _post(w, body, saving=True)["record"]


def _short(w, rows=None):
    draft, = scan(w, [encode(rows or data._book())], staff=w["actor"], allowed=w.get("allowed"))["drafts"]
    return {"patient_id": w["patient"], "expected_patient_version": 1, "read_id": draft["read_id"], "action": "hold"}


def _existing(w, doc, action, **fields):
    return {"patient_id": w["patient"], "expected_patient_version": 1, "read_source_id": doc["read_source_id"],
            "expected_version": doc["version"], "action": action, **fields}


def _target(rx):
    return {"action": "link", "prescription_id": rx["prescription_id"], "prescription_version": rx["version"],
            "pairs": list(data.PAIRS)}


def test_hold_link_correct_and_reopen_same_history_after_backup(w, tmp_path):
    clerk, db = {**w, "actor": w["clerk"]}, w["db"]
    book = _short(clerk)
    held = w["store"]._reads[book["read_id"]]
    first = _confirm(clerk, book)
    assert not w["store"]._scans[held.scan_id].started
    pending = _save(clerk, first)
    assert pending["state"] == "pending" and book["read_id"] not in w["store"]._reads
    assert _save(clerk, first) == pending
    assert data._counts(db, data._BUSINESS) == (0,) * len(data._BUSINESS)
    rx = data._prescription(w)
    business = data._counts(db, data._BUSINESS)
    request = _existing(w, pending, **_target(rx))
    suggested = _post(w, {k: v for k, v in request.items() if k != "pairs"})
    assert suggested["digest"] is None and not suggested["pairs"]
    shown = _post(w, request)
    assert shown["source"]["dispensed_on"] == "2026-12-18" and shown["prescription"]["issued_on"] == "2026-12-17"
    assert len(shown["unmatched"]) == 2 and len(shown["comparisons"]) == 3
    assert shown["comparisons"][0]["fields"]["days"]["status"] == "different"
    saved_link = _confirm(w, request)
    current = _save(w, saved_link)
    assert current == {**pending, "version": 2, "state": "linked", "prescription_id": rx["prescription_id"],
                       "prescription_version": rx["version"]}
    with pytest.raises(Conflict, match="version_conflict"):
        _save(clerk, first)
    for action, reason, state in (("unlink", "wrong_link", "pending"), ("void", "duplicate", "voided"),
                                  ("restore", "voided_in_error", "pending")):
        before = current
        body = _confirm(w, _existing(w, current, action, reason=reason))
        current = _save(w, body)
        assert current == {**pending, "state": state, "version": before["version"] + 1}
        assert _save(w, body) == current
        with pytest.raises(Conflict, match="version_conflict"):
            _save(w, saved_link)
    assert data._counts(db, data._BUSINESS) == business
    assert data._counts(db, (*data._TABLES, "write_requests")) == (1, 4, 5, 5, 5)
    source_id = pending["read_source_id"]
    answer = _get(clerk, id=source_id)
    editions = answer["record"]["versions"]
    assert [v["reason"] for v in editions] == ["voided_in_error", "duplicate", "wrong_link", "linked", "held"]
    assert editions[-1]["actor_staff_id"] == w["clerk"] and editions[-2]["actor_staff_id"] == w["actor"]
    assert editions[-2]["prescription_version"] == 1
    assert all(k not in json.dumps([answer, shown]) for k in ("read_key", "digest_line", "line_digest",
                                                               "content_digest", "comparison_revision"))
    dump = "\n".join(db.iterdump())
    assert not any(value in dump for value in (book["read_id"], "Q13ADDR", "Q13MEMO", "JAHISTC08"))
    with closing(kit.connect(tmp_path / "restored.db")) as restored:
        db.backup(restored)
        assert _get({**clerk, "db": restored}, id=source_id) == answer


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("action", ["hold", "link", "unlink", "void", "restore"])
def test_roles_settings_and_existing_corrections(w, enabled, action):
    db = w["db"]
    admin = kit.staff(db, w["actor"], codes=(), admin=True)["staff_id"]
    operator = w
    if action == "hold":
        operator = {**w, "actor": w["clerk"]}
        body = _short(operator)
    else:
        pending = _save(w, _confirm(w, _short(w)))
        if action in ("link", "unlink"):
            body = _existing(w, pending, **_target(data._prescription(w)))
            if action == "unlink":
                body = _existing(w, _save(w, _confirm(w, body)), "unlink", reason="wrong_link")
        else:
            body = _existing(w, pending, "void", reason="entry_error")
            if action == "restore":
                body = _existing(w, _save(w, _confirm(w, body)), "restore", reason="voided_in_error")
    submit = _confirm(operator, body)
    if not enabled:
        setting(db, w["actor"], session.SETTING_ENABLED, False)
    before = data._counts(db, _ALL)
    with pytest.raises(ValueError, match="actor_required"):
        _post(operator, submit, saving=True, signed=False)
    with pytest.raises(ValueError, match="actor_required"):
        _post(operator, {**submit, "actor": admin}, saving=True)
    if action != "hold":
        for who in (w["clerk"], admin):
            with pytest.raises(ValueError, match="pharmacist_required"):
                _save({**w, "actor": who}, submit)
        assert len(_get({**w, "actor": w["clerk"]})["items"]) == 1
    assert data._counts(db, _ALL) == before
    if not enabled and action in ("hold", "link"):
        with pytest.raises(ValueError, match="scan_unavailable"):
            _post(operator, body)
        with pytest.raises(ValueError, match="scan_unavailable"):
            _save(operator, submit)
        assert data._counts(db, _ALL) == before
        setting(db, w["actor"], session.SETTING_ENABLED, True)
        with pytest.raises((Conflict, InvalidFields)):
            _save(operator, submit)
        return
    result = _save(operator, submit)
    if enabled:
        setting(db, w["actor"], session.SETTING_ENABLED, False)
    assert _save(operator, submit) == result
    assert _get(operator, id=result["read_source_id"])["record"]["state"] == result["state"]
    if action != "hold":
        db.execute("DELETE FROM staff_qualifications WHERE staff_id=?", (operator["actor"],))
        with pytest.raises(ValueError, match="pharmacist_required"):
            _save(operator, submit)
    db.execute("UPDATE staff SET active=0 WHERE staff_id=?", (operator["actor"],))
    with pytest.raises(ValueError, match="actor_required"):
        _save(operator, submit)


def test_original_is_never_supplied_by_the_client_and_unverified_patient_requires_true(w):
    rows = data._book()
    unknown = _short(w, [rows[0], *rows[2:]])
    identified = _short(w)
    paper, = scan(w, [origin.cases(raw)["paper"].symbols[0][0]], staff=w["actor"])["drafts"]
    before = data._counts(w["db"], _ALL)
    for changed in ({}, {"patient_confirmed": 1}, {"patient_confirmed": False}, {"patient_confirmed": "true"},
                    {"patient_confirmed": True, "read_id": identified["read_id"]},
                    {"read_id": paper["read_id"]}):
        with pytest.raises(InvalidFields):
            _post(w, {**unknown, **changed})
    for change in ({"action": "void", "reason": "duplicate"}, {"values": {}}, {"read_source_id": 1},
                   {"expected_version": 1}, {"action": "invalid"}, {"source_lines": []}, {"prescription_id": 1},
                   {"reason": None}, {"pairs": []}, {"patient_id": True}, {"expected_patient_version": True},
                   {"use_dispensed_on": True}, {"read_key": "z"}, {"issued_on": "2026-12-17"}):
        with pytest.raises(InvalidFields):
            _post(w, {**identified, **change})
    with pytest.raises(ValueError, match="scan_expired"):
        _post(w, {**identified, "patient_id": w["other"]})
    assert data._counts(w["db"], _ALL) == before
    decision = _confirm(w, {**unknown, "patient_confirmed": True})
    with pytest.raises(InvalidFields):
        _save(w, {**decision, "read_id": identified["read_id"]})
    saved = _save(w, decision)
    assert _get(w, id=saved["read_source_id"])["record"]["versions"][0]["reason"] == "patient_confirmed"


def test_scope_and_patient_stay_bound_even_on_replay(w):
    db, patient = w["db"], w["patient"]
    links.link(db, patient, 11, actor=w["actor"])
    links.link(db, w["other"], 12, actor=w["actor"])
    scoped, outside = {**w, "allowed": {11}}, {**w, "allowed": {12}}
    foreign = data._prescription(w, w["other"])
    book = _short(scoped)
    submit = _confirm(scoped, book)
    with pytest.raises(ValueError, match="project_not_allowed"):
        _post(scoped, {**book, **_target(foreign)})
    with pytest.raises(Conflict, match="version_conflict"):
        _post({**w, "allowed": {11, 12}}, {**_short({**w, "allowed": {11, 12}}), **_target(foreign)})
    links.unlink(db, patient, 11, actor=w["actor"])
    with pytest.raises(ValueError, match="project_not_allowed"):
        _save(scoped, submit)
    assert book["read_id"] in w["store"]._reads
    links.link(db, patient, 11, actor=w["actor"])
    saved = _save(scoped, submit)
    for widened in (None, {11, 12}):
        with pytest.raises(InvalidFields) as refused:
            _save({**w, "allowed": widened}, submit)
        assert refused.value.fields == ["request_key"]
    assert _get({**outside, "patient": w["other"]})["items"] == []
    for source_id in (saved["read_source_id"], 9999999):
        with pytest.raises(ValueError, match="project_not_allowed"):
            _get({**outside, "patient": w["other"]}, id=source_id)
        with pytest.raises(ValueError, match="project_not_allowed"):
            _post(outside, {"patient_id": w["other"], "read_source_id": source_id})
    with pytest.raises(ValueError, match="not_found"):
        _get(w, patient=w["other"], id=saved["read_source_id"])
    links.unlink(db, patient, 11, actor=w["actor"])
    with pytest.raises(ValueError, match="project_not_allowed"):
        _save(scoped, submit)
    assert data._counts(db, ("pharmacy_dispensing_sources", "write_requests")) == (1, 1)


def test_confirmation_does_not_survive_new_candidates_source_edits_or_expiry(w):
    body = _short(w)
    first = _confirm(w, body)
    db = w["db"]
    rx = prescriptions.create(db, {"patient_id": w["patient"], "issued_on": "2026-12-18",
                                   "lines": [line("合成薬A錠５ｍｇ", days=3)]}, actor=w["actor"])
    with pytest.raises(InvalidFields) as stale:
        _save(w, first)
    assert stale.value.fields == ["expected_digest"] and stale.value.request_key_unused is True
    latest = _confirm(w, body)
    assert latest["expected_digest"] != first["expected_digest"]
    pending = _save(w, latest)
    request = _existing(w, pending, **_target(rx))
    request["pairs"] = [dict(source_position=i, prescription_position=1) for i in range(1, 5)]
    submit = _confirm(w, request)
    prescriptions.update(db, rx["prescription_id"], {"note": "合成の備考"}, actor=w["actor"], expected_version=1)
    with pytest.raises(Conflict, match="version_conflict"):
        _save(w, submit)
    updated = _confirm(w, {**request, "prescription_version": 2})
    assert _save(w, updated)["state"] == "linked"
    prescriptions.update(db, rx["prescription_id"], {"note": "合成の変更"}, actor=w["actor"], expected_version=2)
    with pytest.raises(Conflict, match="version_conflict"):
        _save(w, updated)
    expiring = _confirm(w, _short(w, data._book("R081219")))
    w["clock"].now += session.READ_SECONDS + 1
    with pytest.raises(ValueError, match="scan_expired"):
        _save(w, expiring)
    assert data._counts(db, ("pharmacy_dispensing_sources", "write_requests")) == (1, 2)


def test_all_pair_endpoints_and_both_sides_of_the_confirmation_are_required(w):
    book, rx = _short(w), data._prescription(w)
    request = {**book, **_target(rx)}
    before = data._counts(w["db"], _ALL)
    for invalid in ([], list(data.PAIRS[:-1]), [*data.PAIRS, data.PAIRS[0]],
                    [{"source_position": True, "prescription_position": 1}, *data.PAIRS[1:]],
                    [{**data.PAIRS[0], "prescription_id": 2}, *data.PAIRS[1:]],
                    [{**data.PAIRS[0], "unmatched_reason": None}, *data.PAIRS[1:]],
                    [*data.PAIRS, {"source_position": 1, "unmatched_reason": "incomparable"}]):
        with pytest.raises(InvalidFields):
            _post(w, {**request, "pairs": invalid})
    preview = _post(w, request)
    reordered = {**request, "pairs": list(reversed(data.PAIRS))}
    assert _post(w, reordered) == preview
    valid = _confirm(w, request)
    for field in ("pairs", "expected_digest", "request_key"):
        with pytest.raises(InvalidFields):
            _save(w, {k: v for k, v in valid.items() if k != field})
    changed = [*data.PAIRS[:-1], {"prescription_position": 3, "unmatched_reason": "partial"}]
    with pytest.raises(InvalidFields) as exc:
        _save(w, {**valid, "pairs": changed})
    assert exc.value.fields == ["expected_digest"]
    assert data._counts(w["db"], _ALL) == before
    saved = _save(w, valid)
    assert saved["version"] == 2 and saved["state"] == "linked"
    assert data._counts(w["db"], data._TABLES) == (1, 4, 2, 5)
    with pytest.raises(InvalidFields):
        _save(w, {**valid, "pairs": reordered["pairs"]})


@pytest.mark.parametrize("same_request", [True, False])
def test_two_connections_record_a_source_once_and_only_replay_the_same_request(w, same_request):
    first = _confirm(w, _short(w))
    second = first if same_request else _confirm(w, _short(w))
    start = Barrier(2, timeout=10)

    def submit(body):
        with closing(kit.connect(w["path"])) as db:
            start.wait()
            try:
                return _save({**w, "db": db}, body)
            except Conflict as e:
                assert str(e) == "read_registered" and e.request_key_unused
                return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, (first, second)))
    if same_request:
        assert results[0] is not None and results[0] == results[1]
    else:
        assert results.count(None) == 1
        loser = (first, second)[results.index(None)]
        assert loser["read_id"] in w["store"]._reads
    assert data._counts(w["db"], (*data._TABLES, "pharmacy_read_sources", "write_requests")) == (1, 4, 1, 0, 1, 1)
    assert data._counts(w["db"], data._BUSINESS) == (0,) * len(data._BUSINESS)


@pytest.mark.parametrize("failure", ["audit", "commit"])
def test_scope_transaction_rolls_back_and_only_a_new_success_consumes_the_selected_read(w, monkeypatch, failure):
    db = w["db"]
    links.link(db, w["patient"], 11, actor=w["actor"])
    w = {**w, "allowed": {11}}
    chosen, other = _short(w), _short(w, data._book("R081219"))
    submit = _confirm(w, {**chosen, **_target(data._prescription(w))})
    before = data._counts(db, _ALL)
    calls, consume = [], session.consume

    def committed(rid):
        assert not db.in_transaction
        calls.append(rid)
        consume(rid)

    def deny_commit(op, command, *args):
        if op == sqlite3.SQLITE_TRANSACTION and command == "COMMIT":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    monkeypatch.setattr(session, "consume", committed)
    if failure == "audit":
        db.execute("""CREATE TEMP TRIGGER fail_audit BEFORE INSERT ON audit_events
                      WHEN NEW.kind='pharmacy.dispensing-source.linked' BEGIN SELECT RAISE(ABORT,'synthetic'); END""")
    else:
        db.set_authorizer(deny_commit)
    try:
        with pytest.raises(sqlite3.DatabaseError):
            _save(w, submit)
    finally:
        db.set_authorizer(None)
        db.execute("DROP TRIGGER IF EXISTS temp.fail_audit")
    assert data._counts(db, _ALL) == before and not calls
    assert {chosen["read_id"], other["read_id"]} <= w["store"]._reads.keys()
    result = _save(w, submit)
    assert _save(w, submit) == result and calls == [chosen["read_id"]]
    assert other["read_id"] in w["store"]._reads and chosen["read_id"] not in w["store"]._reads


def test_a_dated_receipt_expires_independently_of_the_read_and_the_history(w, monkeypatch):
    body = _confirm(w, _short(w))
    now = receipts.time.time()
    with pytest.raises(InvalidFields):
        _save(w, {**body, "request_key": "a" * 36})
    saved = _save(w, body)
    w["clock"].now += session.READ_SECONDS + 1
    monkeypatch.setattr(receipts.time, "time", lambda: now + receipts.RETENTION_S - 1)
    assert _save(w, body) == saved
    monkeypatch.setattr(receipts.time, "time", lambda: now + receipts.RETENTION_S + 2)
    assert receipts.prune(w["db"]) == 1
    with pytest.raises(InvalidFields) as refused:
        _save(w, body)
    assert refused.value.fields == ["request_key"]
    assert _get(w)["items"][0]["read_source_id"] == saved["read_source_id"]


def test_pages_bind_unseen_facts_and_do_not_recalculate_all_3600_differences(w, monkeypatch):
    positions = range(1, 61)
    rx = prescriptions.create(w["db"], {"patient_id": w["patient"], "issued_on": origin.ISSUED,
                              "lines": [line("合成薬A錠５ｍｇ", no, days=14) for no in positions]}, actor=w["actor"])
    rows = data._book()[:7] + [row for no in positions for row in oral_rp(no, name="合成薬A錠５ｍｇ", days=10)]
    pairs = [{"source_position": i, "prescription_position": j} for i in positions for j in positions]
    request = {**_short(w, rows), **_target(rx), "pairs": pairs}
    calls, diff = [], api.comparison._differences

    def count(*args):
        calls.append(1)
        return diff(*args)

    monkeypatch.setattr(api.comparison, "_differences", count)
    first = _post(w, request)
    assert first["comparison_count"] == 3600 and first["more_comparisons"] is True
    assert first["pairs"] == pairs[:60] and len(first["comparisons"]) == len(calls) == 60
    with pytest.raises(InvalidFields):
        _post(w, {**request, "offset": 60})
    confirmed = {**request, "expected_digest": first["digest"]}
    last = _post(w, {**confirmed, "offset": 3540})
    assert last["digest"] == first["digest"] and last["more_comparisons"] is False
    assert last["pairs"] == pairs[-60:] and len(calls) == 120
    with pytest.raises(InvalidFields) as stale:
        _post(w, {**confirmed, "offset": 60, "pairs": pairs[:-1]})
    assert stale.value.fields == ["expected_digest"]
    with monkeypatch.context() as changed:
        changed.setattr(api.comparison.products, "_lookup", lambda codes: {})
        with pytest.raises(InvalidFields) as stale:
            _post(w, {**confirmed, "offset": 60})
        assert stale.value.fields == ["expected_digest"]
    calls.clear()
    save = {**confirmed, "request_key": key()}
    assert len(json.dumps(save, separators=(",", ":")).encode()) < 256 * 1024
    linked = _save(w, save)
    assert not calls and data._counts(w["db"], ("pharmacy_dispensing_source_pairs",)) == (3600,)
    detail = _get(w, id=linked["read_source_id"])
    assert len(detail["record"]["versions"][0]["pairs"]) == 3600
    _save(w, _confirm(w, _existing(w, linked, "unlink", reason="wrong_link")))
    with pytest.raises(Conflict, match="version_conflict"):
        _get(w, id=linked["read_source_id"], offset=1, revision=detail["revision"])
