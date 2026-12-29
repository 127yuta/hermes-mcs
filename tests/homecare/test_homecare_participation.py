"""Synthetic-only reads of patients whose MCS participation is missing or narrow."""
from contextlib import closing
from datetime import datetime, timedelta
import sqlite3
from unittest.mock import patch

import homecare_api
import homecare_catalog
import homecare_links as links
import homecare_modules
import homecare_participation
import homecare_records as records
import homecare_store
import homecare_testkit
import homecare_visits as visits

REGISTRY = homecare_catalog.registry(["pharmacy"])


def _staff(db):
    return records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
                          actor=None, registry=REGISTRY)["staff_id"]


def _patient(db, actor, name, kana, status="active"):
    return records.create(db, "patient", {"name": name, "kana": kana, "phone": "000-0000-0000", "status": status},
                          actor=actor, registry=REGISTRY)["patient_id"]


def _activity(project_id, professions, *, posts=5, fetch_state="complete", history_floor=-1, project_type="patient"):
    return {"project_id": project_id, "patient_name": f"合成MCS{project_id}", "project_type": project_type,
            "fetch_state": fetch_state, "history_floor": history_floor, "posts": posts,
            "professions": professions, "window_days": 30}


def test_participation_lists_unlinked_and_single_profession_patients_without_guessing(db):
    actor = _staff(db)
    unlinked_later = _patient(db, actor, "合成 未参加A", "ゴウセイ ミサンカA")
    unlinked_soon = _patient(db, actor, "合成 未参加B", "ゴウセイ ミサンカB")
    narrow = _patient(db, actor, "合成 偏り", "ゴウセイ カタヨリ")
    mixed = _patient(db, actor, "合成 多職種", "ゴウセイ タショクシュ")
    incomplete = _patient(db, actor, "合成 未取得", "ゴウセイ ミシュトク")
    shared = _patient(db, actor, "合成 共用", "ゴウセイ キョウヨウ")
    ended = _patient(db, actor, "合成 終了", "ゴウセイ シュウリョウ", status="ended")
    tomorrow = (datetime.strptime(visits.site_today(), "%Y-%m-%d") + timedelta(days=1)).date().isoformat()
    visits.create(db, REGISTRY, {"patient_id": unlinked_soon, "staff_id": actor, "kind": "pharmacy.home_visit",
                                 "visit_date": tomorrow, "start_time": "09:00"}, actor=actor)
    links.link(db, narrow, 11, actor=actor)
    links.link(db, mixed, 12, actor=actor)
    links.link(db, incomplete, 13, actor=actor)
    links.link(db, shared, 14, actor=actor, kind="facility_group")
    rows = [
        _activity(11, ["医師"], posts=7),
        _activity(12, ["医師", "薬剤師"], posts=8),
        _activity(13, ["医師"], fetch_state="incomplete", history_floor=None),
        _activity(14, ["医師"], project_type="group"),
    ]

    def read(allowed):
        return homecare_api.read(db, "participation", {}, registry=REGISTRY, allowed=allowed,
                                 mcs_activity=lambda project_ids: rows)

    with patch.object(visits, "next_planned", wraps=visits.next_planned) as planned:
        answer = read(None)
        for allowed in ({11}, set()):
            limited = read(allowed)
            assert limited["projects"] == sorted(allowed)
            assert [(r["patient_id"], r["next_visit"]) for r in limited["unlinked"]] == [
                (unlinked_later, None), (unlinked_soon, None)]
        planned.assert_called_once()

    assert [row["patient_id"] for row in answer["unlinked"]] == [unlinked_soon, unlinked_later]
    assert answer["unlinked"][0]["next_visit"]["visit_date"] == tomorrow
    assert ended not in [row["patient_id"] for row in answer["unlinked"]]
    assert answer["narrow"] == [{
        "patient_id": narrow, "name": "合成 偏り", "kana": "ゴウセイ カタヨリ",
        "project_id": 11, "profession": "医師", "posts": 7, "window_days": 30}]
    assert answer["unmeasured"] == {"out_of_scope": 0, "incomplete": 1, "no_posts": 0,
                                    "profession_unknown": 0, "shared_room": 1}
    assert answer["projects"] == [11, 12, 13]


def test_participation_does_not_call_zero_or_unknown_profession_posts_narrow(db):
    actor = _staff(db)
    silent = _patient(db, actor, "合成 記録なし", "ゴウセイ キロクナシ")
    unknown = _patient(db, actor, "合成 職種不明", "ゴウセイ ショクシュフメイ")
    missing = _patient(db, actor, "合成 範囲外", "ゴウセイ ハンイガイ")
    links.link(db, silent, 21, actor=actor)
    links.link(db, unknown, 22, actor=actor)
    links.link(db, missing, 23, actor=actor)
    rows = [_activity(21, [], posts=0), _activity(22, [], posts=4)]

    answer = homecare_api.read(db, "participation", {}, registry=REGISTRY, mcs_patients=lambda: [],
                               mcs_activity=lambda project_ids=None: rows)

    assert answer["narrow"] == []
    assert answer["unmeasured"] == {"out_of_scope": 1, "incomplete": 0, "no_posts": 1,
                                    "profession_unknown": 1, "shared_room": 0}


def test_participation_does_not_call_a_known_profession_beside_unknown_posts_narrow(db):
    actor = _staff(db)
    partly = _patient(db, actor, "合成 一部不明", "ゴウセイ イチブフメイ")
    joint = _patient(db, actor, "合成 複数職種", "ゴウセイ フクスウ")
    links.link(db, partly, 31, actor=actor)
    links.link(db, joint, 32, actor=actor)
    rows = [{**_activity(31, ["医師"], posts=2), "profession_unknown_posts": True},
            {**_activity(32, ["ケアマネジャー", "薬剤師"], posts=3), "profession_unknown_posts": False}]

    answer = homecare_api.read(db, "participation", {}, registry=REGISTRY, mcs_patients=lambda: [],
                               mcs_activity=lambda project_ids=None: rows)

    assert answer["narrow"] == []
    assert answer["unmeasured"] == {"out_of_scope": 0, "incomplete": 0, "no_posts": 0,
                                    "profession_unknown": 1, "shared_room": 0}
    assert answer["projects"] == [31, 32]


def test_participation_reads_reservations_once_and_tells_reviews_from_saved_holds(db):
    actor = _staff(db)
    paired = _patient(db, actor, "合成 二室", "ゴウセイ ニシツ")
    held = _patient(db, actor, "合成 保留", "ゴウセイ ホリュウ")
    review = _patient(db, actor, "合成 確認中", "ゴウセイ カクニンチュウ")
    _patient(db, actor, "合成 休止", "ゴウセイ キュウシ", status="suspended")
    links.link(db, review, 44, actor=actor)
    db.execute("INSERT INTO mcs_chart_reviews(karte_id,project_id) VALUES(74,44)")
    db.executemany("INSERT INTO mcs_patient_channels(project_id,karte_id,project_type,registered_patient_id,"
                   "created_at,hold_reason) VALUES(?,?,?,?,1,?)",
                   [(42, 72, "medical", paired, None), (41, 72, "patient", None, None),
                    (43, 73, "medical", held, "inactive")])

    def activity(*, project_ids):
        assert project_ids == [41, 42]
        return [_activity(project, ["医師"]) for project in project_ids]

    queries = []
    db.set_trace_callback(queries.append)
    try:
        answer = homecare_api.read(db, "participation", {}, registry=REGISTRY, mcs_activity=activity)
    finally:
        db.set_trace_callback(None)
    for source in ("FROM patient_mcs_actions", "FROM mcs_patient_channels a",
                   "FROM mcs_patient_channels WHERE hold_reason", "FROM mcs_chart_reviews"):
        assert sum(source in sql for sql in queries) == 1, source
    assert not any("FROM visits" in sql for sql in queries)
    assert answer["unlinked"] == []
    assert answer["unmeasured"] == {"out_of_scope": 1, "incomplete": 1, "no_posts": 0,
                                    "profession_unknown": 0, "shared_room": 0}
    assert answer["projects"] == [41, 42]
    row, = answer["narrow"]
    assert (row["patient_id"], row["project_id"], row["posts"]) == (paired, 42, 10)

    limited = homecare_api.read(db, "participation", {}, registry=REGISTRY, allowed={41}, mcs_activity=activity)
    assert limited["projects"] == [41] and limited["narrow"] == []
    # The two excluded rooms have different reasons. Their combined totals hide a mix-up.
    for project_id, incomplete in ((43, 1), (44, 0)):
        scoped = homecare_api.read(db, "participation", {}, registry=REGISTRY,
                                   allowed={project_id}, mcs_activity=activity)
        assert scoped["unmeasured"]["incomplete"] == incomplete


def test_participation_keeps_one_snapshot_and_reloads_links_and_activity_on_the_next_read(db, tmp_path, monkeypatch):
    actor = _staff(db)
    patient = _patient(db, actor, "合成 更新", "ゴウセイ コウシン")
    links.link(db, patient, 51, actor=actor)
    events = []

    def today():
        events.append("today")
        return "2026-01-01"

    monkeypatch.setattr(visits, "site_today", today)
    with closing(homecare_testkit.connect(tmp_path / "homecare.db")) as writer:
        def activity(*, project_ids):
            assert db.in_transaction
            events.append(project_ids)
            with homecare_store.transaction(writer):
                links.unlink(writer, patient, 51, actor=actor)
                writer.execute("UPDATE patients SET name='合成 更新後' WHERE patient_id=?", (patient,))
            return [_activity(51, ["医師"])]

        before = homecare_api.read(db, "participation", {}, registry=REGISTRY, mcs_activity=activity)
        after = homecare_api.read(db, "participation", {}, registry=REGISTRY, mcs_activity=activity)
    assert events == [[51], "today", "today"]
    assert before["narrow"][0]["patient_id"] == patient and before["unlinked"] == []
    assert after["unlinked"][0]["patient_id"] == patient and after["projects"] == []
    assert before["narrow"][0]["name"] == "合成 更新"
    assert after["unlinked"][0]["name"] == "合成 更新後"

    links.link(db, patient, 51, actor=actor)
    changed = homecare_api.read(db, "participation", {}, registry=REGISTRY,
                                mcs_activity=lambda project_ids: [{**_activity(51, ["医師"]), "on_hold": True}])
    assert changed["unlinked"] == changed["narrow"] == changed["projects"] == []
    assert changed["unmeasured"]["incomplete"] == 1


def test_participation_reads_pre_import_link_history_without_channel_tables():
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        db.row_factory = sqlite3.Row
        folder = homecare_modules.CORE.migrations
        assert folder is not None
        # 0041 is the last schema before automatic links and the patient_mcs_actions view.
        for path in sorted(folder.glob("*.sql")):
            if path.name >= "0042_":
                break
            db.executescript(path.read_text(encoding="utf-8"))
        actor = homecare_testkit.old_row(db, "staff", name="合成 職員")
        patient = homecare_testkit.old_row(db, "patients", name="合成 旧台帳")
        previous = homecare_testkit.old_row(db, "patients", name="合成 解除")
        links.link(db, patient, 61, actor=actor)
        links.link(db, previous, 62, actor=actor)
        links.unlink(db, previous, 62, actor=actor)
        db.execute("PRAGMA query_only=ON")
        assert homecare_participation.measured_project_ids(db) == [61]
        answer = homecare_api.read(db, "participation", {}, registry=REGISTRY,
                                   mcs_activity=lambda project_ids: [_activity(p, ["医師"]) for p in project_ids])
        assert [row["patient_id"] for row in answer["unlinked"]] == [previous]
        assert [row["patient_id"] for row in answer["narrow"]] == [patient]
        assert answer["projects"] == [61]
