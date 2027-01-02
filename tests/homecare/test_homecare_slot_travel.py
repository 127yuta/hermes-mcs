"""#694 空きの検索の移動・帰着の規則（完全合成）。"""
import homecare_slot_travel as st


def _window(start="10:00", end="11:00"):
    return {"date": "2027-01-04", "start": start, "end": end,
            "minutes": 60 if end == "11:00" else 30}


def _visit(vid, patient, start_min, end_min):
    return {"visit_id": vid, "patient_id": patient, "start_min": start_min, "end_min": end_min}


POINT_A = {"lat": 35.0, "lon": 135.0}
POINT_B = {"lat": 35.01, "lon": 135.01}


def test_travel_minutes_units_and_none_when_missing():
    assert st.travel_minutes(None, POINT_B, 1.0) is None
    minutes = st.travel_minutes(POINT_A, POINT_B, 1.0)
    assert isinstance(minutes, int) and minutes > 0
    faster = st.travel_minutes(POINT_A, POINT_B, 0.5)
    assert faster < minutes  # 係数は時間に比例


def test_both_sides_must_fit():
    windows = [_window()]
    # 前の訪問 9:00-9:50、次の訪問 11:10-。窓は60分。
    visits = [_visit(1, 1, 540, 590), _visit(2, 2, 670, 730)]
    positions = {1: POINT_A, 2: POINT_A}
    big = {"lat": 35.5, "lon": 135.5}  # 遠い患者: 移動が大きい
    out = st.annotate_windows(windows, visits, positions, 2.0, 20, patient_point=big)
    assert out[0]["feasible"] is False and st.TOO_TIGHT in out[0]["reasons"]
    near = {"lat": 35.001, "lon": 135.001}
    out = st.annotate_windows(windows, visits, positions, 1.0, 20, patient_point=near)
    assert out[0]["feasible"] is True
    assert out[0]["travel_before"] > 0 and out[0]["travel_after"] > 0


def test_unknown_position_is_provisional_not_zero():
    visits = [_visit(1, 1, 540, 590)]
    positions = {}  # 前の訪問の位置がない
    out = st.annotate_windows([_window()], visits, positions, 1.0, 20, patient_point=POINT_B)
    assert out[0]["provisional"] == ["before"]
    assert st.PROVISIONAL in out[0]["reasons"]
    assert out[0]["travel_before"] == 0 or out[0]["travel_before"] is None
    assert out[0]["feasible"] is True  # 目安なしで落とさない（暫定）


def test_patient_unresolved_is_time_only():
    out = st.annotate_windows([_window()], [], {}, 1.0, 20, patient_point=None)
    assert out[0]["time_only"] is True and st.TIME_ONLY in out[0]["reasons"]


def test_moving_visit_released_once():
    visits = [_visit(7, 1, 540, 700)]  # 自身の旧枠が窓を覆う
    out = st.annotate_windows([_window()], visits, {1: POINT_A}, 1.0, 20,
                              patient_point=POINT_B, moving_visit_id=7)
    assert out[0]["feasible"] is True  # 自身の旧枠は隣接に数えない


def test_headroom_reports_next_fixed():
    visits = [_visit(2, 2, 690, 720)]
    assert st.headroom(_window(), visits, 20) == 30
    assert st.headroom(_window(), [], 20) is None
