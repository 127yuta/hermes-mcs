"""G2の合成正解を根拠から照合する。画面の操作結果や人の成績は採点しない。"""
from collections import Counter
from datetime import date, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RESUME = ROOT / "evaluation/previsit_resume.json"


def _unique(pairs):
    assert len(dict(pairs)) == len(pairs)
    return dict(pairs)


DATA = json.loads(RESUME.read_text(encoding="utf-8"), object_pairs_hook=_unique)
SHIFT = DATA["shift"]
ANSWERS = DATA["answers"]


def test_frozen_resume_is_separate_from_e2():
    assert DATA["synthetic"] is True and DATA["timezone"] == "Asia/Tokyo"
    assert sha256(RESUME.read_bytes()).hexdigest() == "615cc19a2210d0d0e692569b7f328c185a908eec06f07e943d654d369ba94434"
    e2 = ROOT / DATA["e2"]["path"]
    assert e2 == ROOT / "evaluation/previsit_workflows.json"
    assert sha256(e2.read_bytes()).hexdigest() == DATA["e2"]["sha256"]
    assert "G2" in json.loads(e2.read_bytes())["conditions"]["common"]
    assert list(ANSWERS) == ["K2", "W2", "J2", "G1"]
    assert len({r["as_of"] for r in ANSWERS.values()}) == 4
    assert all(r["action"] for r in ANSWERS.values())


def _report_evidence(edition, answer):
    rows = [r for r in SHIFT["reports"] if r["edition"] <= edition]
    assert all(r["visit"] == 1 and (not r["provided"] or r["output"]) for r in rows)
    for provided, key in [(True, "provided"), (False, "no_provision_record")]:
        assert [[r["document"], r["edition"], r["recipient"]] for r in rows if r["provided"] == provided] == answer[key]


def test_k2_only_morning_changed_and_only_physician_received_first_edition():
    answer = ANSWERS["K2"]
    rx = SHIFT["rx"]
    assert (SHIFT["patient"], rx["id"]) == (answer["patient"], answer["rx"]) == (1, 3)
    order = rx["order"]
    assert (order["id"], order["version"], order["step"]) == (answer["order"], 6, "set")
    assert order["saved_rx_version"] == answer["prepared_from"] == 2
    assert rx["corrected_version"] == answer["current"] == 3
    changed, = [line for line in rx["lines"] if line["days_v2"] != line["days_v3"]]
    assert (changed["position"], changed["days_v2"], changed["days_v3"]) == (
        answer["changed_position"], answer["old_days"], answer["new_days"]) == (1, 14, 7)
    assert [(r["position"], r["usage"], r["original"]) for r in rx["lines"]] == [
        (1, "朝食後", "合成の朝の原文"), (2, "夕食後", "合成の夕の原文")]
    _report_evidence(1, answer)
    assert answer["provided"] == [[1, 1, "physician"]]
    assert answer["no_provision_record"] == [[2, 1, "caremanager"]]
    assert answer["work_items"] == 1 + len(answer["provided"]) + len(answer["no_provision_record"]) == 3


def test_w2_neither_the_family_claim_nor_the_pharmacy_check_extends_direct_observation():
    home, answer = SHIFT["home"], ANSWERS["W2"]
    assert home["rx_version"] == SHIFT["rx"]["pharmacy_rechecked_version"] == answer["rechecked"] == 3
    end = date.fromisoformat(home["through"])
    assert end.weekday() == 2 and end - date.fromisoformat(home["from"]) == timedelta(days=2)
    assert home["through"] == SHIFT["day"] == answer["last_witnessed"]
    rows = home["observations"]
    assert [r["id"] for r in rows if r["source"] == "family"] == answer["family_only"] == [2]
    direct = [r for r in rows if r["source"] == "direct"]
    assert [r["id"] for r in direct] == answer["witnessed"] == [1]
    assert [(r["position"], r["timing"], r["place"], r["result"]) for r in rows] == [
        (1, "morning", "calendar", "set"), (2, "evening", "bag", "set")]
    witnessed = {r["place"] + "/" + r["timing"] for r in direct}
    targets = {"calendar/morning", "calendar/evening", "bag/evening", "after_range"}
    assert targets - witnessed == set(answer["unconfirmed"])
    assert answer["actual_use"] is None


def test_j2_one_contact_two_topics_and_one_due_time_even_after_rescheduling():
    call, answer = SHIFT["call"], ANSWERS["J2"]
    threads = {t["id"]: t for t in SHIFT["threads"]}
    assert call["actor"] == DATA["roles"]["office"]["staff"]
    assert call["recipient"] == answer["recipient"] == 2
    assert len(call["logs"]) == answer["thread_count"] == 2
    assert {r["thread"] for r in call["logs"]} == {k for k, t in threads.items() if t["recipient"] == call["recipient"]}
    assert [k for k, t in threads.items() if t["clinic"] == "B"] == answer["unchanged_threads"] == [3]
    shipping, = [r for r in call["logs"] if r["answer"] is not None]
    assert (shipping["id"], shipping["result"], shipping["answer"]) == (answer["answer_log"], "replied", "発送済み")
    assert threads[shipping["thread"]]["purpose"] == "未着"
    callback, = [r for r in call["logs"] if r["result"] == "callback"]
    assert threads[callback["thread"]]["purpose"] == "照会" and callback["answer"] is None
    assert (callback["id"], callback["thread"]) == (answer["callback_log"], answer["callback_thread"]) == (6, 4)
    assert callback["staff"] == answer["staff"] == SHIFT["visit"]["staff_after"] == 3
    assert callback["due"] == answer["due"] == SHIFT["day"] + "T14:00"
    assert answer["answer_count"] == 1 and answer["receipt_confirmed"] is False
    assert all(answer[k] is None for k in ("inquiry_answer", "reflected_prescription", "intervention_outcome"))
    assert answer["duplicate_logs"] == 0
    assert SHIFT["home"]["at"] < call["at"] < callback["due"] < SHIFT["visit"]["before"] < SHIFT["closed"]


def test_g1_after_close_visits_and_unfinished_work_have_different_counts():
    answer, call = ANSWERS["G1"], ANSWERS["J2"]
    assert SHIFT["closed"][:10] < SHIFT["next_day"] < answer["next_visit"][:10]
    assert answer["next_visit"] == SHIFT["visit"]["after"]
    assert (answer["visits_today"], answer["patient_count"], answer["patient"]) == (0, 1, SHIFT["patient"])
    assert (answer["thread"], answer["log"]) == (call["callback_thread"], call["callback_log"])
    assert (answer["due"], answer["staff"]) == (call["due"], call["staff"])
    assert answer["due"][:10] < SHIFT["next_day"]
    _report_evidence(2, answer)
    assert answer["provided"] == ANSWERS["K2"]["provided"] + [[1, 2, "physician"]]
    assert answer["no_provision_record"] == ANSWERS["K2"]["no_provision_record"]
    assert answer["callback_count"] == 1
    assert answer["work_items"] == answer["callback_count"] + len(answer["no_provision_record"]) == 2


def test_two_software_versions_keep_missing_routes_and_denials_separate():
    comparison = DATA["comparison"]
    assert len(set(comparison["screens"])) == 8
    assert [(p["patient"], p["project"]) for p in SHIFT["patients"]] == [(1, 11), (2, 12)]
    assert [p["name"].split()[0] for p in SHIFT["patients"]] == ["合成", "合成"]
    assert DATA["limits"]["revoked"] == {"staff": 3, "projects": [], "answers": [], "flow": None}
    for route in ("previous", "candidate"):
        counts = Counter()
        config = comparison[route]
        inputs = 2 if route == "previous" else 1
        assert config["common_inputs"] == config["saves"] == inputs
        for role, row in DATA["roles"].items():
            assert row["order"] == ("forward" if row["staff"] in (1, 2) else "reverse")
            outside = role == "out_of_scope"
            assert row["projects"] == ([12] if outside else [11])
            assert row["flow"] == (None if outside else "contact")
            for task in ANSWERS:
                allowed = not outside and (role != "office" or task in {"W2", "J2"})
                assert (task in row["answers"]) == allowed
                if not allowed:
                    counts["hidden"] += len(comparison["screens"])
                elif task not in config["entries"]:
                    counts["not_available"] += len(comparison["screens"])
                else:
                    counts["accessible"] += len(comparison["screens"])
        assert counts["hidden"] == 48
        assert counts["not_available"] == (56 if route == "previous" else 0)
        assert counts["accessible"] == (24 if route == "previous" else 80)
        assert sum(counts.values()) == 128


def test_short_flow_is_a_separate_contact_on_the_same_screen_day():
    flow = DATA["flow"]
    clock = datetime.fromisoformat(DATA["comparison"]["clock"])
    assert clock.utcoffset() == timedelta(hours=9)
    assert clock.date().isoformat() == flow["day"] == SHIFT["day"]
    assert flow["at"] < SHIFT["call"]["at"] < flow["due"] < clock.isoformat()
    assert (flow["recipient"], flow["shipping_thread"], flow["callback_thread"]) == (1, 1, 2)
    assert (flow["staff"], flow["due"]) == (ANSWERS["J2"]["staff"], ANSWERS["J2"]["due"])
    assert (flow["board_items"], flow["visits_today"]) == (1, 0)
    assert flow["callback_thread"] != ANSWERS["G1"]["thread"]
