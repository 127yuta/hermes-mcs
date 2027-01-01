"""#2069 読み手別の絞り込みの検証。合成の項目だけを使う。"""
import meeting_readers as mr


def item(i, section="shareable_course", share="all", **kw):
    base = {"id": f"i{i}", "section": section, "share_scope": share}
    base.update(kw)
    return base


def test_purposes_are_independent_and_internal_memos_never_appear():
    items = [item(1), item(2, internal_memo=True)]
    for purpose in mr.PURPOSES:
        out = mr.filter_items(items, purpose, "patient_family")
        assert [x["id"] for x in out] == ["i1"]  # 内部メモは全目的で除外
    assert mr.filter_items(items, "bogus", "patient_family") == []


def test_share_scope_limits_visibility():
    items = [item(1, share="facility"), item(2, share="all")]
    out = mr.filter_items(items, "discharge_conference", "patient_family")
    assert [x["id"] for x in out] == ["i2"]  # 施設限定は本人家族へ出さない


def test_reader_scope_requires_verified_fixation():
    assert mr.reader_scope("patient", {"verified": True}) == "patient_family"
    assert mr.reader_scope("patient", {"verified": False}) is None
    assert mr.reader_scope("stranger", {"verified": True}) is None


def test_patient_and_family_intents_are_separate():
    items = [{"id": "a", "speaker": "patient"}, {"id": "b", "speaker": "family"}]
    out = mr.separate_intents(items)
    assert out["patient"] == ["a"] and out["family"] == ["b"]


def test_only_previously_unanswered_reappear_and_absence_is_not_non_response():
    previous = [{"id": "q1", "unanswered": True}, {"id": "q2", "unanswered": True}]
    out = mr.reconvene_unanswered(previous, ["q1"])
    assert [q["id"] for q in out] == ["q2"]  # 回答済みは再び出さない
    assert mr.absence_is_not_non_response() is True
