"""紙と手帳の患者照合・日付の選び直し・訂正時の調剤資料を合成台帳で確かめる。"""

import pytest

from homecare_records import InvalidFields
from homecare_store import Conflict
from techo_testkit import encode
import test_pharmacy_combined_register as combined
from test_pharmacy_combined_register import world as world
from test_pharmacy_dispensing_sources import _book
from test_pharmacy_read_register import key
from test_pharmacy_read_session import scan


def _paper_body(world, unknown):
    raw = combined._paper_raw()
    if unknown:
        raw = raw.replace(b"13,3300101", b"13,33001")
    paper, = scan(world, [raw], staff=world["actor"])["drafts"]
    assert paper["patient"] == ("unknown" if unknown else "match")
    return {
        "values": {"patient_id": world["patient"], "issued_on": "2026-12-17",
                   "institution": "合成医療法人 合成病院", "department": "内科", "prescriber": "合成 医師",
                   "lines": combined._completed_lines(paper), "prep_groups": [], "mixes": []},
        "read": {"id": paper["read_id"], "row_ids": [1], "excluded": []},
        "expected_patient_version": 1,
    }


@pytest.mark.parametrize("paper_unknown", [False, True])
@pytest.mark.parametrize("book_state", ["held", "unknown", "match"])
def test_each_source_requires_its_own_patient_confirmation(world, paper_unknown, book_state):
    link = {"pairs": combined._one_line_pairs()}
    if book_state == "held":
        link.update(read_source_id=combined._hold_book(world), expected_version=1)
    else:
        rows = _book()
        if book_state == "unknown":
            del rows[1]
        book, = scan(world, [encode(rows)], staff=world["actor"])["drafts"]
        assert book["patient"] == book_state
        link.update(read_id=book["read_id"])
    if paper_unknown:
        link["paper_patient_confirmed"] = True
    if book_state == "unknown":
        link["patient_confirmed"] = True
    body = {**_paper_body(world, paper_unknown), "dispensing_link": link}
    preview = combined._write(world, "prescription.preview", body)
    request = {**body, "expected_digest": preview["digest"], "request_key": key()}
    for field in ("paper_patient_confirmed", "patient_confirmed"):
        wrong = dict(link)
        if field in wrong:
            del wrong[field]
        else:
            wrong[field] = True
        for op, payload in (("preview", body), ("create", request)):
            with pytest.raises(InvalidFields):
                combined._write(world, "prescription." + op, {**payload, "dispensing_link": wrong})
    for value in (False, 1, "true", None):
        with pytest.raises(InvalidFields):
            combined._write(world, "prescription.preview", {
                **body, "dispensing_link": {**link, "paper_patient_confirmed": value}})
    assert world["db"].execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0] == 0
    saved = combined._write(world, "prescription.create", request)
    assert saved["dispensing_source"]["state"] == "linked"
    assert saved["dispensing_source"]["prescription_id"] == saved["record"]["prescription_id"]


def test_paper_date_conflict_allows_a_different_book_and_correction_shows_the_saved_link(world):
    book = combined._scan_book(world, date="R081216")
    body = _paper_body(world, False)
    with pytest.raises(InvalidFields) as err:
        combined._write(world, "prescription.preview", {**body, "dispensing_link": {"read_id": book["read_id"]}})
    assert err.value.fields == ["dispensing_link.dispensed_on"]
    with pytest.raises(Conflict, match="version_conflict"):
        combined._write(world, "prescription.preview", {**body, "expected_patient_version": 2,
                                                       "dispensing_link": {"read_id": book["read_id"]}})
    source_id = combined._hold_book(world)
    body["dispensing_link"] = {"read_source_id": source_id, "expected_version": 1, "pairs": combined._one_line_pairs()}
    preview = combined._write(world, "prescription.preview", body)
    saved = combined._write(world, "prescription.create", {**body, "expected_digest": preview["digest"],
                                                          "request_key": key()})["record"]
    values = {k: v for k, v in body["values"].items() if k != "patient_id"}
    values["paper_origin"] = {k: v for k, v in saved["paper_origin"].items() if k not in ("version", "work_digest", "basis")}
    edit = {"id": saved["prescription_id"], "expected_version": saved["version"], "values": values}
    unchanged = combined._write(world, "prescription.preview", edit)["three_layer"]
    assert unchanged["layers"]["dispensed"]["present"]
    source, = unchanged["dispensing_sources"]
    assert source["read_source_id"] == source_id and source["pairs"] and source["comparisons"]
    values["lines"][0]["days"] = 12
    changed = combined._write(world, "prescription.preview", edit)["three_layer"]
    assert changed["layers"]["dispensed"]["present"] and changed["recheck_dispensing"]
    source, = changed["dispensing_sources"]
    assert source["read_source_id"] == source_id and not source["pairs"] and not source["comparisons"]
    stored = combined._history(world, saved["prescription_id"])[0]["three_layer"]
    assert stored["dispensing_sources"] == unchanged["dispensing_sources"]
    assert stored["layers"]["registered"]["lines"][0]["days"] == 14
