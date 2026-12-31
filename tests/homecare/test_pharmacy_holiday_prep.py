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


# --- #1838: 判定の純粋関数への切り出し。next だけでなく runout でも期間内を抽出する ---

def _two_line_prescription(db, actor, pid, issued_on, long_days, short_days):
    return prescriptions.create(db, {"patient_id": pid, "issued_on": issued_on, "institution": "合成医院",
                                     "department": "", "prescriber": "合成医", "note": "",
                                     "lines": [line("合成薬長", days=long_days, started_on=issued_on),
                                               line("合成薬短", 2, days=short_days, started_on=issued_on)]}, actor=actor)


def test_runout_inside_is_extracted_even_when_next_is_after_the_period(world):
    db, actor, pid, _other = world
    # 長い行28日: 次回 2027-01-17（期間外）。短い行12日: 薬切れ 2027-01-01（期間内）。
    _two_line_prescription(db, actor, pid, "2026-12-20", 28, 12)
    entries = prep.selection_for(db, "2026-12-31", "2027-01-03")
    assert [(row["kind"], row["date"]) for row in entries] == [("runout", "2027-01-01")]
    # 現行の next だけの選択ではこの患者は対象にならない — 漏れの再現と対になる。
    assert prep.due_during(db, "2026-12-31", "2027-01-03")["patients"] == []


def test_next_and_runout_inside_are_both_extracted(world):
    db, actor, pid, _other = world
    # 長い行14日: 次回 2027-01-03。短い行13日: 薬切れ 2027-01-02。両方期間内。
    _two_line_prescription(db, actor, pid, "2026-12-20", 14, 13)
    entries = prep.selection_for(db, "2026-12-31", "2027-01-03")
    assert {(row["kind"], row["date"]) for row in entries} == {("next", "2027-01-03"), ("runout", "2027-01-02")}


def test_both_dates_after_the_period_are_outside(world):
    db, actor, pid, _other = world
    # 両行15日: 次回も薬切れも 2027-01-04。期間は 12/31〜1/3。
    _two_line_prescription(db, actor, pid, "2026-12-20", 15, 15)
    assert prep.selection_for(db, "2026-12-31", "2027-01-03") == []


def test_the_first_and_last_day_of_the_period_are_inclusive(world):
    db, actor, pid, _other = world
    # 薬切れ 2026-12-31（初日）と次回 2027-01-03（最終日）を両端に置く。
    _two_line_prescription(db, actor, pid, "2026-12-20", 14, 11)
    entries = {(row["kind"], row["date"]) for row in prep.selection_for(db, "2026-12-31", "2027-01-03")}
    assert ("runout", "2026-12-31") in entries and ("next", "2027-01-03") in entries
    assert prep.selection_for(db, "2027-01-01", "2027-01-02") == [] or all(
        "2026-12-31" != row["date"] and "2027-01-03" != row["date"] for row in prep.selection_for(db, "2027-01-01", "2027-01-02"))


def test_a_single_source_dedupes_patient_wide_and_source_entries(world):
    db, actor, pid, _other = world
    _prescription(db, actor, pid, "2026-12-01", 28)  # 1処方元だけ
    entries = prep.selection_for(db, "2026-12-28", "2027-01-10")
    kinds = [row["kind"] for row in entries]
    assert kinds.count("next") == 1 and kinds.count("runout") == 1


def test_same_day_entries_of_another_kind_or_source_stay(world):
    db, actor, pid, _other = world
    # 同じ発行日・日数の別院2件: 次回は同日だが処方元が違うので両方残る。
    _prescription(db, actor, pid, "2026-12-01", 28)
    prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-12-01", "institution": "合成別院",
                              "department": "", "prescriber": "合成医", "note": "",
                              "lines": [line("合成薬乙", days=28, started_on="2026-12-01")]}, actor=actor)
    entries = prep.selection_for(db, "2026-12-28", "2027-01-10")
    nexts = [row for row in entries if row["kind"] == "next" and row["date"] == "2026-12-29"]
    assert len(nexts) >= 2, "同日でも別処方元は残す"


def test_a_correction_moves_entries_in_and_out_of_the_period(world):
    import pharmacy_supply as supply
    db, actor, pid, _other = world
    rx = _prescription(db, actor, pid, "2026-12-01", 7)  # 次回 2026-12-08 → 期間 12/28〜1/4 の外
    assert [row for row in prep.selection_for(db, "2026-12-28", "2027-01-04") if row["kind"] == "next"] == []
    supply.adjust(db, {"patient_id": pid, "kind": "next", "adjusted_on": "2026-12-30",
                       "reason": "合成補正", "basis_prescription_id": rx["prescription_id"]}, actor=actor, registry=REGISTRY)
    entries = prep.selection_for(db, "2026-12-28", "2027-01-04")
    corrected = [row for row in entries if row["kind"] == "next"]
    assert [row["date"] for row in corrected] == ["2026-12-30"]
    assert all(row["corrected"] for row in corrected)
    # 補正前の 2026-12-08 は復活しない
    assert all(row["date"] != "2026-12-08" for row in entries)
    # 期間を狭めると補正後の日も外れる
    assert [row for row in prep.selection_for(db, "2027-01-01", "2027-01-04") if row["kind"] == "next"] == []


def test_a_patient_wide_corrected_runout_carries_no_drug_name(world):
    import pharmacy_supply as supply
    db, actor, pid, _other = world
    rx = _two_line_prescription(db, actor, pid, "2026-12-20", 28, 12)
    supply.adjust(db, {"patient_id": pid, "kind": "runout", "adjusted_on": "2027-01-02",
                       "reason": "合成補正", "basis_prescription_id": rx["prescription_id"]}, actor=actor, registry=REGISTRY)
    entries = prep.selection_for(db, "2026-12-31", "2027-01-03")
    runouts = [row for row in entries if row["kind"] == "runout" and row["corrected"]]
    assert runouts, "補正後の薬切れが期間内に入る"
    for row in runouts:
        first = row.get("first") or {}
        assert "drug_name" not in first and "position" not in first
    assert any(row["date"] == "2027-01-02" for row in runouts)


def test_runout_only_and_neither_unknown(world):
    db, actor, pid, other = world
    # 日数のない処方だけ: 次回も薬切れも計算できず、抽出も黙って出さない。
    historical(db, {"patient_id": other, "issued_on": "2026-12-01", "lines": [{"drug_name": "合成薬"}]}, actor=actor)
    assert prep.selection_for(db, "2026-12-01", "2027-02-01") == []
    # 薬切れ補正だけが残る処方元は次回不明でも薬切れが出る。
    rx = _prescription(db, actor, pid, "2026-12-01", 28)
    import pharmacy_supply as supply
    supply.adjust(db, {"patient_id": pid, "kind": "runout", "adjusted_on": "2027-01-02",
                       "reason": "合成補正", "basis_prescription_id": rx["prescription_id"]}, actor=actor, registry=REGISTRY)
    entries = prep.selection_for(db, "2026-12-31", "2027-01-20")
    assert ("runout", "2027-01-02") in {(row["kind"], row["date"]) for row in entries}


def test_due_during_keeps_listing_one_next_row_per_patient(world):
    db, actor, pid, _other = world
    # 次回が期間内なら画面の既存の形は変わらない: 患者ごと次回1行、訪問つき。
    _two_line_prescription(db, actor, pid, "2026-12-20", 14, 12)
    result = prep.due_during(db, "2026-12-31", "2027-01-03")
    assert [(row["patient_id"], row["expected"]) for row in result["patients"]] == [(pid, "2027-01-03")]


def test_one_correction_is_one_entry_however_many_readings_reflect_it(world):
    """同じ薬切れ補正は患者全体と処方元の読取にまたがっても1件だけ。計算元の処方ではなく補正で重複を判定する。"""
    import pharmacy_supply
    db, actor, pid, _other = world
    _prescription(db, actor, pid, "2026-12-01", 28)   # A院: 見込み 2026-12-29
    rxb = prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-12-05", "institution": "合成B院",
                                    "department": "", "prescriber": "合成医", "note": "",
                                    "lines": [line("合成薬B", days=21, started_on="2026-12-05")]}, actor=actor)
    pharmacy_supply.adjust(db, {"patient_id": pid, "kind": "runout", "adjusted_on": "2027-01-02",
                                "reason": "合成の確認", "basis_prescription_id": rxb["prescription_id"]}, actor=actor, registry=REGISTRY)
    computed, _unc, sources = prep._expectations(db)
    own = next((r for r in computed if r["patient_id"] == pid), None)
    entries = prep.dedupe_entries(prep.due_entries((pid, "合成 患者"), own, sources[(pid, "合成 患者")]))
    corrected = [entry for entry in entries if entry["kind"] == "runout" and entry["corrected"]]
    assert len(corrected) == 1, "患者全体と処方元に映る同じ補正は1件"
    assert corrected[0]["date"] == "2027-01-02"


def test_a_correction_does_not_erase_another_sources_same_day(world):
    """補正された次回と同日に来る別処方元の計算値は残る。"""
    import pharmacy_supply
    db, actor, pid, _other = world
    prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-12-01", "institution": "合成A院",
                              "department": "", "prescriber": "合成医", "note": "",
                              "lines": [line("合成薬", days=31, started_on="2026-12-01")]}, actor=actor)  # A院 計算 2027-01-01
    rxb = prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-12-05", "institution": "合成B院",
                                    "department": "", "prescriber": "合成医", "note": "",
                                    "lines": [line("合成薬B", days=21, started_on="2026-12-05")]}, actor=actor)
    pharmacy_supply.adjust(db, {"patient_id": pid, "kind": "next", "adjusted_on": "2027-01-01",
                                "reason": "合成の確認", "basis_prescription_id": rxb["prescription_id"]}, actor=actor, registry=REGISTRY)
    computed, _unc, sources = prep._expectations(db)
    own = next((r for r in computed if r["patient_id"] == pid), None)
    entries = prep.dedupe_entries(prep.due_entries((pid, "合成 患者"), own, sources[(pid, "合成 患者")]))
    same_day = [entry for entry in entries if entry["kind"] == "next" and entry["date"] == "2027-01-01"]
    assert len(same_day) == 2, "補正1件とA院の計算1件。同日でも別根拠は残る"
    assert {entry["corrected"] for entry in same_day} == {True, False}
