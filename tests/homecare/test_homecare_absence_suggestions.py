"""個人部屋の投稿からの入院・退院・退去の候補（#568） — 完全合成。"""
import hashlib
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

import homecare_absence_suggestions as absence_suggestions
import homecare_api
import homecare_facilities
import homecare_links
import homecare_store
import homecare_suggestions as suggestions
import homecare_testkit
import inference_dependency_loss
import ledger
import local_chat_homecare
from extract_testkit import _ledger, _message
from homecare_testkit import REGISTRY

ROOM, DAY, UPTO = 101, "2026-12-10", "2026-12-12"


class Room:
    """The synthetic answer of the MCS-side reader: posts of the patient's own room, and their present hashes."""

    def __init__(self, *posts, state="ok"):
        self.posts, self.state, self.asked, self.hashes = posts, state, [], {post["id"]: post["content_hash"] for post in posts}

    def read(self, rooms, since, until):
        self.asked.append((dict(rooms), since, until))
        return {pid: {"state": self.state, "posts": list(self.posts)} for pid in rooms}

    def content_hash(self, project, message):
        return self.hashes.get(message) if project == ROOM else None

    def content_hashes(self, posts):
        return {post: self.hashes[post[1]] for post in posts if post[0] == ROOM and post[1] in self.hashes}


def _event(quote, kind="admission", **axes):
    return {"kind": kind, "subject": "patient", "status": "current", "negated": False, "unverified": False,
            "event_day": None, "event_type": None, "quote": quote, **axes}


def _post(mid, *events, text="", own=False, day=DAY):
    return {"id": mid, "project_id": ROOM, "date": day, "content_hash": f"{mid:064x}", "own_office": own,
            "text": text or "".join(event["quote"] for event in events), "events": list(events)}


@pytest.fixture
def world(db):
    actor, pid = homecare_testkit.staff_and_patient(db)
    homecare_links.link(db, pid, ROOM, actor=actor)
    return db, actor, pid


def _write(world, op, room=None, *, allowed=None, **body):
    db, actor, _ = world
    return homecare_api.write(db, op, {"actor": actor, **body}, registry=REGISTRY, allowed=allowed, mcs_patients=list,
                              room_posts=lambda *a: {"state": "ok", "posts": []}, care_events=room)


def _generate(world, *posts, **room):
    source = Room(*posts, **room)
    return _write(world, "visit-suggestions.generate", source, upto_day=UPTO)["absences"], source


def _items(db, room=None):
    return homecare_api.read(db, "suggestions", {}, registry=REGISTRY, mcs_patients=list, care_events=room)["items"]


def _accept(world, item, room, **body):
    return _write(world, "suggestion.accept", room, id=item["suggestion_id"], expected_version=item["version"], **body)


def _absences(db):
    return [dict(row) for row in db.execute("SELECT * FROM patient_absences ORDER BY absence_id")]


def _hospital(world, started_on="2026-12-01"):
    db, _, pid = world
    return _write(world, "absence.start", values={"patient_id": pid, "kind": "hospital", "started_on": started_on})["record"]


@pytest.mark.parametrize("event", [
    _event("母が入院しました。", subject="family"),
    _event("入院しませんでした。", negated=True),
    _event("入院しました。", unverified=True),
    _event("熱が続けば入院します。", status="conditional"),
    _event("入院しました。", status="unknown"),
    _event("以前入院していました。", status="past"),
    _event("本人は昨年に入院しました。"),
    _event("本人は2024年3月に入院しました。"),
    _event("本人は9月1日に入院しました。"),
    _event("本人は2026年10月1日に入院しました。", event_day="2026-10-01"),
    _event("入院時カンファレンスを実施しました。"),
    _event("入院しました。", event_type="pre_discharge_conference"),
    _event("転院しました。", kind="transfer"),
], ids=lambda event: f"{event['quote']}{event['subject']}-{event['status']}")
def test_nothing_is_offered_for_what_is_not_the_patients_own_recent_admission(world, event):
    counts, _ = _generate(world, _post(1, event))
    assert counts == {"made": 0, "examined": 1, "missing": 0}
    assert not _items(world[0])


@pytest.mark.parametrize("quote", ["退院前カンファレンスを実施しました。", "退院時共同指導を実施しました。", "施設を退所しました。"])
def test_a_conference_or_a_facility_leave_does_not_end_a_hospital_stay(world, quote):
    _hospital(world)
    assert _generate(world, _post(1, _event(quote, "discharge")))[0]["made"] == 0


def test_a_post_of_the_own_office_is_left_out_but_an_unknown_sender_is_not(world):
    event = _event("本人は本日入院しました。")
    assert _generate(world, _post(1, event, own=True))[0]["made"] == 0
    assert _generate(world, _post(2, event, own=None))[0]["made"] == 1


def test_a_shared_room_and_a_room_of_two_patients_are_never_read(world):
    db, actor, pid = world
    homecare_links.unlink(db, pid, ROOM, actor=actor)
    homecare_links.link(db, pid, ROOM, actor=actor, kind="facility_group")
    counts, room = _generate(world, _post(1, _event("本人は本日入院しました。")))
    assert counts == {"made": 0, "examined": 0, "missing": 0} and room.asked[0][0] == {}
    homecare_links.unlink(db, pid, ROOM, actor=actor)
    other = homecare_testkit.patient(db, actor)["patient_id"]
    for patient in (pid, other):
        db.execute("INSERT INTO patient_mcs_links(patient_id,project_id,action,actor_staff_id,at) VALUES(?,?,'link',?,0)",
                   (patient, ROOM, actor))
    counts, room = _generate(world, _post(1, _event("本人は本日入院しました。")))
    assert counts["made"] == 0 and room.asked[0][0] == {}


def test_an_admission_is_adopted_through_the_audited_absence_write(world):
    db, actor, pid = world
    counts, room = _generate(world, _post(7, _event("本人は2026年12月9日に入院しました。", event_day="2026-12-09")))
    assert counts["made"] == 1 and not _absences(db), "a candidate never changes the ledger"
    item, = _items(db)
    assert item["kind"] == suggestions.ABSENCE_START and item["source_current"] is True
    assert item["payload"]["body"]["values"] == {"patient_id": pid, "kind": "hospital", "started_on": "2026-12-09"}
    assert "入院しました" not in json.dumps(item["evidence"], ensure_ascii=False)
    _accept(world, item, room)
    row, = _absences(db)
    assert (row["patient_id"], row["kind"], row["started_on"], row["ended_on"]) == (pid, "hospital", "2026-12-09", None)
    assert db.execute("SELECT count(*) FROM audit_events WHERE kind='absence.start'").fetchone()[0] == 1
    assert _generate(world, _post(8, _event("本人は現在入院中です。")))[0]["made"] == 0, "the ledger already says so"


def test_an_undated_admission_never_takes_the_day_of_the_post(world):
    db, _, pid = world
    _, room = _generate(world, _post(7, _event("本人は本日入院しました。")))
    item, = _items(db)
    assert "started_on" not in item["payload"]["body"]["values"] and item["evidence"]["event_day"] is None
    with pytest.raises(ValueError, match="invalid_fields"):
        _accept(world, item, room)
    _accept(world, item, room, overrides={"values": {"patient_id": pid, "kind": "overnight", "started_on": "2026-12-10"}})
    assert [(row["kind"], row["started_on"]) for row in _absences(db)] == [("overnight", "2026-12-10")]


def test_an_adoption_cannot_be_pointed_at_another_patient(world):
    db, actor, _ = world
    other = homecare_testkit.patient(db, actor)["patient_id"]
    _, room = _generate(world, _post(7, _event("本人は本日入院しました。")))
    item, = _items(db)
    with pytest.raises(ValueError, match="invalid_fields"):
        _accept(world, item, room, overrides={"values": {"patient_id": other, "kind": "hospital", "started_on": DAY}})
    assert not _absences(db)


@pytest.mark.parametrize("change", ["edited", "deleted", "no reader", "unlinked"])
def test_an_adoption_stops_when_the_post_is_no_longer_the_one_read(world, change):
    db, actor, pid = world
    _, room = _generate(world, _post(7, _event("本人は2026年12月9日に入院しました。", event_day="2026-12-09")))
    item, = _items(db)
    if change == "edited":
        room.hashes[7] = "f" * 64
    elif change == "deleted":
        room.hashes.clear()
    elif change == "unlinked":
        homecare_links.unlink(db, pid, ROOM, actor=actor)
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        _accept(world, item, None if change == "no reader" else room)
    assert not _absences(db) and _items(db)[0]["status"] == "pending"


def test_the_list_names_a_candidate_whose_post_was_edited_or_cannot_be_read(world):
    db, _, _ = world
    _, room = _generate(world, _post(7, _event("本人は2026年12月9日に入院しました。", event_day="2026-12-09")))
    assert "post_state" not in _items(db, room)[0]
    room.hashes[7] = "f" * 64
    assert _items(db, room)[0]["post_state"] == "changed"
    room.hashes.clear()
    assert _items(db, room)[0]["post_state"] == "unreadable", "a post that cannot be read is not called edited"
    assert _items(db)[0]["post_state"] == "unreadable", "adoption refuses without a reader too"


def test_an_adoption_stops_when_the_room_came_to_be_shared_by_two_patients(world):
    db, actor, _ = world
    _, room = _generate(world, _post(7, _event("本人は2026年12月9日に入院しました。", event_day="2026-12-09")))
    other = homecare_testkit.patient(db, actor)["patient_id"]
    db.execute("INSERT INTO patient_mcs_links(patient_id,project_id,action,actor_staff_id,at) VALUES(?,?,'link',?,0)",
               (other, ROOM, actor))
    item, = _items(db)
    assert item["source_current"] is False
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        _accept(world, item, room)
    assert not _absences(db)


@pytest.mark.parametrize("op", [["x"], {"x": 1}, 1, None])
def test_a_proposal_with_an_unusable_op_does_not_break_the_list(world, op):
    db, actor, pid = world
    with homecare_store.transaction(db):
        suggestions.propose_tx(db, "synthetic", pid, {"op": op, "body": {}}, {}, "synthetic-odd-op", actor=actor)
    assert [item["payload"]["op"] for item in _items(db)] == [op]


def test_a_discharge_ends_only_the_period_and_version_it_was_made_from(world):
    db, _, _ = world
    event = _event("本人は2026年12月10日に退院しました。", "discharge", event_day="2026-12-10")
    assert _generate(world, _post(1, event))[0]["made"] == 0, "nobody is in hospital"
    row = _hospital(world)
    _, room = _generate(world, _post(1, event))
    item, = _items(db)
    assert item["kind"] == suggestions.ABSENCE_END and item["absence"]["version"] == row["version"]
    for wrong in ({"id": row["absence_id"] + 1}, {"expected_version": 2}):
        with pytest.raises((homecare_store.Conflict, ValueError)):
            _accept(world, item, room, overrides=wrong)
    _accept(world, item, room, overrides={"ended_on": "2026-12-09"})
    assert _absences(db)[0]["ended_on"] == "2026-12-09"


def test_a_discharge_is_refused_after_the_period_was_corrected(world):
    db, _, _ = world
    row = _hospital(world)
    _, room = _generate(world, _post(1, _event("本人は2026年12月10日に退院しました。", "discharge", event_day="2026-12-10")))
    _write(world, "absence.update", id=row["absence_id"], expected_version=1, values={"note": "合成の訂正"})
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        _accept(world, _items(db)[0], room)
    assert _absences(db)[0]["ended_on"] is None


def test_a_plan_is_shown_but_can_never_become_a_period(world):
    db, actor, pid = world
    _, room = _generate(world, _post(3, _event("本人は12月20日に入院予定です。", status="planned")))
    item, = _items(db)
    assert item["kind"] == suggestions.ABSENCE_PLANNED and item["payload"] == {}
    values = {"patient_id": pid, "kind": "hospital", "started_on": DAY}
    with pytest.raises(ValueError, match="invalid_fields"):
        _accept(world, item, room, overrides={"values": values})
    with homecare_store.transaction(db):
        suggestions.propose_tx(db, suggestions.ABSENCE_PLANNED, pid, {"op": "absence.start", "body": {"values": values}},
                               item["evidence"], "synthetic-planned-write", actor=actor)
    forged = next(row for row in _items(db) if row["payload"])
    with pytest.raises(homecare_store.Conflict):
        _accept(world, forged, room)
    assert not _absences(db)


def test_a_rejected_candidate_is_not_offered_again(world):
    db, _, _ = world
    post = _post(7, _event("本人は本日入院しました。"))
    _generate(world, post)
    item, = _items(db)
    _write(world, "suggestion.reject", id=item["suggestion_id"], expected_version=1, reason="incorrect")
    assert _generate(world, post)[0]["made"] == 0 and not _items(db)


def _resident(world, started_on="2026-11-01", name="合成ホーム"):
    db, actor, pid = world
    home = homecare_facilities.create_facility(db, {"name": name, "kind_code": "group_home"}, actor=actor)
    return _write(world, "residency.start", values={"patient_id": pid, "facility_id": home["facility_id"],
                                                     "started_on": started_on})["record"]


@pytest.mark.parametrize("text,day", [
    ("本日、施設を退去されました。", None), ("2026年12月9日に退去しました。", "2026-12-09"), ("ご自宅へ転居となりました。", None),
    ("お世話になっております。\nご本人様は12月9日に合成ホームを退去され、ご自宅へ転居されました。よろしくお願いします。", None),
    ("本人が退去しましたので、ご報告いたします。", None), ("合成ホームから合成苑へ転居されました。", None),
    ("ひより苑を退去しました。", None), ("サービス付き高齢者向け住宅を退去しました。", None), ("合成荘を退去しました。", None),
    ("合成荘を退去し、市営住宅へ転居されました。", None),
    ("合成ホームを退去されました。合成苑へ転居されました。", None), ("合成苑へ転居されました。合成ホームを退去されました。", None)])
def test_a_plain_report_of_a_move_offers_the_end_of_the_stay(world, text, day):
    db, _, _ = world
    stay = _resident(world)
    counts, room = _generate(world, _post(5, text=text))
    assert counts["made"] == 1
    item, = _items(db)
    assert item["kind"] == suggestions.RESIDENCY_END and item["residency"]["residency_id"] == stay["residency_id"]
    assert item["evidence"]["event_day"] == day
    _accept(world, item, room, overrides={"ended_on": "2026-12-09"})
    assert db.execute("SELECT ended_on FROM patient_residencies").fetchone()[0] == "2026-12-09"


@pytest.mark.parametrize("name,text,made", [
    ("合成ホーム", "合成ホームから合成苑へ転居されました。", 1), ("合成 ホーム", "合成ホームから施設へ転居されました。", 1),
    ("合成苑", "合成ホームから合成苑へ転居されました。", 0), ("合成苑", "合成ホームを退去されました。合成苑へ転居されました。", 0),
    ("合成苑", "合成ホームから施設へ転居されました。", 0), ("合成苑", "合成ホームから合成園へ転居し、合成苑へ転居されました。", 0),
    # The report leaves open which of the two homes the recorded stay is in.
    ("合成ホーム", "サービス付き高齢者向け住宅から施設へ転居されました。", 0), ("合成ホーム", "施設から合成苑へ転居されました。", 0)])
def test_a_move_between_facilities_ends_only_the_stay_that_was_left(world, name, text, made):
    db, _, _ = world
    _resident(world, started_on="2026-12-09", name=name)
    assert _generate(world, _post(5, text=text))[0]["made"] == made == len(_items(db))


@pytest.mark.parametrize("text", [
    "退去の予定です。", "退去していません。", "長男が転居しました。", "退去しました。ご家族より連絡がありました。", "退去しましたら連絡します。",
    "隣の方が退去しました。", "昨年に転居しました。", "2020年3月1日に退去しました。", "退去について検討しています。", "転居先を確認しました。",
    "奥様が施設を退去されました。", "ご主人が退去されました。", "旦那さんが転居しました。", "同室の方が退去されました。",
    "ケアマネが転居しました。", "主治医が転居されました", "退去されたか確認中です。", "先月退去された方の件", "合成様が退去されました。",
    "合成さんと施設を退去しました。", "奥様の件です。施設を退去されました。", "ケアマネについてです。転居されました。",
    "退去しました。友達が転居しました。", "退去しましたが戻りました。",
    "ご自宅から施設へ転居されました。", "12月5日に施設へ転居されました。", "本日、合成ホームへ転居されました。",
    "2階居室から1階居室へ転居されました。", "居室を転居しました。", "病院を退去しました。",
    "ご自宅を退去し、施設へ転居されました。", "退去し、1階居室へ転居されました。", "本日転居されました。",
    "市営住宅から合成ホームへ転居されました。", "県営住宅を退去し、施設へ転居されました。", "合成荘から施設へ転居されました。",
    "集合住宅より合成ホームに転居しました。", "公営住宅から施設へ転居されました。", "市営住宅を退去し、合成ホームへ転居されました。",
    "市営住宅を退去しました。", "市営住宅を退去しました。合成ホームへ転居されました。", "合成荘を退去しました。合成ホームへ転居されました。",
    "合成ハウスから施設へ転居されました。", "マイホームから施設へ転居されました。", "退去し、合成ホームへ転居されました。",
    "退去されました。合成ホームへ転居されました。", "合成ホームを退去されました。1階居室へ転居されました。"])
def test_a_plan_a_denial_an_arrival_or_another_persons_move_offers_nothing(world, text):
    _resident(world)
    assert _generate(world, _post(5, text=text))[0]["made"] == 0


def test_a_move_without_a_recorded_stay_or_on_its_first_day_offers_nothing(world):
    post = _post(5, text="施設を退去されました。")
    assert _generate(world, post)[0]["made"] == 0
    _resident(world, started_on=DAY)
    assert _generate(world, post)[0]["made"] == 0


def test_an_unread_room_is_counted_and_a_missing_reader_is_not_a_zero(world):
    assert _generate(world, state="partial")[0] == {"made": 0, "examined": 1, "missing": 1}
    assert _write(world, "visit-suggestions.generate", upto_day=UPTO)["absences"] is None


@pytest.mark.parametrize("unlinked", [False, True])
def test_a_restricted_launch_reads_the_posts_outside_the_write_and_checks_the_scope_again(world, unlinked):
    db, actor, pid = world
    room, read, locked = Room(_post(1, _event("本人は本日入院しました。"))), Room.read, []

    def reading(*args):
        locked.append(db.in_transaction)
        found = read(room, *args)
        if unlinked:
            homecare_links.unlink(db, pid, ROOM, actor=actor)
        return found

    room.read = reading
    counts = _write(world, "visit-suggestions.generate", room, allowed={ROOM}, upto_day=UPTO)["absences"]
    assert locked == [False], "other staff can write while the posts are read"
    assert counts == {"made": int(not unlinked), "examined": int(not unlinked), "missing": 0}
    assert len(_items(db)) == int(not unlinked)


def test_the_period_is_bounded_and_ends_today(world):
    room = Room()
    _write(world, "visit-suggestions.generate", room, upto_day=UPTO, post_days=7)
    assert room.asked[0][1:] == ("2026-12-06", UPTO)
    for wrong in (0, absence_suggestions.MAX_POST_DAYS + 1, "7", True):
        with pytest.raises(ValueError, match="invalid_fields"):
            _write(world, "visit-suggestions.generate", room, upto_day=UPTO, post_days=wrong)


# --- the reader on a published snapshot ---------------------------------------------------------------------------

@pytest.fixture
def source(tmp_path, monkeypatch):
    import extract_llm
    import extract_llm_runner
    import extract_llm_source_contract
    import extract_llm_store
    monkeypatch.setattr(extract_llm.writer_lock, "updater_state", lambda: (False, 1))
    for module in (extract_llm, extract_llm_runner, extract_llm_source_contract):
        monkeypatch.setattr(module, "_WRITER_STATE", (False, 1))
    for module in (extract_llm, extract_llm_store):
        monkeypatch.setattr(module, "_rerender_cards", lambda *a, **k: None)
    (tmp_path / "mcs").mkdir()
    store = _ledger(tmp_path / "mcs")
    store.ensure_patient(ROOM)
    with store.db:
        store.db.execute("UPDATE patients SET fetch_state='complete',fetch_reason=NULL,history_floor=-1")

    def save(mid, body, *kinds, extracted=True, posted_at="2026-12-10T09:00:00+09:00", sender=None):
        message = _message(mid=mid, project_id=ROOM, body=body, posted_at=posted_at)
        store.save_messages([message if sender is None else replace(message, sender_id=sender)], project_id=ROOM)
        if not extracted:
            return
        row = dict(store.db.execute("SELECT * FROM messages WHERE message_id=?", (mid,)).fetchone())
        row["_source_binding"] = inference_dependency_loss.source_binding(store.db, ROOM, mid)
        row["_target"] = ("", extract_llm.resolved_model({}))
        integrity = {"validation": {"items_dropped": 0, "evidence_dropped": 0}, "completeness_chunks": 1,
                     "completeness": {"0": {"state": "hint_gaps_resolved", "remaining_hint_candidates": 0}}}
        records = [{"kind": kind, "subject": "unknown", "status": "unknown", "negated": None, "evidence": body,
                    "span": {"start": 0, "end": len(body)}} for kind in kinds]
        assert extract_llm._replace_current(store, row, json.dumps({"event_records": records}, ensure_ascii=False),
                                            integrity=integrity)

    published = []

    def publish():
        published.append(ledger.publish_snapshot(store.db.execute("PRAGMA database_list").fetchone()[2],
                                                 str(tmp_path / f"snapshot{len(published)}")))
        return published[-1]

    yield SimpleNamespace(save=save, publish=publish)
    store.close()


def _read(db, snapshot, **options):
    reader = local_chat_homecare.care_event_reader(db, snapshot, options.pop("allowed", None), **options)
    return reader, reader.read({1: [ROOM]}, "2026-12-01", UPTO)[1]


def test_the_reader_returns_verified_events_without_inference_and_the_present_hash(db, source, monkeypatch):
    import extract_llm
    import extract_llm_engine
    import extract_llm_runner
    for module in (extract_llm, extract_llm_engine, extract_llm_runner):
        monkeypatch.setattr(module, "_llm_call", lambda *a, **k: pytest.fail("inference was started"))
    body = "本人は2026年12月9日に入院しました。"
    source.save(1, "本人は落ち着いています。")
    source.save(2, body, "admission")
    source.save(3, "母が入院しました。", "admission")
    source.save(4, "本人は2026年11月1日に入院しました。", "admission", posted_at="2026-11-01T09:00:00+09:00")
    seen = []
    reader, room = _read(db, source.publish(), record_access=lambda project: seen.append(project) or True)
    assert room["state"] == "ok" and seen == [ROOM]
    assert [post["id"] for post in room["posts"]] == [2, 3], "only the posts of the period that name a stay"
    event, = room["posts"][0]["events"]
    assert (event["subject"], event["status"], event["event_day"], event["quote"]) == ("patient", "current", "2026-12-09", body)
    assert room["posts"][1]["events"][0]["subject"] == "family"
    assert reader.content_hash(ROOM, 2) == room["posts"][0]["content_hash"] == hashlib.sha256(body.encode()).hexdigest()
    source.save(2, body + "追記です。", extracted=False)
    reader, room = _read(db, source.publish())
    assert reader.content_hash(ROOM, 2) != hashlib.sha256(body.encode()).hexdigest()
    assert room["state"] == "partial", "an edited post that is not extracted yet is not 'nothing found'"


@pytest.mark.parametrize("roster, own", [((), {2: True, 3: False}), ((8,), {2: True, 3: True})])
def test_the_operators_own_post_is_known_even_without_a_roster(db, source, monkeypatch, roster, own):
    import self_identity
    monkeypatch.setattr(self_identity, "self_sender_id", lambda _db: 7)
    monkeypatch.setattr(self_identity, "own_sender_ids", lambda _db: frozenset(roster))
    for mid, sender in ((2, 7), (3, 8)):
        source.save(mid, "本人は本日入院しました。", "admission", sender=sender)
    room = _read(db, source.publish())[1]
    assert {post["id"]: post["own_office"] for post in room["posts"]} == own


def test_the_reader_keeps_to_the_scope_and_refuses_an_unrecorded_read(db, source, tmp_path):
    from access_log import AccessLogError
    source.save(2, "本人は本日入院しました。", "admission")
    snapshot = source.publish()
    reader, room = _read(db, snapshot, allowed={999})
    assert room == {"state": "missing", "posts": []} and reader.content_hash(ROOM, 2) is None
    assert set(_read(db, snapshot)[0].content_hashes([(ROOM, 2), (ROOM, 3), (999, 2)])) == {(ROOM, 2)}
    assert _read(db, tmp_path / "no-snapshot.db")[1] == {"state": "missing", "posts": []}
    with pytest.raises(AccessLogError):
        _read(db, snapshot, record_access=lambda project: False)
