"""部屋の投稿を文書の根拠にする規則（documents B01, #1103）。完全合成・一時DB。"""
from types import SimpleNamespace

import pytest

import homecare_document_context as context
import homecare_document_rooms as rooms
import homecare_links as links
import homecare_testkit
import ledger
import mcs_contract
import self_identity
from homecare_document_context import ContextError, ContextRequest
from homecare_document_contract import Contract, Field, Schema

NOW = 1_780_000_000.0
JUNE = ("2026-06-01", "2026-06-30")
VERIFIED = 1_800_000_000  # 期間より後ろまで取得を確かめた部屋
CONTRACT = Contract([
    Schema("pharmacy.care_plan", 1, "rule", (Field("policy", "text"),), subjects=("patient",)),
    Schema("pharmacy.monthly_report", 1, "rule", (Field("policy", "text"),), subjects=("patient", "period"))])


@pytest.fixture
def world(tmp_path):
    db = homecare_testkit.connect(tmp_path / "homecare.db")
    store = ledger.Ledger(str(tmp_path / "source.db"))
    actor = homecare_testkit.first_staff(db)["staff_id"]
    pid = homecare_testkit.patient(db, actor)["patient_id"]
    other = homecare_testkit.patient(db, actor, name="合成 太郎", kana="ゴウセイ タロウ")["patient_id"]
    with store.db:
        store.db.executemany(
            "INSERT INTO patients(project_id,project_type,patient_name,fetch_state,history_floor,coverage_ts) "
            f"VALUES(?,?,?,'complete',-1,{VERIFIED})",
            [(11, "patient", "合成 花子"), (12, "patient", "合成 太郎"), (13, "group", "見本ホーム")])
        self_identity.record_station_staff(store.db, [{"staff_id": 51, "name": "合成 薬剤師", "is_self": True}])
    links.link(db, pid, 11, actor=actor, reason="合成")
    links.link(db, other, 12, actor=actor, reason="合成")

    def post(mid, project=11, *, body="合成の報告", day="2026-06-10", state="full", sender=61, at="09:00:00", files=()):
        store.save_messages([mcs_contract.Message(
            message_id=mid, project_id=project, parent_id=None, sender_id=sender, sender_name="合成 投稿者",
            sender_type="staff", profession="看護師", organization="合成 訪問室", posted_at=f"{day}T{at}+09:00",
            body_html=body, body_state=state, is_unread=False, reply_count=0,
            attachments=[mcs_contract.Attachment(file_id=name, name=name, url="") for name in files])], project_id=project)

    def session(kind="pharmacy.monthly_report", patient=pid, period=JUNE, allowed=None):
        return context.open_session(db, CONTRACT, ContextRequest(patient, kind, 1, period=period),
                                    actor=actor, allowed=allowed, now=NOW)

    def read(opened=None, *, allowed=None, **values):
        store.db.execute("BEGIN")
        try:
            return rooms.read_posts(db, opened or session(), rooms.RoomPosts(store.db), allowed=allowed, **values)
        finally:
            store.db.execute("ROLLBACK")

    yield SimpleNamespace(db=db, store=store, actor=actor, pid=pid, other=other, post=post, session=session,
                          read=read, source=rooms.RoomPosts(store.db))
    store.close()
    db.close()


def refused(code, fn, *args, **values):
    with pytest.raises(ContextError) as err:
        fn(*args, **values)
    assert err.value.code == code


def test_only_this_patients_posts_inside_the_period_are_read_oldest_first(world):
    world.post(2, day="2026-06-30", at="23:59:59")
    world.post(1, day="2026-06-01", at="00:00:00")
    world.post(3, day="2026-05-31", at="23:59:59")
    world.post(4, day="2026-07-01", at="00:00:00")
    world.post(5, project=12)
    found = world.read()
    assert [post.message_id for post in found.posts] == [1, 2]
    assert found.rooms == (rooms.RoomState(11, "read", False, VERIFIED),) and not found.has_gaps


def test_the_same_text_from_two_reports_stays_two_pieces_of_evidence(world):
    world.post(1, body="合成 変わりなし", sender=61)
    world.post(2, body="合成 変わりなし", sender=51)
    world.post(3, body="合成 変わりなし", sender=None)
    found = world.read()
    assert [(post.message_id, post.origin) for post in found.posts] == [(1, "other"), (2, "own"), (3, "unknown")]
    opened = world.session()
    for post in found.posts:
        opened = rooms.pin_post(world.db, opened, world.source, post, now=NOW)
    assert [(pin.source, pin.row_id, pin.version, pin.status) for pin in opened.pins] == [
        ("core.room_post", mid, 1, "full") for mid in (1, 2, 3)]


def test_without_a_roster_the_poster_is_unknown_rather_than_another_office(world):
    with world.store.db:
        world.store.db.execute("DELETE FROM artifacts WHERE kind=?", (self_identity.STATION_STAFF_KIND,))
    world.post(1)
    assert [post.origin for post in world.read().posts] == ["unknown"]


def test_an_unfetched_body_is_shown_as_unfetched_and_cannot_be_pinned(world):
    world.post(1, body="合成の途中まで", state="snippet")
    found = world.read()
    assert [(post.acquired, post.text) for post in found.posts] == [(False, "")] and found.has_gaps
    refused("evidence_not_acquired", rooms.pin_post, world.db, world.session(), world.source, found.posts[0])


@pytest.mark.parametrize("change", [
    "UPDATE patients SET fetch_state='incomplete',fetch_reason='http_error' WHERE project_id=11",
    "UPDATE patients SET history_floor=0 WHERE project_id=11",
    "UPDATE patients SET coverage_ts=1780300000 WHERE project_id=11",  # 6月1日まで。保存済みの投稿は6月10日
    "UPDATE patients SET coverage_ts=NULL WHERE project_id=11",
    "UPDATE messages SET reply_count=1 WHERE message_id=1",
    "UPDATE messages SET posted_at_ts=NULL WHERE message_id=2"])
def test_a_recorded_gap_in_the_acquisition_is_always_shown(world, change):
    world.post(1)
    world.post(2)
    assert not world.read().has_gaps
    with world.store.db:
        world.store.db.execute(change)
    assert world.read().has_gaps


@pytest.mark.parametrize("message_id,state,payload,gap", [
    (0, "pending", '{"page":1}', False),  # 定期の確認の順番待ち
    (0, "done", '{"notify":true}', False),
    (0, "pending", '{"notify":true}', True),  # 既読化の後に届いた投稿の追いかけ取得
    (0, "failed", None, True),
    (99, "pending", '{"page":1}', True),  # 見えたのに手元に無い投稿
    (99, "failed", None, True),
    (1, "failed", None, False)])  # 追っていた投稿は、別の取得で手元に入った
def test_a_newest_side_walk_is_a_gap_only_when_posts_may_be_missing(world, message_id, state, payload, gap):
    world.post(1)
    with world.store.db:
        world.store.db.execute("INSERT INTO fetch_jobs(kind,project_id,message_id,state,payload) "
                               "VALUES('history_head',11,?,?,?)", (message_id, state, payload))
    assert world.read().has_gaps is gap


def test_posts_without_a_time_are_counted_not_listed(world):
    world.post(1)
    with world.store.db:
        world.store.db.execute("UPDATE messages SET posted_at_ts=NULL")
    found = world.read()
    assert found.posts == () and found.undated == 1
    refused("evidence_outside_period", context.pin_evidence, world.db, world.session(), world.source, 1)


def test_a_shared_facility_room_never_becomes_evidence_about_one_resident(world):
    resident = homecare_testkit.patient(world.db, world.actor, name="合成 次郎", kana="ゴウセイ ジロウ")["patient_id"]
    links.link(world.db, resident, 13, actor=world.actor, kind="facility_group")
    world.post(1, project=13, body="合成 次郎さんは変わりなし")
    opened = world.session(patient=resident)
    found = world.read(opened)
    assert found.posts == () and found.rooms == (rooms.RoomState(13, "patient_unconfirmed"),) and found.has_gaps
    refused("evidence_patient_unconfirmed", context.pin_evidence, world.db, opened, world.source, 1)


def test_another_patients_post_and_an_unlinked_rooms_post_are_refused(world):
    world.post(1, project=12)
    refused("evidence_other_patient", context.pin_evidence, world.db, world.session(), world.source, 1)
    links.unlink(world.db, world.other, 12, actor=world.actor, reason="合成")
    refused("evidence_room_unavailable", context.pin_evidence, world.db, world.session(), world.source, 1)
    refused("evidence_missing", context.pin_evidence, world.db, world.session(), world.source, 99)


def test_a_restricted_launch_reads_nothing_outside_its_rooms(world):
    world.post(1)
    opened = world.session()
    refused("project_not_allowed", world.read, opened, allowed=frozenset({12}))
    refused("project_not_allowed", context.pin_evidence, world.db, opened, world.source, 1, allowed=frozenset({12}))
    pinned = context.pin_evidence(world.db, opened, world.source, 1, now=NOW)
    assert "project_not_allowed" in context.inspect_session(
        world.db, pinned, [world.source], now=NOW, allowed=frozenset({12}))


def test_a_hidden_room_of_the_same_patient_is_only_counted(world):
    with world.store.db:
        world.store.db.execute("INSERT INTO patients(project_id,karte_id,project_type,patient_name,fetch_state,"
                               "history_floor,coverage_ts,is_archived) "
                               f"VALUES(21,7,'medical','合成 花子','complete',-1,{VERIFIED},0),"
                               f"(22,7,'patient','合成 花子','complete',-1,{VERIFIED},0)")
        world.store.db.execute("UPDATE patients SET is_archived=0")
    import homecare_mcs_import
    import patient_channels
    homecare_mcs_import.sync(world.db, patient_channels.rooms(world.store.db, None),
                             registry=homecare_testkit.REGISTRY, generation="synthetic")
    patient = links.patient_of(world.db, 21)
    world.post(1, project=21)
    world.post(2, project=22)
    opened = world.session(patient=patient)
    whole = world.read(opened)
    assert [post.message_id for post in whole.posts] == [1, 2] and not whole.has_gaps
    part = world.read(opened, allowed=frozenset({21}))
    assert [post.message_id for post in part.posts] == [1] and part.hidden_rooms == 1 and part.has_gaps
    assert [room.project_id for room in part.rooms] == [21]
    # 患者は範囲に届いていても、範囲の外の部屋の投稿は固定できない
    refused("project_not_allowed", context.pin_evidence, world.db, opened, world.source, 2, allowed=frozenset({21}))
    pinned = context.pin_evidence(world.db, opened, world.source, 2, now=NOW)
    assert context.inspect_session(world.db, pinned, [world.source], now=NOW, allowed=frozenset({21})) == (
        "project_not_allowed",)


def test_the_other_room_of_the_chart_is_shown_until_it_is_linked(world):
    with world.store.db:
        world.store.db.execute("UPDATE patients SET karte_id=7,is_archived=0 WHERE project_id=11")
        world.store.db.execute("INSERT INTO patients(project_id,karte_id,project_type,patient_name,is_archived) "
                               "VALUES(14,7,'medical','合成 花子',0)")
    world.post(1)
    world.post(2, project=14, body="合成 医療側の報告")
    found = world.read()
    assert [post.message_id for post in found.posts] == [1] and found.has_gaps
    assert found.rooms[1:] == (rooms.RoomState(14, "unlinked_pair"),)
    narrow = world.read(allowed=frozenset({11}))
    assert [room.project_id for room in narrow.rooms] == [11] and narrow.hidden_rooms == 1 and narrow.has_gaps


@pytest.mark.parametrize("archived,fetch_state", [(1, "complete"), (0, "forbidden")])
def test_a_closed_room_of_the_chart_is_unavailable_rather_than_waiting_for_a_link(world, archived, fetch_state):
    with world.store.db:
        world.store.db.execute("UPDATE patients SET karte_id=7,is_archived=0 WHERE project_id=11")
        world.store.db.execute("INSERT INTO patients(project_id,karte_id,project_type,patient_name,is_archived,fetch_state) "
                               "VALUES(14,7,'medical','合成 花子',?,?)", (archived, fetch_state))
    world.post(1)
    found = world.read()
    assert found.rooms[1:] == (rooms.RoomState(14, "unavailable"),) and found.has_gaps
    assert world.read(allowed=frozenset({11})).hidden_rooms == 1


def test_a_room_of_the_same_chart_linked_to_another_patient_is_not_offered_for_linking(world):
    with world.store.db:
        world.store.db.execute("UPDATE patients SET karte_id=7,is_archived=0 WHERE project_id=11")
        world.store.db.execute("UPDATE patients SET karte_id=7,is_archived=0,project_type='medical' WHERE project_id=12")
    world.post(1)
    world.post(2, project=12)
    found = world.read()
    assert 2 not in [post.message_id for post in found.posts] and found.has_gaps
    assert {room.project_id: room.state for room in found.rooms}[12] == "unavailable"


def test_attachments_are_counted_and_a_replacement_is_noticed(world):
    world.post(1, body="", files=("合成A.pdf",))
    post, = world.read().posts
    assert (post.text, post.attachments, post.attachments_missing) == ("", 1, 1) and world.read().has_gaps
    pinned = rooms.pin_post(world.db, world.session(), world.source, post, now=NOW)
    with world.store.db:
        world.store.db.execute("UPDATE attachments SET state='downloaded'")
    assert world.read().posts[0].attachments_missing == 0 and not world.read().has_gaps
    assert context.inspect_session(world.db, pinned, [world.source], now=NOW) == ()  # 取得が進んだだけ
    world.post(1, body="", files=("合成B.pdf",))
    assert context.inspect_session(world.db, pinned, [world.source], now=NOW) == ("evidence_corrected",)
    refused("evidence_corrected", rooms.pin_post, world.db, world.session(), world.source, post)


@pytest.mark.parametrize("change", ["DROP TABLE message_revisions", "ALTER TABLE patients DROP COLUMN coverage_ts"])
def test_an_old_snapshot_is_refused_with_a_fixed_code(world, change):
    world.post(1)
    pinned = context.pin_evidence(world.db, world.session(), world.source, 1, now=NOW)
    for trigger, in world.store.db.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall():
        world.store.db.execute(f"DROP TRIGGER {trigger}")
    world.store.db.execute(change)
    refused("source_snapshot_unsupported", world.read)
    assert context.inspect_session(world.db, pinned, [world.source], now=NOW) == ("source_snapshot_unsupported",)


def test_a_room_that_can_no_longer_be_read_keeps_its_state_visible(world):
    world.post(1)
    pinned = context.pin_evidence(world.db, world.session(), world.source, 1, now=NOW)
    with world.store.db:
        world.store.db.execute("UPDATE patients SET fetch_state='forbidden' WHERE project_id=11")
    found = world.read()
    assert found.posts == () and found.rooms == (rooms.RoomState(11, "unavailable"),) and found.has_gaps
    assert context.inspect_session(world.db, pinned, [world.source], now=NOW) == ("evidence_room_unavailable",)


def test_an_edit_or_a_deletion_after_reading_is_noticed(world):
    world.post(1, body="合成 血圧は落ち着いている")
    post, = world.read().posts
    pinned = rooms.pin_post(world.db, world.session(), world.source, post, now=NOW)
    assert context.inspect_session(world.db, pinned, [world.source], now=NOW) == ()
    world.post(1, body="合成 血圧は高め")
    assert context.revalidate_pin(world.db, world.source, pinned.pins[0]) == context.PIN_CORRECTED
    assert context.inspect_session(world.db, pinned, [world.source], now=NOW) == ("evidence_corrected",)
    refused("evidence_corrected", rooms.pin_post, world.db, world.session(), world.source, post)
    fresh, = world.read().posts
    assert fresh.revision == 2 and fresh.text == "合成 血圧は高め"
    world.post(1, body="", state="deleted")
    assert world.read().posts == ()
    assert context.inspect_session(world.db, pinned, [world.source], now=NOW) == ("evidence_missing",)


def test_evidence_that_moved_to_another_patient_fails_the_inspection(world):
    world.post(1)
    pinned = context.pin_evidence(world.db, world.session(), world.source, 1, now=NOW)
    links.unlink(world.db, world.pid, 11, actor=world.actor, reason="合成の取り違え")
    links.unlink(world.db, world.other, 12, actor=world.actor, reason="合成の取り違え")
    links.link(world.db, world.other, 11, actor=world.actor, reason="合成")
    assert context.inspect_session(world.db, pinned, [world.source], now=NOW) == (
        "link_changed", "evidence_other_patient")


def test_a_read_needs_a_period_and_never_leaves_the_sessions(world):
    world.post(1)
    plan = world.session("pharmacy.care_plan", period=None)
    refused("invalid_period", world.read, plan)
    refused("invalid_period", world.read, plan, period=("2026-06-30", "2026-06-01"))
    assert [post.message_id for post in world.read(plan, period=JUNE).posts] == [1]
    refused("evidence_outside_period", world.read, period=("2026-05-31", "2026-06-30"))
    assert world.read(period=("2026-06-11", "2026-06-12")).posts == ()


def test_a_cut_list_keeps_the_newest_and_says_so(world):
    for mid in (1, 2, 3):
        world.post(mid, at=f"0{mid}:00:00")
    found = world.read(limit=2)
    assert [post.message_id for post in found.posts] == [2, 3] and found.truncated and found.has_gaps
    whole = world.read(limit=3)
    assert len(whole.posts) == 3 and not whole.truncated
    refused("invalid_context", world.read, limit=rooms.POST_LIMIT + 1)
