"""#585 E2の合成資料。参加者の測定値やソフトウェアの合否をここには置かない。"""
from datetime import date, datetime
from hashlib import sha256
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
E1_SHA = "17a7b383bf8c8024518b0ff26061b1b6c0f963b480f6af3aab4e5864c4387803"
UNITS = ("S5 S6", "V4 V5 V6", "L2 L3 L4 L5", "U1 U2 U3 U4 U5", "Y1 Y2", "F3 F4",
         "P3", "X1 X2", "S3 S4", "H5 H6", "O3 O4", "M2")
IDS = [f"{i:02d}" for i in range(1, 13)]


def _unique(pairs):
    obj = dict(pairs)
    assert len(obj) == len(pairs)
    return obj


def _workflows():
    return json.loads((ROOT / "evaluation/previsit_workflows.json").read_text(encoding="utf-8"), object_pairs_hook=_unique)


def test_original_handoff_stays_separate_from_later_events():
    data = _workflows()
    original = data["e1"]
    assert original["path"] == "evaluation/previsit_handoff.json"
    raw = (ROOT / original["path"]).read_bytes()
    assert sha256(raw).hexdigest() == original["sha256"] == E1_SHA
    baseline = json.loads(raw)
    assert data["synthetic"] is baseline["synthetic"] is True
    assert original["questions"] == list(range(1, 11))
    assert len(baseline["questions"]) == 10
    assert set(data["cases"]) == {case["case"] for case in baseline["cases"]} == {"A", "B"}
    for old in baseline["cases"]:
        case = data["cases"][old["case"]]
        assert old["patient"] == case["patient"]
        assert len(old["key"]) == 10 and not old["sources"].keys() & case["sources"].keys()
        for answer, *refs in old["key"]:
            assert answer and refs and set(refs) <= old["sources"].keys()
        day = date.fromisoformat(case["day"])
        assert day > date(2027, 2, 17) and day.weekday() == 2


def test_twelve_fixed_scenes_have_paired_answers_and_retest_targets():
    data = _workflows()
    assert [t["id"] for t in data["tasks"]] == IDS
    assert [t["units"] for t in data["tasks"]] == [units.split() for units in UNITS]
    assert data["conditions"]["common"] == ["N2", "N3", "G2"]
    assert set(data["faults"]) == {"inference_off", "late", "withdrawn", "revisit", "switch", "revoked",
                                   "concurrent", "lost_reply", "offline", "rollback"}
    for task in data["tasks"]:
        assert all(task[k].strip() for k in ("title", "question", "start", "end"))
        assert task["critical"] and all(task["critical"])
        assert task["retest"] and all(r.startswith("#") for r in task["retest"])
    left, right = data["cases"]["A"], data["cases"]["B"]
    assert left["order"] != right["order"]
    for key in IDS:
        a, b = left["key"][key], right["key"][key]
        assert a["answer"] != b["answer"]
        assert a["faults"] == b["faults"]
        assert [ref[2:] for ref in a["evidence"]] == [ref[2:] for ref in b["evidence"]]


def test_every_reference_is_available_in_the_right_case_and_phase():
    data = _workflows()
    for code, case in data["cases"].items():
        assert sorted(case["order"]) == sorted(case["key"]) == IDS
        assert all(k.startswith(code + "-") and v.strip() for k, v in case["sources"].items())
        stages = case["checkpoints"]
        times = [datetime.fromisoformat(stage["at"]) for stage in stages]
        assert times == sorted(set(times)) and times[0].date().isoformat() == case["day"]
        assert [key for stage in stages for key in stage["tasks"]] == case["order"]
        visible, faults, used = set(), set(), set()
        for stage in stages:
            assert not visible.intersection(stage["sources"])
            visible.update(stage["sources"])
            for key in stage["tasks"]:
                row = case["key"][key]
                assert set(row) == {"answer", "evidence", "faults"}
                assert row["answer"].strip() and row["evidence"] and row["faults"]
                refs = set(row["evidence"])
                assert len(refs) == len(row["evidence"])
                # Only the correction follow-up in 04 is released after the measured draft review.
                assert refs - visible == ({code + "-correct"} if key == "04" else set())
                used.update(refs)
                faults.update(row["faults"])
        assert visible == used == set(case["sources"])
        assert faults == set(data["faults"])
        assert case["patient"] in case["resume"]["answer"]
        assert set(case["resume"]["evidence"]) <= set(stages[0]["sources"])


def test_recipient_and_pending_round_differ_without_changing_the_denominator():
    for code, case in _workflows()["cases"].items():
        last, pending = ("ケアマネジャー", "R4") if code == "A" else ("医師", "R3")
        key = case["key"]
        assert last + "宛て" in case["sources"][code + "-receipt"]
        assert last + "宛ては照会" in key["04"]["answer"]
        assert "実施は4回" in key["11"]["answer"]
        assert pending + "は期限超過" in key["11"]["answer"]
        assert case["patient"] in key["12"]["answer"]
