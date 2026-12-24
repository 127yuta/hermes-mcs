"""薬の年表（#1425）の読取り: 期間・変更・処方の記録が無い期間・不在・訪問 — 完全合成。"""
import json

import pytest

import homecare_absences as absences
import homecare_catalog
import homecare_records
import homecare_store
import homecare_visits as visits
import pharmacy_api
import pharmacy_drug_timeline as timeline
import pharmacy_prescriptions as prescriptions
from rx_testkit import historical, line

REGISTRY = homecare_catalog.registry(["pharmacy"])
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


def _rx(db, actor, pid, issued_on, *lines, institution="合成医院", kind=""):
    return prescriptions.create(db, {"patient_id": pid, "issued_on": issued_on, "institution": institution,
                                     "prescription_kind": kind, "lines": list(lines)}, actor=actor)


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
                                 "kind": "pharmacy.home_visit", "status": "planned"}]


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
