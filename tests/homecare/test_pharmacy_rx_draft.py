"""OCR の文字からの処方の下書き（#710）— 完全合成。"""
import pharmacy_rx_draft as rd

TEXT = """○○医院
交付 令和8年6月1日
氏名：山田 太郎
1980年4月2日生
アムロジピン錠5mg 1日1回朝食後 14日分
ロスバスタチン錠2.5mg 1日1回夕食後 14日分
"""


def test_rule_extraction():
    found = rd.extract_fields(TEXT)
    assert found["issued_on_text"] == "令和8年6月1日"
    assert found["patient_name"] == "山田" or "山田" in found["patient_name"]
    assert found["birthdate_text"] == "1980年4月2日"
    assert len(found["drug_lines"]) == 2


def test_verbatim_drops_not_in_text():
    assert rd.verbatim("アムロジピン錠5mg", TEXT) == "アムロジピン錠5mg"
    assert rd.verbatim("捏造の薬", TEXT) is None  # 元の文字にない欄は空


def test_patient_mismatch_stops_unreadable_warns():
    draft = {"patient_name": "鈴木 花子", "birthdate_text": "1980年4月2日"}
    assert rd.check_patient(draft, {"name": "山田 太郎"})["result"] == "stop"
    draft2 = {"patient_name": "山田 太郎", "birthdate_text": "1980年4月2日"}
    assert rd.check_patient(draft2, {"name": "山田 太郎", "birthdate": None})["result"] == "warn"
    draft3 = {"patient_name": None, "birthdate_text": None}
    assert rd.check_patient(draft3, {"name": "山田"})["result"] == "warn"
    assert "患者を確かめてください" in rd.check_patient(draft3, {"name": "山田"})["note"]


def test_master_match_states():
    master = [{"name": "アムロジピン錠5mg"}, {"name": "アムロジピン錠2.5mg"}]
    assert rd.master_match("アムロジピン錠5mg", master)["state"] == "matched"
    multi = rd.master_match("アムロジピン", master)
    assert multi["state"] == "multiple" and "規格・剤形の合わない候補は選ばないでください" in multi["note"]
    assert rd.master_match("未知の薬", master)["state"] == "none"
    assert rd.master_match("x", None)["state"] == "unverified"
    assert "照合していません" in rd.master_match("x", None)["note"]


def test_page_notes():
    pages = [{"page": 1, "tables_unrecovered": 2}, {"page": 2, "tables_unrecovered": 0}]
    notes = rd.page_notes(pages, 35)
    assert any("表の一部が読めていません" in n for n in notes)
    assert any("複数のページ" in n for n in notes)
    assert any("超えています" in n for n in notes)
