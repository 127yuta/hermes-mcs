"""薬の年表（#1425）の読取り: 期間・変更・処方の記録が無い期間・不在・訪問 — 完全合成。"""
import json
from pathlib import Path

import pytest

import homecare_absences as absences
import homecare_catalog
import homecare_records
import homecare_store
import homecare_visits as visits
import pharmacy_api
import pharmacy_change_causes as change_causes
import pharmacy_drug_links as drug_links
import pharmacy_drug_timeline as timeline
import pharmacy_expected as expected
import pharmacy_inquiries as inquiries
import pharmacy_prep
import pharmacy_prescriptions as prescriptions
from rx_testkit import historical, line

REGISTRY = homecare_catalog.registry(["pharmacy"])
# One reply the screen's checks are built from (tests/views/local_chat_dom/suites/rx_drug_timeline.js): the server's
# reply must have its keys at every level, so the screen is never checked against a shape the server does not send.
SAMPLE = json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "drug_timeline_reply.json").read_text("utf-8"))
CODE_A, CODE_B = "690000011", "690000012"


@pytest.fixture
def world(tmp_path):
    db = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    actor = homecare_records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
                                    actor=None, registry=REGISTRY)["staff_id"]
    pid = homecare_records.create(db, "patient", {"name": "合成 患者", "phone": "0"}, actor=actor,
                                  registry=REGISTRY)["patient_id"]
    yield db, actor, pid
    db.close()


def _rx(db, actor, pid, issued_on, *lines, institution="合成医院", kind="", **extra):
    return prescriptions.create(db, {"patient_id": pid, "issued_on": issued_on, "institution": institution,
                                     "prescription_kind": kind, "lines": list(lines), **extra}, actor=actor)


def _drug(name="合成薬A錠5mg", code=CODE_A, *, amount="1", days=14, started_on=None, **fields):
    return line(name, amount=amount, days=days, started_on=started_on, drug_code=code, **fields)


def _read(db, pid, start, end):
    return timeline.timeline(db, pid, start=start, end=end, today="2026-12-24")


def _row(result, name):
    found = [row for row in result["rows"] if row["name"] == name]
    assert len(found) == 1, [row["name"] for row in result["rows"]]
    return found[0]


def test_a_dose_change_and_a_gap_across_the_window_edge_are_both_read(world):
    db, actor, pid = world
    _rx(db, actor, pid, "2026-07-10", _drug(started_on="2026-07-10"))           # 7/10〜7/23 1錠
    _rx(db, actor, pid, "2026-08-05", _drug(amount="2", started_on="2026-08-05"))  # 8/5〜8/18 2錠
    result = _read(db, pid, "2026-08-01", "2026-12-31")
    row = _row(result, "合成薬A錠5mg")
    assert [(i["start"], i["end"]) for i in row["items"]] == [("2026-08-05", "2026-08-18")]
    item = row["items"][0]
    # The earlier course lies before the window, yet the change against it is still read.
    assert item["comparison"] == "ok" and any("1日量" in text and "→" in text for text in item["changes"])
    assert row["gaps"] == [{"from": "2026-07-24", "to": "2026-08-04", "days": 12, "estimated": False}]
    assert "中止" not in json.dumps(result, ensure_ascii=False) and "休薬" not in json.dumps(result, ensure_ascii=False)


def test_the_first_course_says_why_it_is_not_compared_and_days_alone_are_no_change(world):
    db, actor, pid = world
    _rx(db, actor, pid, "2026-09-01", _drug(started_on="2026-09-01"))
    _rx(db, actor, pid, "2026-09-15", _drug(days=28, started_on="2026-09-15"))
    first, second = _row(_read(db, pid, "2026-09-01", "2026-12-31"), "合成薬A錠5mg")["items"]
    assert first["changes"] is None and first["comparison"] == "first"
    assert second["comparison"] == "ok" and second["changes"] == [] and not second["added"]


def test_another_source_is_not_compared_silently(world):
    db, actor, pid = world
    _rx(db, actor, pid, "2026-09-01", _drug(started_on="2026-09-01"), institution="合成医院")
    _rx(db, actor, pid, "2026-09-15", _drug(amount="2", started_on="2026-09-15"), institution="合成クリニック")
    _first, second = _row(_read(db, pid, "2026-09-01", "2026-12-31"), "合成薬A錠5mg")["items"]
    assert second["changes"] is None and second["comparison"] == "no_same_source"


def test_brands_never_merge_without_a_link_but_one_code_stays_one_row(world):
    db, actor, pid = world
    _rx(db, actor, pid, "2026-09-01", _drug("合成薬A錠5mg", CODE_A, started_on="2026-09-01"),
        _drug("合成薬B錠5mg", CODE_B, started_on="2026-09-01", rp_no=2))
    _rx(db, actor, pid, "2026-09-15", _drug("合成薬A錠5mg", CODE_A, started_on="2026-09-15"),
        _drug("合成薬B錠5mg", CODE_B, started_on="2026-09-15", rp_no=2))
    result = _read(db, pid, "2026-09-01", "2026-12-31")
    assert sorted(row["name"] for row in result["rows"]) == ["合成薬A錠5mg", "合成薬B錠5mg"]
    assert all(len(row["items"]) == 2 for row in result["rows"])


def test_the_row_takes_the_newest_spelling_of_one_code(world):
    db, actor, pid = world
    _rx(db, actor, pid, "2026-09-01", _drug("合成薬A錠5mg", started_on="2026-09-01"))
    _rx(db, actor, pid, "2026-09-15", _drug("合成薬A錠5ｍｇ", started_on="2026-09-15"))
    (row,) = _read(db, pid, "2026-09-01", "2026-12-31")["rows"]
    assert row["name"] == "合成薬A錠5ｍｇ" and len(row["items"]) == 2


def test_temporary_voided_and_as_needed_lines(world):
    db, actor, pid = world
    _rx(db, actor, pid, "2026-09-01", _drug(started_on="2026-09-01"))
    _rx(db, actor, pid, "2026-09-10", _drug(amount="3", days=3, started_on="2026-09-10"), kind="temporary")
    voided = _rx(db, actor, pid, "2026-09-12", _drug(started_on="2026-09-12"))
    prescriptions.void(db, voided["prescription_id"], "entry_error", "", expected_version=voided["version"],
                       actor=actor)
    _rx(db, actor, pid, "2026-09-20", line("合成頓服", form="2", times=10, drug_code="690000013"))
    result = _read(db, pid, "2026-09-01", "2026-12-31")
    assert result["voided_count"] == 1
    assert voided["prescription_id"] not in {rx["prescription_id"] for rx in result["prescriptions"]}
    temporary = [i for i in _row(result, "合成薬A錠5mg")["items"] if i["temporary"]]
    assert [(i["comparison"], i["changes"]) for i in temporary] == [("temporary", None)]
    (point,) = _row(result, "合成頓服")["items"]
    assert point["mark"] == "point" and point["start"] == "2026-09-20" and point["end"] is None


def test_a_long_course_from_before_the_window_reaches_into_it(world):
    db, actor, pid = world
    _rx(db, actor, pid, "2026-05-20", _drug(days=90, started_on="2026-05-20"))
    (item,) = _row(_read(db, pid, "2026-07-01", "2026-12-31"), "合成薬A錠5mg")["items"]
    assert (item["start"], item["end"]) == ("2026-05-20", "2026-08-17")


def test_a_window_entirely_between_courses_shows_and_prints_only_the_gap(world):
    db, actor, pid = world
    _rx(db, actor, pid, "2026-06-01", _drug(started_on="2026-06-01"))
    _rx(db, actor, pid, "2027-01-01", _drug("合成薬A錠5ｍｇ", started_on="2027-01-01"))
    start, end = "2026-07-01", "2026-12-31"
    shown = _read(db, pid, start, end)
    (row,) = shown["rows"]
    assert row["name"] == "合成薬A錠5mg" and row["drug_code"] == CODE_A
    assert row["items"] == [] and row["lanes"] == 1 and shown["prescriptions"] == []
    assert row["gaps"] == [{"from": "2026-06-15", "to": "2026-12-31", "days": 200, "estimated": False}]
    sheet = timeline.print_sheet(db, pid, start=start, end=end, expected_revision=shown["history_revision"], actor=actor)
    assert sheet["timeline"]["rows"] == [row]
    assert not _read(db, pid, "2026-01-01", "2026-05-31")["rows"]
    assert not _read(db, pid, "2027-01-15", "2027-06-30")["rows"]


def test_gap_alone_uses_the_last_covered_day_and_respects_unknown_ends(world):
    db, actor, pid = world
    _rx(db, actor, pid, "2026-06-01", _drug(started_on="2026-06-01", days=28))
    _rx(db, actor, pid, "2026-06-10", _drug("合成薬A錠5ｍｇ", started_on="2026-06-10", days=7))
    _rx(db, actor, pid, "2027-01-01", _drug(started_on="2027-01-01"))
    (gap_row,) = _read(db, pid, "2026-12-31", "2026-12-31")["rows"]
    assert gap_row["name"] == "合成薬A錠5mg" and gap_row["items"] == []
    assert [gap["from"] for gap in gap_row["gaps"]] == ["2026-06-29"]
    _rx(db, actor, pid, "2026-06-30", _drug(started_on="2026-06-30", interval_days=2))
    (unknown,) = _read(db, pid, "2026-07-01", "2026-12-31")["rows"]
    assert [item["mark"] for item in unknown["items"]] == ["unknown"]
    assert not unknown["gaps"]


def test_latest_unknown_course_issued_in_window_occupies_one_lane(world):
    db, actor, pid = world
    _rx(db, actor, pid, "2026-06-01", _drug(started_on="2026-06-01", interval_days=2))
    _rx(db, actor, pid, "2026-07-01", _drug(started_on="2026-06-20", interval_days=2))
    # The second issue is both the latest unknown course from before the window
    # and, at either boundary, a prescription already selected by its issue date.
    for start, end in (("2026-07-01", "2026-12-31"), ("2026-06-30", "2026-07-01"),
                       ("2026-07-02", "2026-12-31")):
        row = _row(_read(db, pid, start, end), "合成薬A錠5mg")
        (item,) = row["items"]
        assert item["mark"] == "unknown" and item["start"] == "2026-06-20"
        assert row["lanes"] == 1 and item["lane"] == 0


def test_an_unknown_end_is_shown_and_never_followed_by_a_gap(world):
    db, actor, pid = world
    historical(db, {"patient_id": pid, "issued_on": "2026-06-20", "institution": "合成医院",
                    "lines": [{"drug_name": "合成旧薬", "line_kind": "regular", "started_on": "2026-06-20"}]},
               actor=actor)
    historical(db, {"patient_id": pid, "issued_on": "2026-08-10", "institution": "合成医院",
                    "lines": [{"drug_name": "合成旧薬", "line_kind": "regular", "days": 14}]}, actor=actor)
    row = _row(_read(db, pid, "2026-07-01", "2026-12-31"), "合成旧薬")
    unknown, substituted = row["items"]
    assert unknown["mark"] == "unknown" and unknown["reason"] == "no_days" and unknown["start"] == "2026-06-20"
    assert substituted["derivation"] == "issue_day_substituted"
    assert row["gaps"] == []


def test_a_gap_next_to_an_issue_day_stand_in_is_marked_estimated(world):
    db, actor, pid = world
    _rx(db, actor, pid, "2026-09-01", _drug())
    _rx(db, actor, pid, "2026-10-01", _drug(started_on="2026-10-01"))
    (gap,) = _row(_read(db, pid, "2026-09-01", "2026-12-31"), "合成薬A錠5mg")["gaps"]
    assert gap == {"from": "2026-09-15", "to": "2026-09-30", "days": 16, "estimated": True}


def test_parallel_courses_take_lanes_and_cover_one_another(world):
    db, actor, pid = world
    _rx(db, actor, pid, "2026-09-01", _drug(days=28, started_on="2026-09-01"), institution="合成医院")
    _rx(db, actor, pid, "2026-09-10", _drug(days=7, started_on="2026-09-10"), institution="合成クリニック")
    _rx(db, actor, pid, "2026-10-05", _drug(days=7, started_on="2026-10-05"), institution="合成クリニック")
    row = _row(_read(db, pid, "2026-09-01", "2026-12-31"), "合成薬A錠5mg")
    assert [item["lane"] for item in row["items"]] == [0, 1, 0]
    assert row["gaps"] == [{"from": "2026-09-29", "to": "2026-10-04", "days": 6, "estimated": False}]


def test_absences_and_visits_in_the_window(world):
    db, actor, pid = world
    _rx(db, actor, pid, "2026-09-01", _drug(started_on="2026-09-01"))
    absences.create(db, {"patient_id": pid, "kind": "hospital", "started_on": "2026-08-25", "ended_on": "2026-09-03"},
                    actor=actor)
    absences.create(db, {"patient_id": pid, "kind": "pause", "started_on": "2026-06-01", "ended_on": "2026-06-05"},
                    actor=actor)
    visit = visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                         "visit_date": "2026-09-14", "start_time": "09:00", "status": "planned"},
                          actor=actor)
    result = _read(db, pid, "2026-09-01", "2026-12-31")
    assert [(a["kind"], a["started_on"]) for a in result["absences"]] == [("hospital", "2026-08-25")]
    assert result["visits"] == [{"visit_id": visit["visit_id"], "visit_date": "2026-09-14",
                                 "kind": "pharmacy.home_visit", "status": "planned", "version": visit["version"],
                                 "purposes": [], "purpose_note": ""}]


def test_empty_windows_say_whether_there_is_earlier_history(world):
    db, actor, pid = world
    empty = _read(db, pid, "2026-09-01", "2026-12-31")
    assert empty["rows"] == [] and not empty["has_history"] and empty["earlier_on"] is None
    _rx(db, actor, pid, "2026-03-01", _drug(started_on="2026-03-01"))
    before = _read(db, pid, "2026-09-01", "2026-12-31")
    assert before["rows"] == [] and before["has_history"] and before["earlier_on"] == "2026-03-01"


def test_the_revision_follows_every_layer_drawn(world):
    db, actor, pid = world
    _rx(db, actor, pid, "2026-09-01", _drug(started_on="2026-09-01"))
    first = _read(db, pid, "2026-09-01", "2026-12-31")["history_revision"]
    assert _read(db, pid, "2026-09-01", "2026-12-31")["history_revision"] == first
    absences.create(db, {"patient_id": pid, "kind": "hospital", "started_on": "2026-10-01", "ended_on": "2026-10-03"},
                    actor=actor)
    assert _read(db, pid, "2026-09-01", "2026-12-31")["history_revision"] != first


@pytest.mark.parametrize(("start", "end"), [("2027-01-01", "2029-01-01"), ("2026-02-31", "2026-03-31"),
                                            ("2026-03-02", "2026-03-01"), ("2026-03", "2026-04-01")])
def test_bad_windows_are_refused(world, start, end):
    db, _actor, pid = world
    with pytest.raises(ValueError, match="bad_request"):
        _read(db, pid, start, end)


def test_window_lengths_including_a_leap_year():
    assert timeline.window({"from": "2027-01-01", "to": "2028-12-31"}, "2026-12-24") == ("2027-01-01", "2028-12-31")
    assert timeline.window({}, "2026-12-24") == ("2026-07-01", "2026-12-31")
    assert timeline.window({"from": "2028-02-29"}, "2026-12-24") == ("2028-02-29", "2028-07-31")
    assert timeline.window({"to": "2028-02-29"}, "2026-12-24") == ("2027-09-01", "2028-02-29")


def test_unreadable_direction_does_not_fail_the_whole_timeline(world):
    db, actor, pid = world
    saved = _rx(db, actor, pid, "2026-09-01", _drug(started_on="2026-09-01"),
                _drug("合成薬B錠5mg", CODE_B, started_on="2026-09-01", rp_no=2))
    db.execute("UPDATE pharmacy_prescription_lines SET direction=? WHERE prescription_id=? AND position=2",
               ('{"form":"1","form_name":"","supplements":null}', saved["prescription_id"]))
    result = _read(db, pid, "2026-09-01", "2026-12-31")
    assert _row(result, "合成薬A錠5mg")["items"][0]["mark"] == "period"
    assert _row(result, "合成薬B錠5mg")["items"][0]["reason"] == "unreadable"


def test_an_entered_end_cannot_restore_an_unreadable_course_or_imply_a_gap(world):
    db, actor, pid = world
    first = _rx(db, actor, pid, "2026-09-01", _drug(started_on="2026-09-01", ended_on="2026-09-14"))
    assert expected.expected_next(db, pid) == "2026-09-15"
    db.execute("UPDATE pharmacy_prescription_lines SET direction=? WHERE prescription_id=?",
               ('{"form":"1","form_name":"","supplements":null}', first["prescription_id"]))
    assert expected.expected_next(db, pid) == "2026-09-15"
    forecast = expected.expected_with_width(db, pid)
    assert (forecast["expected"], forecast["basis"]["derivation"]) == ("2026-09-15", "entered_end")
    saved = prescriptions.effective_for_patient(db, pid)[0]
    assert saved["lines"][0]["unreadable_direction"]
    assert expected.expected_after(saved["lines"], saved["issued_on"]) == "2026-09-15"
    _rx(db, actor, pid, "2026-10-01", _drug(started_on="2026-10-01"))
    row = _row(_read(db, pid, "2026-09-01", "2026-12-31"), "合成薬A錠5mg")
    assert [(i["mark"], i["reason"], i["end"]) for i in row["items"]] == [
        ("unknown", "unreadable", None), ("period", None, "2026-10-14")]
    assert row["gaps"] == []
    assert expected.expected_next(db, pid) == "2026-10-15"


def _visit(db, actor, pid, day):
    return visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                        "visit_date": day, "start_time": "10:00", "status": "planned",
                                        "purposes": ["pharmacy.purpose.rx_change"]}, actor=actor)


def _context(db, actor, pid, saved, visit):
    """What the timeline lays over the bars for one prescription: an inquiry sent that day, a reason for a
    dispensing change, and both joined as its causes."""
    day = saved["issued_on"]
    with homecare_store.transaction(db):
        asked = inquiries.write_tx(db, "inquiry.save", {"actor": actor, "values": {
            "patient_id": pid, "kind": "inquiry", "category": "other", "content": "合成の照会", "rationale": "合成の検討",
            "to_whom": "合成医", "channel": "phone"}}, actor=actor, registry=REGISTRY)
        asked = inquiries.write_tx(db, "inquiry.send", {"actor": actor, "id": asked["inquiry_id"],
                                                        "expected_version": asked["version"],
                                                        "sent_at": day + "T09:00"}, actor=actor, registry=REGISTRY)
        db.execute("INSERT INTO pharmacy_prep_reasons(prescription_id,version,reason) VALUES (?,?,?)",
                   (saved["prescription_id"], saved["version"], "合成の理由"))
        for key, target in (("visit_id", visit), ("inquiry_id", asked)):
            change_causes.create_tx(db, {"prescription_id": saved["prescription_id"],
                                         "expected_prescription_version": saved["version"], key: target[key],
                                         "expected_target_version": target["version"]}, actor=actor, registry=REGISTRY)
    if not db.execute("SELECT 1 FROM pharmacy_patient_prep_defaults WHERE patient_id=?", (pid,)).fetchone():
        pharmacy_prep.save(db, pid, {"expected_revision": 0, "effective_on": day, "reason": "",
                                     "values": {"holder": "BOX"}}, actor=actor)


def _queries(db, pid):
    statements = []
    db.set_trace_callback(statements.append)
    try:
        _read(db, pid, "2026-01-01", "2026-12-31")
    finally:
        db.set_trace_callback(None)
    return len(statements)


def test_the_query_count_does_not_grow_with_the_history(world):
    db, actor, pid = world
    for week in range(10):
        day = f"2026-{1 + week // 4:02d}-{1 + 7 * (week % 4):02d}"
        _rx(db, actor, pid, day, _drug(days=7, started_on=day))
    small = _queries(db, pid)
    for week in range(10, 40):
        day = f"2026-{1 + week // 4:02d}-{1 + 7 * (week % 4):02d}"
        _rx(db, actor, pid, day, _drug(days=7, started_on=day), _drug("合成薬B錠5mg", CODE_B, days=7, started_on=day,
                                                                      rp_no=2))
    assert _queries(db, pid) == small


def test_the_route_reads_through_the_pharmacy_api(world):
    db, actor, pid = world
    _rx(db, actor, pid, "2026-09-01", _drug(started_on="2026-09-01"))
    answer = pharmacy_api.read(db, "drug-timeline", {"patient": str(pid), "from": "2026-09-01", "to": "2026-12-31"},
                               registry=REGISTRY)
    assert [row["name"] for row in answer["timeline"]["rows"]] == ["合成薬A錠5mg"]
    with pytest.raises(ValueError):
        pharmacy_api.read(db, "drug-timeline", {"patient": "0"}, registry=REGISTRY)


def _outputs(db):
    return db.execute("SELECT report, format, fieldset, row_count FROM output_events").fetchall()


def test_print_records_the_output_before_returning_the_same_timeline(world):
    db, actor, pid = world
    _rx(db, actor, pid, "2026-09-01", _drug(started_on="2026-09-01"))
    shown = timeline.timeline(db, pid, start="2026-09-01", end="2026-12-31")
    sheet = timeline.print_sheet(db, pid, start="2026-09-01", end="2026-12-31",
                                 expected_revision=shown["history_revision"], actor=actor)
    assert sheet["patient_name"] == "合成 患者" and sheet["timeline"]["rows"] == shown["rows"]
    assert [tuple(row) for row in _outputs(db)] == [("pharmacy.drug-timeline", "print", "drug_timeline", 1)]


def test_print_refuses_a_sheet_that_changed_since_it_was_shown(world):
    db, actor, pid = world
    _rx(db, actor, pid, "2026-09-01", _drug(started_on="2026-09-01"))
    shown = timeline.timeline(db, pid, start="2026-09-01", end="2026-12-31")
    visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                 "visit_date": "2026-10-01", "start_time": "10:00", "status": "planned"}, actor=actor)
    for revision in (shown["history_revision"], None, ""):
        with pytest.raises(homecare_store.Conflict, match="version_conflict"):
            timeline.print_sheet(db, pid, start="2026-09-01", end="2026-12-31", expected_revision=revision, actor=actor)
    assert _outputs(db) == []


def test_print_goes_through_the_pharmacy_write_route(world):
    db, actor, pid = world
    _rx(db, actor, pid, "2026-09-01", _drug(started_on="2026-09-01"))
    revision = timeline.timeline(db, pid, start="2026-09-01", end="2026-12-31")["history_revision"]
    answer = pharmacy_api.write(db, "drug-timeline.print", {"patient": str(pid), "from": "2026-09-01",
                                                            "to": "2026-12-31", "expected_revision": revision},
                                actor=actor, registry=REGISTRY)
    assert answer["timeline"]["history_revision"] == revision and len(_outputs(db)) == 1


# --- review fixes (#1425): the reply's shape, every comparison, the window edges ---------------------------------

def _shapes(entries):
    return {frozenset(entry) for entry in entries}


def _sample_lines():
    reply = SAMPLE["reply"]
    return _shapes([line for rx in reply["prescriptions"] for line in rx["lines"]] + SAMPLE["variants"]["lines"])


def _assert_sample_shape(result):
    """Every list of the reply has exactly the key sets of the sample's entries; lines may be any sample shape
    (the flagged one is made separately), and a prescription has at least the sample's keys."""
    reply = SAMPLE["reply"]
    assert set(result) == set(reply)
    for name in ("absences", "visits", "inquiries", "prep_changes", "causes", "links", "rows"):
        assert _shapes(result[name]) == _shapes(reply[name]), name
    for side in ("a", "b"):
        assert _shapes(link[side] for link in result["links"]) == _shapes(link[side] for link in reply["links"])
    for part in ("items", "gaps"):
        assert _shapes(e for row in result["rows"] for e in row[part]) == _shapes(e for row in reply["rows"] for e in row[part])
    assert _shapes(line for rx in result["prescriptions"] for line in rx["lines"]) <= _sample_lines()
    sample_rx = set().union(*(set(rx) for rx in reply["prescriptions"]))
    assert all(sample_rx <= set(rx) for rx in result["prescriptions"])


SHOWN_RX = ("issued_on", "institution", "department", "prescription_kind", "version", "prep_groups", "mixes",
            "course_changes")


def test_sample_prescription_headers_lines_bars_gaps_window_counts_and_absences_match_the_ledger(world):
    """Compare selected headers, complete lines and rows, and absence dates and kind. Visits, inquiries,
    dispensing changes, causes and links are checked for keys only against a separate ledger below."""
    db, actor, pid = world
    _rx(db, actor, pid, "2026-06-01", _drug("合成薬C錠", "690000013", days=3, started_on="2026-06-01"), kind="temporary")
    _rx(db, actor, pid, "2026-08-01", _drug("合成薬A錠", CODE_A))
    second = _rx(db, actor, pid, "2026-09-01", _drug("合成薬A錠", CODE_A, amount="2", days=19, started_on="2026-09-01"),
                 _drug("合成頓服", CODE_B, form="2", days=None, times=5, started_on="2026-09-01", rp_no=2))
    third = _rx(db, actor, pid, "2026-09-20", _drug("合成薬A錠", CODE_A, amount="3", days=3, started_on="2026-09-20"),
                kind="temporary")
    for saved in (second, third):
        prescriptions.confirm_periods(db, saved["prescription_id"], expected_version=saved["version"], actor=actor,
                                      registry=REGISTRY)
    for day in ("2026-10-01", "2026-10-02"):
        voided = _rx(db, actor, pid, day, _drug("合成薬D錠", "690000014", started_on=day))
        prescriptions.void(db, voided["prescription_id"], "entry_error", "", expected_version=voided["version"],
                           actor=actor)
    absences.create(db, {"patient_id": pid, "kind": "hospital", "started_on": "2026-08-20", "ended_on": "2026-08-25"},
                    actor=actor)
    result, sample = _read(db, pid, "2026-07-01", "2026-12-31"), SAMPLE["reply"]
    for key in ("from", "to", "earlier_on", "voided_count", "has_history"):
        assert result[key] == sample[key], key
    ids = {rx["prescription_id"]: shown["prescription_id"]
           for rx, shown in zip(result["prescriptions"], sample["prescriptions"], strict=True)}
    ids[None] = None
    for rx, shown in zip(result["prescriptions"], sample["prescriptions"]):
        assert {k: rx[k] for k in SHOWN_RX} == {k: shown[k] for k in SHOWN_RX}
        assert rx["lines"] == shown["lines"]
    for row, want in zip(result["rows"], sample["rows"], strict=True):
        assert {k: v for k, v in row.items() if k != "items"} == {k: v for k, v in want.items() if k != "items"}
        for item, shown in zip(row["items"], want["items"], strict=True):
            assert {**item, "prescription_id": ids[item["prescription_id"]],
                    "compared_with": ids[item["compared_with"]]} == shown, (item["issued_on"], item["drug_name"])
    assert [{k: a[k] for k in ("kind", "started_on", "ended_on")} for a in result["absences"]] == [
        {k: a[k] for k in ("kind", "started_on", "ended_on")} for a in sample["absences"]]


def test_the_reply_has_the_shape_of_the_sample_the_screen_is_checked_with(world):
    """Lines carry their stored position, so bars, groups and the compare table find their line; a reply with
    every layer (a gap, an absence, a visit, an inquiry, both kinds of dispensing change, causes and a join) has
    the sample's keys. Other replies of the prescriptions keep theirs."""
    db, actor, pid = world
    saved = _rx(db, actor, pid, "2026-09-01", _drug(started_on="2026-09-01"),
                _drug("合成薬B錠5mg", CODE_B, started_on="2026-09-01", rp_no=2))
    _rx(db, actor, pid, "2026-09-15", _drug(started_on="2026-09-15"), prep_groups=[_pack(1)], mixes=[])
    _rx(db, actor, pid, "2026-10-15", _drug(started_on="2026-10-15"))
    absences.create(db, {"patient_id": pid, "kind": "hospital", "started_on": "2026-10-01", "ended_on": "2026-10-03"},
                    actor=actor)
    visit = visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                         "visit_date": "2026-10-05", "start_time": "10:00", "status": "planned",
                                         "purposes": ["pharmacy.purpose.rx_change"]}, actor=actor)
    _context(db, actor, pid, saved, visit)
    keys = [f"code:mhlw_medicine:{code}" for code in (CODE_A, CODE_B)]
    drug_links.create(db, {"patient_id": pid, "a": keys[0], "b": keys[1], "a_members": keys[:1], "b_members": keys[1:]},
                      actor=actor, registry=REGISTRY)
    result = _read(db, pid, "2026-09-01", "2026-12-31")
    assert result["prep_state"] == "ok" and {event["kind"] for event in result["prep_changes"]} == {"default", "prescription"}
    assert any(row["gaps"] for row in result["rows"]) and len(result["causes"]) == 2
    _assert_sample_shape(result)
    lines = {(rx["prescription_id"], line["position"]): line for rx in result["prescriptions"] for line in rx["lines"]}
    for row in result["rows"]:
        for item in row["items"]:
            assert lines[item["prescription_id"], item["position"]]["drug_name"] == item["drug_name"]
    assert "position" not in prescriptions.prescription(db, saved["prescription_id"])["lines"][0]
    _total, history = prescriptions.effective_history(db, pid, 20)
    assert all("position" not in line for rx, *_rest in history for line in rx["lines"])


def test_dropping_one_usage_leaves_the_other_bar_unchanged(world):
    db, actor, pid = world
    _rx(db, actor, pid, "2026-09-01", _drug(started_on="2026-09-01", usage="合成用法朝"),
        _drug(started_on="2026-09-01", usage="合成用法夕", rp_no=2))
    _rx(db, actor, pid, "2026-09-15", _drug(started_on="2026-09-15", usage="合成用法朝"))
    result = _read(db, pid, "2026-09-01", "2026-12-31")
    assert result["rows"][0]["items"][-1]["changes"] == []
    missing, = result["prescriptions"][-1]["course_changes"]
    assert missing.startswith("合成薬A錠5mg：今回の処方に記載なし") and "合成用法夕" in missing


def test_dropped_group_is_listed_only_on_the_prescription(world):
    db, actor, pid = world
    group = {"group_no": 1, "kind": "one_pack", "label": "", "timings": [], "note": "", "positions": [2]}
    _rx(db, actor, pid, "2026-09-01", _drug("合成薬B錠5mg", CODE_B, started_on="2026-09-01"),
        _drug(started_on="2026-09-01", rp_no=2), prep_groups=[group], mixes=[])
    _rx(db, actor, pid, "2026-09-15", _drug("合成薬B錠5mg", CODE_B, started_on="2026-09-15"),
        _drug(started_on="2026-09-15", rp_no=2), prep_groups=[], mixes=[])
    result = _read(db, pid, "2026-09-01", "2026-12-31")
    for row in result["rows"]:
        second = row["items"][-1]
        assert second["comparison"] == "ok" and second["changes"] == []
    group_text, = result["prescriptions"][-1]["course_changes"]
    assert "一包化" in group_text and "2行目 合成薬A錠5mg" in group_text
    assert "1行目 合成薬A錠5mg" not in group_text


def test_a_mix_ratio_change_is_read_for_the_mixed_drug(world):
    db, actor, pid = world

    def ointment(name, code, day, position):
        return line(name, position, form="3", unit="g", mix_no=1, usage="塗布", drug_code=code, started_on=day)

    for day, ratio in (("2026-09-01", "1:1"), ("2026-09-15", "2:1")):
        _rx(db, actor, pid, day, ointment("合成軟膏A", CODE_A, day, 1), ointment("合成軟膏B", CODE_B, day, 1),
            prep_groups=[], mixes=[{"mix_no": 1, "rp_no": 1, "ratio_text": ratio, "note": ""}])
    items = _row(_read(db, pid, "2026-09-01", "2026-12-31"), "合成軟膏A")["items"]
    assert any("比率 1:1 → 2:1" in text for text in items[-1]["changes"])


def test_an_unreadable_direction_on_either_side_is_not_compared_and_not_no_difference(world):
    db, actor, pid = world
    first = _rx(db, actor, pid, "2026-09-01", _drug(started_on="2026-09-01"))
    _rx(db, actor, pid, "2026-09-15", _drug(started_on="2026-09-15"))
    db.execute("UPDATE pharmacy_prescription_lines SET direction=? WHERE prescription_id=?",
               ('{"form":"1","form_name":"","supplements":null}', first["prescription_id"]))
    result = _read(db, pid, "2026-09-01", "2026-12-31")
    assert result["prep_unreadable"] == 1 and result["prep_state"] == "ok"
    assert any(line.get("unreadable_direction") and frozenset(line) in _sample_lines()
               for rx in result["prescriptions"] for line in rx["lines"])
    _old, new = _row(result, "合成薬A錠5mg")["items"]
    assert new["comparison"] == "unreadable" and new["changes"] is None


def test_a_start_standing_in_from_the_issue_day_is_marked_whichever_end_was_entered(world):
    db, actor, pid = world
    _rx(db, actor, pid, "2026-09-01", _drug(started_on=None, ended_on="2026-09-10"))
    _rx(db, actor, pid, "2026-09-20", _drug(started_on="2026-09-20"))
    row = _row(_read(db, pid, "2026-09-01", "2026-12-31"), "合成薬A錠5mg")
    first, second = row["items"]
    assert first["derivation"] == "entered_end" and first["start_substituted"] and not second["start_substituted"]
    assert row["gaps"][0]["estimated"], "a gap next to a substituted start is an estimate"
    assert not first["confirmed"]


def test_confirmed_periods_are_marked(world):
    db, actor, pid = world
    saved = _rx(db, actor, pid, "2026-09-01", _drug(started_on="2026-09-01"))
    prescriptions.confirm_periods(db, saved["prescription_id"], expected_version=saved["version"], actor=actor,
                                  registry=REGISTRY)
    (item,) = _row(_read(db, pid, "2026-09-01", "2026-12-31"), "合成薬A錠5mg")["items"]
    assert item["confirmed"]


def test_visits_just_outside_the_window_are_returned_for_the_near_list(world):
    db, actor, pid = world
    _rx(db, actor, pid, "2026-12-28", _drug(started_on="2026-12-28", days=3))
    for day in ("2027-01-10", "2027-01-20", "2026-06-20"):
        visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                     "visit_date": day, "start_time": "10:00", "status": "planned"}, actor=actor)
    result = _read(db, pid, "2026-07-01", "2026-12-31")
    assert [visit["visit_date"] for visit in result["visits"]] == ["2026-06-20", "2027-01-10"]


def test_the_row_is_named_by_the_newest_spelling_drawn_in_the_window(world):
    db, actor, pid = world
    _rx(db, actor, pid, "2026-09-01", _drug("合成薬A錠5mg", started_on="2026-09-01"))
    _rx(db, actor, pid, "2027-02-01", _drug("合成薬A錠5ｍｇ", started_on="2027-02-01"))
    (row,) = _read(db, pid, "2026-09-01", "2026-12-31")["rows"]
    assert row["name"] == "合成薬A錠5mg"


def test_the_query_count_with_twenty_drugs_does_not_grow(world):
    """The perf test is deselected on pull requests; this count runs in every CI. Each side has visits with
    purposes, inquiries, a dispensing change with its reason and joined causes, so the marks read in bulk too."""
    db, actor, pid = world

    def course(day, amount="1"):
        return [_drug(f"合成薬{n:02d}錠", f"6900002{n:02d}", amount=amount, started_on=day, days=7, rp_no=n + 1)
                for n in range(20)]

    for week in range(3):
        day = f"2026-0{7 + week}-01"
        saved = _rx(db, actor, pid, day, *course(day, amount=str(1 + week % 2)))
        _context(db, actor, pid, saved, _visit(db, actor, pid, day))
    small = _queries(db, pid)
    for week in range(3, 9):
        day = f"2026-{7 + week // 2:02d}-{1 + 14 * (week % 2):02d}"
        saved = _rx(db, actor, pid, day, *course(day, amount=str(1 + week % 2)))
        _context(db, actor, pid, saved, _visit(db, actor, pid, day))
    assert _queries(db, pid) == small


# --- second review (#1425): the comparison reads the prescriptions as stored -------------------------------------

def test_an_added_line_is_described_with_what_it_records_not_a_neutral_amount(world):
    """Days and totals are skipped by the comparison, never rewritten: an added 30 g line says 30 g."""
    db, actor, pid = world

    def ointment(day, amount, usage, rp_no):
        return line("合成軟膏A", rp_no, form="3", unit="g", amount=amount, usage=usage, drug_code=CODE_A,
                    started_on=day)

    _rx(db, actor, pid, "2026-09-01", ointment("2026-09-01", "10", "合成用法朝", 1))
    _rx(db, actor, pid, "2026-09-15", ointment("2026-09-15", "10", "合成用法朝", 1),
        ointment("2026-09-15", "30", "合成用法夕", 2))
    items = _row(_read(db, pid, "2026-09-01", "2026-12-31"), "合成軟膏A")["items"]
    texts = [text for item in items for text in item["changes"] or []]
    assert any("総量 30g" in text for text in texts), texts
    assert not any("総量 1g" in text for text in texts), texts


def _pack(*positions):
    return {"group_no": 1, "kind": "one_pack", "label": "", "timings": [], "note": "", "positions": list(positions)}


def test_a_pack_partner_change_is_read_on_the_drug_that_stayed(world):
    """A packed with B, then A packed with C: A's own line is the same, its preparation is not."""
    db, actor, pid = world
    code_c = "690000013"
    _rx(db, actor, pid, "2026-09-01", _drug(started_on="2026-09-01"),
        _drug("合成薬B錠5mg", CODE_B, started_on="2026-09-01", rp_no=2), prep_groups=[_pack(1, 2)], mixes=[])
    _rx(db, actor, pid, "2026-09-15", _drug(started_on="2026-09-15"),
        _drug("合成薬C錠5mg", code_c, started_on="2026-09-15", rp_no=2), prep_groups=[_pack(1, 2)], mixes=[])
    result = _read(db, pid, "2026-09-01", "2026-12-31")
    _first, second = _row(result, "合成薬A錠5mg")["items"]
    assert second["comparison"] == "ok"
    assert any("一包化" in text and "合成薬B錠5mg" in text for text in result["prescriptions"][-1]["course_changes"])
    assert all("合成薬B錠5mg" not in text for text in second["changes"])
    added, = _row(result, "合成薬C錠5mg")["items"]
    assert added["added"] and added["changes"] == second["changes"]
    assert any("一包化" in text and "合成薬C錠5mg" in text for text in second["changes"])


def test_a_mix_order_change_with_the_same_ratio_is_a_change(world):
    db, actor, pid = world

    def ointment(name, code, day):
        return line(name, 1, form="3", unit="g", mix_no=1, usage="塗布", drug_code=code, started_on=day)

    _rx(db, actor, pid, "2026-09-01", ointment("合成軟膏A", CODE_A, "2026-09-01"),
        ointment("合成軟膏B", CODE_B, "2026-09-01"),
        prep_groups=[], mixes=[{"mix_no": 1, "rp_no": 1, "ratio_text": "1:1", "note": ""}])
    _rx(db, actor, pid, "2026-09-15", ointment("合成軟膏B", CODE_B, "2026-09-15"),
        ointment("合成軟膏A", CODE_A, "2026-09-15"),
        prep_groups=[], mixes=[{"mix_no": 1, "rp_no": 1, "ratio_text": "1:1", "note": ""}])
    items = _row(_read(db, pid, "2026-09-01", "2026-12-31"), "合成軟膏A")["items"]
    assert any("混合" in text for text in items[-1]["changes"]), items[-1]["changes"]


def test_each_pair_of_prescriptions_is_compared_once(world, monkeypatch):
    db, actor, pid = world
    for day in ("2026-09-01", "2026-09-15"):
        _rx(db, actor, pid, day, *[_drug(started_on=day, usage=f"合成用法{n}", rp_no=n + 1) for n in range(3)],
            _drug("合成薬B錠5mg", CODE_B, started_on=day, rp_no=4))
    calls = []
    real = timeline.pharmacy_copy.compare_details
    monkeypatch.setattr(timeline.pharmacy_copy, "compare_details",
                        lambda *a, **k: calls.append("timeline" if k.get("ignored") else "prep") or real(*a, **k))
    _read(db, pid, "2026-09-01", "2026-12-31")
    # The timeline's own comparison (days and totals left out, a switched drug renamed) runs once per pair. The
    # dispensing history (pharmacy_prep.changes) compares on its own terms, so neither stands in for the other,
    # and its comparisons are not counted here.
    assert calls.count("timeline") == 1


def test_a_course_issued_in_the_window_and_starting_after_it_belongs_to_it(world):
    db, actor, pid = world
    saved = _rx(db, actor, pid, "2026-12-20", _drug(started_on="2027-01-05"))
    result = _read(db, pid, "2026-07-01", "2026-12-31")
    (item,) = _row(result, "合成薬A錠5mg")["items"]
    assert item["prescription_id"] == saved["prescription_id"] and item["start"] == "2027-01-05"
    assert [rx["prescription_id"] for rx in result["prescriptions"]] == [saved["prescription_id"]]


def test_a_course_starting_after_the_window_takes_a_lane_by_its_issue_day(world):
    db, actor, pid = world
    running = _rx(db, actor, pid, "2026-12-01", _drug(days=28, started_on="2026-12-01"))
    later = _rx(db, actor, pid, "2026-12-20", _drug(started_on="2027-01-05"), institution="合成クリニック")
    lanes = {item["prescription_id"]: item["lane"]
             for item in _row(_read(db, pid, "2026-07-01", "2026-12-31"), "合成薬A錠5mg")["items"]}
    # Drawn on 12-20, inside the bar of 12-01〜12-28: never on the same lane.
    assert lanes[running["prescription_id"]] != lanes[later["prescription_id"]]
    # Read in a window that holds its own start, it is drawn there, after the first bar, on the first lane.
    lanes = {item["prescription_id"]: item["lane"]
             for item in _row(_read(db, pid, "2026-12-01", "2027-01-31"), "合成薬A錠5mg")["items"]}
    assert lanes == {running["prescription_id"]: 0, later["prescription_id"]: 0}


@pytest.mark.parametrize("start", ["2026-12-01", "2026-12-15"])
def test_future_course_mark_avoids_the_gap_even_when_the_first_bar_is_out_of_view(world, start):
    db, actor, pid = world
    _rx(db, actor, pid, "2026-12-01", _drug(days=10, started_on="2026-12-01"))
    _rx(db, actor, pid, "2026-12-20", _drug(started_on="2027-01-05"))
    row = _row(_read(db, pid, start, "2026-12-31"), "合成薬A錠5mg")
    gap, = row["gaps"]
    assert (gap["from"], gap["to"]) == ("2026-12-11", "2027-01-04")
    assert row["lanes"] == 2 and row["items"][-1]["lane"] == 1


def test_a_change_issued_before_the_window_is_read_with_the_visits_near_its_issue_day(world):
    db, actor, pid = world
    _rx(db, actor, pid, "2026-04-20", _drug(started_on="2026-04-20", days=14))
    _rx(db, actor, pid, "2026-05-10", _drug(amount="2", started_on="2026-05-10", days=90))
    visit = visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                         "visit_date": "2026-05-08", "start_time": "10:00", "status": "done"},
                          actor=actor)
    result = _read(db, pid, "2026-07-01", "2026-12-31")
    (item,) = _row(result, "合成薬A錠5mg")["items"]
    assert item["issued_on"] == "2026-05-10" and item["changes"]
    assert visit["visit_id"] in [entry["visit_id"] for entry in result["visits"]]


def test_a_window_at_the_calendars_end_still_reads(world):
    db, actor, pid = world
    _rx(db, actor, pid, "2026-09-01", _drug(started_on="2026-09-01"))
    result = _read(db, pid, "9999-01-01", "9999-12-31")
    assert result["rows"] == [] and result["to"] == "9999-12-31"


@pytest.mark.parametrize("usage", ["合成用法", "合成用法夕"])
def test_missing_usage_code_compares_the_text_and_keeps_the_preparation_change(world, usage):
    db, actor, pid = world
    _rx(db, actor, pid, "2026-09-01", _drug(started_on="2026-09-01"))
    second = _rx(db, actor, pid, "2026-09-15", _drug(started_on="2026-09-15", usage=usage),
                 prep_groups=[_pack(1)], mixes=[])
    db.execute("UPDATE pharmacy_prescription_lines SET direction=? WHERE prescription_id=?",
               ('{"form":"1","form_name":"","supplements":[]}', second["prescription_id"]))
    result = _read(db, pid, "2026-09-01", "2026-12-31")
    _first, item = _row(result, "合成薬A錠5mg")["items"]
    assert item["comparison"] == "ok"
    text = " ".join(item["changes"])
    assert "用法コード" not in text and ("合成用法夕" in text) == (usage == "合成用法夕")
    assert result["prep_state"] == "ok" and result["prep_unreadable"] == 0
    change, = result["prep_changes"]
    assert change["prescription_id"] == second["prescription_id"] and "一包化" in change["text"]


def test_window_limits_the_changes_before_applying_the_cap(world):
    db, actor, pid = world
    for index in range(102):
        pharmacy_prep.save(db, pid, {"expected_revision": index, "effective_on": "2020-01-02" if index else "2020-01-01",
                                     "values": {"holder": "BOX"}, "reason": "合成の理由"}, actor=actor)
    old = _read(db, pid, "2020-01-01", "2020-01-01")
    assert old["prep_state"] == "ok" and [e["revision"] for e in old["prep_changes"]] == [1]
    recent = _read(db, pid, "2020-01-02", "2020-01-02")
    assert recent["prep_state"] == "more" and len(recent["prep_changes"]) == 100


def test_a_change_of_one_of_two_lines_of_a_drug_marks_that_line_only(world):
    db, actor, pid = world
    _rx(db, actor, pid, "2026-09-01", _drug(started_on="2026-09-01"), _drug(started_on="2026-09-01", rp_no=2))
    _rx(db, actor, pid, "2026-09-15", _drug(started_on="2026-09-15"),
        _drug(amount="2", started_on="2026-09-15", rp_no=2))
    late = {item["position"]: item for item in _row(_read(db, pid, "2026-09-01", "2026-12-31"), "合成薬A錠5mg")["items"]
            if item["issued_on"] == "2026-09-15"}
    assert late[1]["changes"] == []
    assert len(late[2]["changes"]) == 1 and "→" in late[2]["changes"][0]


def test_matched_unlinked_strength_or_uncertain_lines_are_not_marked_added(world):
    db, actor, pid = world
    _rx(db, actor, pid, "2026-09-01", _drug("合成薬A錠5mg", CODE_A, started_on="2026-09-01"))
    _rx(db, actor, pid, "2026-09-15", _drug("合成薬A錠10mg", CODE_B, started_on="2026-09-15"))
    (changed,) = _row(_read(db, pid, "2026-09-01", "2026-12-31"), "合成薬A錠10mg")["items"]
    assert changed["comparison"] == "ok" and not changed["added"]
    assert any("規格の変更" in text for text in changed["changes"])
    _rx(db, actor, pid, "2026-10-01",
        _drug("合成薬B錠5mg", "690000021", started_on="2026-10-01", usage="合成用法朝"),
        _drug("合成薬B錠5mg", "690000021", started_on="2026-10-01", usage="合成用法夕", rp_no=2))
    _rx(db, actor, pid, "2026-10-15",
        _drug("合成薬B錠10mg", "690000022", started_on="2026-10-15", usage="合成用法昼"),
        _drug("合成薬B錠10mg", "690000022", started_on="2026-10-15", usage="合成用法眠前", rp_no=2))
    uncertain = _row(_read(db, pid, "2026-09-01", "2026-12-31"), "合成薬B錠10mg")["items"]
    assert len(uncertain) == 2
    assert all(not item["added"] and any("対応未確定" in text for text in item["changes"]) for item in uncertain)


def test_unknown_end_from_before_the_window_avoids_overlapping_a_bar_at_the_window_start(world):
    db, actor, pid = world
    historical(db, {"patient_id": pid, "issued_on": "2026-06-20", "institution": "合成医院",
                    "lines": [{"drug_name": "合成旧薬", "line_kind": "regular", "started_on": "2026-06-20"}]},
               actor=actor)
    historical(db, {"patient_id": pid, "issued_on": "2026-07-01", "institution": "合成医院",
                    "lines": [{"drug_name": "合成旧薬", "line_kind": "regular", "started_on": "2026-07-01",
                               "days": 14}]}, actor=actor)
    row = _row(_read(db, pid, "2026-07-01", "2026-12-31"), "合成旧薬")
    unknown, running = row["items"]
    assert unknown["mark"] == "unknown" and running["mark"] == "period"
    assert row["lanes"] == 2 and unknown["lane"] != running["lane"]
