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
    assert st.travel_minutes(POINT_A, POINT_A, 1.0) == 0  # 同一施設・同一地点は0分でよい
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
    out = st.annotate_windows([_window()], visits, positions, 1.0, 20, patient_point=POINT_B,
                              office_point=POINT_A)
    assert out[0]["provisional"] == ["before"]
    assert st.PROVISIONAL in out[0]["reasons"]
    assert out[0]["travel_before"] is None
    assert out[0]["travel_after"] is not None
    assert out[0]["feasible"] is True  # 目安なしで落とさない（暫定）
    without_office = st.annotate_windows([_window()], visits, positions, 1.0, 20,
                                         patient_point=POINT_B)[0]
    assert without_office["provisional"] == ["before", "after"]
    assert without_office["travel_after"] is None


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


def test_exact_five_minute_boundary_and_six_minute_failure(monkeypatch):
    prev_p, next_p, target = ({"lat": 35.0, "lon": 135.0}, {"lat": 35.1, "lon": 135.1},
                              {"lat": 35.2, "lon": 135.2})
    metres = {"exact": 300, "over": 360}

    def fake_distance(a, b):
        return metres["exact"] if {id(a), id(b)} & {id(prev_p), id(next_p), id(target)} else 0

    monkeypatch.setattr(st, "straight_line_m", fake_distance)
    visits = [_visit(1, 1, 540, 600), _visit(2, 2, 660, 700)]
    positions = {1: prev_p, 2: next_p}
    window = {"date": "2027-01-04", "start": "10:00", "end": "10:30", "minutes": 30}
    exact = st.annotate_windows([window], visits, positions, 1.0, 20, patient_point=target)[0]
    assert (exact["start"], exact["end"], exact["minutes"], exact["feasible"]) == ("10:05", "10:25", 20, True)
    metres["exact"] = metres.pop("over")
    over = st.annotate_windows([window], visits, positions, 1.0, 20, patient_point=target)[0]
    assert over["feasible"] is False and st.TOO_TIGHT in over["reasons"]


def test_first_departure_and_last_return_use_the_office(monkeypatch):
    office, target = {"lat": 35.0, "lon": 135.0}, {"lat": 35.1, "lon": 135.1}
    monkeypatch.setattr(st, "straight_line_m", lambda a, b: 300 if office in (a, b) else 0)
    window = {"date": "2027-01-04", "start": "09:00", "end": "10:00", "minutes": 60}
    out = st.annotate_windows([window], [], {}, 1.0, 20, patient_point=target, office_point=office)[0]
    assert (out["start"], out["end"], out["travel_before"], out["travel_after"]) == ("09:05", "09:55", 5, 5)
    assert (out["distance_before_m"], out["travel_before_seconds"]) == (300, 300)


def test_exact_slot_fit_ignores_unknown_travel_and_never_reads_it_as_zero(monkeypatch):
    office, prev_p, next_p, target = ({"lat": 35.0, "lon": 135.0}, {"lat": 35.1, "lon": 135.1},
                                      {"lat": 35.2, "lon": 135.2}, {"lat": 35.3, "lon": 135.3})
    monkeypatch.setattr(st, "straight_line_m", lambda a, b: 300)
    visits = [_visit(1, 1, 540, 600), _visit(2, 2, 630, 670)]
    positions = {1: prev_p, 2: next_p}
    fit = st.slot_travel_fit(601, 626, visits, positions, 1.0, patient_point=target,
                             office_point=office, work_start=540, work_end=1080)
    assert (fit["before_ok"], fit["after_ok"]) == (False, False)
    exact = st.slot_travel_fit(605, 625, visits, positions, 1.0, patient_point=target,
                               office_point=office, work_start=540, work_end=1080)
    assert (exact["before_ok"], exact["after_ok"]) == (True, True)
    unknown = st.slot_travel_fit(601, 626, visits, {}, 1.0, patient_point=target,
                                 office_point=None, work_start=540, work_end=1080)
    assert (unknown["before_ok"], unknown["after_ok"]) == (None, None)
