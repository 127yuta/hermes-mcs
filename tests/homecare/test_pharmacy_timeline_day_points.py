"""薬の年表の日別時点（#1817）: 服用予定の射影を行ごとに読取へ載せ、解けない行は従来の表示のままにする。完全合成。"""
import homecare_catalog
import homecare_testkit
import pharmacy_api
import pharmacy_drug_timeline as timeline
import pharmacy_prescriptions as prescriptions
from rx_testkit import line
from test_pharmacy_schedule_period import _schedule

REGISTRY = homecare_catalog.registry(["pharmacy"])


def _drug(key, rp=1, *, amount="1", slots=("morning",), days=28, **extra):
    names = {"morning": "朝", "noon": "昼", "evening": "夕", "bedtime": "眠前"}
    usage = "1日%d回%s食後" % (len(slots), "".join(names.get(slot, "") for slot in slots))
    return line("合成薬" + key, rp, drug_code=f"6900000{ord(key) - 64:02}", amount=amount, days=days,
                per_day=len(slots), timings=list(slots), usage=usage, **extra)


def _rx(db, actor, pid, issued_on, *lines, **extra):
    return prescriptions.create(db, {"patient_id": pid, "issued_on": issued_on, "institution": "合成医院",
                                     "prescription_kind": "", "lines": list(lines), **extra}, actor=actor)


def _row(result, name):
    found = [row for row in result["rows"] if row["name"] == name]
    assert len(found) == 1, [row["name"] for row in result["rows"]]
    return found[0]


def test_daily_timings_are_projected_per_day(db):
    actor, pid = homecare_testkit.staff_and_patient(db)
    _rx(db, actor, pid, "2026-09-01", _drug("A", slots=("morning", "evening"), days=3, started_on="2026-09-01"))
    result = timeline.timeline(db, pid, start="2026-09-01", end="2026-12-31", today="2026-12-24")
    item = _row(result, "合成薬A")["items"][0]
    points = item["day_points"]
    # 連日3日・朝夕。窓で切っても周期の起点は動かない。
    assert sorted(points) == ["2026-09-01", "2026-09-02", "2026-09-03"]
    assert points["2026-09-01"] == [["morning", "dose"], ["evening", "dose"]]


def test_an_alternate_day_course_has_no_point_on_its_rest_days(db):
    actor, pid = homecare_testkit.staff_and_patient(db)
    inst = {"kind": "schedule", "status": "confirmed", "origin": {"kind": "manual"},
            "targets": [{"scope": "line", "number": 1}],
            "value": {"pattern": "every_other_day", "start_basis": "specified_date", "calendar_days": 5, "dose_days": 3},
            "starts_on": "2026-09-01", "ends_on": "2026-09-05"}
    values = {"patient_id": pid, "issued_on": "2026-09-01", "institution": "合成医院",
              "lines": [_drug("A", slots=("morning",), days=5, started_on="2026-09-01")], "instructions": [inst]}
    shown = pharmacy_api.write(db, "prescription.preview", {"values": values}, actor=actor, registry=REGISTRY)
    prescriptions.create(db, values, actor=actor, expected_digest=shown["digest"])
    result = timeline.timeline(db, pid, start="2026-09-01", end="2026-12-31", today="2026-12-24")
    item = _row(result, "合成薬A")["items"][0]
    points = item["day_points"]
    dosing = sorted(day for day in points if any(kind == "dose" for _timing, kind in points[day]))
    # 9/1起点の隔日: 服用は9/1・9/3・9/5だけ。非服用日の9/2・9/4に服用の時点はない。
    assert dosing == ["2026-09-01", "2026-09-03", "2026-09-05"], dosing
    assert not any(kind == "dose" for _timing, kind in points.get("2026-09-02", []))


def test_a_line_without_timings_keeps_the_legacy_display(db):
    actor, pid = homecare_testkit.staff_and_patient(db)
    # 時点の解けない合成の用法コードの行は射影を載せない。
    _rx(db, actor, pid, "2026-09-01", line("合成薬A", 1, drug_code="690000065", amount="1", days=14,
                                           started_on="2026-09-01"))
    result = timeline.timeline(db, pid, start="2026-09-01", end="2026-12-31", today="2026-12-24")
    item = _row(result, "合成薬A")["items"][0]
    assert "day_points" not in item


def test_a_substituted_start_is_not_projected_as_a_confirmed_plan(db):
    actor, pid = homecare_testkit.staff_and_patient(db)
    # 開始日未入力（交付日を目安に代用）の行は確定した予定に数えない。
    _rx(db, actor, pid, "2026-09-01", _drug("A", slots=("morning",), days=3, started_on=None))
    result = timeline.timeline(db, pid, start="2026-09-01", end="2026-12-31", today="2026-12-24")
    item = _row(result, "合成薬A")["items"][0]
    assert item["start_substituted"] or "day_points" not in item or not any(
        day < item["start"] for day in item["day_points"])
