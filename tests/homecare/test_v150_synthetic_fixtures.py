"""Fixture-only validation for the fully synthetic v1.5.0 home-care assets."""
from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
EVALUATION = ROOT / "evaluation" / "v150_homecare"
IMPORT_FILES = ROOT / "evaluation" / "v150_import_files"
GENERATOR = ROOT / "tests" / "fixtures" / "v150_homecare" / "v150_homecare_generator.py"


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_facility_fixture_keeps_the_required_confusing_premises():
    data = load_json(EVALUATION / "facility_synthetic.json")
    assert data["synthetic"] is True and "完全合成" in data["notice"]
    assert len(data["facilities"]) == 2
    assert [len(facility["units"]) for facility in data["facilities"]] == [3, 2]
    assert len(data["residents"]) == 30
    assert len(data["posts"]) == 86
    assert len({post["author_role"] for post in data["posts"]}) >= 6
    assert {post["expected_scope"] for post in data["posts"]} >= {
        "resident", "multiple_residents", "facility_wide", "staff_only", "ambiguous_resident", "quoted_repost",
    }
    expected = data["expected"]
    residents = {row["resident_id"]: row for row in data["residents"]}
    for group in expected["same_family_groups"]:
        names = [residents[ref]["display_name"].split()[0] for ref in group["resident_refs"]]
        assert len(set(names)) == 1
    assert len(residents[expected["room_change"]]["room_history"]) == 2
    transfer_units = {row["unit_id"] for row in residents[expected["unit_transfer"]]["room_history"]}
    assert len(transfer_units) == 2
    statuses = {(row["resident_id"], row["kind"]) for row in data["resident_status_periods"]}
    assert (expected["hospitalized"], "hospitalization") in statuses
    assert (expected["away"], "overnight_away") in statuses
    assert residents[expected["shared_room_pair"][0]]["shared_room_with"] == expected["shared_room_pair"][1]
    assert {post.get("confirmation_pattern") for post in data["posts"]} >= set(expected["confirmation_patterns"])
    assert all("【合成投稿" in post["body"] for post in data["posts"])
    posts = {post["post_id"]: post for post in data["posts"]}
    events = {event["event_id"]: event for event in data["source_events"]}
    assert {event["kind"] for event in events.values()} == {"correction", "retraction", "fetch_failure"}
    corrections = [event for event in events.values() if event["kind"] == "correction"]
    assert [event["post_id"] for event in corrections] == [expected["corrected_post"]]
    assert corrections[0]["body_state"] == "full" and corrections[0]["body"].startswith("【合成投稿085】")
    assert corrections[0]["body"] != posts[expected["corrected_post"]]["body"]
    retractions = [event for event in events.values() if event["kind"] == "retraction"]
    assert [(event["post_id"], event["body_state"], event["body"]) for event in retractions] == [
        (expected["retracted_post"], "deleted", "")]
    failures = [event for event in events.values() if event["kind"] == "fetch_failure"]
    assert [event["fetch_reason"] for event in failures] == expected["fetch_failure_reasons"]
    assert len({event["room_ref"] for event in failures}) == len(failures)
    assert all("施設記号" in facility["name"] for facility in data["facilities"])


def test_resident_matching_asset_and_rules_baseline_report_wrong_assignment_count():
    cases = load_json(EVALUATION / "resident_matching_cases.json")
    baseline = load_json(EVALUATION / "resident_matching_rules_baseline.json")
    assert cases["synthetic"] is True and len(cases["cases"]) == 60
    assert len(cases["resident_directory"]) == 8
    assert baseline["mode"] == "rules_only"
    assert baseline["wrong_resident_assignment_count"] == 0
    assert baseline["posts"] == 60
    assert baseline["post_exact_match_rate"] is not None
    assert cases["llm_comparison"]["status"] == "harness_only_not_measured"

    spec = importlib.util.spec_from_file_location("resident_matching_eval", ROOT / "evaluation" / "resident_matching_eval.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    metrics = module.evaluate(cases, lambda case: module.rule_match(case["body"], cases["resident_directory"]))
    assert metrics["wrong_resident_assignment_count"] == baseline["wrong_resident_assignment_count"]
    assert metrics["post_exact_match_rate"] == baseline["post_exact_match_rate"]


def test_visit_schedule_fixture_covers_prescription_and_schedule_boundaries():
    data = load_json(EVALUATION / "visit_schedule_synthetic.json")
    assert data["synthetic"] is True and "完全合成" in data["notice"]
    assert len(data["patients"]) == 56
    assert len(data["staff"]) == 8
    assert data["scale"]["individual_home_patients"] == 40
    assert data["scale"]["weeks"] == 12
    assert sum(patient["home_kind"] == "individual_home" for patient in data["patients"]) == 40
    first_series = [prescription for prescription in data["prescriptions"] if prescription["patient_id"] == "HC001" and prescription["prescription_id"].startswith("RX001")]
    assert [prescription["issued_on"] for prescription in first_series] == ["2027-11-06", "2027-12-04", "2028-01-01", "2028-01-29"]
    same_day = [prescription for prescription in data["prescriptions"] if prescription["patient_id"] == "HC002" and prescription["issued_on"] == "2028-01-03"]
    assert len(same_day) >= 2 and {prescription["kind"] for prescription in same_day} == {"regular", "temporary"}
    assert any(prescription["issued_on"] == "2027-12-30" and prescription["days"] == 14 for prescription in data["prescriptions"])
    assert {example["document_kind"] for example in data["document_examples"]} == {"prescription", "nursing_instruction", "care_plan"}
    assert all(example["gold_candidates"] and example["text"].startswith("【合成") for example in data["document_examples"])
    boundary_ids = {case["case_id"] for case in data["prescription_outlook_boundary_cases"]}
    assert boundary_ids == {f"OUT-{index:03d}" for index in range(1, 15)}
    flags = {flag for case in data["prescription_outlook_boundary_cases"] for flag in case["expected"].get("flags", [])}
    assert {
        "month_end", "leap_day", "medication_start_missing", "excluded_line_kind", "days_vary", "start_dates_vary",
        "multiple_institutions", "cancelled", "included_line_kind_exception", "dose_count_not_days", "manual_override",
        "temporary_does_not_replace", "residual_use_per_drug", "residual_auto_decrement", "pharmacist_confirmation_required",
    } <= flags
    assert any(len(prescription["lines"]) == 30 for prescription in data["prescriptions"])
    assert any(prescription["days"] == 365 for prescription in data["prescriptions"])
    assert any(prescription["issued_on"] == "2028-02-28" for prescription in data["prescriptions"])
    assert any(prescription["cancelled"] for prescription in data["prescriptions"])
    assert any(prescription["kind"] == "temporary" for prescription in data["prescriptions"])
    assert any(prescription["kind"] == "regular" for prescription in data["prescriptions"])
    assert any(line.get("started_on") for prescription in data["prescriptions"] for line in prescription["lines"])
    assert any(line.get("residual_use") for prescription in data["prescriptions"] for line in prescription["lines"])
    assert any("表記揺れ" in prescription["institution"] for prescription in data["prescriptions"])
    schedule_flags = {case["expected_flag"] for case in data["schedule_examples"]}
    assert {
        "staff_overlap", "patient_absent", "preference_conflict", "frequency_exceeded", "hospitalized",
        "planned_date_passed", "staff_unassigned", "patient_inactive", "date_boundary",
    } == schedule_flags
    assert any(case.get("hard_negative") == "negation" for case in data["inference_examples"])


def test_import_file_fixture_is_explicitly_generic_and_hashes_match_manifest():
    manifest = load_json(IMPORT_FILES / "manifest.json")
    assert manifest["synthetic"] is True
    assert "not_nsips" in manifest["format_status"]
    assert manifest["cases"]["normal_generic_resend.csv"]["expect"] == "duplicate_of_normal"
    for name in manifest["cases"]:
        assert (IMPORT_FILES / name).is_file()
    root_manifest = load_json(EVALUATION / "manifest.json")
    for rel, row in root_manifest["files"].items():
        path = EVALUATION.parent / rel
        assert hashlib.sha256(path.read_bytes()).hexdigest() == row["sha256"]
        assert path.stat().st_size == row["bytes"]
    normal = (IMPORT_FILES / "normal_generic.csv").read_bytes()
    assert normal == (IMPORT_FILES / "normal_generic_resend.csv").read_bytes()
    assert b"not NSIPS" in normal
    assert b"\x82" in (IMPORT_FILES / "mojibake_generic.csv").read_bytes()


def test_fixture_generation_is_deterministic():
    result = subprocess.run(
        [sys.executable, str(GENERATOR), "--check"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_facility_fixture_loads_into_temporary_homecare_and_original_ledgers(tmp_path):
    import common_testkit
    import homecare_api
    import homecare_testkit

    db = homecare_testkit.connect(tmp_path / "homecare.db")
    ledger_db = common_testkit.make_ledger(tmp_path)
    try:
        actor = homecare_testkit.first_staff(db)["staff_id"]
        loaded = homecare_testkit.load_facility_fixture(db, actor, ledger_db=ledger_db)
        assert len(loaded["facility_ids"]) == 2
        assert len(loaded["unit_ids"]) == 5
        assert len(loaded["patient_ids"]) == 30
        assert len(loaded["prescription_ids"]) == 6
        assert len(loaded["round_ids"]) == 2
        assert len(loaded["visit_ids"]) > 2
        assert sum(len(rows) for rows in loaded["posts_by_project"].values()) == 86
        assert db.execute("SELECT count(*) FROM facilities").fetchone()[0] == 2
        assert db.execute("SELECT count(*) FROM facility_units").fetchone()[0] == 5
        assert db.execute("SELECT count(*) FROM patients").fetchone()[0] == 30
        assert db.execute("SELECT count(*) FROM patient_residencies").fetchone()[0] >= 30
        assert db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0] == 6
        assert db.execute("SELECT count(*) FROM pharmacy_prescription_lines WHERE direction IS NOT NULL "
                          "AND dosage IS NOT NULL AND drug_code IS NOT NULL").fetchone()[0] == 6
        assert db.execute("SELECT count(*) FROM patient_absences").fetchone()[0] == 2
        assert ledger_db.db.execute("SELECT count(*) FROM messages").fetchone()[0] == 86

        data = loaded["data"]
        expected = data["expected"]

        def rooms():
            return [dict(row) for row in ledger_db.db.execute(
                "SELECT project_id,project_type,patient_name,group_name,fetch_state,fetch_reason "
                "FROM patients ORDER BY project_id")]

        def header(ref):
            project = homecare_testkit.room_project_id(ref, data)
            return homecare_api.read(db, "linked", {"project": str(project), "header": "1"},
                                     registry=homecare_testkit.REGISTRY, mcs_patients=rooms)

        listed = rooms()
        assert len(listed) == 5 and all(row["fetch_state"] == "pending" for row in listed)
        assert {row["group_name"] for row in listed if row["project_type"] == "group"} == {
            facility["name"] for facility in data["facilities"]}
        assert header("facility_group:FAC-SYN-A") == {"kind": "facility_group", "residents": 16}
        assert header("facility_group:FAC-SYN-G") == {"kind": "facility_group", "residents": 11}
        for link in data["resident_room_links"]:
            room = header(link["room_ref"])
            assert room["kind"] == "patient_room"
            assert room["patient"]["patient_id"] == loaded["patient_ids"][link["resident_id"]]

        homecare_testkit.apply_source_events(ledger_db, data)
        assert ledger_db.db.execute("SELECT count(*) FROM messages").fetchone()[0] == 86

        def message(post_id):
            return ledger_db.db.execute(
                "SELECT body_state,body_text FROM messages WHERE message_id=?", (int(post_id[1:]),)).fetchone()

        correction = next(event for event in data["source_events"] if event["kind"] == "correction")
        assert tuple(message(expected["corrected_post"])) == ("full", correction["body"])
        assert tuple(message(expected["retracted_post"])) == ("deleted", "")
        assert tuple(message("P001"))[0] == "full"
        failures = {
            homecare_testkit.room_project_id(event["room_ref"], data): event["fetch_reason"]
            for event in data["source_events"] if event["kind"] == "fetch_failure"}
        stored = {row[0]: (row[1], row[2]) for row in ledger_db.db.execute(
            "SELECT project_id,fetch_state,fetch_reason FROM patients")}
        for project_id, reason in failures.items():
            assert stored[project_id] == ("incomplete", reason)
        posted_room = homecare_testkit.room_project_id("facility_group:FAC-SYN-A", data)
        assert stored[posted_room][1] is None
        assert stored[homecare_testkit.room_project_id("resident_room:R001", data)] == ("pending", None)
        assert header("resident_room:R020") == {"kind": "patient_room", "patient": None}
        assert header("facility_group:FAC-SYN-G") == {"kind": "facility_group", "residents": 11}
        assert [(row["project_id"], row["patient_name"], row["group_name"]) for row in rooms()] == [
            (row["project_id"], row["patient_name"], row["group_name"]) for row in listed]
    finally:
        ledger_db.close()
        db.close()


def test_previsit_handoff_keeps_questions_sources_missing_measurements_and_guidance_separate():
    spec = importlib.util.spec_from_file_location("score_previsit_handoff",
                                                 ROOT / "scripts/development/score_previsit_handoff.py")
    scoring = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(scoring)
    data = load_json(scoring.CASES)
    assert data["synthetic"] and [case["case"] for case in data["cases"]] == ["A", "B"]
    for case in data["cases"]:
        assert len(case["key"]) == len(data["questions"]) == 10
        assert {ref for answer in case["key"] for ref in answer[1:]} == set(case["sources"])
    attempt = {key: values[0] for key, values in scoring.GROUPS.items()} | dict.fromkeys(scoring.COUNTS, 0)
    attempt.update(guided=False, wait_ms=40, reading_ms=800, results=["correct"] * 10,
                   first_view={"patient": "correct", "reference_day": "not_run", "next_action": "unavailable"})
    interrupted = {**attempt, "lost_edits": 1, "reading_ms": None, "results": ["abandoned"] + ["not_run"] * 9}
    initial, guided = scoring.summarize([attempt, interrupted, {**attempt, "guided": True}])
    assert initial["reading_ms"]["missing"] == 1 and initial["questions"] == 20
    assert initial["by_question"][0] == {"correct": 1, "abandoned": 1}
    assert initial["review_required"] and not guided["review_required"]
    assert guided["first_view"]["next_action"]["correct_rate"] is None
    assert guided["first_view"]["patient"]["correct_rate"] == 1


def test_previsit_handoff_cli_excludes_unrun_values_and_preserves_measured_zero():
    counts = ("round_trips", "taps", "scrolls", "wrong_patient", "misclicks", "hesitations", "lost_edits", "return_failures")
    unavailable = dict(role="cover", experience="new", device="phone", case="A", order="AB", version="before",
                       guided=False, first_view=dict(patient="correct", reference_day="not_run", next_action="unavailable"),
                       results=["unavailable"] * 10, wait_ms=None, reading_ms=None, **dict.fromkeys(counts))
    legacy = unavailable | dict.fromkeys(counts, 0) | dict(results=["not_run"] * 10, reading_ms=10, wait_ms=0, taps=4)
    mixed = legacy | dict(results=["not_run", "unavailable"] * 5, lost_edits=1)
    measured = legacy | dict(version="after", results=["timeout"] + ["not_run"] * 9, reading_ms=0, taps=0)
    rows = [unavailable, legacy, mixed, measured, measured | dict(taps=None, reading_ms=40, wait_ms=None),
            legacy | dict(version="after")]

    def score(attempts):
        return subprocess.run([sys.executable, str(ROOT / "scripts/development/score_previsit_handoff.py")],
                              input="".join(json.dumps(row) + "\n" for row in attempts), text=True, capture_output=True)

    response = score(rows)
    assert response.returncode == 0, response.stderr
    before, after = json.loads(response.stdout)
    assert before["attempts"] == 3 and before["questions"] == 30
    assert before["results"]["unavailable"] == before["results"]["not_run"] == 15
    assert before["first_view"]["patient"]["tested"] == 3 and before["review_required"]
    for field in counts:
        assert before[field] is None and before["count_samples"][field] == {"n": 0, "missing": 3}
    for field in ("reading_ms", "wait_ms"):
        assert before[field] == {"n": 0, "missing": 3, "median": None, "p90": None}
    assert all(row[k] is None for row in before["trials"] for k in (*counts, "reading_ms", "wait_ms"))
    assert after["taps"] == 0 and after["count_samples"]["taps"] == {"n": 1, "missing": 2}
    assert after["reading_ms"] == {"n": 2, "missing": 1, "median": 20, "p90": 40}
    assert after["wait_ms"] == {"n": 1, "missing": 2, "median": 0, "p90": 0}
    assert after["trials"][0]["taps"] == 0 and after["trials"][1]["taps"] is None
    for invalid in (-1, False, "0"):
        assert score([legacy | dict(taps=invalid)]).returncode != 0
