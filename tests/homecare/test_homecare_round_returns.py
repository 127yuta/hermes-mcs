"""施設を出る前の戻る部屋の一覧（#1954）— 完全合成、一時台帳。"""
import homecare_api
import homecare_catalog
import homecare_records as records
import homecare_rounds

REGISTRY = homecare_catalog.registry(["pharmacy"])
DAY = "2026-11-24"
KIND = "pharmacy.home_visit"


def _write(db, op, body, actor):
    return homecare_api.write(db, op, {**body, "actor": actor}, registry=REGISTRY, allowed=None, mcs_patients=list)


def _staff(db, name="合成 薬剤師"):
    return records.create(db, "staff", {"name": name, "qualifications": ["pharmacy.pharmacist"]}, actor=None,
                          registry=REGISTRY)["staff_id"]


def _patient(db, actor, name):
    return records.create(db, "patient", {"name": name, "phone": "000-0000-0000"}, actor=actor,
                          registry=REGISTRY)["patient_id"]


def _round_of(db, actor, count=3, prefix="合成 入居"):
    facility = _write(db, "facility.create", {"values": {"name": "見本ホーム"}}, actor)["record"]["facility_id"]
    unit = _write(db, "facility-unit.create", {"values": {"facility_id": facility, "name": "北棟"}}, actor)["record"]["unit_id"]
    ids = []
    for n in range(1, count + 1):
        patient = _patient(db, actor, f"{prefix}{n}")
        _write(db, "residency.start", {"values": {"patient_id": patient, "facility_id": facility, "unit_id": unit,
                                                  "started_on": "2026-01-01", "round_order": n}}, actor)
        ids.append(patient)
    made = _write(db, "round.create", {"values": {"facility_id": facility, "unit_id": unit, "round_date": DAY,
                                                  "kind": KIND, "start_time": "10:00", "staff_id": actor}}, actor)["record"]
    return facility, unit, ids, made


def _pending(db, round_id):
    return homecare_rounds.pending_returns(db, REGISTRY, round_id, allowed=None)


def test_unvisited_absent_and_done_are_distinguished_in_room_order(db):
    actor = _staff(db)
    _facility, _unit, ids, made = _round_of(db, actor, 3)
    # resident 2 is absent that day
    _write(db, "absence.start", {"values": {"patient_id": ids[1], "kind": "hospital", "started_on": DAY}}, actor)
    pending = _pending(db, made["round_id"])
    assert pending["total"] == 3, "全部未訪問か不在なら3件"
    reasons = [item["reason"] for item in pending["items"]]
    assert reasons == ["unvisited", "absent", "unvisited"], "部屋順を保ち、不在は再訪判断待ちと区別"
    assert pending["items"][1]["absence_kind"] == "hospital"
    assert pending["incomplete"] is False, "薬局は根拠のhookを持つので欠測ではない"
    # complete resident 1's visit through the round
    children = homecare_rounds._members(db, [made["round_id"]])
    first = [c for c in children if c["patient_id"] == ids[0]][0]
    _write(db, "visit.update", {"id": first["visit_id"],
                                "values": {"status": "done", "staff_id": actor},
                                "expected_version": first["version"]}, actor)
    pending = _pending(db, made["round_id"])
    kinds = {item["patient_id"]: item["reason"] for item in pending["items"]}
    assert kinds[ids[0]] == "unrecorded", "実施済みだがepisodeが閉じていないので未記録"
    assert ids[1] in kinds and ids[2] in kinds


def test_closed_episode_leaves_the_return_list(db):
    import pharmacy_episodes as episodes
    actor = _staff(db)
    _f, _u, ids, made = _round_of(db, actor, 1)
    children = homecare_rounds._members(db, [made["round_id"]])
    first = children[0]
    row = episodes.create_episode(db, {"visit_id": first["visit_id"]}, actor=actor)
    for phase in ("departed", "onsite"):
        row = episodes.transition_episode(db, REGISTRY, row["episode_id"], phase, reason="合成の移動",
                                          expected_version=row["version"], actor=actor)
    _write(db, "visit.update", {"id": first["visit_id"], "values": {"status": "done", "staff_id": actor},
                                "expected_version": first["version"]}, actor)
    pending = _pending(db, made["round_id"])
    assert any(item["reason"] == "unrecorded" for item in pending["items"]), "episodeが途中なら未記録に残る"
    row = episodes.transition_episode(db, REGISTRY, row["episode_id"], "visit_finished", reason="合成の記録",
                                      expected_version=row["version"], actor=actor)
    pending = _pending(db, made["round_id"])
    assert pending["items"] == [], "記録まで終わった訪問は戻る対象に残らない"
    assert pending["total"] == 0


def test_unrecorded_stays_and_cancelled_never_appears(db):
    actor = _staff(db)
    _f, _u, ids, made = _round_of(db, actor, 2)
    children = homecare_rounds._members(db, [made["round_id"]])
    first = [c for c in children if c["patient_id"] == ids[0]][0]
    _write(db, "visit.update", {"id": first["visit_id"], "values": {"status": "done", "staff_id": actor},
                                "expected_version": first["version"]}, actor)
    pending = _pending(db, made["round_id"])
    unrecorded = [i for i in pending["items"] if i["patient_id"] == ids[0]]
    assert unrecorded, "episode未作成または未終了なら未記録に残る"
    # cancel the round's other visit: cancelled never appears
    second = [c for c in children if c["patient_id"] == ids[1]][0]
    _write(db, "visit.update", {"id": second["visit_id"], "values": {"status": "cancelled"},
                                "expected_version": second["version"]}, actor)
    pending = _pending(db, made["round_id"])
    assert all(item["patient_id"] != ids[1] for item in pending["items"]), "取消は戻る対象に出ない"
    assert pending["followups"] == []


def test_same_room_same_name_keep_both_rows(db):
    actor = _staff(db)
    facility = _write(db, "facility.create", {"values": {"name": "見本ホーム"}}, actor)["record"]["facility_id"]
    unit = _write(db, "facility-unit.create", {"values": {"facility_id": facility, "name": "北棟"}}, actor)["record"]["unit_id"]
    ids = []
    for n in (1, 2):
        patient = _patient(db, actor, "合成 同名")  # 同室同姓
        _write(db, "residency.start", {"values": {"patient_id": patient, "facility_id": facility, "unit_id": unit,
                                                  "started_on": "2026-01-01", "round_order": n, "room_label": "101"}}, actor)
        ids.append(patient)
    made = _write(db, "round.create", {"values": {"facility_id": facility, "unit_id": unit, "round_date": DAY,
                                                  "kind": KIND, "start_time": "10:00"}}, actor)["record"]
    pending = _pending(db, made["round_id"])
    rows = [item for item in pending["items"] if item["patient_name"] == "合成 同名"]
    assert len(rows) == 2, "同室同姓は2行とも残す（訪問ごとに区別）"
    assert len({row["visit_id"] for row in rows}) == 2
    assert all(row["room_label"] == "101" for row in rows)


def test_module_without_hook_marks_incomplete(db):
    class BareModule:
        class api:
            pass
    class BareRegistry:
        modules = [BareModule()]
    _staff(db)
    actor = db.execute("SELECT staff_id FROM staff").fetchone()[0]
    _f, _u, ids, made = _round_of(db, actor, 1)
    pending = homecare_rounds.pending_returns(db, BareRegistry(), made["round_id"], allowed=None)
    assert pending["incomplete"] is True, "hookのない構成では全員完了と見せない"
