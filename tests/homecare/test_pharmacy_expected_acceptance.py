"""#624 の受入試験: 最初に切れ得る薬・問い合わせ数の患者数非比例・出典と計算法 — 完全合成。"""
import pytest

import homecare_catalog
import homecare_records
import homecare_store
import homecare_testkit
import pharmacy_expected as expected
import pharmacy_holiday_prep as prep
import pharmacy_prescriptions as prescriptions
from rx_separate_testkit import create_separate
from rx_testkit import historical, line

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def world(db):
    return db, *homecare_testkit.staff_and_patient(db)



def test_seven_and_twentyeight_days_mixed_keep_the_first_runout_visible(world):
    """同月1日開始の7日分と28日分と頓用: 終了は7日と28日。次回の見込みは29日だが、
    最初に切れ得る薬は8日——短期の行が最長の日数に埋もれない。"""
    db, actor, pid = world
    prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-01-01", "institution": "合成医院",
                              "lines": [line("合成薬7日", days=7, started_on="2026-01-01"),
                                        line("合成薬28日", 2, days=28, started_on="2026-01-01"),
                                        line("合成頓用10回", 3, form="2", times=10, started_on="2026-01-01")]},
                         actor=actor)
    reading = expected.expected_with_width(db, pid)
    assert reading["expected"] == "2026-01-29", "the next-prescription expectation still follows the longest line"
    runout = reading["first_runout"]
    assert runout is not None and runout["date"] == "2026-01-08", "the shortage candidate from the 8th never disappears"
    assert runout["end"] == "2026-01-07" and runout["drug_name"] == "合成薬7日"
    # 頓用は不足候補に入らない（10回分は毎日の服用ではない）
    assert runout["drug_name"] != "合成頓用10回"


def test_a_line_without_days_is_never_counted_as_run_out(world):
    """日数の記録がない処方は「切れた」と出ない: 見込みも不足候補も計算不能のまま。"""
    db, actor, pid = world
    # 旧台帳では内服に日数が未入力のまま残り得る。
    historical(db, {"patient_id": pid, "issued_on": "2026-01-01", "institution": "合成医院",
                    "lines": [{"drug_name": "合成薬日数なし", "started_on": "2026-01-01"}]}, actor=actor)
    assert expected.expected_next(db, pid) is None
    assert expected.expected_with_width(db, pid) is None
    # 日数ありの行が同居すればそちらだけで計算し、日数なしの行は数え方の印に残る
    historical(db, {"patient_id": pid, "issued_on": "2026-01-15", "institution": "合成医院",
                    "lines": [{"drug_name": "合成薬日数なし", "started_on": "2026-01-15"},
                              {"drug_name": "合成薬14日", "days": 14, "started_on": "2026-01-15"}]}, actor=actor)
    reading = expected.expected_with_width(db, pid)
    assert reading["expected"] == "2026-01-29"
    assert reading["basis"]["counted_without_days"] == 1, "the no-days line stays visible as a counting caveat"
    assert reading["first_runout"]["drug_name"] == "合成薬14日"


def test_provenance_travels_with_both_readings(world):
    """交付日と開始日が異なる場合、次回の目安と薬切れの両方に出典と計算法がある。"""
    db, actor, pid = world
    # 1日交付・5日開始の7日分 → 終了は11日（5+6）、切れるのは12日
    prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-01-01", "institution": "合成医院",
                              "lines": [line("合成薬7日", days=7, started_on="2026-01-05")]},
                         actor=actor)
    reading = expected.expected_with_width(db, pid)
    assert reading["expected"] == "2026-01-12"
    for source in (reading["basis"], reading["first_runout"]):
        assert source["derivation"] == "started_days", "the counting method is named"
    assert reading["basis"]["end"] == "2026-01-11" and reading["first_runout"]["end"] == "2026-01-11"
    assert reading["basis"]["prescription_id"] and reading["basis"]["issued_on"] == "2026-01-01"
    # 開始日が空なら交付日の代用であることが名前つきで分かる
    db2_pid = homecare_records.create(db, "patient", {"name": "合成 患者2", "phone": "0"}, actor=actor, registry=REGISTRY)["patient_id"]
    prescriptions.create(db, {"patient_id": db2_pid, "issued_on": "2026-01-01", "institution": "合成医院",
                              "lines": [line("合成薬7日", days=7, started_on="")]},
                         actor=actor)
    reading2 = expected.expected_with_width(db, db2_pid)
    assert reading2["basis"]["derivation"] == "issue_day_substituted"
    assert reading2["first_runout"]["derivation"] == "issue_day_substituted"
    # 確定状態の印: 未確定は False、確定すれば True
    assert reading2["basis"]["period_confirmed"] is False


def test_same_day_prescriptions_attribute_the_end_to_the_owning_prescription(world):
    """同じ交付日に2件あるとき、終了日の出典はその行を書いた処方のもの——もう片方の医院名を着ない。"""
    db, actor, pid = world
    long_owner = prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-01-01", "institution": "合成A院",
                                           "lines": [line("合成薬28日", days=28, started_on="2026-01-01")]}, actor=actor)
    prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-01-01", "institution": "合成B院",
                              "lines": [line("合成薬7日", days=7, started_on="2026-01-01")]}, actor=actor)
    reading = expected.expected_with_width(db, pid)
    assert reading["expected"] == "2026-01-29", "the longest period of the day leads"
    assert reading["basis"]["prescription_id"] == long_owner["prescription_id"]
    assert reading["basis"]["institution"] == "合成A院", "the end date belongs to the prescription that wrote it"
    assert reading["basis"]["end"] == "2026-01-28"


def test_first_runout_keeps_its_own_source_position_and_substituted_start(world):
    db, actor, pid = world
    values = {"patient_id": pid, "issued_on": "2026-12-01"}
    long = prescriptions.create(db, {**values, "institution": "合成A院", "lines": [
        line("合成同名錠", days=28, started_on="2026-12-15", ended_on="2027-01-11")]}, actor=actor)
    short = prescriptions.create(db, {**values, "institution": "合成B院", "lines": [
        line("合成同名錠", days=7, started_on="2026-12-15"),
        line("合成同名錠", 2, days=3)]}, actor=actor)
    reading = expected.expected_with_width(db, pid)
    assert reading["expected"] == "2027-01-12"
    assert reading["basis"]["prescription_id"] == long["prescription_id"]
    assert reading["basis"]["derivation"] == "entered_end"
    first = reading["first_runout"]
    assert first["date"] == "2026-12-04" and first["derivation"] == "issue_day_substituted"
    assert first["institution"] == "合成B院" and first["prescription_id"] == short["prescription_id"]
    assert first["position"] == 2
    for listing in (prep.overdue(db, "2027-01-13"), prep.due_during(db, "2027-01-12", "2027-01-12")):
        row, = listing["patients"]
        assert row["first_runout"] == first


def test_per_source_readings_split_institutions(world):
    """処方元ごとの見込み日: 2つの病院の処方が混ざっても、それぞれの系列で読める。"""
    db, actor, pid = world
    for issued, institution, days in [("2026-01-01", "合成A院", 7), ("2026-01-01", "合成B院", 28)]:
        prescriptions.create(db, {"patient_id": pid, "issued_on": issued, "institution": institution,
                                  "lines": [line("合成薬", days=days, started_on=issued)]},
                             actor=actor)
    reading = expected.expected_with_width(db, pid)
    by_institution = {item["institution"]: item for item in reading["by_source"]}
    assert by_institution["合成A院"]["expected"] == "2026-01-08"
    assert by_institution["合成B院"]["expected"] == "2026-01-29"
    assert all(item["linked"] for item in reading["by_source"]), "entered prescriptions link their sources"


def test_unlinked_sources_keep_institution_and_department_separate(world):
    """台帳に未接続の旧処方でも、医院名や診療科に区切りが含まれる別の処方元を混ぜない。"""
    db, actor, pid = world
    owners = {}
    for institution, department, days in [("合成病院|東", "内科", 28), ("合成病院", "東|内科", 7)]:
        row = prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-01-01", "institution": institution,
                                        "department": department, "lines": [line("合成薬", days=days, started_on="2026-01-01")]},
                                   actor=actor)
        owners[institution] = row["prescription_id"]
    db.execute("UPDATE pharmacy_prescriptions SET source_id=NULL WHERE patient_id=?", (pid,))
    reading = expected.expected_with_width(db, pid)
    assert reading["expected"] == "2026-01-29"
    items = reading["by_source"]
    assert len(items) == len({item["key"] for item in items}) == 2
    assert all(not item["linked"] for item in items)
    assert {item["institution"]: (item["expected"], item["basis"]["prescription_id"]) for item in items} == {
        "合成病院|東": ("2026-01-29", owners["合成病院|東"]), "合成病院": ("2026-01-08", owners["合成病院"])}


def _count_queries(db, patient_ids, fn, *args):
    """問い合わせを数えた一覧に、準備した全員が1回ずつ載ることも確かめる。"""
    statements = []
    db.set_trace_callback(statements.append)
    try:
        listing = fn(db, *args)
    finally:
        db.set_trace_callback(None)
    rows = listing["patients"]
    assert len(rows) == len(patient_ids)
    assert {row["patient_id"] for row in rows} == patient_ids
    assert listing["uncomputable"] == []
    assert all(row["expected"] == "2026-03-29" for row in rows)
    assert all(row["basis"]["days"] == 28 for row in rows)
    return len(statements)


def test_the_listings_query_count_does_not_grow_with_patient_count(tmp_path):
    """患者50人と300人で、一覧読取りの問い合わせ回数は同じ（set_trace_callback で数える）。"""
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
                                          "lines": [line("合成薬", days=28, started_on="2026-03-01")]},
                                     actor=actor)
        return db, patient_ids

    small, small_ids = build(tmp_path / "small.db", 50)
    large, large_ids = build(tmp_path / "large.db", 300)
    try:
        assert len(small_ids) == 50
        assert len(large_ids) == 300
        small_overdue = _count_queries(small, small_ids, prep.overdue, "2026-04-01")
        large_overdue = _count_queries(large, large_ids, prep.overdue, "2026-04-01")
        assert small_overdue == large_overdue, f"overdue queries {small_overdue} at 50 vs {large_overdue} at 300"
        small_due = _count_queries(small, small_ids, prep.due_during, "2026-03-20", "2026-04-15")
        large_due = _count_queries(large, large_ids, prep.due_during, "2026-03-20", "2026-04-15")
        assert small_due == large_due, f"due_during queries {small_due} at 50 vs {large_due} at 300"
    finally:
        small.close()
        large.close()


def test_a_pharmacists_adjustment_overrides_with_the_calculation_kept_visible(world):
    """人が直した値: 次回の見込みを薬剤師が直すと、その日が出る。計算した値は calculated として残り、
    数え方は人が直したと分かる。傾向の補正は計算に掛かるものなので、人の値には掛からない。"""
    import pharmacy_supply as supply
    db, actor, pid = world
    # 幅が出るように履歴を作る
    for issued in ("2025-12-01", "2025-12-13", "2025-12-25"):
        prescriptions.create(db, {"patient_id": pid, "issued_on": issued, "institution": "合成医院",
                                  "lines": [line("合成薬", days=14, started_on=issued)]}, actor=actor)
    rx = prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-01-06", "institution": "合成医院",
                                   "lines": [line("合成薬", days=14, started_on="2026-01-06")]}, actor=actor)
    before = expected.expected_with_width(db, pid)
    assert before.get("adjusted"), "history gives a trend-adjusted day before the correction"
    record = supply.adjust(db, {"patient_id": pid, "kind": "next", "adjusted_on": "2026-01-22",
                                "reason": "入院のため2日分少なく調剤", "basis_prescription_id": rx["prescription_id"]},
                           actor=actor, registry=REGISTRY)
    reading = expected.expected_with_width(db, pid)
    assert reading["expected"] == "2026-01-22"
    assert reading["human_adjustment"]["calculated"] == before["expected"]
    assert reading["human_adjustment"]["adjustment_id"] == record["adjustment_id"]
    assert "入院のため" in reading["human_adjustment"]["reason"]
    assert "adjusted" not in reading, "the trend never bends the pharmacist's own word"
    for listing in (prep.overdue(db, "2026-01-23"), prep.due_during(db, "2026-01-22", "2026-01-22")):
        row, = listing["patients"]
        assert row["expected"] == "2026-01-22"
        assert row["human_adjustment"] == {"calculated": before["expected"]}
    # 監査は adjust の種類で残る
    kinds = [row["kind"] for row in db.execute("SELECT kind FROM audit_events WHERE kind LIKE 'pharmacy.supply%'")]
    assert kinds == ["pharmacy.supply.adjust"]


def test_the_runout_kind_overrides_only_the_runout(world):
    import pharmacy_supply as supply
    db, actor, pid = world
    rx = prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-01-01", "institution": "合成医院",
                                   "lines": [line("合成薬7日", days=7, started_on="2026-01-01"),
                                             line("合成薬28日", 2, days=28, started_on="2026-01-01")]}, actor=actor)
    supply.adjust(db, {"patient_id": pid, "kind": "runout", "adjusted_on": "2026-01-10",
                       "reason": "残薬を確認し2日分多い", "basis_prescription_id": rx["prescription_id"]},
                  actor=actor, registry=REGISTRY)
    reading = expected.expected_with_width(db, pid)
    assert reading["first_runout"]["date"] == "2026-01-10"
    calculated = reading["first_runout"]["human_adjustment"]["calculated"]
    assert calculated["date"] == "2026-01-08" and calculated["drug_name"] == "合成薬7日"
    assert "drug_name" not in reading["first_runout"], \
        "the corrected date names no drug — the calculated line stays inside the correction"
    assert reading["expected"] == "2026-01-29", "the next-prescription expectation is untouched"
    for listing in (prep.overdue(db, "2026-01-30"), prep.due_during(db, "2026-01-29", "2026-01-29")):
        row, = listing["patients"]
        assert row["first_runout"] == {"date": "2026-01-10", "human_adjustment": {"calculated": calculated}}
    assert reading["first_runout"]["human_adjustment"]["reason"] == "残薬を確認し2日分多い"


@pytest.mark.parametrize("kind, days", [("prn", 7), ("topical", 7), ("regular", None)])
def test_adjustment_needs_a_computable_period_on_its_own_prescription(world, kind, days):
    import pharmacy_supply as supply
    db, actor, pid = world
    values = {"patient_id": pid, "issued_on": "2028-02-27", "institution": "合成A院"}
    if kind == "regular":  # 日数なしの内服は旧記録だけに存在する。
        basis = historical(db, {**values, "lines": [{"drug_name": "合成薬", "line_kind": kind,
                                                     "started_on": "2028-02-28"}]}, actor=actor)
    else:
        drug = (line("合成薬", form="2", times=days, started_on="2028-02-28") if kind == "prn" else
                line("合成薬", form="3", unit="g", days=days, started_on="2028-02-28"))
        basis = prescriptions.create(db, {**values, "lines": [drug]}, actor=actor)
    prescriptions.create(db, {"patient_id": pid, "issued_on": "2028-02-28", "institution": "合成B院",
                              "lines": [line("別の合成薬", days=2, started_on="2028-02-28")]}, actor=actor)
    for target in ("next", "runout"):
        with pytest.raises(homecare_records.InvalidFields) as refused:
            supply.adjust(db, {"patient_id": pid, "kind": target, "adjusted_on": "2028-02-29", "reason": "合成",
                               "basis_prescription_id": basis["prescription_id"]}, actor=actor, registry=REGISTRY)
        assert refused.value.fields == ["basis_prescription_id"]
    assert not supply.uncancelled(db, [pid])
    assert expected.expected_with_width(db, pid)["expected"] == "2028-03-01"


def test_editing_out_the_last_period_detaches_only_its_corrections(world):
    import pharmacy_supply as supply
    db, actor, pid = world
    adjustments = {}
    for name, issued, day in (("合成A院", "2028-02-27", "2028-02-29"), ("合成B院", "2028-02-28", "2028-03-03")):
        row = prescriptions.create(db, {"patient_id": pid, "issued_on": issued, "institution": name,
                                        "lines": [line("合成薬", days=2, started_on=issued)]}, actor=actor)
        for kind in ("next", "runout"):
            adjustments[name, kind] = supply.adjust(db, {"patient_id": pid, "kind": kind, "adjusted_on": day,
                                                         "reason": "合成", "basis_prescription_id": row["prescription_id"]},
                                                     actor=actor, registry=REGISTRY)

    def edit(days):
        basis_id = adjustments["合成A院", "next"]["basis_prescription_id"]
        current = prescriptions.prescription(db, basis_id)
        # 日数なしに変更するときは、日数が任意の外用に切り替える。
        drug = (line("合成薬", days=days, started_on="2028-02-27") if days is not None else
                line("合成薬", form="3", unit="g", started_on="2028-02-27"))
        prescriptions.update(db, basis_id, {"lines": [drug], "prep_groups": [], "mixes": []},
                             expected_version=current["version"], actor=actor)

    def dates():
        reading = expected.expected_with_width_many(db, [pid])[pid]
        assert reading["human_adjustment"]["calculated"] == "2028-03-01"
        return reading["expected"], reading["first_runout"]["date"]

    assert dates() == ("2028-02-29", "2028-02-29")
    edit(None)
    assert dates() == ("2028-03-03", "2028-03-03")
    assert len(supply.uncancelled(db, [pid])[pid]) == 4
    edit(3)
    assert dates() == ("2028-02-29", "2028-02-29")
    edit(None)
    supply.clear(db, adjustments["合成A院", "next"]["adjustment_id"], expected_version=1, actor=actor, registry=REGISTRY)
    edit(3)
    assert dates() == ("2028-03-03", "2028-02-29")


def test_a_newer_prescription_detaches_the_adjustment_at_read_time(world):
    """新しい処方が入ると直した値は外れる: 行は残るが読取りには出ない。取消しの行も残る。"""
    import pharmacy_supply as supply
    db, actor, pid = world
    rx = prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-01-01", "institution": "合成医院",
                                   "lines": [line("合成薬", days=14, started_on="2026-01-01")]}, actor=actor)
    adjustment = supply.adjust(db, {"patient_id": pid, "kind": "next", "adjusted_on": "2026-01-20",
                                    "reason": "合成の事情", "basis_prescription_id": rx["prescription_id"]},
                               actor=actor, registry=REGISTRY)
    assert expected.expected_with_width(db, pid)["expected"] == "2026-01-20"
    # 同じ処方元の新しい処方が入る → 外れる（行は消えない）
    prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-01-15", "institution": "合成医院",
                              "lines": [line("合成薬", days=14, started_on="2026-01-15")]}, actor=actor)
    reading = expected.expected_with_width(db, pid)
    assert reading["expected"] == "2026-01-29" and "human_adjustment" not in reading
    row = db.execute("SELECT * FROM pharmacy_supply_adjustments WHERE adjustment_id=?",
                     (adjustment["adjustment_id"],)).fetchone()
    assert row is not None and row["cancelled_at"] is None, "detachment rewrites nothing — the row stays as written"
    # 別の処方元の新しい処方では外れない
    other_pid = homecare_records.create(db, "patient", {"name": "合成 患者2", "phone": "0"},
                                        actor=actor, registry=REGISTRY)["patient_id"]
    rx2 = prescriptions.create(db, {"patient_id": other_pid, "issued_on": "2026-01-01", "institution": "合成A院",
                                    "lines": [line("合成薬", days=14, started_on="2026-01-01")]}, actor=actor)
    supply.adjust(db, {"patient_id": other_pid, "kind": "next", "adjusted_on": "2026-01-20",
                       "reason": "合成の事情", "basis_prescription_id": rx2["prescription_id"]},
                  actor=actor, registry=REGISTRY)
    prescriptions.create(db, {"patient_id": other_pid, "issued_on": "2026-01-10", "institution": "合成B院",
                              "lines": [line("合成薬", days=14, started_on="2026-01-10")]}, actor=actor)
    assert expected.expected_with_width(db, other_pid)["expected"] == "2026-01-20", \
        "a different source's new prescription never detaches this source's correction"


def test_clearing_keeps_the_row_and_reverts_the_reading(world):
    import pharmacy_supply as supply
    db, actor, pid = world
    rx = prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-01-01", "institution": "合成医院",
                                   "lines": [line("合成薬", days=14, started_on="2026-01-01")]}, actor=actor)
    adjustment = supply.adjust(db, {"patient_id": pid, "kind": "next", "adjusted_on": "2026-01-20",
                                    "reason": "合成の事情", "basis_prescription_id": rx["prescription_id"]},
                               actor=actor, registry=REGISTRY)
    cleared = supply.clear(db, adjustment["adjustment_id"], expected_version=1, actor=actor, registry=REGISTRY)
    assert cleared["cancelled_at"] is not None and cleared["cancelled_by"] == actor
    assert expected.expected_with_width(db, pid)["expected"] == "2026-01-15"
    kinds = [row["kind"] for row in db.execute("SELECT kind FROM audit_events WHERE kind LIKE 'pharmacy.supply%'")]
    assert kinds == ["pharmacy.supply.adjust", "pharmacy.supply.clear"]
    with pytest.raises(homecare_store.Conflict, match="already_cancelled"):
        supply.clear(db, adjustment["adjustment_id"], expected_version=1, actor=actor, registry=REGISTRY)


def test_a_second_active_adjustment_of_the_same_kind_is_refused(world):
    import pharmacy_supply as supply
    db, actor, pid = world
    rx = prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-01-01", "institution": "合成医院",
                                   "lines": [line("合成薬", days=14, started_on="2026-01-01")]}, actor=actor)
    supply.adjust(db, {"patient_id": pid, "kind": "next", "adjusted_on": "2026-01-20",
                       "reason": "合成の事情", "basis_prescription_id": rx["prescription_id"]},
                  actor=actor, registry=REGISTRY)
    with pytest.raises(homecare_store.Conflict, match="supply_adjustment_exists"):
        supply.adjust(db, {"patient_id": pid, "kind": "next", "adjusted_on": "2026-01-21",
                           "reason": "直しの直し", "basis_prescription_id": rx["prescription_id"]},
                      actor=actor, registry=REGISTRY)
    # 種類が違えば両立する
    supply.adjust(db, {"patient_id": pid, "kind": "runout", "adjusted_on": "2026-01-19",
                       "reason": "別の種類", "basis_prescription_id": rx["prescription_id"]},
                  actor=actor, registry=REGISTRY)


def test_the_duplicate_key_follows_merges_and_separates_unlinked_institutions(world):
    """重複判定は読取りと同じ系列キー: 統合されれば同一系列、未リンクは施設名・診療科ごとに別系列。"""
    import pharmacy_sources as sources
    import pharmacy_supply as supply
    db, actor, pid = world
    first = prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-01-01", "institution": "合成医院",
                                      "lines": [line("合成薬", days=14, started_on="2026-01-01")]}, actor=actor)
    second = prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-01-05", "institution": "合成 分院",
                                       "lines": [line("合成薬", days=14, started_on="2026-01-05")]}, actor=actor)
    supply.adjust(db, {"patient_id": pid, "kind": "next", "adjusted_on": "2026-01-20",
                       "reason": "統合前の直し", "basis_prescription_id": second["prescription_id"]},
                  actor=actor, registry=REGISTRY)
    # 補正の基準だった処方元がもう片方へ統合されると同じ系列になる——保存時の source_id は
    # 統合前のままでも、基準処方を現在の台帳へ解決した判定では二つ目は拒否される
    sources.merge(db, second["source_id"], first["source_id"], "合成の統合", expected_version=1, actor=actor)
    with pytest.raises(homecare_store.Conflict, match="supply_adjustment_exists"):
        supply.adjust(db, {"patient_id": pid, "kind": "next", "adjusted_on": "2026-01-22",
                           "reason": "統合後の直し", "basis_prescription_id": first["prescription_id"]},
                      actor=actor, registry=REGISTRY)
    # 未リンクの行は施設名・診療科ごとの別系列——片方への補正がもう片方を塞がない
    db.execute("UPDATE pharmacy_prescriptions SET source_id=NULL WHERE prescription_id IN (?,?)",
               (first["prescription_id"], second["prescription_id"]))
    db.execute("UPDATE pharmacy_supply_adjustments SET cancelled_at=1, cancelled_by=?", (actor,))
    supply.adjust(db, {"patient_id": pid, "kind": "next", "adjusted_on": "2026-01-20",
                       "reason": "未リンク甲への直し", "basis_prescription_id": first["prescription_id"]},
                  actor=actor, registry=REGISTRY)
    supply.adjust(db, {"patient_id": pid, "kind": "next", "adjusted_on": "2026-01-21",
                       "reason": "未リンク乙への直し", "basis_prescription_id": second["prescription_id"]},
                  actor=actor, registry=REGISTRY)
    # 同じ未リンク系列への二つ目はやはり拒否される
    with pytest.raises(homecare_store.Conflict, match="supply_adjustment_exists"):
        supply.adjust(db, {"patient_id": pid, "kind": "next", "adjusted_on": "2026-01-23",
                           "reason": "同じ系列の直し", "basis_prescription_id": first["prescription_id"]},
                      actor=actor, registry=REGISTRY)


def test_a_detached_adjustment_never_blocks_the_series_next_correction(world):
    """新しい処方で計算から外れた補正は、同じ系列への新しい補正を塞がない——画面に取消す手段がなくても行き止まらない。"""
    import pharmacy_supply as supply
    db, actor, pid = world
    first = prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-01-01", "institution": "合成医院",
                                      "lines": [line("合成薬", days=14, started_on="2026-01-01")]}, actor=actor)
    supply.adjust(db, {"patient_id": pid, "kind": "next", "adjusted_on": "2026-01-20",
                       "reason": "合成の事情", "basis_prescription_id": first["prescription_id"]},
                  actor=actor, registry=REGISTRY)
    # 同じ処方元に新しい処方が入ると最初の補正は読取りから外れる
    second = prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-01-15", "institution": "合成医院",
                                       "lines": [line("合成薬", days=14, started_on="2026-01-15")]}, actor=actor)
    reading = expected.expected_with_width(db, pid)
    assert "human_adjustment" not in reading, "the older correction no longer applies"
    # それでも行は取消しされずに残るが、新しい基準への補正は受け付ける——外れた補正は塞がない
    supply.adjust(db, {"patient_id": pid, "kind": "next", "adjusted_on": "2026-02-01",
                       "reason": "新しい処方への直し", "basis_prescription_id": second["prescription_id"]},
                  actor=actor, registry=REGISTRY)
    reading = expected.expected_with_width(db, pid)
    assert reading["expected"] == "2026-02-01" and reading["human_adjustment"]["reason"] == "新しい処方への直し", \
        "the new correction leads the reading"
    # 生きている補正はやはり拒否される——新しい補正の二重登録は防ぐ
    with pytest.raises(homecare_store.Conflict, match="supply_adjustment_exists"):
        supply.adjust(db, {"patient_id": pid, "kind": "next", "adjusted_on": "2026-02-02",
                           "reason": "重ねての直し", "basis_prescription_id": second["prescription_id"]},
                      actor=actor, registry=REGISTRY)
    # 無効化でも外れる: 基準を取消した補正は読取りに効かず、新しい補正を塞がない
    prescriptions.void(db, second["prescription_id"], "other", "合成の取消し",
                       expected_version=second["version"], actor=actor)
    third = prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-02-01", "institution": "合成医院",
                                      "lines": [line("合成薬", days=14, started_on="2026-02-01")]}, actor=actor)
    supply.adjust(db, {"patient_id": pid, "kind": "next", "adjusted_on": "2026-02-20",
                       "reason": "取消しの後の直し", "basis_prescription_id": third["prescription_id"]},
                  actor=actor, registry=REGISTRY)


def test_stale_correction_is_refused_even_on_the_same_day(world):
    import pharmacy_supply as supply
    db, actor, pid = world
    values = {"patient_id": pid, "issued_on": "2026-01-01", "institution": "合成医院",
              "lines": [line("合成薬", days=14, started_on="2026-01-01")]}
    first = prescriptions.create(db, values, actor=actor)
    latest = create_separate(db, values, actor=actor)
    correction = {"patient_id": pid, "kind": "next", "adjusted_on": "2026-01-20", "reason": "合成"}
    with pytest.raises(homecare_records.InvalidFields) as refused:
        supply.adjust(db, {**correction, "basis_prescription_id": first["prescription_id"]},
                      actor=actor, registry=REGISTRY)
    assert refused.value.fields == ["basis_prescription_id"]
    assert not supply.uncancelled(db, [pid])
    supply.adjust(db, {**correction, "basis_prescription_id": latest["prescription_id"]},
                  actor=actor, registry=REGISTRY)
    assert expected.expected_with_width_many(db, iter([pid]))[pid]["expected"] == "2026-01-20"


def test_a_voided_or_temporary_basis_is_refused_at_write_time(world):
    """読取りで一度も効かない補正を残さない——無効化済み・臨時の基準は保存時に拒否する。"""
    import pharmacy_supply as supply
    db, actor, pid = world
    rx = prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-01-01", "institution": "合成医院",
                                   "lines": [line("合成薬", days=14, started_on="2026-01-01")]}, actor=actor)
    temporary = prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-01-03", "institution": "合成医院",
                                          "prescription_kind": "temporary",
                                          "lines": [line("合成薬", days=5, started_on="2026-01-03")]}, actor=actor)
    with pytest.raises(homecare_records.InvalidFields) as refused:
        supply.adjust(db, {"patient_id": pid, "kind": "next", "adjusted_on": "2026-01-20",
                           "reason": "臨時を基準", "basis_prescription_id": temporary["prescription_id"]},
                      actor=actor, registry=REGISTRY)
    assert refused.value.fields == ["basis_prescription_id"]
    prescriptions.void(db, rx["prescription_id"], "other", "合成の取消し",
                       expected_version=rx["version"], actor=actor)
    with pytest.raises(homecare_records.InvalidFields) as refused:
        supply.adjust(db, {"patient_id": pid, "kind": "next", "adjusted_on": "2026-01-20",
                           "reason": "無効化済みを基準", "basis_prescription_id": rx["prescription_id"]},
                      actor=actor, registry=REGISTRY)
    assert refused.value.fields == ["basis_prescription_id"]


def test_adjustment_input_is_validated_and_needs_a_pharmacist(world):
    import pharmacy_supply as supply
    db, actor, pid = world
    rx = prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-01-01", "institution": "合成医院",
                                   "lines": [line("合成薬", days=14, started_on="2026-01-01")]}, actor=actor)
    office = homecare_records.create(db, "staff", {"name": "合成 事務", "qualifications": []},
                                     actor=actor, registry=REGISTRY)["staff_id"]
    with pytest.raises(ValueError, match="pharmacist_required"):
        supply.adjust(db, {"patient_id": pid, "kind": "next", "adjusted_on": "2026-01-20",
                           "reason": "合成", "basis_prescription_id": rx["prescription_id"]},
                      actor=office, registry=REGISTRY)
    for broken in ({"kind": "bogus"}, {"adjusted_on": "not-a-date"}, {"adjusted_on": "2026-W04-1"},
                   {"adjusted_on": 20260115}, {"reason": "  "}, {"reason": ""}, {"reason": False}, {"reason": ["x"]}):
        values = {"patient_id": pid, "kind": "next", "adjusted_on": "2026-01-20",
                  "reason": "合成", "basis_prescription_id": rx["prescription_id"]} | broken
        with pytest.raises(homecare_records.InvalidFields) as refused:
            supply.adjust(db, values, actor=actor, registry=REGISTRY)
        assert refused.value.fields == list(broken)
    # 他の患者の処方を根拠にはできない
    other_pid = homecare_records.create(db, "patient", {"name": "合成 患者2", "phone": "0"},
                                        actor=actor, registry=REGISTRY)["patient_id"]
    with pytest.raises(homecare_records.InvalidFields) as refused:
        supply.adjust(db, {"patient_id": other_pid, "kind": "next", "adjusted_on": "2026-01-20",
                           "reason": "合成", "basis_prescription_id": rx["prescription_id"]},
                      actor=actor, registry=REGISTRY)
    assert refused.value.fields == ["basis_prescription_id"]


def test_the_api_route_maps_the_body_and_holds_the_same_rules(world):
    """supply.adjust / supply.clear は API 経路でも同じ規則: 薬剤師のみ・理由必須・監査が残る。
    body のキー（date・basis_prescription）が内部の名前へ正しく写ることを固定する。"""
    import pharmacy_api
    db, actor, pid = world
    rx = prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-01-01", "institution": "合成医院",
                                   "lines": [line("合成薬", days=14, started_on="2026-01-01")]}, actor=actor)
    written = pharmacy_api.write(db, "supply.adjust", {"patient": str(pid), "kind": "next", "date": "2026-01-20",
                                                       "reason": "合成の事情", "basis_prescription": str(rx["prescription_id"]),
                                                       "expected_basis_version": rx["version"]},
                                 actor=actor, registry=REGISTRY)
    record = written["record"]
    assert record["adjusted_on"] == "2026-01-20" and record["basis_prescription_id"] == rx["prescription_id"]
    assert expected.expected_with_width(db, pid)["expected"] == "2026-01-20"
    # パディングのない日付は CHECK 制約の IntegrityError ではなく InvalidFields として拒否される
    with pytest.raises(homecare_records.InvalidFields) as refused:
        pharmacy_api.write(db, "supply.adjust", {"patient": str(pid), "kind": "runout", "date": "2026-1-5",
                                                 "reason": "合成", "basis_prescription": str(rx["prescription_id"]),
                                                 "expected_basis_version": rx["version"]},
                           actor=actor, registry=REGISTRY)
    assert refused.value.fields == ["adjusted_on"]
    pharmacy_api.write(db, "supply.adjust", {"patient": str(pid), "kind": "runout", "date": "2026-01-05",
                                             "reason": "合成", "basis_prescription": str(rx["prescription_id"]),
                                             "expected_basis_version": rx["version"]},
                       actor=actor, registry=REGISTRY)
    # 薬剤師でなければ API 経路でも拒否される
    office = homecare_records.create(db, "staff", {"name": "合成 事務", "qualifications": []},
                                     actor=actor, registry=REGISTRY)["staff_id"]
    other = prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-02-01", "institution": "合成医院",
                                      "lines": [line("合成薬", days=14, started_on="2026-02-01")]}, actor=actor)
    with pytest.raises(ValueError, match="pharmacist_required"):
        pharmacy_api.write(db, "supply.adjust", {"patient": str(pid), "kind": "next", "date": "2026-02-20",
                                                 "reason": "合成", "basis_prescription": str(other["prescription_id"]),
                                                 "expected_basis_version": other["version"]},
                           actor=office, registry=REGISTRY)
    # 取消しも API 経路で行に残る
    cleared = pharmacy_api.write(db, "supply.clear", {"id": str(record["adjustment_id"]),
                                                      "expected_version": record["version"]},
                                 actor=actor, registry=REGISTRY)
    assert cleared["record"]["cancelled_at"] is not None
    kinds = [row["kind"] for row in db.execute("SELECT kind FROM audit_events WHERE kind LIKE 'pharmacy.supply%'")]
    assert kinds == ["pharmacy.supply.adjust", "pharmacy.supply.adjust", "pharmacy.supply.clear"]


def test_next_correction_survives_another_sources_interval_without_end(world):
    """他院の隔日処方を取り消し、復元しても、元の医院の補正だけは有効なまま。"""
    import pharmacy_supply as supply
    db, actor, pid = world
    first = prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-01-01", "institution": "合成医院A",
                                      "lines": [line(days=14, started_on="2026-01-01")]}, actor=actor)
    supply.adjust(db, {"patient_id": pid, "kind": "next", "adjusted_on": "2026-01-20",
                       "reason": "合成の事情", "basis_prescription_id": first["prescription_id"]},
                  actor=actor, registry=REGISTRY)
    other = prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-01-02", "institution": "合成医院B",
                                      "lines": [line(days=7, started_on="2026-01-02", interval_days=2)]}, actor=actor)
    reading = expected.expected_with_width(db, pid)
    assert expected.expected_next(db, pid) is None
    assert reading["expected"] == "2026-01-20" and "adjusted" not in reading
    assert reading["human_adjustment"]["basis_prescription_id"] == first["prescription_id"]
    assert reading["human_adjustment"]["calculated"] is None
    assert reading["basis"] is None and reading["first_runout"] is None
    assert [row["expected"] for row in reading["by_source"]] == ["2026-01-15"]
    assert prep.due_during(db, "2026-01-20", "2026-01-20")["patients"][0]["expected"] == "2026-01-20"
    voided = prescriptions.void(db, other["prescription_id"], "other", "合成の取消し",
                                expected_version=other["version"], actor=actor)
    assert expected.expected_with_width(db, pid)["human_adjustment"]["calculated"] == "2026-01-15"
    prescriptions.restore(db, other["prescription_id"], "合成の復元", expected_version=voided["version"], actor=actor)
    assert expected.expected_with_width_many(db, [pid])[pid] == reading
    supply.adjust(db, {"patient_id": pid, "kind": "runout", "adjusted_on": "2026-01-19",
                       "reason": "合成の残数", "basis_prescription_id": first["prescription_id"]},
                  actor=actor, registry=REGISTRY)
    supply.clear(db, reading["human_adjustment"]["adjustment_id"], expected_version=1, actor=actor, registry=REGISTRY)
    runout = expected.expected_with_width(db, pid)
    assert runout["expected"] is None and runout["first_runout"]["date"] == "2026-01-19"
    assert runout["first_runout"]["human_adjustment"]["calculated"] is None
    assert prep.due_during(db, "2026-01-01", "2026-01-31")["uncomputable"][0]["patient_id"] == pid
