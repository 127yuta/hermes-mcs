"""MCS の部屋の投稿からの訪問の候補（#706） — 完全合成。MCS の側の読取りはスタブを注入する。"""
import json

import pytest

import homecare_catalog
import homecare_modules
import homecare_post_suggestions as post_suggestions
import homecare_records
import homecare_store
import homecare_testkit
import homecare_visits as visits

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def world(db):
    return db, *homecare_testkit.staff_and_patient(db)


def _link(db, pid, actor, project_id=101):
    db.execute("INSERT INTO patient_mcs_links(patient_id,project_id,action,actor_staff_id,at) VALUES(?,?,'link',?,0)",
               (pid, project_id, actor))


def _visit(db, actor, pid, day):
    with homecare_store.transaction(db):
        return visits.create_tx(db, REGISTRY, {"patient_id": pid, "visit_date": day, "kind": "pharmacy.home_visit",
                                               "staff_id": actor}, actor=actor)


def test_done_candidate_with_evidence(world):
    db, actor, pid = world
    visit = _visit(db, actor, pid, "2026-01-08")
    _link(db, pid, actor)
    posts = {"state": "ok", "posts": [{"id": 55, "date": "2026-01-08", "text": "薬剤師が訪問し、実施しました"}]}
    result = post_suggestions.generate(db, REGISTRY, upto_day="2026-01-10",
                                       room_posts=lambda *a: posts, actor=actor)
    assert result["made"] == 1
    row = db.execute("SELECT * FROM suggestions WHERE kind='core.visit_done_from_post'").fetchone()
    assert row is not None and "55" in row["evidence_json"]
    # 同じ組は2回出ない
    again = post_suggestions.generate(db, REGISTRY, upto_day="2026-01-10", room_posts=lambda *a: posts, actor=actor)
    assert again["made"] == 0
    assert visit["visit_id"]


def test_ambiguous_room_never_identifies_a_resident_and_missing_is_counted(world):
    import homecare_links
    db, actor, pid = world
    _visit(db, actor, pid, "2026-01-08")
    homecare_links.link(db, pid, 201, actor=actor, kind="facility_group")
    result = post_suggestions.generate(db, REGISTRY, upto_day="2026-01-09",
                                       room_posts=lambda *a: pytest.fail("shared room was read"), actor=actor)
    assert result["shared_rooms"] == 1 and result["no_room"] == result["examined"] == result["made"] == 0
    homecare_links.unlink(db, pid, 201, actor=actor)
    _link(db, pid, actor)
    partial = {"state": "partial", "posts": [{"id": 81, "date": "2026-01-08", "text": "薬剤師が実施しました"}]}
    result = post_suggestions.generate(db, REGISTRY, upto_day="2026-01-09", room_posts=lambda *a: partial, actor=actor)
    assert result["shared_rooms"] == 0 and result["examined"] == result["missing"] == result["made"] == 1


def test_candidates_respect_scope_use_current_patient_and_refuse_a_changed_link(world):
    import homecare_api
    import homecare_links
    db, actor, pid = world
    visit = _visit(db, actor, pid, "2026-01-08")
    _link(db, pid, actor)
    posts = {"state": "ok", "posts": [{"id": 55, "date": "2026-01-08", "text": "薬剤師が実施しました"}]}

    def write(op, **params):
        return homecare_api.write(db, op, {"actor": actor, **params}, registry=REGISTRY, allowed=None,
                                  mcs_patients=list, room_posts=lambda *a: posts)

    def read(scope):
        return homecare_api.read(db, "suggestions", {"actor": actor, "scope": scope}, registry=REGISTRY,
                                 mcs_patients=list)["items"]

    assert write("visit-suggestions.generate", scope="mine", upto_day="2026-01-09")["overdue"] == 0
    assert write("visit-suggestions.generate", upto_day="2026-01-09")["made"] == 1
    assert not read("mine")
    item, = read("all")
    assert item["source_current"] and item["patient_name"] == "合成 患者"
    assert item["visit"]["visit_id"] == visit["visit_id"] and item["visit"]["staff_id"] == actor
    params = dict(id=item["suggestion_id"], expected_version=item["version"])
    with pytest.raises(ValueError, match="bad_scope"):
        write("suggestion.reject", **params, scope="mine", reason="other")
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        write("suggestion.accept", **params, patient_version=item["patient_version"] + 1)
    homecare_links.unlink(db, pid, 101, actor=actor)
    assert not read("all")[0]["source_current"]
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        write("suggestion.accept", **params)
    assert visits.visit(db, visit["visit_id"])["status"] == "planned"
    assert write("suggestion.reject", **params, reason="incorrect")["record"]["status"] == "rejected"


def test_pending_cursor_does_not_skip_items_after_deciding_a_row(world):
    import homecare_api
    import homecare_suggestions as suggestions
    db, actor, pid = world
    with homecare_store.transaction(db):
        for i in range(101):
            suggestions.propose_tx(db, "house_call_visit", pid, {"op": "visit.create", "body": {}}, {},
                                   f"synthetic-{i}", actor=actor)

    def page(**params):
        return homecare_api.read(db, "suggestions", params, registry=REGISTRY, mcs_patients=list)

    first = page()
    assert len(first["items"]) == 100
    last = first["items"][-1]
    with homecare_store.transaction(db):
        suggestions.decide_tx(db, last["suggestion_id"], "rejected", expected_version=last["version"],
                              actor=actor, reason="duplicate")
    second = page(before=first["next_before"])
    assert len(second["items"]) == 1 and second["next_before"] is None
    assert len({item["suggestion_id"] for item in first["items"] + second["items"]}) == 101


def test_other_occupation_and_wrong_date_produce_nothing(world):
    db, actor, pid = world
    _visit(db, actor, pid, "2026-01-08")
    _link(db, pid, actor)
    cases = [
        {"id": 1, "date": "2026-01-08", "text": "訪問看護に行きました。実施しました"},   # 他の職種の記載
        {"id": 2, "date": "2026-01-07", "text": "薬剤師が1月5日に実施しました"},          # 日付が合わない
        {"id": 3, "date": "2026-01-09", "text": "薬剤師が実施しました"},                  # 投稿日が訪問の日でない
    ]
    for post in cases:
        posts = {"state": "ok", "posts": [post]}
        result = post_suggestions.generate(db, REGISTRY, upto_day="2026-01-10", room_posts=lambda *a: posts, actor=actor)
        assert result["made"] == 0, post


def test_cancel_candidate_and_no_room_count(world):
    db, actor, pid = world
    _visit(db, actor, pid, "2026-01-08")
    # 部屋なしは別に数え、候補なしと混ぜない
    result = post_suggestions.generate(db, REGISTRY, upto_day="2026-01-10", room_posts=lambda *a: {"state": "ok", "posts": []}, actor=actor)
    assert result["no_room"] == 1 and result["examined"] == 0
    _link(db, pid, actor)
    posts = {"state": "ok", "posts": [{"id": 9, "date": "2026-01-08", "text": "薬の配達は中止しました"}]}
    result = post_suggestions.generate(db, REGISTRY, upto_day="2026-01-10", room_posts=lambda *a: posts, actor=actor)
    assert result["made"] == 1
    row = db.execute("SELECT * FROM suggestions WHERE kind='core.visit_cancelled_from_post'").fetchone()
    assert row is not None


def test_missing_posts_are_counted_not_guessed(world):
    db, actor, pid = world
    _visit(db, actor, pid, "2026-01-08")
    _link(db, pid, actor)
    result = post_suggestions.generate(db, REGISTRY, upto_day="2026-01-10",
                                       room_posts=lambda *a: {"state": "missing", "posts": []}, actor=actor)
    assert result["missing"] == 1 and result["made"] == 0


def test_visits_never_written_by_generation(world):
    db, actor, pid = world
    _visit(db, actor, pid, "2026-01-08")
    _link(db, pid, actor)
    posts = {"state": "ok", "posts": [{"id": 55, "date": "2026-01-08", "text": "薬剤師が実施しました"}]}
    post_suggestions.generate(db, REGISTRY, upto_day="2026-01-10",
                              room_posts=lambda *a: posts, actor=actor)
    status = db.execute("SELECT status FROM visits").fetchone()["status"]
    assert status == "planned", "生成は訪問を書き換えない"


def test_accept_marks_visit_done_through_the_write_path(world):
    db, actor, pid = world
    _visit(db, actor, pid, "2026-01-08")
    _link(db, pid, actor)
    posts = {"state": "ok", "posts": [{"id": 55, "date": "2026-01-08", "text": "薬剤師が実施しました"}]}
    post_suggestions.generate(db, REGISTRY, upto_day="2026-01-10", room_posts=lambda *a: posts, actor=actor)
    row = db.execute("SELECT * FROM suggestions").fetchone()
    import homecare_api
    homecare_api.write(db, "suggestion.accept",
                                {"id": row["suggestion_id"], "expected_version": row["version"], "actor": actor},
                                registry=REGISTRY, allowed=None, mcs_patients=lambda: [])
    status = db.execute("SELECT status FROM visits").fetchone()["status"]
    assert status == "done", "採用は訪問を実施済みにする"
    decided = db.execute("SELECT status, adopted_record_json FROM suggestions").fetchone()
    assert decided["status"] == "adopted" and "visit_id" in decided["adopted_record_json"]


def test_unqualified_staff_cannot_adopt(world):
    db, actor, pid = world
    helper = homecare_records.create(db, "staff", {"name": "合成 無資格"}, actor=actor, registry=REGISTRY)["staff_id"]
    _visit(db, actor, pid, "2026-01-08")
    _link(db, pid, actor)
    posts = {"state": "ok", "posts": [{"id": 55, "date": "2026-01-08", "text": "薬剤師が実施しました"}]}
    post_suggestions.generate(db, REGISTRY, upto_day="2026-01-10", room_posts=lambda *a: posts, actor=actor)
    row = db.execute("SELECT * FROM suggestions").fetchone()
    import homecare_api
    with pytest.raises(Exception):
        homecare_api.write(db, "suggestion.accept",
                           {"id": row["suggestion_id"], "expected_version": row["version"], "actor": helper},
                           registry=REGISTRY, allowed=None, mcs_patients=lambda: [])
    assert db.execute("SELECT status FROM visits").fetchone()["status"] == "planned"
    assert db.execute("SELECT status FROM suggestions").fetchone()["status"] == "pending", "失敗は何も書かない"


@pytest.mark.parametrize("fetch,floor,expected", [
    ("complete", -1, "ok"), ("complete", 0, "partial"), ("complete", None, "partial"),
    ("complete", "start", "ok"), ("complete", "later", "partial"), ("incomplete", -1, "partial"),
])
def test_visit_post_coverage(world, monkeypatch, fetch, floor, expected):
    import sqlite3
    from types import SimpleNamespace

    import local_chat_homecare as chat

    db, actor, pid = world
    _link(db, pid, actor)
    day = "2026-01-08"
    _visit(db, actor, pid, day)
    start = int(chat.datetime.fromisoformat(day).replace(tzinfo=chat.SITE_TIME).timestamp())
    floor = {"start": start, "later": start + 1}.get(floor, floor)
    source = sqlite3.connect(":memory:")
    try:
        source.execute("CREATE TABLE patients(project_id, fetch_state, history_floor)")
        source.execute("INSERT INTO patients VALUES(101, ?, ?)", (fetch, floor))
        source.execute("CREATE TABLE messages(project_id, parent_id, posted_at_ts, body_state)")
        items = []
        view = SimpleNamespace(db=source, meta={"generation_id": 1}, close=lambda: None,
                               read=lambda *a, **kw: {"items": items})
        monkeypatch.setattr(chat, "View", lambda snapshot: view)
        monkeypatch.setattr(chat.homecare_links, "unavailable_sources", lambda *a, **kw: set())
        read = chat.room_posts_reader(db, None, {101})
        assert read(pid, day, day) == {"state": expected, "posts": []}
        items.append({"project_id": 101, "message_id": 81, "posted_at_ts": start, "body_state": "full",
                      "body_text": "合成 薬剤師が実施しました"})
        result = post_suggestions.generate(db, REGISTRY, upto_day="2026-01-09", room_posts=read, actor=actor)
        assert result["missing"] == int(expected == "partial")
        assert result["made"] == 1
    finally:
        source.close()


def test_a_visit_report_never_proposes_an_errand_as_done(world):
    db, actor, pid = world
    visit = _visit(db, actor, pid, "2026-01-08")
    visits.create(db, REGISTRY, {"patient_id": pid, "visit_date": "2026-01-08", "kind": "pharmacy.task.collection",
                                 "staff_id": actor}, actor=actor)
    _link(db, pid, actor)
    posts = {"state": "ok", "posts": [{"id": 55, "date": "2026-01-08", "text": "薬剤師が訪問し、実施しました"}]}
    result = post_suggestions.generate(db, REGISTRY, upto_day="2026-01-10", room_posts=lambda *a: posts, actor=actor)
    assert (result["overdue"], result["examined"], result["made"]) == (1, 1, 1)
    row, = db.execute("SELECT evidence_json FROM suggestions").fetchall()
    assert json.loads(row["evidence_json"])["visit_id"] == visit["visit_id"]


# --- the words of the visit's own occupation (#1176) --------------------------------------------------------------

def _nursing(words=("看護",)):
    return homecare_modules.Module("nursing", "合成職種", visit_kinds={"nursing.home_visit": "合成の訪問"},
                                   report_words=words)


def _generate_for(world, registry, kind, room_posts):
    """The counts for one overdue visit of ``kind`` in a linked room, generated under ``registry``."""
    db, actor, pid = world
    every = homecare_modules.Registry([homecare_catalog.AVAILABLE["pharmacy"], _nursing()])
    with homecare_store.transaction(db):
        visits.create_tx(db, every, {"patient_id": pid, "visit_date": "2026-01-08", "kind": kind, "staff_id": actor},
                         actor=actor)
    _link(db, pid, actor)
    return post_suggestions.generate(db, registry, upto_day="2026-01-10", room_posts=room_posts, actor=actor)


def _made_from(world, registry, kind, text):
    posts = {"state": "ok", "posts": [{"id": 1, "date": "2026-01-08", "text": text}]}
    result = _generate_for(world, registry, kind, lambda *a: posts)
    assert result["overdue"] == result["examined"] == 1
    return result["made"]


def _assert_not_a_target(world, registry, kind):
    result = _generate_for(world, registry, kind, lambda *a: pytest.fail("the room was read"))
    assert set(result.values()) == {0}, result


@pytest.mark.parametrize("kind, text, made", [
    ("nursing.home_visit", "薬剤師が服薬の確認を実施しました", 0),
    ("nursing.home_visit", "訪問看護を実施しました", 1),
    ("pharmacy.home_visit", "訪問看護を実施しました", 0),
    ("pharmacy.home_visit", "薬剤師が実施しました", 1),
    ("core.other", "訪問看護を実施しました", 1),
    ("core.other", "合成の訪問を実施しました", 0),
])
def test_a_post_reports_only_the_visits_of_the_occupation_it_names(world, kind, text, made):
    registry = homecare_modules.Registry([homecare_catalog.AVAILABLE["pharmacy"], _nursing()])
    assert _made_from(world, registry, kind, text) == made


def test_an_occupation_without_words_gets_no_suggestion(world):
    _assert_not_a_target(world, homecare_modules.Registry([_nursing(words=())]), "nursing.home_visit")


def test_a_core_visit_still_takes_any_post_when_no_module_declares_words(world):
    assert _made_from(world, homecare_modules.Registry([_nursing(words=())]), "core.other",
                      "合成の訪問を実施しました") == 1


def test_a_disabled_modules_visit_gets_no_suggestion(world):
    pharmacy = homecare_catalog.AVAILABLE["pharmacy"]
    registry = homecare_modules.Registry([_nursing()], bundled=[pharmacy, _nursing()])
    _assert_not_a_target(world, registry, "pharmacy.home_visit")
