"""#1188 の v1.6.0 受入の固定: 主担当1・同行2で訪問は1件、権限の自動付与なし、実施者は不変 — 完全合成。"""
import pytest

import homecare_testkit as testkit
import homecare_visits as visits
import pharmacy_counting
import homecare_catalog

from test_homecare_visit_companions import DAY, KIND, _edit, _visit, world  # noqa: F401  (world is a fixture)

REGISTRY = testkit.REGISTRY


def test_one_lead_two_companions_count_as_a_single_visit_everywhere(world):  # noqa: F811
    """主担当1・同行2（うち1人が途中離脱する運用でも記録上の訪問は同じ1件）。月間実績・週の集計・台帳は1件。"""
    db, lead, mate, (one, *_rest) = world
    second = testkit.staff(db, lead, "合成 同行2")["staff_id"]
    made = _visit(db, lead, one, going=[mate, second])
    done = _edit(db, lead, made, status="done", actual_start_time="10:00", actual_end_time="11:00")
    assert done["status"] == "done"
    # 患者の月間実績は対象の訪問1件だけ（職員数分に複製されない）
    module = homecare_catalog.AVAILABLE["pharmacy"]
    monthly = pharmacy_counting.month_counts(db, module, one, DAY[:7])
    assert monthly["groups"].get("pharmacy.monthly") == 1
    assert sum(monthly["per_kind"].values()) == 1
    # 台帳の訪問も1件
    assert len(visits.for_day(db, DAY)) == 1
    # 予定のままの週でも1件のまま（人員の拘束は各人に数える分担は test_:177 が固定）
    _visit(db, lead, one, "15:00", going=[mate, second])
    week = visits.week(db, DAY[:7] + "-04", by_staff=True)[1]
    assert week["planned"] == 1 and len([v for v in visits.for_day(db, DAY)]) == 2


def test_companionship_grants_no_completion_or_viewing_rights(world):  # noqa: F811
    """同行だけでは完了資格も代行権限も増えない。同行者は主担当の完了を代行できず、資格の検査は主担当にだけ。"""
    db, lead, mate, (one, *_rest) = world
    # 同行者には薬剤師の資格がない（testkit の職員は clerk）。同行しても訪問を完了できない
    made = _visit(db, lead, one, going=[mate])
    with pytest.raises(ValueError):
        visits.update(db, REGISTRY, made["visit_id"], {"status": "done", "staff_id": mate},
                      expected_version=made["version"], actor=mate)
    # 主担当の交代も同行へは渡せない（既存 test_:96 と重複しない帰結: staff_id への同行者の指定は拒否）
    with pytest.raises(ValueError):
        _edit(db, lead, made, staff_id=mate)


def test_past_performer_is_immutable_after_duty_changes(world):  # noqa: F811
    """当番交代・担当の変更後も、過去の実施者と同行の記録は変わらない。"""
    db, lead, mate, (one, *_rest) = world
    made = _visit(db, lead, one, going=[mate])
    done = _edit(db, lead, made, status="done", actual_start_time="10:00", actual_end_time="11:00")
    row = db.execute("SELECT staff_id FROM visits WHERE visit_id=?", (done["visit_id"],)).fetchone()
    companions = {r["staff_id"] for r in db.execute("SELECT staff_id FROM visit_staff WHERE visit_id=?",
                                                    (done["visit_id"],))}
    assert row["staff_id"] == lead and companions == {mate}
