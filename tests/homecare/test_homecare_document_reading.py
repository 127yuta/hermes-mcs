"""書類の読み取りの候補（#662）— 完全合成。"""
import homecare_document_reading as dr

DIRECTION = """訪問看護指示書
令和8年5月1日
医療法人さくら医院 電話 03-1234-5678
訪問日: 月曜日・木曜日
有効期限 令和8年10月31日
"""


def test_classify():
    assert dr.classify(DIRECTION) == "direction"
    assert dr.classify("居宅サービス計画書 ケアプラン") == "careplan"
    assert dr.classify("サービス担当者一覧") == "contact_list"
    assert dr.classify("退院時看護サマリー") == "discharge"
    assert dr.classify("関係ない文書") == "other"


def test_extract_with_evidence_spans():
    items = dr.extract(DIRECTION, "direction", page=1)
    fields = {i["field"] for i in items}
    assert "phone" in fields and "weekday" in fields and "document_date" in fields and "deadline" in fields
    phone = [i for i in items if i["field"] == "phone"][0]
    assert phone["value"] == "03-1234-5678"
    assert phone["evidence"]["page"] == 1 and phone["evidence"]["span"][0] >= 0  # 根拠つき


def test_same_value_not_candidate_different_marked():
    items = [{"field": "phone", "value": "03-1234-5678", "evidence": {"page": 1, "span": [0, 12]}, "kind": "direction"},
             {"field": "phone", "value": "03-9999-9999", "evidence": {"page": 1, "span": [20, 32]}, "kind": "direction"}]
    found = dr.filter_candidates(items, {"phone": {"03-1234-5678"}})
    assert len(found["items"]) == 1  # 同じ値は候補に出ない
    assert found["items"][0]["state"] == "different" and "台帳と違う" in found["items"][0]["note"]
    found2 = dr.filter_candidates(items[:1], {})
    assert found2["items"][0]["state"] == "new"


def test_clinical_not_included():
    assert dr.is_clinical("病名: 高血圧") is True
    assert dr.is_clinical("電話番号") is False
