"""#928 S3/S4。投稿と現物の一致条件、投稿の再確認と閲覧範囲を検証する。"""
import homecare_links
import pharmacy_state_comparisons as comparisons
from state_review_testkit import World, home_case, home_save, observation


def _mixed(db, *, with_record=False):
    world = World(db)
    values = home_case(world)
    values.update(observed_at="2026-12-23T18:00", timing="evening", result="empty")
    world.posts = [observation(3, "2026-12-23", "合成の家族の報告。夕の区画に設置済み", item="medication")]
    record = home_save(world, values)
    world.confirm(3, values["observed_at"], "設置済み", "family", target="合成錠 1錠 合成用法", scene="dinner",
                  role="check", place=values["place"], informant="家族", condition="カレンダー",
                  starts_on=values["starts_on"], ends_on=values["ends_on"], scale="", unit="", denominator="")
    return (world, values, record) if with_record else world


def test_report_and_physical_observation_require_the_same_drug_slot_and_minute(db):
    world = _mixed(db)
    data = world.read()
    pair, = data["pairs"]
    assert pair["relation"] == "conflict" and pair["pending"]
    physical = next(row for row in data["items"] if "witness" in row)
    post = next(row for row in data["items"] if row["confirmation"])
    assert "合成錠 1錠 合成用法" in world.read(detail=physical["key"])["original"]["body_text"]
    for change, expected in [
        ({}, "conflict"), ({"value": "空"}, "agree"), ({"value": "未観察"}, "unknown"),
        ({"role": "prepare"}, "other_scope"), ({"scene": "breakfast"}, "other_scope"),
        ({"place": "施設"}, "other_scope"), ({"condition": "袋"}, "other_scope"),
        ({"condition": ""}, "unknown"), ({"observed_at": "2026-12-23T18:10"}, "other_time"),
        ({"observed_at": "2026-12-23"}, "unknown"), ({"starts_on": "", "ends_on": ""}, "unknown"),
        ({"target": "合成錠"}, "unknown"), ({"target": "合成錠 2錠 合成用法"}, "unknown"),
        ({"target": "合成錠 1錠 別用法"}, "unknown"), ({"unit": "錠"}, "unknown"),
    ]:
        report = dict(post, confirmation={**post["confirmation"], **change})
        assert comparisons.classify(physical, report) == comparisons.classify(report, physical) == expected
    a, b = dict(post, key="a"), dict(physical, key="c")
    unrelated = dict(post, key="b", confirmation=dict(post["confirmation"], place="施設"))
    assert any(p["rows"] == ["a", "c"] and p["pending"] for p in comparisons.comparisons([a, unrelated, b]))


def test_deleted_post_rechecks_only_the_visible_counterpart_in_the_same_room_link(db):
    world = _mixed(db)
    pair, = world.read()["pairs"]
    world.write(pair, "resolve", "corrected", {}, "合成の照合理由")
    world.posts.clear()
    before = db.total_changes
    data = world.read()
    remaining, = data["items"]
    assert remaining["counterpart_missing"] and not remaining.get("counterpart_cancelled")
    assert not data["pairs"] and "合成の照合理由" not in str(data)
    assert not world.read(history="medication")["history"]
    assert db.total_changes == before
    world.fresh["analysis"] = "invalidated"
    assert not world.read()["items"][0].get("counterpart_missing")
    world.fresh["analysis"] = "complete"
    world.available = False
    assert not world.read()["items"][0].get("counterpart_missing")
    world.available = True
    homecare_links.unlink(db, world.patient, 11, actor=world.actor)
    homecare_links.link(db, world.patient, 11, actor=world.actor)
    assert not world.read()["items"][0].get("counterpart_missing")


def test_revised_post_reopens_its_old_pair_even_when_another_record_intervenes(db):
    world = _mixed(db)
    pair, = world.read()["pairs"]
    world.write(pair, "resolve", "corrected", {}, "合成の照合理由")
    world.posts = [observation(3, "2026-12-21", "合成の訂正", item="medication", revision=2),
                   observation(4, "2026-12-22", "別の投稿", item="medication")]
    data = world.read()
    reopened, = [p for p in data["pairs"] if p["pending"]]
    assert "再確認" in reopened["reason"] and "resolution" not in reopened
    assert set(reopened["rows"]) == {r["key"] for r in data["items"]
                                      if "witness" in r or r["source"].get("message_id") == 3}
    assert not any(row.get("counterpart_missing") for row in data["items"])


def test_visible_filter_does_not_invent_adjacency():
    rows = [dict(observation(i, f"2026-01-0{i}"), key=str(i), needs_review=False) for i in (1, 2, 3)]
    assert len(comparisons.comparisons(rows)) == 2
    assert comparisons.comparisons(rows, visible={"1", "3"}) == []


def test_post_only_pair_does_not_infer_absence_from_partial_publication(db):
    world = World(db)
    world.posts.append(observation(2))
    for mid in (1, 2):
        world.confirm(mid, "2026-01-03T08:00", str(mid))
    world.write(world.read()["pairs"][0], "resolve", "corrected", {}, "合成の照合")
    world.posts.pop()
    assert world.read()["items"][0]["counterpart_missing"]
    world.state = "partial"
    assert not world.read()["items"][0].get("counterpart_missing")


def test_two_corrections_before_recheck_keep_only_the_current_witness(db):
    world, values, record = _mixed(db, with_record=True)
    pair, = world.read()["pairs"]
    world.write(pair, "resolve", "corrected", {}, "合成の照合")
    fixed = home_save(world, values, previous=record, result="set")
    again = home_save(world, values, previous=fixed, result="set", note="合成の備考")
    before = db.total_changes
    data = world.read()
    reopened, = data["pairs"]
    assert reopened["pending"] and reopened["relation"] == "agree" and "再確認" in reopened["reason"]
    assert "resolution" not in reopened and db.total_changes == before
    witness, = [r for r in data["items"] if "witness" in r]
    assert witness["source"]["source_id"] == again["observation_id"] and witness["key"] in reopened["rows"]
    world.write(reopened, "resolve", "corrected", {}, "再確認済み")
    assert not world.read()["pairs"][0]["pending"]
    home_save(world, values, previous=again, cancel=True)
    remaining, = world.read()["items"]
    assert remaining["counterpart_cancelled"]
