"""選択の一括取得（#1911）: 乱数種155の同値性、照会数の定型化、手計算例 — 完全合成。

比較は `_comparison_courses` の旧実装（処方ごとに partner_id と同日定期を照会する形）を写した参照と、
現在の一括取得の出力が全件一致すること。乱数の処方は見出しだけを直接入れる。"""
import random

import pytest

import homecare_catalog
import homecare_records
import pharmacy_copy as copying
import pharmacy_sources as sources
import pharmacy_visit_report as visit_report

REGISTRY = homecare_catalog.registry(["pharmacy"])


def _head(db, prescription_id):
    return db.execute("SELECT prescription_id,patient_id,issued_on,source_id,prescription_kind "
                      "FROM pharmacy_prescriptions WHERE prescription_id=?", (prescription_id,)).fetchone()


def _reference_same_day_ids(db, rx):
    """`_same_day_ids` の写し（一括取得前の、処方ごとの照会）。"""
    key = sources.key_of(db, rx)
    if key is None or rx["prescription_kind"] != "regular":
        return []
    return [row[0] for row in db.execute(
        "SELECT p.prescription_id FROM pharmacy_prescriptions p LEFT JOIN pharmacy_rx_sources s "
        "ON s.source_id=p.source_id WHERE p.patient_id=? AND p.voided_at IS NULL AND p.prescription_kind='regular' "
        "AND p.issued_on=? AND COALESCE(s.merged_into,p.source_id)=? ORDER BY p.prescription_id",
        (rx["patient_id"], rx["issued_on"], key))]


def reference_courses(db, prescription_ids):
    """`_comparison_courses` の旧実装の写し。返す形式・順序・欠測はこの参照が正とする。"""
    picked, courses = set(prescription_ids), []
    for prescription_id in prescription_ids:
        rx, partners = _head(db, prescription_id), []
        while len(partners) <= len(picked):
            partner = copying.partner_id(db, rx, skip=partners)
            if partner is None:
                break
            partners.append(partner)
            if partner not in picked:
                break
        courses.append([prescription_id, sources.key_of(db, rx), _reference_same_day_ids(db, rx),
                        [[partner, _reference_same_day_ids(db, _head(db, partner))] for partner in partners]])
    return courses


def insert_patient(db, name, actor):
    return homecare_records.create(db, "patient", {"name": name, "phone": "0", "birth_date": "1940-01-02"},
                                   actor=actor, registry=REGISTRY)["patient_id"]


def insert_source(db, name, fold, merged_into=None):
    return db.execute("INSERT INTO pharmacy_rx_sources(name,department,fold_key,merged_into,created_at,updated_at) "
                      "VALUES(?,?,?,?,1,1)", (name, "", fold, merged_into)).lastrowid


def insert_rx(db, patient_id, issued_on, source_id=None, kind="regular", voided=None):
    return db.execute(
        "INSERT INTO pharmacy_prescriptions(patient_id,issued_on,institution,department,source_id,prescriber,note,"
        "prescription_kind,received_at,entry_method,created_at,updated_at,voided_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,'manual',1,1,?)",
        (patient_id, issued_on, "", "", source_id, "", "", kind, None, voided)).lastrowid


@pytest.fixture
def actor(db):
    return homecare_records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
                                   actor=None, registry=REGISTRY)["staff_id"]


def test_the_batched_selection_matches_the_per_prescription_reference_on_random_seed_155(db, actor):
    """乱数種155: 複数患者・0〜30件の選択・同日・統合・取消・区分なしを交ぜた500例で全出力一致。"""
    rng = random.Random(155)
    patients = [insert_patient(db, f"合成 {index}", actor) for index in range(3)]
    # 統合の連鎖: 1→3、2→3（3 に統合される2元）、4→5、6 は統合なし。
    src3 = insert_source(db, "合成 丙医院", "fold-c")
    src1 = insert_source(db, "合成 甲医院", "fold-a", merged_into=src3)
    src2 = insert_source(db, "合成 乙医院", "fold-b", merged_into=src3)
    src5 = insert_source(db, "合成 戊医院", "fold-e")
    src4 = insert_source(db, "合成 丁医院", "fold-d", merged_into=src5)
    src6 = insert_source(db, "合成 己医院", "fold-f")
    pool = [src1, src2, src3, src4, src5, src6, None]
    ids_by_patient = {patient: [] for patient in patients}
    for patient in patients:
        count = rng.randint(20, 40)
        for index in range(count):
            # 同じ日を多めにして同日の衝突を作る。
            day = f"2026-{rng.randint(1, 6):02d}-{rng.randint(1, 28):02d}" if rng.random() < 0.7 \
                else f"2026-0{rng.randint(1, 6)}-{rng.choice(['05', '12', '19', '26'])}"
            kind = rng.choice(["regular", "regular", "regular", "temporary", ""])
            voided = 1.0 if rng.random() < 0.15 else None
            key = insert_rx(db, patient, day, source_id=rng.choice(pool), kind=kind, voided=voided)
            ids_by_patient[patient].append(key)
    all_ids = [key for keys in ids_by_patient.values() for key in keys]
    cases = 0
    for _ in range(500):
        patient = rng.choice(patients)
        size = rng.randint(0, 30)
        chosen = sorted(rng.sample(ids_by_patient[patient], min(size, len(ids_by_patient[patient]))))
        # たまに他患者の番号や欠けた番号に近い値は混ぜない（選定の入力は同じ患者の実在する処方）。
        expected = reference_courses(db, chosen)
        actual = visit_report._comparison_courses(db, chosen)
        assert actual == expected, f"chosen={chosen}"
        cases += 1
    assert cases >= 500
    assert len(all_ids) >= 60


def test_the_batched_selection_keeps_a_constant_query_count(db, actor):
    """同じ処方元の同日定期を 1/4/8/16/32/64 件選んでも SELECT は件数に比例しない。"""
    patient = insert_patient(db, "合成 花子", actor)
    counts = {}
    for target in (1, 4, 8, 16, 32, 64):
        db.execute("DELETE FROM pharmacy_prescriptions")
        db.execute("DELETE FROM pharmacy_rx_sources")
        source = insert_source(db, "合成 医院", "fold-one")
        ids = [insert_rx(db, patient, "2026-12-01", source_id=source) for _ in range(target)]
        queries = []
        db.set_trace_callback(lambda statement: queries.append(statement))
        try:
            visit_report._comparison_courses(db, ids)
        finally:
            db.set_trace_callback(None)
        selects = len([statement for statement in queries if statement.lstrip().upper().startswith("SELECT")])
        counts[target] = selects
    assert len(set(counts.values())) == 1, f"SELECT の回数が件数に比例する: {counts}"
    assert counts[1] <= 5, f"1件でも5回を越える: {counts}"


def test_the_hand_computed_neighbourhood_is_kept(db, actor):
    """手計算例: 統合をたどる比較相手・同日の2件・選ばれた相手を越える連鎖・処方元なし・取消。"""
    patient = insert_patient(db, "合成 花子", actor)
    surviving = insert_source(db, "合成 丙医院", "fold-c")
    merged_a = insert_source(db, "合成 甲医院", "fold-a", merged_into=surviving)
    merged_b = insert_source(db, "合成 乙医院", "fold-b", merged_into=surviving)
    other = insert_source(db, "合成 丁医院", "fold-d")
    # rx1: 1/10 甲（丙に統合済み）、rx2: 1/20 乙、rx3: 1/20 乙（rx2 と同日）、rx4: 1/15 丁、rx5: 1/05 甲（取消）。
    rx5 = insert_rx(db, patient, "2026-01-05", source_id=merged_a, voided=1.0)
    rx1 = insert_rx(db, patient, "2026-01-10", source_id=merged_a)
    rx4 = insert_rx(db, patient, "2026-01-15", source_id=other)
    rx2 = insert_rx(db, patient, "2026-01-20", source_id=merged_b)
    rx3 = insert_rx(db, patient, "2026-01-20", source_id=merged_b)
    no_source = insert_rx(db, patient, "2026-01-25", source_id=None)
    courses = {entry[0]: entry for entry in visit_report._comparison_courses(db, [rx2, rx3, rx4, no_source])}
    # rx2: 乙の存続キーは丙。丙系のそれより前の非臨時は rx1（rx5 は取消）。同日の定期は rx2・rx3。
    key2, same2, partners2 = courses[rx2][1], courses[rx2][2], courses[rx2][3]
    assert key2 == surviving
    assert same2 == sorted([rx2, rx3])
    assert [partner for partner, _ in partners2] == [rx1]
    assert partners2[0][1] == [rx1], "rx1 の同日は自分だけ"
    # rx1 の比較相手は無い（rx5 は取消で候補から外れる）。
    alone = visit_report._comparison_courses(db, [rx1])
    assert alone[0][3] == []
    # 選ばれた相手の先までたどる: rx2 と rx1 を両方選ぶと rx1 の先（無し）まで連鎖が続く。
    chained = {entry[0]: entry for entry in visit_report._comparison_courses(db, [rx2, rx1])}
    assert [partner for partner, _ in chained[rx2][3]] == [rx1]
    # 処方元の無い処方は key も同日も比較相手も無い。
    assert courses[no_source][1] is None
    assert courses[no_source][2] == []
    assert courses[no_source][3] == []
    # 別の処方元（丁）だけの処方は比較相手が無い。
    assert courses[rx4][3] == []


def insert_line(db, prescription_id, position, drug_name):
    db.execute("INSERT INTO pharmacy_prescription_lines(prescription_id,position,drug_name) VALUES(?,?,?)",
               (prescription_id, position, drug_name))


def test_the_prescription_rows_identify_same_day_pairs_without_per_row_queries(db, actor):
    """同日・同じ施設と科・同じ区分の2件: 版・内訳数・互いに無い薬の名前をまとめて返す。順序は入力のまま。"""
    import pharmacy_visit_report_set as report_set
    patient = insert_patient(db, "合成 花子", actor)
    source = insert_source(db, "合成 医院", "fold-one")
    first = insert_rx(db, patient, "2026-12-01", source_id=source)
    second = insert_rx(db, patient, "2026-12-01", source_id=source)
    other_day = insert_rx(db, patient, "2026-12-05", source_id=source)
    insert_line(db, first, 1, "合成薬A錠5mg")
    insert_line(db, first, 2, "合成薬B錠10mg")
    insert_line(db, second, 1, "合成薬A錠5mg")
    insert_line(db, second, 2, "合成薬C錠25mg")
    insert_line(db, second, 3, "合成薬D錠50mg")
    insert_line(db, other_day, 1, "合成薬A錠5mg")
    rows = report_set._prescription_rows(db, [second, first, other_day])
    assert [row["prescription_id"] for row in rows] == [second, first, other_day], "入力の順序を保つ"
    by_id = {row["prescription_id"]: row for row in rows}
    assert by_id[first]["version"] == 1
    assert by_id[first]["line_count"] == 2
    # 共有の 合成薬A錠5mg は区別に効かないので identity に入れない。
    assert by_id[first]["identity"] == ["合成薬B錠10mg"]
    assert by_id[second]["line_count"] == 3
    assert by_id[second]["identity"] == ["合成薬C錠25mg", "合成薬D錠50mg"]
    # 同日でない行はこれまでの形のまま（識別の鍵を足さない）。
    assert "identity" not in by_id[other_day] and "line_count" not in by_id[other_day]
    # 照会数は件数に比例しない（見出し1回・行1回の定数）。
    queries = []
    db.set_trace_callback(lambda statement: queries.append(statement))
    try:
        report_set._prescription_rows(db, [second, first, other_day])
    finally:
        db.set_trace_callback(None)
    selects = len([statement for statement in queries if statement.lstrip().upper().startswith("SELECT")])
    assert selects <= 2, f"3件で {selects} 回"


def test_the_same_day_identity_does_not_list_shared_or_reordered_drugs(db, actor):
    """同名別規格は薬の名前で区別できる。順序の入れ替えだけなら identity は空で、版と内訳数で区別する。"""
    import pharmacy_visit_report_set as report_set
    patient = insert_patient(db, "合成 花子", actor)
    source = insert_source(db, "合成 医院", "fold-one")
    first = insert_rx(db, patient, "2026-12-01", source_id=source)
    second = insert_rx(db, patient, "2026-12-01", source_id=source)
    insert_line(db, first, 1, "合成薬A錠5mg")
    insert_line(db, first, 2, "合成薬A錠10mg")  # 同名でも規格が違えば名前の記入が違う
    insert_line(db, second, 1, "合成薬A錠10mg")
    insert_line(db, second, 2, "合成薬A錠5mg")  # 順序だけの入れ替え
    rows = {row["prescription_id"]: row for row in report_set._prescription_rows(db, [first, second])}
    assert rows[first]["identity"] == []
    assert rows[second]["identity"] == []
    assert rows[first]["line_count"] == rows[second]["line_count"] == 2
