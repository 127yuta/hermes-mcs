"""入居者の参照の帰属（#538/#540のv1.6.0連携の受入）— 完全合成。"""
import homecare_resident_attribution as ra


def test_same_name_sequential_late_post_not_new_residents_fact():
    """同じ居室に同姓の2人が順に入居。最初の人の投稿が後着。
    投稿時点では1人目の入居だが、届いたときは2人目。新入居者の事実にならず、
    現在の所属から引き直さない（1人目の入居期間内なら1人目に確定できる）。"""
    residencies = [
        {"patient_id": 1, "name": "山田 太郎", "started_on": "2026-01-01", "ended_on": "2026-03-31"},
        {"patient_id": 2, "name": "山田 太郎", "started_on": "2026-04-01", "ended_on": None},
    ]
    refs = [{"ref_id": "r1", "name_text": "山田太郎", "span": [0, 4]}]
    # 2人同姓 → 人の確認まで誰の事実にもしない
    found = ra.attribute(refs, residencies, {}, "2026-02-15")
    assert found[0]["status"] == ra.AMBIGUOUS
    # 確認で1人目に確定し、投稿日は1人目の入居期間内 → 1人目の事実
    found2 = ra.attribute(refs, residencies, {"r1": 1}, "2026-02-15")
    assert found2[0]["status"] == ra.RESOLVED and found2[0]["patient_id"] == 1
    # もし誤って2人目に確定しても、投稿日は2人目の入居前 → out_of_period で事実にしない
    found3 = ra.attribute(refs, residencies, {"r1": 2}, "2026-02-15")
    assert found3[0]["status"] == ra.OUT_OF_PERIOD
    assert "引き直しません" in found3[0]["note"]


def test_confirmed_only_to_summary_unconfirmed_to_neither():
    """ひとつの投稿で同姓2人、片方だけ確定。確定範囲外はどちらの要約にも渡さない。"""
    residencies = [
        {"patient_id": 1, "name": "佐藤", "started_on": "2026-01-01", "ended_on": None},
        {"patient_id": 2, "name": "佐藤", "started_on": "2026-01-01", "ended_on": None},
    ]
    refs = [{"ref_id": "a", "name_text": "佐藤", "span": [0, 2]},
            {"ref_id": "b", "name_text": "佐藤", "span": [10, 12]}]
    attributed = ra.attribute(refs, residencies, {"a": 1}, "2026-06-01")
    spans = ra.summary_spans(attributed)
    assert spans == {1: [(0, 2)]}  # b はどちらにも渡らない
    assert attributed[1]["status"] == ra.AMBIGUOUS


def test_name_match_is_candidate_not_fact_until_confirmed():
    residencies = [{"patient_id": 1, "name": "鈴木", "started_on": "2026-01-01", "ended_on": None}]
    refs = [{"ref_id": "x", "name_text": "鈴木", "span": [0, 2]}]
    found = ra.attribute(refs, residencies, {}, "2026-06-01")
    assert found[0]["status"] == ra.PENDING and found[0]["patient_id"] is None
    assert "人の確認で確定するまで事実にしません" in found[0]["note"]
    assert ra.summary_spans(found) == {}  # 未確定は要約に渡らない
