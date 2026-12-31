"""#1933 紙の特殊日程の未転記がある処方の比較は『変更なし』を断定しない。すべて合成データ。"""
import homecare_catalog
import homecare_records as records
import pharmacy_copy as copying
import pharmacy_prescriptions as prescriptions
from rx_testkit import line as rx_line

REGISTRY = homecare_catalog.registry(["pharmacy"])


def _staff(db):
    return records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
                          actor=None, registry=REGISTRY)["staff_id"]


def _patient(db, actor):
    return records.create(db, "patient", {"name": "合成 花子", "phone": "000"}, actor=actor, registry=REGISTRY)["patient_id"]


def _paper_origin(*codes):
    """登録薬と同じ順の原本行。先頭の行にだけ「隔日」の用法補足がある。"""
    rows = [{"origin_position": n, "origin_key": f"synthetic-{n}", "drug_code": code, "code_system": "mhlw_medicine"}
            for n, code in enumerate(codes, 1)]
    rows[0]["usage_supplements"] = [{"kind": "5", "text": "隔日"}]
    return {"lines": rows}


def _untranscribed_rx(db, patient, actor, issued_on, *, with_paper=True):
    values = {"patient_id": patient, "issued_on": issued_on, "institution": "合成病院", "prescription_kind": "regular",
              "lines": [rx_line("合成錠A", amount="1", single="1", per_day=1, usage="1日1回 朝食後", days=14,
                                drug_code="999999991", code_system="mhlw_medicine")]}
    if with_paper:
        values["paper_origin"] = _paper_origin("999999991")
        return prescriptions.create(db, values, actor=actor,
                                    expected_digest=prescriptions.draft(db, values)["digest"])
    return prescriptions.create(db, values, actor=actor)


def test_positions_detected_only_for_untranscribed_lines():
    rx = {"lines": [{"rp_no": 1, "position": 1, "line_kind": "regular", "drug_code": "999999991",
                     "code_system": "mhlw_medicine", "days": 14},
                    {"rp_no": 2, "position": 2, "line_kind": "regular", "drug_code": "999999992",
                     "code_system": "mhlw_medicine", "days": 14}],
          "paper_origin": {"lines": [
              {"origin_position": 1, "origin_key": "s-1", "drug_code": "999999991", "code_system": "mhlw_medicine",
               "usage_supplements": [{"kind": "5", "text": "隔日"}]},
              {"origin_position": 2, "origin_key": "s-2", "drug_code": "999999992", "code_system": "mhlw_medicine"}]},
          "instructions": []}
    assert copying._untranscribed_positions(rx) == [1]
    # 紙の対応が無ければ未転記とは決めない。
    assert copying._untranscribed_positions({**rx, "paper_origin": None}) == []
    assert copying._untranscribed_positions(None) == []
    assert copying._untranscribed_positions({"lines": []}) == []


def test_comparison_never_claims_no_change_before_transcription(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    _untranscribed_rx(db, patient, actor, "2026-10-31")
    rx = _untranscribed_rx(db, patient, actor, "2026-11-20")
    selection = copying.select_comparison(db, rx)
    assert selection["state"] == "ok"
    assert selection["untranscribed"]["current"] == [1]
    assert selection["untranscribed"]["previous"] == [1]
    rows = copying.diff_lines(rx, selection)
    assert not any("前回から変わりはありません" in row for row in rows)
    assert any("前回と同じとは断定できません" in row for row in rows)


def test_comparison_without_paper_keeps_no_change(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    _untranscribed_rx(db, patient, actor, "2026-10-31", with_paper=False)
    rx = _untranscribed_rx(db, patient, actor, "2026-11-20", with_paper=False)
    selection = copying.select_comparison(db, rx)
    assert "untranscribed" not in selection
    rows = copying.diff_lines(rx, selection)
    assert any("前回から変わりはありません" in row for row in rows)


def test_differences_still_shown_with_confirmation_note(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    _untranscribed_rx(db, patient, actor, "2026-10-31")
    values = {"patient_id": patient, "issued_on": "2026-11-20", "institution": "合成病院",
              "prescription_kind": "regular",
              "lines": [rx_line("合成錠A", amount="2", single="1", per_day=2,
                                usage="1日2回 朝夕食後", days=14,
                                drug_code="999999991", code_system="mhlw_medicine")],
              "paper_origin": _paper_origin("999999991")}
    rx = prescriptions.create(db, values, actor=actor, expected_digest=prescriptions.draft(db, values)["digest"])
    selection = copying.select_comparison(db, rx)
    rows = copying.diff_lines(rx, selection)
    assert any("変わりはありません" not in row for row in rows[1:])
    assert any("転記が未確認の行があります" in row for row in rows)


def test_end_in_confirmed_instruction_counts_as_transcribed():
    line = {"rp_no": 1, "position": 1, "line_kind": "regular", "drug_code": "999999991",
            "code_system": "mhlw_medicine", "days": 14, "usage": "1日1回 朝食後"}
    rx = {"lines": [line],
          "paper_origin": {"lines": [
              {"origin_position": 1, "origin_key": "s-1", "drug_code": "999999991", "code_system": "mhlw_medicine",
               "usage_supplements": [{"kind": "4", "text": "1月31日まで服用"}]}]},
          "instructions": [{"kind": "schedule", "status": "confirmed", "origin": {"kind": "manual"},
                            "targets": [{"scope": "prescription"}], "value": {"pattern": "daily"},
                            "starts_on": None, "ends_on": "2027-01-31"}]}
    # 確定済みの追加指示に入力した服用期限は転記済み。未入力なら未転記のまま。
    assert copying._untranscribed_positions(rx) == []
    assert copying._untranscribed_positions({**rx, "instructions": []}) == [1]


def test_titration_increase_supplement_is_detected():
    line = {"rp_no": 1, "position": 1, "line_kind": "regular", "drug_code": "999999991",
            "code_system": "mhlw_medicine", "days": 14, "usage": "1日1回 朝食後"}
    origin = {"lines": [
        {"origin_position": 1, "origin_key": "s-1", "drug_code": "999999991", "code_system": "mhlw_medicine",
         "usage_supplements": [{"kind": "5", "text": "漸増"}]}]}
    rx = {"lines": [line], "paper_origin": origin, "instructions": []}
    assert copying._untranscribed_positions(rx) == [1]


def test_timing_scoped_instruction_end_does_not_transcribe_line_end():
    line = {"rp_no": 1, "position": 1, "line_kind": "regular", "drug_code": "999999991",
            "code_system": "mhlw_medicine", "days": 14, "usage": "1日2回 朝夕食後",
            "timings": ["morning", "evening"]}
    base = {"lines": [line],
            "paper_origin": {"lines": [
                {"origin_position": 1, "origin_key": "s-1", "drug_code": "999999991", "code_system": "mhlw_medicine",
                 "usage_supplements": [{"kind": "5", "text": "1月31日まで服用"}]}]},
            "instructions": []}
    scoped = {"kind": "schedule", "status": "confirmed", "origin": {"kind": "manual"},
              "targets": [{"scope": "prescription"}], "value": {"pattern": "daily"},
              "starts_on": None, "ends_on": "2027-01-31", "timings": ["morning"]}
    # 朝だけの指示では行全体の期限は転記済みにならない。時点を限定しない指示なら転記済み。
    assert copying._untranscribed_positions({**base, "instructions": [scoped]}) == [1]
    assert copying._untranscribed_positions({**base, "instructions": [{k: v for k, v in scoped.items() if k != "timings"}]}) == []


def test_continuation_text_without_schedule_words_is_not_untranscribed():
    line = {"rp_no": 1, "position": 1, "line_kind": "regular", "drug_code": "999999991",
            "code_system": "mhlw_medicine", "days": 14, "usage": "1日1回 朝食後"}
    rx = {"lines": [line], "instructions": [],
          "paper_origin": {"lines": [
              {"origin_position": 1, "origin_key": "s-1", "drug_code": "999999991", "code_system": "mhlw_medicine",
               "usage_supplements": [{"kind": "5", "text": "毎日服用すること"}]}]}}
    assert copying._untranscribed_positions(rx) == []


def test_staged_increase_detected_but_plain_dose_change_is_not():
    line = {"rp_no": 1, "position": 1, "line_kind": "regular", "drug_code": "999999991",
            "code_system": "mhlw_medicine", "days": 14, "usage": "1日1回 朝食後"}

    def rx_with(text):
        return {"lines": [line], "instructions": [],
                "paper_origin": {"lines": [
                    {"origin_position": 1, "origin_key": "s-1", "drug_code": "999999991", "code_system": "mhlw_medicine",
                     "usage_supplements": [{"kind": "5", "text": text}]}]}}
    assert copying._untranscribed_positions(rx_with("3日目から2錠に増量")) == [1]
    assert copying._untranscribed_positions(rx_with("前回より増量")) == []
    assert copying._untranscribed_positions(rx_with("前回より減量")) == []
    assert copying._untranscribed_positions(rx_with("3日後から1錠に減量")) == [1]
    assert copying._untranscribed_positions(rx_with("退院翌日に減量済み")) == []
    assert copying._untranscribed_positions(rx_with("入院中に減量済みのため今回は休薬")) == [1]
    assert copying._untranscribed_positions(rx_with("入院中は休薬し退院時に減量済み")) == []
    assert copying._untranscribed_positions(rx_with("発熱したら休薬")) == [1]
    assert copying._untranscribed_positions(rx_with("入院中は休薬したり再開したりしていた")) == []
    assert copying._untranscribed_positions(rx_with("発熱したり発疹が出たりしたら休薬")) == [1]
    assert copying._untranscribed_positions(rx_with("発熱してたら休薬")) == [1]
    assert copying._untranscribed_positions(rx_with("入院中は休薬したり再開したりの繰り返し")) == []
    assert copying._untranscribed_positions(rx_with("発熱を繰り返したら休薬")) == [1]
    assert copying._untranscribed_positions(rx_with("入院中は休薬を繰り返したりすることがあった")) == []
    assert copying._untranscribed_positions(rx_with("発熱することがあるため発熱時は休薬")) == [1]
    assert copying._untranscribed_positions(rx_with("前回の入院中は休薬の可能性があった")) == []
    assert copying._untranscribed_positions(rx_with("入院中は休薬の可能性があった")) == []
    assert copying._untranscribed_positions(rx_with("発熱があった場合は休薬")) == [1]
    assert copying._untranscribed_positions(rx_with("発熱した場合は休薬")) == [1]
    assert copying._untranscribed_positions(rx_with("発熱した時は休薬")) == [1]
    assert copying._untranscribed_positions(rx_with("あしたから休薬")) == [1]
    assert copying._untranscribed_positions(rx_with("前回減量済みのため翌日から休薬")) == [1]
    assert copying._untranscribed_positions(rx_with("休薬のため再診した")) == []


def test_confirmed_increase_instruction_clears_the_original_note():
    line = {"rp_no": 1, "position": 1, "line_kind": "regular", "drug_code": "999999991",
            "code_system": "mhlw_medicine", "days": 14, "usage": "1日1回 朝食後"}
    instruction = {"kind": "schedule", "status": "confirmed", "origin": {"kind": "manual"},
                   "targets": [{"scope": "prescription"}], "starts_on": None, "ends_on": None,
                   "value": {"pattern": "titration", "direction": "increase",
                             "steps": [{"quantity": {"meaning": "single", "amount": "1"}, "days": 1},
                                       {"quantity": {"meaning": "single", "amount": "2"}, "days": None}]}}
    rx = {"lines": [line], "instructions": [instruction],
          "paper_origin": {"lines": [
              {"origin_position": 1, "origin_key": "s-1", "drug_code": "999999991", "code_system": "mhlw_medicine",
               "usage_supplements": [{"kind": "5", "text": "翌日から2錠に増量"}]}]}}
    # 一致する漸増の確定指示は転記の根拠。指示がなければ未転記のまま。
    assert copying._untranscribed_positions(rx) == []
    assert copying._untranscribed_positions({**rx, "instructions": []}) == [1]
