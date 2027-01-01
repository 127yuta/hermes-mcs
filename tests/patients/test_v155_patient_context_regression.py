"""v1.5.5 の整備前に固定する患者コンテキストの生成・公開・未反映・訂正/失効の境界。"""
import hashlib

import patient_context_plan as context_plan
import patient_context_projection as projection_state
import patient_context_refresh_readiness as readiness
from test_context_nonmed_safety import category_fact, source
from test_patient_context_refresh import CFG, finish, runtime as runtime, seed, step  # noqa: F401


def test_generated_context_is_published_and_a_late_source_is_unreflected(runtime):  # noqa: F811
    led, clock, _ = runtime
    bodies = {
        1: "生活環境: 合成の居住記録。本人は自宅で生活しています。",
        2: "服薬: 合成の降圧薬を朝1回服用と記載されています。",
    }
    for mid, body in bodies.items():
        seed(led, mid=mid, pid=1, body=body, posted_at="2026-09-19T00:00:00+09:00")

    finish(runtime)

    published = readiness.context_view_input(led.db, 1, cfg=CFG)
    assert published is not None
    assert published["coverage"]["partial"] is False
    assert published["coverage"]["unreflected"] == 0
    assert published["coverage"]["source_coverage"] == {
        "included": 2, "observed": 2, "unreflected": 0, "acquisition_complete": True}
    assert {fact["message_id"] for fact in published["facts"]} == {1, 2}
    assert {fact["evidence"] for fact in published["facts"]} == set(bodies.values())

    seed(led, mid=3, pid=1, body="生活環境: 後着した合成の連絡。", proof=False,
         posted_at="2026-10-18T08:00:00+09:00")
    led.db.execute("UPDATE messages SET first_seen=? WHERE project_id=1 AND message_id=3",
                   (clock.wall + 60,))
    led.db.commit()

    shown = readiness.context_view_input(led.db, 1, cfg=CFG)
    assert shown is not None
    assert shown["as_of"] == published["as_of"]
    assert {fact["message_id"] for fact in shown["facts"]} == {1, 2}
    assert shown["coverage"]["unreflected"] == 1
    assert shown["coverage"]["partial"] is True
    assert shown["coverage"]["source_coverage"] == {
        "included": 2, "observed": 3, "unreflected": 1, "acquisition_complete": True}


def test_explicit_correction_keeps_evidence_but_removes_corrected_pair_from_current():
    old_body = "生活環境: 本人は本日独居しています。"
    correction_body = f"生活環境: 投稿#1の「{old_body}」を訂正しました。"
    old = category_fact(source(1, old_body, day=1), "living")
    correction = category_fact(source(2, correction_body, day=2), "living")

    projection = projection_state.project([old, correction])

    assert old["evidence"] == old_body
    assert correction["evidence"] == correction_body
    assert old["id"] not in projection["groups"]["current"]
    assert correction["id"] not in projection["groups"]["current"]
    assert [{"type": rel["type"], "target": rel["target_fact_id"]} for rel in projection["relations"]] == [
        {"type": "corrects", "target": old["id"]}]


def test_revised_or_deleted_source_cannot_validate_the_old_context_fact():
    row = source(1, "生活環境: 本人は本日独居しています。")
    fact = category_fact(row, "living")
    revised_body = "生活環境: 本人は同居しています。"
    revised = {**row, "body_text": revised_body,
               "content_hash": hashlib.sha256(revised_body.encode()).hexdigest()}

    assert context_plan.validated_source_facts(row, [fact]) == [fact]
    assert context_plan.validated_source_facts(revised, [fact]) == []
    assert context_plan.validated_source_facts({**row, "body_state": "deleted", "body_text": ""}, [fact]) == []


def test_permission_revocation_hides_the_published_context(runtime):  # noqa: F811
    led, _, _ = runtime
    seed(led, mid=1, pid=1)
    finish(runtime)
    assert readiness.context_view_input(led.db, 1, cfg=CFG) is not None

    led.db.execute("UPDATE patients SET fetch_reason='access_revoked' WHERE project_id=1")
    led.db.commit()

    assert readiness.context_view_input(led.db, 1, cfg=CFG) is None


def test_permission_revocation_stops_unfinished_generation(runtime):  # noqa: F811
    led, _, calls = runtime
    seed(led, mid=1, pid=1)
    step(runtime)
    led.db.execute("UPDATE patients SET fetch_reason='access_revoked' WHERE project_id=1")
    led.db.commit()

    assert readiness.context_view_input(led.db, 1, cfg=CFG) is None
    before = len(calls)
    for _ in range(3):
        step(runtime)
    assert len(calls) == before
