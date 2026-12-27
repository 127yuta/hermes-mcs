"""完全合成の処方と手帳で、処方元の統合・診療科の欠落・原本の施設コードを照合する。"""
import json

import pytest

import homecare_store as store
import pharmacy_prescriptions as prescriptions
import pharmacy_read_matches as matching
import pharmacy_sources as sources
import rx_origin_cases as origin
from rx_testkit import line
import test_pharmacy_dispensing_sources as data


@pytest.fixture
def world(db, monkeypatch):
    with data.synthetic_ledger(db, monkeypatch) as w:
        yield w


def _request(name, department="", code=None):
    record = {"institution": name, "department": department, "issued_on": origin.ISSUED,
              "lines": [line("合成後発錠５ｍｇ", days=10, drug_code="690000012")]}
    return matching.from_read(record, {"source_institution": name, "source_department": department,
                                       "source_institution_code": code})


def _values(w, name, department):
    return {"patient_id": w["patient"], "issued_on": origin.ISSUED, "institution": name, "department": department,
            "lines": [line("合成薬A錠５ｍｇ", days=7)]}


def _original(w, *, retain=True):
    db = w["db"]
    rid = data._scan(w)
    held = w["store"].read(rid, staff_id=w["actor"], patient_id=w["patient"], allowed=None)
    read = {**held.origin(), "read_key": held.read_key, "terms": {}}
    values = _values(w, held.source_institution, held.source_department or "")
    digest = prescriptions.draft(db, values, read=read)["digest"]
    with store.transaction(db):
        rx = prescriptions.create_tx(db, values, actor=w["actor"], read=read, expected_digest=digest)
        key = db.execute("SELECT read_source_id FROM pharmacy_read_prescriptions WHERE prescription_id=?",
                         (rx["prescription_id"],)).fetchone()[0]
        if retain:
            data._create(w, rid, read_source_id=key)
    return rx, key


def _matching(w, *requests):
    db, reads = w["db"], []
    changes = db.total_changes
    db.set_trace_callback(lambda sql: reads.append(sql) if sql.lstrip().upper().startswith(("SELECT", "WITH")) else None)
    try:
        result = matching.compare_many(db, w["patient"], requests)
    finally:
        db.set_trace_callback(None)
    assert db.total_changes == changes and len(reads) == 3
    return result


def test_code_is_available_to_matching_only_for_the_same_origin_patient_and_unchanged_institution(world):
    w, db = world, world["db"]
    rx, _ = _original(w)
    request = _request("合成別表記", code="1319100001")
    same, different, both_departments, unknown = _matching(
        w, request, _request("合成別表記", code="1319100002"), _request("合成別表記", "外科", "1319100001"),
        _request("合成別表記"))
    assert same["conflicts"] == [{"id": rx["prescription_id"], "version": 1, "reason": "same_institution",
                                  "source_key": rx["source_id"]}]
    assert same["duplicate"] is None and same["matches"][0]["differences"]["drug"] == "different"
    assert not any(r["matches"] for r in (different, both_departments, unknown))
    assert not matching.compare(db, w["other"], request)["matches"]
    assert not {"source_institution_code", "merged_institution"}.intersection(
        prescriptions.history_headers(db, w["patient"])[0].keys())
    assert all(key not in json.dumps(same) for key in ("read_source_id", "read_key", "1319100001", "merged_institution"))
    prescriptions.update(db, rx["prescription_id"], {"department": "外科"}, expected_version=1, actor=w["actor"])
    assert not _matching(w, request)[0]["matches"]
    prescriptions.update(db, rx["prescription_id"], {"institution": "合成訂正先", "department": "内科"},
                         expected_version=2, actor=w["actor"])
    assert not _matching(w, request)[0]["matches"]


def test_later_association_and_old_or_released_records_are_not_original_evidence(world):
    w, db = world, world["db"]
    rx, key = _original(w)
    request = _request("合成別表記", code="1319100001")
    other = prescriptions.create(db, _values(w, "合成他院", "内科"), actor=w["actor"])
    pairs = [{"source_position": 1, "prescription_position": 1},
             *({"source_position": pos, "unmatched_reason": "unmatched"} for pos in (2, 3, 4))]
    data._link(w, key, other, pairs)
    assert not _matching(w, request)[0]["matches"]
    data._append(w, key, 2, "stale")
    assert not _matching(w, request)[0]["matches"]
    data._link(w, key, rx, pairs, version=3)
    assert [c["id"] for c in _matching(w, request)[0]["conflicts"]] == [rx["prescription_id"]]
    data._append(w, key, 4, "voided")
    assert not _matching(w, request)[0]["matches"]
    prescriptions.void(db, rx["prescription_id"], "entry_error", "", actor=w["actor"], expected_version=1)
    _, replacement = _original(w, retain=False)
    assert replacement != key and not _matching(w, request)[0]["matches"]


@pytest.mark.parametrize("input_is_alias", [False, True])
def test_only_current_merge_targets_supply_missing_department_matches_and_change_review_keys(world, input_is_alias):
    w, db, actor = world, world["db"], world["actor"]
    recorded, incoming = ("合成新院", "合成旧院") if input_is_alias else ("合成旧院", "合成新院")
    saved = prescriptions.create(db, _values(w, recorded, "" if input_is_alias else "内科"), actor=actor)
    with store.transaction(db):
        old = sources.link_or_create_tx(db, "合成旧院", "内科")
        new = sources.link_or_create_tx(db, "合成新院", "内科")
    request = _request(incoming, "内科" if input_is_alias else "")
    direct = _request(recorded)
    before, previous = _matching(w, request, direct)
    assert not before["matches"] and previous["conflicts"][0]["source_key"] == saved["source_id"]
    merged = sources.merge(db, old, new, "合成の統合", expected_version=1, actor=actor)
    after, current, unrelated, other_dept = _matching(w, request, direct, _request("合成新院分院"),
                                                     _request(incoming, "外科"))
    assert [c["reason"] for c in after["conflicts"]] == ["same_institution"]
    assert after["matches"][0]["institution"] == recorded
    assert not unrelated["matches"] and not other_dept["matches"]
    if input_is_alias:
        assert (before["source_key"], after["source_key"]) == (old, new)
    else:
        assert (previous["conflicts"][0]["source_key"], current["conflicts"][0]["source_key"]) == (old, new)
    sources.unmerge(db, old, "合成の解除", expected_version=merged["version"], actor=actor)
    assert _matching(w, request, direct) == [before, previous]
