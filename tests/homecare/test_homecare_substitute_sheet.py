"""#659 代行の1枚の組立て（完全合成）。"""
import homecare_substitute_sheet as ss


def _sheet(**over):
    base = dict(
        visit={"visit_id": 8, "patient_id": 17, "visit_date": "2027-01-05", "assignee": 3},
        patient={"patient_id": 17, "address": "合成市1-2-3"},
        access_note="裏口から", caution_note="犬がいます", tags=["sheet_only", "fall_risk"],
        contacts=[{"name": "長女", "phone": "090", "preferred": False},
                  {"name": "ケアマネ", "phone": "080", "preferred": True}],
        delivery_lines=["A錠 2包分の違い"], recent_changes=["歩行が不安定"],
        pending_items=["未回答の問い1件"], photos=["photo-ref-1"],
        substitutions=[{"from_staff": 2, "to_staff": 3, "reason": "急な欠勤"}],
        fetched_at="2027-01-05T07:00:00")
    base.update(over)
    return ss.assemble(**base)


def test_changes_and_pending_come_first():
    sheet = _sheet()
    assert sheet["order"][0] == "changes" and sheet["order"][1] == "pending"
    assert sheet["sections"]["changes"]["items"]
    assert sheet["sections"]["contacts"]["items"][0]["name"] == "ケアマネ"  # 優先が先頭


def test_not_substitute_is_marked():
    sheet = _sheet(substitutions=[])
    assert sheet["substitute"] is False
    assert any("出しません" in n for n in sheet["notes"])


def test_unfetched_is_explicit_not_blank():
    sheet = _sheet(photos=None, fetched_at=None)
    assert sheet["sections"]["access"]["photos_note"] == ss.NOT_FETCHED
    assert sheet["sections"]["recent"]["note"] == ss.NOT_FETCHED


def test_print_variant_excludes_photos_and_key_notes():
    variant = ss.print_variant(_sheet())
    access = variant["sections"]["access"]
    assert "photos" not in access
    assert access["address"] == "合成市1-2-3"  # 住所は残す（この帳票の既定）
    cautions = variant["sections"]["cautions"]
    assert cautions["tags"] == ["fall_risk"]  # sheet_only は外れる
    assert "犬がいます" in cautions["caution_note"]


def test_revoked_after_handback_hides_details():
    resp = ss.revoked_response()
    assert resp["stale"] is True and resp["sections"] == {}
    assert "開き直し" in resp["message"]


def test_no_new_records_and_order_fixed():
    sheet = _sheet()
    assert sheet["order"] == list(ss.ORDER)
    assert sheet["visit_id"] == 8 and sheet["patient_id"] == 17
