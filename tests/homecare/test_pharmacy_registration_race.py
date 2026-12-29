"""同日・同じ処方元の新規受付を、別の職員の2接続で確認して登録する（#1610）。"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from threading import Barrier

import pytest

from homecare_records import InvalidFields
from homecare_store import Conflict
from homecare_testkit import connect
import pharmacy_prescriptions as prescriptions
from techo_testkit import encode, example
from test_pharmacy_read_register import count, desk as desk, key, reviewed, scanned, write


@pytest.fixture
def other(desk, tmp_path):
    with closing(connect(tmp_path / "rx.db")) as db:
        yield {**desk, "db": db, "clerk": desk["pharmacist"]}


def _book(desk, kind="temporary", *, different=False):
    lines = example()
    if different:
        # 除外する薬の量だけ違う。交付日・調剤日・採った薬が同じで、原本のキーだけ異なる。
        lines = [line.replace(",1.5,g,", ",2.5,g,") for line in lines]
    values, read = reviewed(desk, scanned(desk, encode(lines)))
    return {"values": {**values, "prescription_kind": kind}, "read": read}


def _regular(desk, book, method):
    values = {**book["values"], "prescription_kind": "regular"}
    if method == "manual":
        return {"values": values}
    old = prescriptions.create(desk["db"], {**values, "issued_on": "2024-11-17"}, actor=desk["clerk"])
    request = {"values": {**values, "copied_from": old["prescription_id"], "prep_groups": [], "mixes": []},
               "expected_source_version": old["version"], "expected_patient_version": 1}
    if method == "do":
        request["expected_previous_key"] = f"source:{old['source_id']}"
    return request


def _confirm(desk, request, *, conflicts=0):
    shown = write(desk, "prescription.preview", request)
    body = {**request, "request_key": key(), "expected_digest": shown["digest"]}
    if not conflicts:
        assert "registration" not in shown
        return body
    registration = shown["registration"]
    assert registration["count"] == conflicts
    return {**body, "registration_choice": {"action": "separate", "reason": "distinct",
                                             "review": registration["review"]},
            "expected_digest": registration["digests"]["distinct"]}


def _save(desk, body):
    return write(desk, "prescription.create", body)["record"]


def _stale(desk, body):
    with pytest.raises(InvalidFields) as refused:
        _save(desk, body)
    assert refused.value.fields == ["expected_digest"]
    assert refused.value.request_key_unused is True


def _check(desk, saved, *, history=0):
    """保存に成功した順の (担当者, 登録結果) と、取引に含まれる全件数を照らす。"""
    db = desk["db"]
    n = len(saved)
    reads = sum(record["entry_method"] == "read" for _, record in saved)
    assert count(desk) == history + n
    assert count(desk, "write_requests") == count(desk, "pharmacy_dispensing_orders") == n
    assert count(desk, "pharmacy_dispensing_events") == n
    assert count(desk, "pharmacy_read_sources") == count(desk, "pharmacy_read_prescriptions") == reads
    assert count(desk, "pharmacy_read_usage_mappings") == min(reads, 1)
    assert db.execute("SELECT count(DISTINCT read_key) FROM pharmacy_read_sources "
                      "WHERE released_at IS NULL").fetchone()[0] == reads
    steps = db.execute("SELECT o.prescription_id, o.kind, o.created_by, e.actor_staff_id, e.step, e.action "
                       "FROM pharmacy_dispensing_orders o JOIN pharmacy_dispensing_events e USING(order_id) "
                       "ORDER BY o.order_id")
    assert [tuple(row) for row in steps] == [
        (record["prescription_id"], record["prescription_kind"], who, who, "input", "done") for who, record in saved]
    assert dict(db.execute("SELECT kind, count(*) FROM audit_events WHERE kind LIKE 'pharmacy.%' GROUP BY kind")) == {
        "pharmacy.prescription.create": history + n, "pharmacy.dispensing.create": n, "pharmacy.dispensing.done": n,
        **({"pharmacy.read-mapping.save": 1} if reads else {}),
        **({"pharmacy.prescription.separate": n - 1} if n > 1 else {})}
    created = db.execute("SELECT actor_staff_id, entity_id FROM audit_events "
                         "WHERE kind='pharmacy.prescription.create' ORDER BY event_id")
    assert [tuple(row) for row in created][history:] == [(who, record["prescription_id"]) for who, record in saved]
    if n == 2:
        who, record = saved[1]
        row, = db.execute("SELECT actor_staff_id, entity_id, before_json, after_json FROM audit_events "
                          "WHERE kind='pharmacy.prescription.separate'")
        assert tuple(row[:3]) == (who, record["prescription_id"], None)
        assert json.loads(row[3]) == {"reason": "distinct", "count": 1}


@pytest.mark.parametrize("method", ["manual", "copy", "do"])
@pytest.mark.parametrize("book_first", [True, False])
def test_regular_and_temporary_need_a_fresh_decision_after_the_other_commit(desk, other, method, book_first):
    book = _book(desk)
    regular = _regular(other, book, method)
    history = int(method != "manual")
    first, second = (desk, book), (other, regular)
    if not book_first:
        first, second = second, first
    a, b = _confirm(*first), _confirm(*second)
    winner, loser = first[0], second[0]
    saved = [(winner["clerk"], _save(winner, a))]
    if book_first and method == "do":
        # 「前回」の約束が先に失効する。履歴からの複製とは違い、同じコピー元での再確認もできない。
        with pytest.raises(Conflict, match="version_conflict") as refused:
            _save(loser, b)
        assert refused.value.request_key_unused is True
        with pytest.raises(Conflict, match="version_conflict"):
            _confirm(*second, conflicts=1)
        _check(desk, saved, history=history)
        return
    _stale(loser, b)
    _check(desk, saved, history=history)
    decision = _confirm(*second, conflicts=1)
    saved.append((loser["clerk"], _save(loser, decision)))
    assert _save(loser, decision)["prescription_id"] == saved[1][1]["prescription_id"]
    assert {row["entry_method"] for _, row in saved} == {"read", "manual" if method == "manual" else "copy"}
    assert {row["prescription_kind"] for _, row in saved} == {"regular", "temporary"}
    _check(desk, saved, history=history)


def test_different_keys_cannot_race_past_confirmation(desk, other, tmp_path):
    attempts = [(desk, _book(desk)), (other, _book(other, "regular", different=True))]
    bodies = [_confirm(*attempt) for attempt in attempts]
    start = Barrier(2, timeout=10)

    def submit(index):
        with closing(connect(tmp_path / "rx.db")) as db:
            start.wait()
            try:
                return _save({**attempts[index][0], "db": db}, bodies[index])
            except InvalidFields as refused:
                assert refused.fields == ["expected_digest"] and refused.request_key_unused is True
                return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, (0, 1)))
    assert results.count(None) == 1
    loser = results.index(None)
    winner = 1 - loser
    saved = [(attempts[winner][0]["clerk"], results[winner])]
    _check(desk, saved)
    who, request = attempts[loser]
    saved.append((who["clerk"], _save(who, _confirm(who, request, conflicts=1))))
    assert {row["prescription_kind"] for _, row in saved} == {"regular", "temporary"}
    _check(desk, saved)


def test_a_new_candidate_invalidates_an_already_separate_decision(desk, other):
    book = _book(desk)
    regular = _regular(other, book, "manual")
    first = _save(other, _confirm(other, regular))
    pending = _confirm(desk, book, conflicts=1)
    extra = {"values": {**book["values"], "note": "合成の別受付"}}
    second = _save(other, _confirm(other, extra, conflicts=1))
    _stale(desk, pending)
    refreshed = _confirm(desk, book, conflicts=2)
    assert refreshed["expected_digest"] != pending["expected_digest"]
    assert refreshed["registration_choice"]["review"] != pending["registration_choice"]["review"]
    _check(desk, [(other["clerk"], first), (other["clerk"], second)])


def test_separate_does_not_reuse_the_same_active_original(desk, other):
    book, same = _book(desk), _book(other, "regular")
    assert book["read"]["id"] != same["read"]["id"]
    first = _save(desk, _confirm(desk, book))
    decision = _confirm(other, same, conflicts=1)
    # 登録済みの職員にも、別の職員の読取・確認を使う権限はない。
    with pytest.raises(ValueError, match="scan_expired") as wrong_actor:
        _save(desk, decision)
    assert wrong_actor.value.request_key_unused is True
    with pytest.raises(Conflict, match="read_registered") as refused:
        _save(other, decision)
    assert refused.value.request_key_unused is True
    _check(desk, [(desk["clerk"], first)])
