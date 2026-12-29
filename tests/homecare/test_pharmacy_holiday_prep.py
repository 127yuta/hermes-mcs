"""休みの前のまとめ: 期間に見込み日が来る患者だけが出る — 完全合成。"""
import pytest

import homecare_catalog
import homecare_records
import pharmacy_holiday_prep as prep
import pharmacy_prescriptions as prescriptions
from rx_testkit import historical, line

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def world(db):
    actor = homecare_records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
                                    actor=None, registry=REGISTRY)["staff_id"]
    pid = homecare_records.create(db, "patient", {"name": "合成 患者", "phone": "0"}, actor=actor, registry=REGISTRY)["patient_id"]
    other = homecare_records.create(db, "patient", {"name": "別の 患者", "phone": "0"}, actor=actor, registry=REGISTRY)["patient_id"]
    return db, actor, pid, other


def _prescription(db, actor, pid, issued_on, days):
    return prescriptions.create(db, {"patient_id": pid, "issued_on": issued_on, "institution": "合成医院",
                                     "department": "", "prescriber": "合成医", "note": "",
                                     "lines": [line("合成薬", days=days, started_on=issued_on)]}, actor=actor)


def test_only_patients_due_in_period(world):
    db, actor, pid, other = world
    _prescription(db, actor, pid, "2026-12-01", 28)   # 見込み 2026-12-29 → 年末年始に当たる
    _prescription(db, actor, other, "2026-12-01", 7)  # 見込み 2026-12-08 → 当たらない
    result = prep.due_during(db, "2026-12-28", "2027-01-04")
    ids = [row["patient_id"] for row in result["patients"]]
    assert pid in ids and other not in ids


def test_the_date_of_another_source_in_the_period_lists_the_patient_once(world):
    db, actor, pid, _other = world
    historical(db, {"patient_id": pid, "issued_on": "2026-12-09", "institution": "別の合成医院",
                    "lines": [{"drug_name": "合成薬", "days": 21}]}, actor=actor)  # 見込み 2026-12-30
    _prescription(db, actor, pid, "2026-12-10", 28)                               # 見込み 2027-01-07
    for end in ("2027-01-04", "2027-01-10"):
        assert [row["expected"] for row in prep.due_during(db, "2026-12-28", end)["patients"]] == ["2026-12-30"]
    assert [row["expected"] for row in prep.due_during(db, "2027-01-05", "2027-01-10")["patients"]] == ["2027-01-07"]


def test_a_newest_prescription_without_a_date_does_not_hide_another_source(world):
    db, actor, pid, _other = world
    _prescription(db, actor, pid, "2026-12-01", 28)  # 見込み 2026-12-29
    historical(db, {"patient_id": pid, "issued_on": "2026-12-10", "institution": "別の合成医院",
                    "lines": [{"drug_name": "合成軟膏", "line_kind": "topical"}]}, actor=actor)
    result = prep.due_during(db, "2026-12-28", "2027-01-04")
    assert [(row["patient_id"], row["expected"]) for row in result["patients"]] == [(pid, "2026-12-29")]
    assert [row["patient_id"] for row in result["uncomputable"]] == [pid], "直近の処方を確かめる必要は残る"


def test_uncomputable_patients_are_returned_apart_not_dropped(world):
    db, actor, pid, other = world
    # 日数のない処方だけの患者は見込み日を計算できない。処方のない患者は数えない。
    historical(db, {"patient_id": other, "issued_on": "2026-12-01", "lines": [{"drug_name": "合成薬"}]}, actor=actor)
    homecare_records.create(db, "patient", {"name": "処方なし 患者", "phone": "0"}, actor=actor, registry=REGISTRY)
    result = prep.due_during(db, "2026-12-28", "2027-01-04")
    assert result["patients"] == []
    assert result["uncomputable"] == [{"patient_id": other, "name": "別の 患者"}]
    _prescription(db, actor, pid, "2026-12-01", 28)
    result = prep.due_during(db, "2026-12-28", "2027-01-04")
    assert [row["patient_id"] for row in result["patients"]] == [pid]
    assert [row["patient_id"] for row in result["uncomputable"]] == [other]


def test_overdue_lists_patients_past_their_expected_day_oldest_first(world):
    db, actor, pid, other = world
    third = homecare_records.create(db, "patient", {"name": "三人目 患者", "phone": "0"}, actor=actor, registry=REGISTRY)["patient_id"]
    _prescription(db, actor, pid, "2026-12-01", 7)     # 見込み 2026-12-08
    _prescription(db, actor, other, "2026-11-01", 14)  # 見込み 2026-11-15
    _prescription(db, actor, third, "2026-12-10", 14)  # 見込み 2026-12-24 → まだ来ない
    result = prep.overdue(db, "2026-12-19")
    assert [(row["patient_id"], row["days_past"]) for row in result["patients"]] == [(other, 34), (pid, 11)]
    assert result["patients"][0]["name"] == "別の 患者"
    # 見込み日当日は「過ぎた」に入らない
    assert [row["patient_id"] for row in prep.overdue(db, "2026-11-15")["patients"]] == []


def test_overdue_route_uses_the_site_day(world, monkeypatch):
    import homecare_visits
    import pharmacy_api
    db, actor, pid, _ = world
    _prescription(db, actor, pid, "2026-12-01", 7)
    monkeypatch.setattr(homecare_visits, "site_today", lambda: "2026-12-19")
    reply = pharmacy_api.read(db, "expected-overdue", {})["overdue"]
    assert reply["today"] == "2026-12-19"
    assert [row["patient_id"] for row in reply["patients"]] == [pid]


def test_overdue_returns_uncomputable_patients_apart(world):
    db, actor, pid, other = world
    third = homecare_records.create(db, "patient", {"name": "三人目 患者", "phone": "0"}, actor=actor, registry=REGISTRY)["patient_id"]
    _prescription(db, actor, pid, "2026-12-01", 7)  # 見込み 2026-12-08 → 過ぎている
    # 頓服だけの処方は回数があっても見込み日にならない。日数の無い処方も計算できない。
    prescriptions.create(db, {"patient_id": other, "issued_on": "2026-12-01",
                              "lines": [line("合成頓服", form="2", times=5, started_on="2026-12-01")]},
                         actor=actor)
    historical(db, {"patient_id": third, "issued_on": "2026-12-01", "lines": [{"drug_name": "合成薬"}]}, actor=actor)
    result = prep.overdue(db, "2026-12-19")
    assert [row["patient_id"] for row in result["patients"]] == [pid]
    assert result["uncomputable"] == [{"patient_id": other, "name": "別の 患者"}, {"patient_id": third, "name": "三人目 患者"}]


def test_a_scoped_launch_drops_out_of_range_rows(world, monkeypatch):
    import homecare_api
    import homecare_visits
    db, actor, pid, other = world
    third = homecare_records.create(db, "patient", {"name": "三人目 患者", "phone": "0"}, actor=actor, registry=REGISTRY)["patient_id"]
    for patient, project in ((pid, 101), (other, 202)):  # third has no room at all
        db.execute("INSERT INTO patient_mcs_links(patient_id,project_id,action,actor_staff_id,at) VALUES(?,?,'link',?,0)",
                   (patient, project, actor))
    db.execute("""INSERT INTO mcs_patient_channels(project_id,karte_id,project_type,created_at,hold_reason)
                  VALUES(202,2,'patient',0,'identity_changed')""")
    db.commit()
    for patient in (pid, other):  # 見込み 2026-12-08: past on 12-19, inside the holiday period; no start, no kind
        historical(db, {"patient_id": patient, "issued_on": "2026-12-01", "institution": "合成医院",
                        "lines": [{"drug_name": "合成薬", "days": 7}]}, actor=actor)
    historical(db, {"patient_id": third, "issued_on": "2026-12-01", "lines": [{"drug_name": "合成薬"}]}, actor=actor)
    monkeypatch.setattr(homecare_visits, "site_today", lambda: "2026-12-19")

    def rows(allowed):
        def read(route, params=None):
            return homecare_api.read(db, f"pharmacy/{route}", params or {}, registry=REGISTRY, allowed=allowed)
        overdue = read("expected-overdue")["overdue"]
        holiday = read("holiday-prep", {"start": "2026-12-05", "end": "2026-12-10"})["prep"]
        return {"overdue": overdue["patients"], "overdue-uncomputable": overdue["uncomputable"],
                "holiday": holiday["patients"], "holiday-uncomputable": holiday["uncomputable"],
                "missing-starts": read("missing-starts")["items"], "usage-review": read("usage-review")["items"]}

    # 事業所全体の起動は従来どおり: 全患者の行が氏名つきで返る
    names = {pid: "合成 患者", other: "別の 患者", third: "三人目 患者"}
    office = rows(None)
    for allowed, shown in ((None, {pid, other, third}), ({101}, {pid}), ({101, 202}, {pid}), (set(), set())):
        for kind, items in rows(allowed).items():
            assert office[kind], kind
            assert items == [row for row in office[kind] if row["patient_id"] in shown], (allowed, kind)
            for row in items:
                assert row["name"] == names[row["patient_id"]], kind
                if kind in ("holiday", "overdue"):
                    assert row["first_runout"]["drug_name"] == "合成薬"
                    assert row["basis"]["institution"] == "合成医院"
    scoped = rows({101})
    for kind in ("overdue", "holiday", "missing-starts", "usage-review"):
        assert scoped[kind] and all(row["patient_id"] == pid for row in scoped[kind]), kind
    assert scoped["overdue-uncomputable"] == []
    assert scoped["holiday-uncomputable"] == []


def test_reception_dates_follow_each_source_and_the_corrected_prescription(world):
    import pharmacy_supply as supply
    db, actor, pid, other = world
    a = _prescription(db, actor, pid, "2026-12-01", 7)
    b = prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-12-02", "institution": "合成別院",
                                  "department": "合成科", "lines": [line("合成薬乙", days=20)]}, actor=actor)
    _prescription(db, actor, other, "2026-12-02", 21)
    prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-12-03", "institution": "合成医院",
                              "prescription_kind": "temporary", "lines": [line("合成臨時", days=8)]}, actor=actor)
    def upcoming():
        return prep.overdue(db, "2026-12-08")["upcoming"]

    today, last = upcoming()
    assert [row["expected"] for row in (today, last)] == ["2026-12-08", "2026-12-22"]
    assert today["source"]["prescription_id"] == a["prescription_id"]
    assert last["source"]["version"] == b["version"] and last["source"]["department"] == "合成科"
    supply.adjust(db, {"patient_id": pid, "kind": "next", "adjusted_on": "2026-12-30",
                       "reason": "合成補正", "basis_prescription_id": a["prescription_id"]}, actor=actor, registry=REGISTRY)
    assert [row["source"]["prescription_id"] for row in upcoming()] == [b["prescription_id"]]
    corrected, = prep.overdue(db, "2026-12-24")["upcoming"]
    assert corrected["source"]["prescription_id"] == a["prescription_id"]
    assert corrected["human_adjustment"] == {"calculated": "2026-12-08"}
    assert "合成補正" not in str(corrected)


@pytest.mark.parametrize("status", ["suspended", "ended"])
def test_reception_ignores_inactive_patients(world, status):
    db, actor, pid, _ = world
    _prescription(db, actor, pid, "2026-12-01", 7)
    homecare_records.update(db, "patient", pid, {"status": status}, expected_version=1, actor=actor, registry=REGISTRY)
    assert not prep.overdue(db, "2026-12-08")["upcoming"]
