"""#2065 施設巡回の引継ぎの検証。合成の投稿だけを使う。"""
import facility_rounds as fr


def post(i, at=10.0, **kw):
    base = {"id": f"p{i}", "at": at, "kind": "changes"}
    base.update(kw)
    return base


def test_targets_are_separate_and_unknown_is_not_attributed():
    assert fr.classify_target(post(1, resident_id=1)) == "resident"
    assert fr.classify_target(post(2, unit_id="u1")) == "unit"
    assert fr.classify_target(post(3, facility_id="f1")) == "facility"
    assert fr.classify_target(post(4)) == "unknown"  # 対象不明は入居者に寄せない


def test_stay_period_excludes_posts_before_move_in():
    stay = {"start": 5.0, "end": 100.0}
    assert fr.within_stay(post(1, at=10.0), stay) is True
    assert fr.within_stay(post(2, at=2.0), stay) is False  # 入居前
    assert fr.within_stay(post(3, at=200.0), stay) is False  # 退所後


def test_resident_diff_excludes_facility_and_unit_posts():
    posts = [post(1, resident_id=1), post(2, unit_id="u1"), post(3, facility_id="f1"),
             post(4, resident_id=1, at=1.0)]  # at=1.0 は入居前
    out = fr.resident_diff(posts, 1, {"start": 5.0, "end": 100.0})
    assert [x["id"] for x in out] == ["p1"]  # 施設全体の投稿を患者に混ぜない


def test_facility_wide_never_becomes_personal_fact():
    assert fr.facility_wide_never_becomes_personal_fact() is True


def test_same_basis_version_carries_through_phases():
    versions = {"before_arrival": "v1", "room_order": "v1", "before_departure": "v1", "handover": "v1"}
    assert fr.handover_version(versions) == "v1"
    versions["handover"] = "v2"
    assert fr.handover_version(versions) is None  # 版が変われば引き継がない


def test_carry_kinds_cover_the_required_items():
    kinds = fr.carry_kinds()
    for expected in ("changes", "old_packages", "carrying", "revisit", "awaiting_reply"):
        assert expected in kinds
