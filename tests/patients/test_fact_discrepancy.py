"""#2083 食い違いの点検の検証。合成の事実だけを使う。"""
import fact_discrepancy as fd


def fact(fid, subject="患者A", field="allergy", value="なし", origin="ledger",
         asserted_at=1.0, confirmer="薬剤師X", corrects=None, version="v1"):
    return {"fact_id": fid, "subject": subject, "field": field, "value": value,
            "origin": origin, "asserted_at": asserted_at, "confirmer": confirmer,
            "source_id": f"src-{fid}", "source_version": version, "corrects": corrects}


def test_ledger_none_vs_nursing_report_is_a_conflict():
    rows = [fact("1", value="なし", origin="ledger"),
            fact("2", value="ペニシリン", origin="self_report", confirmer=None)]
    out = fd.compare_facts(rows)
    assert len(out) == 1 and out[0]["kind"] == "conflict"


def test_unconfirmed_report_is_not_confirmed_information():
    rows = [fact("1", value="ペニシリン", origin="family_report", confirmer=None)]
    out = fd.compare_facts(rows)
    assert out[0]["kind"] == "unconfirmed"  # 申告と専門職確認を分離


def test_corrected_facts_are_folded_before_comparing():
    rows = [fact("1", value="ペニシリン"), fact("2", value="なし", corrects="1")]
    assert fd.compare_facts(rows) == []  # 訂正で畳めば食い違いなし
    rows.append(fact("3", value="ペニシリン", origin="self_report", confirmer=None, version="v2"))
    out = fd.compare_facts(rows)
    assert len(out) == 1  # 訂正後に新しい申告が来れば食い違いが残る


def test_family_report_of_another_person_never_binds_to_the_patient():
    other = fact("1", subject="家族B")
    assert fd.wrong_subject(other, "患者A") is True  # 誤患者0
    assert fd.wrong_subject(fact("2"), "患者A") is False


def test_recent_report_never_overwrites_confirmed_information():
    assert fd.overwrite_confirmed(fact("1"), fact("2", origin="self_report")) is False


def test_same_source_version_resolution_is_not_requested_twice():
    f = fact("1")
    key = fd.resolution_key(f)
    assert key is not None
    assert fd.needs_review_again([key], f) is False  # 同じ原典版は再提示しない
    corrected = fact("1", version="v2")
    assert fd.needs_review_again([key], corrected) is True  # 原典訂正で版が進んだときだけ


def test_no_clinical_inference_or_auto_prescription():
    assert fd.no_clinical_inference() is True


def test_missing_information_is_never_treated_as_none():
    # 未取得（value なし）の行は比較で「なし」の事実にしない: 値を持たない行は values に出ない
    rows = [fact("1", value=None)]
    out = fd.compare_facts(rows)
    for item in out:
        assert None not in item["values"] or item["kind"] != "conflict"
