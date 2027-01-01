"""ユニットの症状の集まり（#574）— 完全合成。"""
from datetime import date

import homecare_unit_clusters as uc

TODAY = date(2026, 6, 3)
HOME = {1: {"facility_id": "f", "unit_id": "u3"}, 2: {"facility_id": "f", "unit_id": "u3"},
        3: {"facility_id": "f", "unit_id": "u3"}, 4: {"facility_id": "f", "unit_id": None},
        5: {"facility_id": "f", "unit_id": "u3"}}


def _sym(pid, text, day=TODAY, **kw):
    base = {"patient_id": pid, "text": text, "negated": False, "status": "new", "subject": "self", "day": day}
    base.update(kw)
    return base


def test_three_patients_same_unit_cluster_once():
    rows = [_sym(1, "発熱"), _sym(2, "発熱"), _sym(3, "発熱"), _sym(1, "発熱")]  # 1の繰り返しは1人
    found = uc.clusters(rows, [], HOME, TODAY)
    assert len(found["items"]) == 1
    item = found["items"][0]
    assert item["category"] == "発熱" and item["patient_count"] == 3 and item["unit_id"] == "u3"
    assert "確定ではありません" in found["note"]


def test_below_threshold_not_shown():
    rows = [_sym(1, "発熱"), _sym(2, "発熱")]
    assert uc.clusters(rows, [], HOME, TODAY)["items"] == []


def test_exclusions_negated_family_resolved_past_outside_window():
    rows = [_sym(1, "発熱"), _sym(2, "発熱"), _sym(3, "発熱", negated=True),
            _sym(4, "発熱", subject="family"), _sym(5, "発熱", status="resolved"),
            _sym(5, "発熱", day=date(2026, 5, 20))]  # 窓の外
    assert uc.clusters(rows, [], HOME, TODAY)["items"] == []


def test_unitless_counted_at_facility_level():
    rows = [_sym(4, "嘔吐"), _sym(4, "下痢"), _sym(1, "嘔吐"), _sym(2, "嘔吐")]
    found = uc.clusters(rows, [], HOME, TODAY, min_patients=2)
    cats = {(i["unit_id"], i["category"]) for i in found["items"]}
    assert ("u3", "消化器の症状") in cats  # 1と2はユニット単位


def test_fall_events_counted():
    rows = [_sym(1, "発熱")]
    events = [{"patient_id": 1, "kind": "fall", "day": TODAY},
              {"patient_id": 2, "kind": "fall", "day": TODAY},
              {"patient_id": 3, "kind": "fall", "day": TODAY},
              {"patient_id": 4, "kind": "other", "day": TODAY}]
    found = uc.clusters(rows, events, HOME, TODAY)
    kinds = [i["category"] for i in found["items"]]
    assert "転倒" in kinds
