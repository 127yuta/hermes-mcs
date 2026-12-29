"""自局調剤の再照合。完全合成の原本で関連版、原本の保有者、取消・復元の順序と競合を検査する。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import sqlite3
from threading import Barrier

import pytest

import homecare_auth
from homecare_records import InvalidFields
import homecare_store as store
import homecare_testkit as kit
import pharmacy_dispensing as dispensing
import pharmacy_dispensing_lifecycle as lifecycle
import pharmacy_prescriptions as prescriptions
import pharmacy_read_session as session
import pharmacy_receipts as receipts
from rx_testkit import line
import test_pharmacy_dispensing_sources as data

# Splitting and combining may both occur. Every source and target row remains accounted for.
_MANY = (*data.PAIRS, {"source_position": 1, "prescription_position": 2})
_ONE = ({"source_position": 1, "prescription_position": 1},
        *({"source_position": pos, "unmatched_reason": "unmatched"} for pos in (2, 3, 4)))
_BUSINESS = (*data._BUSINESS, "pharmacy_visit_records", "pharmacy_report_copies", "pharmacy_rx_receipts")


@pytest.fixture
def world(db, monkeypatch):
    with data.synthetic_ledger(db, monkeypatch) as w:
        yield w


def _link(rx, pairs=_MANY):
    return {"action": "link", "prescription_id": rx["prescription_id"], "prescription_version": rx["version"],
            "pairs": pairs}


def _change(w, key, version, *, preview=False, **request):
    db = w["db"]
    args = {**w["access"], "patient_id": w["patient"], "expected_patient_version": 1, "read_source_id": key,
            "expected_version": version, **request}
    if preview:
        before = db.total_changes
        try:
            return lifecycle.review(db, kit.REGISTRY, **args)
        finally:
            assert db.total_changes == before
    with store.transaction(db):
        return lifecycle.change_tx(db, kit.REGISTRY, **args)


def _held(w, key):
    return bool(w["db"].execute("SELECT released_at IS NULL FROM pharmacy_read_sources WHERE read_source_id=?",
                                (key,)).fetchone()[0])


def _void(w, rx):
    return prescriptions.void(w["db"], rx["prescription_id"], "entry_error", "",
                              expected_version=rx["version"], actor=w["actor"])


def _restore(w, rx):
    return prescriptions.restore(w["db"], rx["prescription_id"], "合成の取消訂正",
                                 expected_version=rx["version"], actor=w["actor"])


def _update_paper(w, rx, current, expiry="2026-12-24"):
    values = {"paper_origin": {"split": {"total": 3, "current": current}, "expires_on": expiry}}
    db, key, version = w["db"], rx["prescription_id"], rx["version"]
    draft = prescriptions.draft(db, values, prescription_id=key, expected_version=version)
    return prescriptions.update(db, key, values, actor=w["actor"], expected_version=version,
                                expected_digest=draft["digest"])


@pytest.mark.parametrize("legacy", [False, True])
def test_paper_links_across_editions_are_rechecked_in_one_batch(world, monkeypatch, legacy):
    from test_pharmacy_work_instructions import _legacy_digest

    w, db = world, world["db"]

    def link(rx, day):
        key = data._create(w, data._scan(w, data._book(day)))
        with monkeypatch.context() as previous:
            if legacy:
                previous.setattr(dispensing, "content_digest", _legacy_digest)
            _change(w, key, 1, **_link(rx))
        return key, data._history(w, key)

    def measure(rx):
        statements = []
        before = db.total_changes
        with store.transaction(db):
            db.set_trace_callback(statements.append)
            try:
                lifecycle.prescription_changed_tx(db, rx, actor=w["actor"])
            finally:
                db.set_trace_callback(None)
        assert db.total_changes == before
        assert sum("FROM pharmacy_paper_prescriptions" in sql for sql in statements) == int(legacy)
        return len(statements)

    first = _update_paper(w, data._prescription(w), 1)
    links = [link(first, "R081218")]
    one = measure(first)
    expiry = _update_paper(w, first, 1, "2026-12-25")
    links.extend(link(expiry, day) for day in ("R081219", "R081220"))
    assert measure(expiry) == one
    assert all(data._history(w, key) == saved for key, saved in links)

    _update_paper(w, expiry, 2, "2026-12-25")
    for key, saved in links:
        current = data._history(w, key)
        assert current["state"] == "stale" and current["version"] == saved["version"] + 1
        assert current["versions"][:-1] == saved["versions"]
        assert current["versions"][-1]["reason"] == "prescription_changed"


@pytest.mark.parametrize("state,allowed", [
    ("pending", {"link": "linked", "void": "voided"}),
    ("linked", {"unlink": "pending", "void": "voided"}),
    ("stale", {"link": "linked", "void": "voided"}),
    ("voided", {"restore": "pending"}),
])
def test_each_action_requires_its_own_starting_state_in_preview_and_storage(world, state, allowed):
    w, db = world, world["db"]
    rx, key = data._prescription(w), data._create(w, data._scan(w))
    _change(w, key, 1, **_link(rx))
    if state == "pending":
        _change(w, key, 2, action="unlink", reason="wrong_link")
        again, = data.scan(w, [data.encode(data._book())], staff=w["actor"])["drafts"]
        assert again["blocked"] == "already_registered" and not again.get("read_id")
    elif state == "stale":
        rx = prescriptions.update(db, rx["prescription_id"], {"issued_on": "2026-12-16"},
                                  expected_version=1, actor=w["actor"])
    elif state == "voided":
        _change(w, key, 2, action="void", reason="duplicate")
    before = data._history(w, key)
    assert before["state"] == state
    for request in (_link(rx), {"action": "unlink", "reason": "wrong_link"},
                    {"action": "void", "reason": "entry_error"}, {"action": "restore", "reason": "voided_in_error"}):
        target = allowed.get(request["action"])
        if not target:
            for preview in (True, False):
                with pytest.raises(store.Conflict, match="version_conflict"):
                    _change(w, key, before["version"], preview=preview, **request)
            continue
        proposed = _change(w, key, before["version"], preview=True, **request)
        assert proposed["state"] == target and proposed["version"] == before["version"] + 1
        db.execute("SAVEPOINT transition")
        try:
            assert _change(w, key, before["version"], **request) == proposed
            assert _held(w, key) == (target != "voided")
        finally:
            db.execute("ROLLBACK TO transition")
            db.execute("RELEASE transition")
    assert data._history(w, key) == before


def test_reviewed_operations_require_the_live_subject_actor_scope_and_specific_reason(world):
    w, db = world, world["db"]
    rx, other = data._prescription(w), data._prescription(w, w["other"])
    rid = data._scan(w)
    key = data._create(w, rid)
    first = data._history(w, key)
    before = data._counts(db, _BUSINESS)
    with pytest.raises(RuntimeError):
        lifecycle.change_tx(db, kit.REGISTRY, w["patient"], key, **w["access"], expected_patient_version=1,
                            expected_version=1, **_link(rx))
    for preview in (True, False):
        for malformed in (True, str(w["patient"]), 2 ** 64):
            with pytest.raises(InvalidFields):
                _change(w, key, 1, preview=preview, action="void", reason="duplicate", patient_id=malformed)
        for change in ({"actor": w["clerk"]}, {"actor": None}, {"allowed": set()}, {"patient_id": w["other"]},
                       {"expected_patient_version": 2}, {"expected_version": True}, {"prescription_version": 2},
                       _link(other)):
            with pytest.raises(ValueError):
                _change(w, key, 1, preview=preview, **{**_link(rx), **change})
        with homecare_auth.bounded("read_only"), pytest.raises(ValueError, match="auth_required"):
            _change(w, key, 1, preview=preview, **_link(rx))
        for bad in ({"action": "stale"}, {"action": []}, {"action": "void"}, {"action": "void", "reason": "Q15TEXT"},
                    {**_link(rx), "reason": "wrong_link"}, _link(rx, (*_MANY, _MANY[-1])),
                    {**_link(rx), "action": "void", "reason": "wrong_patient"}):
            with pytest.raises(InvalidFields):
                _change(w, key, 1, preview=preview, **bad)
        for action, reason in (("unlink", "wrong_link"), ("restore", "voided_in_error")):
            with pytest.raises(store.Conflict):
                _change(w, key, 1, preview=preview, action=action, reason=reason)
    assert data._history(w, key) == first
    request = _link(rx)
    preview = _change(w, key, 1, preview=True, **request)
    assert preview == _change(w, key, 1, **request) == {
        "read_source_id": key, "patient_id": w["patient"], "state": "linked", "version": 2,
        "prescription_id": rx["prescription_id"], "prescription_version": 1}
    assert len(data._history(w, key)["versions"][1]["pairs"]) == len(_MANY)
    for version in (1, 2):
        with pytest.raises(store.Conflict):
            _change(w, key, version, **request)
    data.setting(db, w["actor"], session.SETTING_ENABLED, False)
    _change(w, key, 2, action="unlink", reason="wrong_link")
    with pytest.raises(ValueError, match="scan_unavailable"):
        _change(w, key, 3, **request)
    assert _held(w, key)
    _change(w, key, 3, action="void", reason="wrong_patient")
    assert not _held(w, key)
    with pytest.raises(store.Conflict):
        _change(w, key, 4, action="void", reason="duplicate")
    _change(w, key, 4, action="restore", reason="voided_in_error")
    data.setting(db, w["actor"], session.SETTING_ENABLED, True)
    again, = data.scan(w, [data.encode(data._book())], staff=w["actor"])["drafts"]
    assert again["blocked"] == "already_registered" and not again.get("read_id")
    history = data._history(w, key)
    assert history["state"] == "pending" and history["lines"] == first["lines"]
    assert [v["reason"] for v in history["versions"]] == [
        "held", "linked", "wrong_link", "wrong_patient", "voided_in_error"]
    assert not history["versions"][-1]["pairs"] and _held(w, key)
    assert data._counts(db, _BUSINESS) == before


def _rows(change=None):
    rows = [line("合成薬A錠５ｍｇ", days=7, amount="2" if change == "amount" else "1", started_on=data.origin.ISSUED),
            line("合成後発錠５ｍｇ", drug_code="690000012", days=7, started_on=data.origin.ISSUED)]
    if change == "order":
        rows.reverse()
    if change == "strength":
        rows[1] = line("合成後発錠１０ｍｇ", drug_code="690000014", days=7, started_on=data.origin.ISSUED)
    return rows


@pytest.mark.parametrize("change", ["order", "strength", "amount", "date", "position", "receipt", "period", "note"])
def test_only_an_instruction_or_correspondence_change_expires_the_current_link(world, change):
    w, db = world, world["db"]
    rx = prescriptions.create(db, {"patient_id": w["patient"], "issued_on": data.origin.ISSUED, "lines": _rows()},
                              actor=w["actor"])
    ident = rx["prescription_id"]
    # Historic positions can be non-contiguous. A replacement may renumber them without changing the drug content.
    offset = 5 if change == "position" else 0
    if offset:
        db.execute("UPDATE pharmacy_prescription_lines SET position=position+? WHERE prescription_id=?", (offset, ident))
    pairs = [{"source_position": i, "prescription_position": (1 if i <= 2 else 2) + offset} for i in range(1, 5)]
    key = data._create(w, data._scan(w))
    _change(w, key, 1, **_link(rx, pairs))
    linked = data._history(w, key)
    if change == "receipt":
        with store.transaction(db):
            item = receipts.record_tx(db, {"patient_id": w["patient"], "channel": "fax",
                                           "received_at": "2026-12-17T09:30"}, actor=w["actor"])
            receipts.link_tx(db, item["receipt_id"], ident, expected_version=1, actor=w["actor"])
        current = prescriptions.prescription(db, ident)
    elif change == "period":
        current = prescriptions.confirm_periods(db, ident, expected_version=1, registry=kit.REGISTRY, actor=w["actor"])
    else:
        values = {"date": {"issued_on": "2026-12-16"}, "note": {"note": "合成の訂正"},
                  "position": {"note": "合成の追記"}}.get(change, {"lines": _rows(change), "prep_groups": [], "mixes": []})
        current = prescriptions.update(db, ident, values, expected_version=1, actor=w["clerk"])
    assert current["version"] == 2
    saved = data._history(w, key)
    assert saved["versions"][:2] == linked["versions"] and saved["versions"][1]["prescription_version"] == 1
    assert _held(w, key)
    if change in ("receipt", "period", "note"):
        assert saved == linked
        return
    if change == "position":
        assert dispensing.content_digest(rx) == dispensing.content_digest(current)
    assert (saved["state"], saved["version"]) == ("stale", 3)
    assert saved["versions"][-1]["reason"] == "prescription_changed"
    assert saved["versions"][-1]["actor_staff_id"] == w["clerk"] and not saved["versions"][-1]["pairs"]
    with pytest.raises(store.Conflict):
        _change(w, key, 3, action="unlink", reason="wrong_link")
    with pytest.raises(store.Conflict):
        _change(w, key, 3, **_link(rx, pairs))
    fresh = [{**edge, "prescription_position": edge["prescription_position"] - offset} for edge in pairs]
    _change(w, key, 3, **_link(current, fresh))
    latest = data._history(w, key)
    assert latest["versions"][:-1] == saved["versions"]
    assert latest["versions"][-1]["reason"] == "relinked" and latest["versions"][-1]["prescription_version"] == 2


@pytest.mark.parametrize("first", ["prescription", "document"])
def test_the_last_live_original_owner_releases_the_key_and_neither_restore_rebinds(world, first):
    w = world
    rx, key = data.shared_original(w)
    _change(w, key, 1, **_link(rx, _ONE))
    prior = data._history(w, key)
    if first == "prescription":
        cancelled = _void(w, rx)
        assert _held(w, key) and data._history(w, key)["state"] == "stale"
        _change(w, key, 3, action="void", reason="entry_error")
    else:
        _change(w, key, 2, action="void", reason="entry_error")
        assert _held(w, key) and prescriptions.prescription(w["db"], rx["prescription_id"]) == rx
        cancelled = _void(w, rx)
    assert not _held(w, key)
    version = 4 if first == "prescription" else 3
    if first == "prescription":
        _restore(w, cancelled)
        assert _held(w, key) and data._history(w, key)["state"] == "voided"
        _change(w, key, version, action="restore", reason="voided_in_error")
    else:
        _change(w, key, version, action="restore", reason="voided_in_error")
        assert _held(w, key)
        _restore(w, cancelled)
    saved = data._history(w, key)
    assert saved["versions"][:2] == prior["versions"] and saved["lines"] == prior["lines"]
    assert saved["state"] == "pending" and saved["version"] == version + 1
    assert not saved["versions"][-1]["pairs"] and _held(w, key)
    assert data._counts(w["db"], ("pharmacy_read_sources", "pharmacy_dispensing_sources")) == (1, 1)


def test_shared_origin_blocks_an_unrelated_live_target_and_reactivation_after_relink(world):
    w = world
    rx, key = data.shared_original(w)
    other = data._prescription(w)
    for preview in (False, True):
        with pytest.raises(store.Conflict, match="read_registered"):
            _change(w, key, 1, preview=preview, **_link(other))
    _change(w, key, 1, **_link(rx, _ONE))
    cancelled = _void(w, rx)
    assert data._history(w, key)["versions"][-1]["reason"] == "prescription_voided"
    _change(w, key, 3, **_link(other))
    current = data._history(w, key)
    with pytest.raises(store.Conflict, match="read_registered"):
        _restore(w, cancelled)
    assert data._history(w, key) == current and _held(w, key)
    assert prescriptions.prescription(w["db"], rx["prescription_id"])["voided_at"] is not None
    _change(w, key, 4, action="unlink", reason="wrong_link")
    _restore(w, cancelled)
    assert data._history(w, key)["state"] == "pending"


def test_only_current_links_to_the_affected_prescription_are_invalidated(world):
    w = world
    rx, other = data._prescription(w), data._prescription(w)
    a, b, c = [data._create(w, data._scan(w, data._book(date))) for date in ("R081218", "R081219", "R081220")]
    for key in (a, b, c):
        _change(w, key, 1, **_link(rx))
    _change(w, b, 2, action="unlink", reason="wrong_link")
    _change(w, c, 2, action="unlink", reason="wrong_link")
    _change(w, c, 3, **_link(other))
    preserved = [data._history(w, key) for key in (b, c)]
    cancelled = _void(w, rx)
    stale = data._history(w, a)
    assert stale["state"] == "stale" and _held(w, a)
    _restore(w, cancelled)
    assert data._history(w, a) == stale
    assert [data._history(w, key) for key in (b, c)] == preserved


@pytest.mark.parametrize("fault", ["edition", "stale", "release", "audit"])
def test_an_interrupted_transition_rolls_back_the_prescription_source_key_and_audit(world, fault):
    w, db = world, world["db"]
    rx, key = data._prescription(w), data._create(w, data._scan(w))
    _change(w, key, 1, **_link(rx))
    tables = (*data._TABLES, "pharmacy_read_sources", "audit_events", *_BUSINESS)
    counts, history = data._counts(db, tables), data._history(w, key)
    event = {"edition": "INSERT ON pharmacy_dispensing_source_versions",
             "stale": "UPDATE ON pharmacy_dispensing_sources WHEN NEW.state='stale'",
             "release": "UPDATE OF released_at ON pharmacy_read_sources",
             "audit": "INSERT ON audit_events WHEN NEW.kind='pharmacy.dispensing-source.voided'"}[fault]
    db.execute(f"CREATE TEMP TRIGGER interrupt BEFORE {event} BEGIN SELECT RAISE(ABORT,'stop'); END")
    with pytest.raises(sqlite3.IntegrityError, match="stop"):
        if fault == "stale":
            _void(w, rx)
        else:
            _change(w, key, 2, action="void", reason="entry_error")
    assert _held(w, key) and data._history(w, key) == history
    assert prescriptions.prescription(db, rx["prescription_id"]) == rx
    assert data._counts(db, tables) == counts
    assert not db.execute("PRAGMA foreign_key_check").fetchall()


@pytest.mark.parametrize("race", ["restore", "unlink", "relink"])
def test_two_writers_leave_one_owner_and_a_contiguous_document_history(tmp_path, monkeypatch, race):
    path = tmp_path / "ledger.db"
    barrier = Barrier(2, timeout=10)
    with closing(kit.connect(path)) as db, data.synthetic_ledger(db, monkeypatch) as w:
        second = kit.staff(db, w["actor"], name="合成 薬剤師二", codes=("pharmacy.pharmacist",))["staff_id"]
        rx, key = data.shared_original(w)
        _change(w, key, 1, **_link(rx, _ONE))
        if race == "restore":
            cancelled = _void(w, rx)
            _change(w, key, 3, action="void", reason="entry_error")
            rid = data._scan(w)
        elif race == "relink":
            current = prescriptions.update(db, rx["prescription_id"], {"issued_on": "2026-12-16"},
                                           expected_version=1, actor=w["actor"])
        before = data._history(w, key)

        def compete(actor):
            with closing(kit.connect(path)) as conn:
                staff = {**w, "db": conn, "actor": actor, "access": {"actor": actor, "allowed": None}}
                barrier.wait()
                try:
                    if race == "restore":
                        if actor == second:
                            _change(staff, key, 4, action="restore", reason="voided_in_error")
                        else:
                            data._create(staff, rid)
                    elif race == "unlink":
                        _change(staff, key, 2, action="unlink", reason="wrong_link")
                    else:
                        _change(staff, key, 3, **_link(current, _ONE))
                except store.Conflict as exc:
                    return str(exc)
                return "saved"

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(compete, [w["actor"], second]))
        assert sorted(results) == sorted(["saved", "read_registered" if race == "restore" else "version_conflict"])
        assert db.execute("SELECT count(*) FROM pharmacy_read_sources WHERE released_at IS NULL").fetchone()[0] == 1
        after = data._history(w, key)
        assert after["versions"][:before["version"]] == before["versions"]
        assert [v["version"] for v in after["versions"]] == list(range(1, after["version"] + 1))
        if race == "restore" and results[0] == "saved":
            assert after == before and not _held(w, key)
            with pytest.raises(store.Conflict, match="read_registered"):
                _restore(w, cancelled)
        else:
            assert after["version"] == before["version"] + 1 and _held(w, key)
            assert after["state"] == ("linked" if race == "relink" else "pending")
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
