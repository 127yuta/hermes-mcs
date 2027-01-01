"""変更の行ごとの受領の追跡（#573）— 完全合成。"""
import homecare_receipt_tracking as rt

LINES = [{"line_id": "L1", "patient_id": 1, "version": 3}, {"line_id": "L2", "patient_id": 2, "version": 3}]


def test_one_answered_other_stays_unconfirmed():
    reactions = [{"line_id": "L1", "patient_id": 1, "version": 3, "kind": "reply",
                  "reactor_affiliation": "facility", "cancelled": False, "target_version": 3}]
    found = rt.track(LINES, reactions)
    states = {row["line_id"]: row["status"] for row in found["lines"]}
    assert states == {"L1": "confirmed", "L2": "unconfirmed"}


def test_unknown_affiliation_is_reaction_unmatched():
    reactions = [{"line_id": "L1", "patient_id": 1, "version": 3, "kind": "reply",
                  "reactor_affiliation": "unknown", "cancelled": False, "target_version": 3}]
    found = rt.track(LINES, reactions)
    line = found["lines"][0]
    assert line["status"] == "reaction_unmatched" and "施設の確認は未確認" in line["note"]


def test_other_profession_reaction_does_not_close():
    reactions = [{"line_id": "L1", "patient_id": 1, "version": 3, "kind": "stamp",
                  "reactor_affiliation": "other", "cancelled": False, "target_version": 3}]
    assert rt.track(LINES, reactions)["lines"][0]["status"] == "reaction_unmatched"


def test_cancelled_stamp_and_old_version_reply_do_not_close():
    reactions = [{"line_id": "L1", "patient_id": 1, "version": 3, "kind": "stamp",
                  "reactor_affiliation": "facility", "cancelled": True, "target_version": 3},
                 {"line_id": "L1", "patient_id": 1, "version": 3, "kind": "reply",
                  "reactor_affiliation": "facility", "cancelled": False, "target_version": 2}]
    assert rt.track(LINES, reactions)["lines"][0]["status"] == "unconfirmed"


def test_no_inference_of_understanding():
    reactions = [{"line_id": "L1", "patient_id": 1, "version": 3, "kind": "stamp",
                  "reactor_affiliation": "facility", "cancelled": False, "target_version": 3}]
    found = rt.track(LINES, reactions)
    assert "実施はここでは推定しません" in found["lines"][0]["note"]
    assert "「未読」と断定しません" in found["note"]
