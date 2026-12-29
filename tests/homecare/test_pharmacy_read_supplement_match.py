"""手帳311を調剤資料に全文転記せず、原本のRPに対応する用法の比較だけを保留する。"""
from copy import deepcopy

import pytest

from homecare_store import transaction
from homecare_testkit import REGISTRY
import pharmacy_dispensing_comparison as comparison
import pharmacy_dispensing_sources as documents
import pharmacy_prescriptions as prescriptions
import pharmacy_read_matches as matches
import pharmacy_read_session as session
import pharmacy_techo as techo
from rx_origin_cases import ISSUED, USAGE
from rx_testkit import line
from techo_testkit import encode, example, oral_rp
from test_pharmacy_read_register import ITEM, TWICE, desk as desk, scanned, write


def _rp(n):
    drug, usage = oral_rp(n, name=ITEM["name"], usage=USAGE)
    return [drug, usage.replace(",1,,1", f",2,{TWICE},1")]


def _line(**fields):
    return line(ITEM["name"], amount="2", days=14, usage=USAGE, code=TWICE, per_day=2, **fields)


@pytest.mark.parametrize("supplements,note,creator", [
    ([], "", 1),
    ([], "隔日", 1),
    ([{"kind": "3", "text": "隔日"}], "隔日", 1),
    ([{"kind": "3", "text": "隔日"}], "合成の別の補足", 1),
    ([], "Q14OMITTED311", 2),
])
def test_notebook_supplement_never_supplies_an_181_kind_or_confirms_a_match(desk, supplements, note, creator):
    db, actor, pid = desk["db"], desk["clerk"], desk["patient"]
    rows = example(date="R081218")[:7] + _rp(1)
    if note:
        rows.append(f"311,1,{note},{creator}")
    raw = encode(rows)
    document, = techo.assemble([techo.read_part(raw)])["documents"]
    section, = techo.parse(document)["prescriptions"]
    rx = prescriptions.create(db, {"patient_id": pid, "issued_on": ISSUED, "department": section["department"],
                                   "institution": section["institution"]["name"],
                                   "lines": [_line(supplements=supplements)]}, actor=actor)
    draft = scanned(desk, raw)
    rid = draft["read_id"]
    held = session.STORE.read(rid, staff_id=actor, patient_id=pid, allowed=None)
    assert held.read_key == session.read_key(document.digest, 0)
    original, = held.source_lines
    assert original.unknown_reasons.count("usage") == int(bool(note))
    initial, = draft["matches"]
    entered, = draft["record"]["lines"]
    assert entered["comment"] == (note if creator == 1 else "")
    assert entered["direction"]["supplements"] == []
    # 正式な用法を選び、コメントを消しても、原本の311を種別付きの指示に読み替えない。
    values = {"patient_id": pid, "issued_on": ISSUED, "institution": draft["record"]["institution"],
              "department": draft["record"]["department"],
              "lines": [_line(selection_digest=entered["selection_digest"])]}
    shown = write(desk, "prescription.preview", {"values": values, "read": {
        "id": rid, "row_ids": [1], "selected_usage_rows": [1], "excluded": []}})
    candidate, = shown["matches"]
    expected = "unknown" if note else "same"
    if note:
        assert initial["differences"]["usage"] == "unknown"
    assert candidate["differences"] == {"drug": "same", "days": "same", "usage": expected}

    access = {"patient_id": pid, "actor": actor, "allowed": None, "expected_patient_version": 1}
    target = {**access, "prescription_id": rx["prescription_id"], "prescription_version": rx["version"]}
    fresh = comparison.compare(db, REGISTRY, **target, read_id=rid)
    with transaction(db):
        saved = documents.create_tx(db, REGISTRY, **access, read_id=rid)
    session.consume(rid)
    stored = comparison.compare(db, REGISTRY, **target, read_source_id=saved["read_source_id"], expected_version=1)
    assert stored["comparisons"] == fresh["comparisons"] and stored["source"]["lines"] == fresh["source"]["lines"]
    pair, = stored["comparisons"]
    assert pair["fields"]["usage"]["status"] == expected
    assert pair["fields"]["days"]["status"] == "same"
    assert stored["fields"]["split_number"]["status"] == "unknown"
    if creator != 1:
        assert section["omitted"] == {"311": 1}
        assert note not in repr((section, draft, shown, fresh, stored))
        assert not any(note in statement for statement in db.iterdump())


def test_only_the_original_rp_is_held_even_after_reordering_or_removing_its_first_line(desk):
    drug, usage = _rp(1)
    raw = encode([*example()[:7], drug, "281,1,合成の補足,1", drug, usage, "311,1,隔日,1", *_rp(2)])
    draft = scanned(desk, raw)
    held = session.STORE.read(draft["read_id"], staff_id=desk["clerk"], patient_id=desk["patient"], allowed=None)
    assert ["usage" in row.unknown_reasons for row in held.source_lines] == [True, True, False]
    record = draft["record"]
    original = deepcopy(record)
    first = matches.from_read(record, held.origin())
    assert [key is None for key in matches._facts(first["lines"])[1]] == [True, True, False]
    # RP2 が先頭、追記が2行目、RP1の2剤目だけを最後に残す。
    entered = {**record, "lines": [record["lines"][2], _line(), record["lines"][1]]}
    read = {"id": draft["read_id"], "row_ids": [3, None, 2], "excluded": [1]}
    verified = session.verify(desk["db"], REGISTRY, read, {**entered, "patient_id": desk["patient"]},
                              staff_id=desk["clerk"], allowed=None)
    moved = matches.from_read(entered, verified)
    assert [key is None for key in matches._facts(moved["lines"])[1]] == [False, False, True]
    assert record == original
