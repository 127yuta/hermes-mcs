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


# --- #1839: 拡張読取（理由配列・1患者1行） ---

def test_detail_lists_one_row_per_patient_with_every_reason(world):
    """next と runout が両方期間内の患者は1行で、理由は種別・有効日・根拠区分・補正の有無を持つ。"""
    db, actor, pid, _other = world
    _two_line_prescription(db, actor, pid, "2026-12-20", 14, 12)  # next 2027-01-03, runout 2027-01-01
    result = prep.due_during_detail(db, "2026-12-31", "2027-01-03")
    assert [row["patient_id"] for row in result["patients"]] == [pid]
    row = result["patients"][0]
    assert row["first_date"] == "2027-01-01"
    assert row["expected"] == "2027-01-03", "expected は次回処方の見込みだけ。薬切れ日を代入しない"
    assert [(reason["kind"], reason["date"]) for reason in row["reasons"]] == [("runout", "2027-01-01"), ("next", "2027-01-03")]
    assert all(reason["corrected"] is False and reason["basis"] == "patient" for reason in row["reasons"])
    assert all("reason" not in reason and "note" not in reason for reason in row["reasons"]), "補正の自由記載は返さない"


def test_detail_keeps_a_patient_whose_newest_is_unknown_but_another_source_matches(world):
    """最新の処方は日数不明でも別院の予定が分かる患者を落とさない。patients と uncomputable の両方に載る。"""
    db, actor, pid, _other = world
    _prescription(db, actor, pid, "2026-12-01", 28)  # 見込み 2026-12-29
    historical(db, {"patient_id": pid, "issued_on": "2026-12-10", "institution": "別の合成医院",
                    "lines": [{"drug_name": "合成軟膏", "line_kind": "topical"}]}, actor=actor)
    result = prep.due_during_detail(db, "2026-12-28", "2027-01-04")
    assert [(row["patient_id"], row["first_date"]) for row in result["patients"]] == [(pid, "2026-12-29")]
    assert [row["patient_id"] for row in result["uncomputable"]] == [pid]
    assert len(result["patients"]) == 1, "同じ患者は1行。重複加算しない"


def test_detail_only_runout_patients_appear_without_a_next_row(world):
    """薬切れだけ該当する患者も拾う。leading_date が空でも並べられる。"""
    db, actor, pid, other = world
    _two_line_prescription(db, actor, pid, "2026-12-20", 17, 12)  # next 2027-01-06（期間外）, runout 2027-01-01
    _prescription(db, actor, other, "2026-12-01", 32)              # next 2027-01-02
    result = prep.due_during_detail(db, "2026-12-31", "2027-01-03")
    rows = result["patients"]
    assert [(row["patient_id"], row["first_date"]) for row in rows] == [(pid, "2027-01-01"), (other, "2027-01-02")], \
        "期間内の最初の該当日の順"
    runout_only = rows[0]
    assert [(reason["kind"], reason["date"]) for reason in runout_only["reasons"]] == [("runout", "2027-01-01")]
    assert runout_only["expected"] == "2027-01-06", "期間外でも expected は計算どおり次回。runout を代入しない"


def test_detail_sorts_rows_with_an_empty_leading_date(world):
    """患者全体の日が計算できない行も first_date で並べられる。"""
    db, actor, pid, other = world
    import pharmacy_supply
    # pid: 別院の古い処方は計算できるが、直近の処方に日数がなく患者全体は計算不能。薬切れは別院を根拠に補正する
    rx = _prescription(db, actor, pid, "2026-12-01", 14)  # 別院系列の次回 2026-12-15 → 期間の外
    historical(db, {"patient_id": pid, "issued_on": "2026-12-10", "institution": "別の合成医院",
                    "lines": [{"drug_name": "合成軟膏", "line_kind": "topical"}]}, actor=actor)
    _prescription(db, actor, other, "2026-12-01", 31)  # next 2027-01-01
    result = prep.due_during_detail(db, "2026-12-28", "2027-01-04")
    assert [row["patient_id"] for row in result["patients"]] == [other]
    assert [row["patient_id"] for row in result["uncomputable"]] == [pid]
    pharmacy_supply.adjust(db, {"patient_id": pid, "kind": "runout", "adjusted_on": "2027-01-02",
                                "reason": "合成の確認", "basis_prescription_id": rx["prescription_id"]}, actor=actor, registry=REGISTRY)
    result = prep.due_during_detail(db, "2026-12-28", "2027-01-04")
    assert [(row["patient_id"], row["first_date"]) for row in result["patients"]] == [(other, "2027-01-01"), (pid, "2027-01-02")]
    row = result["patients"][1]
    assert row["expected"] is None and row["first_date"] == "2027-01-02", "leading_date が空でも並ぶ"
    assert [row["patient_id"] for row in result["uncomputable"]] == [pid], "計算不能のまま。両方に載り重複加算しない"


def test_detail_same_day_reasons_of_another_kind_stay(world):
    """同日でも別種別は両方理由に残る。"""
    db, actor, pid, _other = world
    _two_line_prescription(db, actor, pid, "2026-12-20", 12, 12)  # next も runout も 2027-01-01
    result = prep.due_during_detail(db, "2026-12-31", "2027-01-03")
    row = result["patients"][0]
    assert sorted((reason["kind"], reason["date"]) for reason in row["reasons"]) == [("next", "2027-01-01"), ("runout", "2027-01-01")]


def test_detail_source_reasons_carry_permitted_references(world):
    """処方元の理由には医院名など許可された参照だけが付く。"""
    db, actor, pid, _other = world
    historical(db, {"patient_id": pid, "issued_on": "2026-12-09", "institution": "別の合成医院",
                    "lines": [{"drug_name": "合成薬", "days": 21}]}, actor=actor)  # 別院見込み 2026-12-30
    _prescription(db, actor, pid, "2026-12-10", 28)
    result = prep.due_during_detail(db, "2026-12-28", "2027-01-04")
    row = result["patients"][0]
    sourced = [reason for reason in row["reasons"] if reason["basis"] == "source"]
    assert sourced, "別院の該当は source 根拠で残る"
    assert all(set(reason["source"]) == {"prescription_id", "version", "institution", "department"} for reason in sourced)
    assert {reason["source"]["institution"] for reason in sourced} == {"別の合成医院"}


def test_detail_excludes_inactive_patients_and_unplanned_visits(world):
    """非活動の患者は出ず、取消の訪問や期間外の予定は付かない。"""
    import homecare_visits
    db, actor, pid, other = world
    _prescription(db, actor, pid, "2026-12-01", 28)   # 見込み 2026-12-29
    _prescription(db, actor, other, "2026-12-01", 28)
    db.execute("UPDATE patients SET status='suspended' WHERE patient_id=?", (other,))
    for status, day in [("planned", "2026-12-30"), ("cancelled", "2026-12-31"), ("planned", "2027-01-10")]:
        visit_id = homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "visit_date": day,
                                                         "kind": "pharmacy.home_visit", "start_time": "10:00"}, actor=actor)["visit_id"]
        if status != "planned":
            db.execute("UPDATE visits SET status=? WHERE visit_id=?", (status, visit_id))
    result = prep.due_during_detail(db, "2026-12-28", "2027-01-04")
    assert [row["patient_id"] for row in result["patients"]] == [pid]
    assert [(v["visit_date"], v["status"]) for v in result["patients"][0]["visits_in_period"]] == [("2026-12-30", "planned")]


def test_legacy_format_is_unchanged_without_detail(world):
    """従来形式には理由配列を付けない。"""
    db, actor, pid, _other = world
    _prescription(db, actor, pid, "2026-12-01", 28)
    result = prep.due_during(db, "2026-12-28", "2027-01-04")
    assert all("reasons" not in row and "first_date" not in row for row in result["patients"])


def test_the_detail_api_and_the_legacy_api(world):
    """API の拡張要求と従来要求。逆転期間は両方で拒否。"""
    import pharmacy_api
    db, actor, pid, _other = world
    _prescription(db, actor, pid, "2026-12-01", 28)
    legacy = pharmacy_api.read(db, "holiday-prep", {"start": "2026-12-28", "end": "2027-01-04"})["prep"]
    assert all("reasons" not in row for row in legacy["patients"])
    detail = pharmacy_api.read(db, "holiday-prep", {"start": "2026-12-28", "end": "2027-01-04", "detail": "reasons"})["prep"]
    assert detail["patients"][0]["reasons"]
    assert detail["patients"][0]["first_date"] == detail["patients"][0]["expected"]
    for params in ({"start": "2027-01-04", "end": "2026-12-28"}, {"start": "2026-12-28", "end": "2027-01-04", "detail": "unknown"}):
        with pytest.raises(ValueError):
            pharmacy_api.read(db, "holiday-prep", params)


def test_detail_api_drops_out_of_scope_patients(world):
    """閲覧範囲外の患者は patients・uncomputable のどちらにも返さない。"""
    import homecare_links
    import pharmacy_api
    db, actor, pid, other = world
    _prescription(db, actor, pid, "2026-12-01", 28)
    _prescription(db, actor, other, "2026-12-01", 28)
    homecare_links.link(db, pid, 11, actor=actor)
    reply = pharmacy_api.read(db, "holiday-prep", {"start": "2026-12-28", "end": "2027-01-04", "detail": "reasons"},
                              registry=REGISTRY, allowed={11})
    assert [row["patient_id"] for row in reply["prep"]["patients"]] == [pid]
    assert "別の 患者" not in str(reply)


def test_the_detail_listing_query_count_does_not_grow_with_patient_count(tmp_path):
    """拡張読取でも患者50人と300人で問い合わせ回数は同じ。"""
    import homecare_store
    def build(path, count):
        db = homecare_store.connect(path, REGISTRY.modules)
        actor = homecare_records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
                                        actor=None, registry=REGISTRY)["staff_id"]
        patient_ids = set()
        with homecare_store.transaction(db):
            for number in range(count):
                pid = homecare_records.create(db, "patient", {"name": f"合成 患者{number:03d}", "phone": "0"},
                                              actor=actor, registry=REGISTRY)["patient_id"]
                patient_ids.add(pid)
                prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-03-01", "institution": "合成医院",
                                          "lines": [line("合成薬", days=28, started_on="2026-03-01")]}, actor=actor)
        return db, patient_ids

    def count(db, patient_ids):
        statements = []
        db.set_trace_callback(statements.append)
        try:
            listing = prep.due_during_detail(db, "2026-03-20", "2026-04-15")
        finally:
            db.set_trace_callback(None)
        assert {row["patient_id"] for row in listing["patients"]} == patient_ids
        return len(statements)

    small, small_ids = build(tmp_path / "small.db", 50)
    large, large_ids = build(tmp_path / "large.db", 300)
    try:
        assert count(small, small_ids) == count(large, large_ids)
    finally:
        small.close()
        large.close()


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


def test_a_runout_reason_references_the_prescription_the_runout_was_counted_from(world):
    """薬切れの理由は次回処方の参照ではなく、薬切れ日を数えた処方を指す。"""
    db, actor, pid, _other = world
    # 同じ処方元の同日発行が2件。次回は長い行の処方、薬切れは短い行の処方から数える。
    # 別院にさらに短い残りがあると患者全体の薬切れはそちらになり、合成医院の薬切れは処方元の該当として残る。
    short = historical(db, {"patient_id": pid, "issued_on": "2026-12-01", "institution": "合成医院",
                            "lines": [{"drug_name": "合成薬短", "days": 10}]}, actor=actor)
    long_ = historical(db, {"patient_id": pid, "issued_on": "2026-12-01", "institution": "合成医院",
                            "lines": [{"drug_name": "合成薬長", "days": 33}]}, actor=actor)
    historical(db, {"patient_id": pid, "issued_on": "2026-12-01", "institution": "合成別院",
                    "lines": [{"drug_name": "合成薬乙", "days": 9}]}, actor=actor)
    result = prep.due_during_detail(db, "2026-12-10", "2027-01-04")
    row = result["patients"][0]
    runouts = [reason for reason in row["reasons"] if reason["kind"] == "runout" and reason["basis"] == "source"]
    assert runouts, "薬切れの該当がある"
    assert {reason["source"]["prescription_id"] for reason in runouts} == {short["prescription_id"]}, \
        "最短で切れる行の処方を参照する。次回の参照ではない"
    assert all(reason["source"]["prescription_id"] != long_["prescription_id"] for reason in runouts)


def test_selection_for_reads_each_computed_row_once_not_once_per_patient(monkeypatch, db):
    """#1850 selection_for の患者ごとの参照は患者ID索引を通る。

    入力を代替し、算出行の走査回数を数える。患者50人でも算出行の一覧は索引を作る一度だけ走られ、
    患者ごとに先頭から探し直す人数分の走査にはならない。"""
    class Counted(list):
        iterations = 0
        def __iter__(self):
            type(self).iterations += 1
            return super().__iter__()

    patients = {pid: [] for pid in [(n,) for n in range(1, 51)]}
    # sources の形: (patient_id, name) をキーに読取の一覧。空なら entries は読取だけでは増えない。
    sources = {(n, f"合成 患者{n:03d}"): [] for n in range(1, 51)}
    computed = Counted({"patient_id": n, "expected": None, "adjusted": None} for n in range(1, 51))

    def fake_expectations(_db):
        return computed, [], sources

    monkeypatch.setattr(prep, "_expectations", fake_expectations)
    Counted.iterations = 0
    prep.selection_for(db, "2026-12-31", "2027-01-03")
    assert Counted.iterations <= 2, f"算出行の走査は索引の構築だけ（実測 {Counted.iterations}、患者数 50）"
    del patients
