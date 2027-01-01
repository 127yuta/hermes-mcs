"""#2082 相談の資料引渡しの検証。合成の資料だけを使う。"""
import intake_document_handoff as ih


def doc(doc_id="ref-1", subject="患者A", version=1, **kw):
    base = {"document_id": doc_id, "subject": subject, "version": version,
            "request_id": "req-1", "patient_id": 1, "profession": "pharmacy",
            "purpose": "intake", "source_version": "v1",
            "discharge_date": "2027-01-10", "care_manager": "合成CM",
            "brought_medications": "合成薬", "cautions": "なし"}
    base.update(kw)
    return base


def test_same_referral_counts_once_regardless_of_arrival_order():
    in_order = [doc(), doc(), doc()]  # 電話→紹介状→FAX→MCSで3回到着
    out = ih.dedupe_documents(in_order)
    assert len(out["items"]) == 1 and out["duplicates"] == 2
    reverse = list(reversed(in_order))
    assert ih.dedupe_documents(reverse) == out  # 順を逆にしても同じ結果


def test_same_name_different_person_and_replacements_are_not_merged():
    out = ih.dedupe_documents([doc(subject="患者A"), doc(subject="患者B")])
    assert len(out["items"]) == 2  # 同名でも別人は別件
    out = ih.dedupe_documents([doc(version=1), doc(version=2)])
    assert len(out["items"]) == 1 and out["items"][0]["version"] == 2  # 差替えは最新版


def test_citation_requires_reverification_of_all_fields():
    d = doc()
    ok = ih.reverify(d, request_id="req-1", patient_id=1, profession="pharmacy", purpose="intake")
    assert ok["verified"] is True
    bad = ih.reverify(d, request_id="req-1", patient_id=2, profession="pharmacy", purpose="intake")
    assert bad["verified"] is False and "patient_id" in bad["mismatched"]
    nover = ih.reverify(doc(source_version=None), request_id="req-1", patient_id=1,
                        profession="pharmacy", purpose="intake")
    assert "source_version" in nover["mismatched"]  # 版なしは未照合引用させない


def test_no_automatic_provisional_patient_creation():
    assert ih.patient_creation_allowed("pending", link_confirmed=True) is False
    assert ih.patient_creation_allowed("accepted", link_confirmed=False) is False
    assert ih.patient_creation_allowed("accepted", link_confirmed=True) is True  # 人の登録のみ
    assert ih.patient_creation_allowed("declined", link_confirmed=True) is False


def test_unlink_never_moves_written_facts_to_another_patient():
    out = ih.move_on_unlink(["fact-1", "fact-2"])
    assert out["moved"] == []  # 自動移動0
    assert out["requires_review"] == ["fact-1", "fact-2"]  # 影響は人の確認へ


def test_missing_items_stay_visible_per_source_before_visit():
    rows = ih.handoff_summary([doc(cautions="不明"), doc(doc_id="ref-2", discharge_date=None)])
    assert rows[0]["missing"] == ["cautions"]
    assert rows[1]["missing"] == ["discharge_date"]  # 未確認事項が訪問前に残る
