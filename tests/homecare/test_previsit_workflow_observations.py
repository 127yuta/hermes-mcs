"""#585 E2。両症例の普段・確認時点・相違を、訪問前の表示から原文までたどる。"""
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import time
from unittest import TestCase
from unittest.mock import patch
import uuid

import homecare_api
import homecare_inference
import homecare_keypersons
import homecare_store
import homecare_visits
from inference_version import CURRENT_VERSION, VERSION_KEY
import ledger
from local_chat_vocabulary import ITEM_STATES, STATE_ITEMS, STATE_SOURCES
import mcs_contract
import mcs_view
import pharmacy_state_review
from state_review_testkit import REGISTRY, World, life_change, observation

CASES = json.loads((Path(__file__).resolve().parents[2] / "evaluation/previsit_workflows.json").read_text())["cases"]


@contextmanager
def _frozen(day):
    with patch.object(homecare_visits, "site_today", return_value=day), \
            patch.object(pharmacy_state_review, "datetime", wraps=datetime) as clock, \
            patch.object(homecare_inference, "ask", side_effect=AssertionError("推論停止中")) as ask:
        clock.now.return_value = datetime.fromisoformat(day + "T20:00+09:00")
        yield
        ask.assert_not_called()


def _brief(w):
    @contextmanager
    def sheet(projects):
        assert projects == [11]
        yield [{"project_id": 11, "patient_name": "合成", "project_type": 1, "karte_id": None}], (
            lambda channel, **params: {"snapshot": w.snapshot, "sections": []})

    params = dict(patient=w.patient, project=11, compare="visit", actor=w.actor)
    return homecare_api.read(w.db, "sheet-brief", params, registry=REGISTRY, allowed=w.allowed,
                             sheet_reader=sheet, care_events=w.reader)["data"]["state_comparison"]


def _schedule(w, check, family, future):
    homecare_keypersons.create(w.db, w.patient, {"name": family, "relation": "家族"}, actor=w.actor)
    info = homecare_api.read(w.db, "pharmacy/life-support", dict(patient=w.patient, day=future),
                             registry=REGISTRY, allowed=w.allowed)
    person, = [p for p in info["supporters"] if p["supporter"] == family]
    values = dict(patient_id=w.patient, starts_on=check, weekdays=list(range(7)), scene="other",
                  role="prepare", time_band="irregular", place="自宅", source="本人と" + family + "に確認", **person)
    body = dict(actor=w.actor, request_key=f"{int(time.time() * 1000)}-{uuid.uuid4().hex}", values=values,
                revision=info["revision"], expected_version=0)
    w.rule = homecare_api.write(w.db, "pharmacy/life-rule.save", body, registry=REGISTRY, allowed=w.allowed,
                               actor_context={"staff_id": w.actor, "auth_method": "session"})["record"]
    return life_change(w, "change", status="planned", day=future)


def _report(mid, day, text, profession, *, item="nutrition", kind="direct", received=None):
    stamp = datetime.fromisoformat((received or day) + "T18:00+09:00").timestamp()
    return dict(observation(mid, day, text, item=item, source_kind=kind), label=STATE_ITEMS[item],
                profession=profession, source_label=STATE_SOURCES[kind], recorded_at=stamp, acquired_at=stamp)


def _usual_and_freshness(db, code, meal, scene, usual, portion, family):
    case = CASES[code]
    source = {k.split("-", 1)[1]: v for k, v in case["sources"].items()}
    days = [(date.fromisoformat(source["usual"][:10]) + timedelta(days=i)).isoformat() for i in range(3)]
    discharge, check, copied = (source[k][:10] for k in ("discharge", "check", "copy"))
    future = source["future"].split("。")[1][:10]
    w = World(db)
    assert meal + "全体" in source["usual"] and usual + "割" in source["usual"] and family in source["check"]
    # The frozen description covers three distinct meals. A later copy is not a fourth observation.
    w.posts = [_report(i, day, f"{day} 病院食の{meal}全体を{usual}割摂取", "看護師") for i, day in enumerate(days, 1)]
    with _frozen(days[-1]):
        for i, day in enumerate(days, 1):
            w.confirm(i, day, usual, target=meal, scene=scene, place="病棟", informant="病棟看護師",
                      role="none", denominator="配膳量全体", condition="病院食")
        data = w.read()
        group, = data["baselines"]
        refs = [dict(key=r["key"], version=r["version"]) for r in data["items"]]
        w.write(group, "baseline", "selected", dict(starts_on=days[0], ends_on="", observations=refs), "病棟での3日間")
        active = w.read()["baselines"][0]["active"]
        assert active["scope"]["count"] == 3 and active["scope"]["basis"] == {"low": usual, "high": usual, "unit": "割"}
    with _frozen(case["day"]):
        homecare_api.write(db, "pharmacy/discharge.save", dict(actor=w.actor, expected_version=0, values=dict(
            patient_id=w.patient, hospital="合成病院", discharged_on=discharge, received_on=discharge,
            document=source["discharge"], document_version=1)),
            registry=REGISTRY, allowed=w.allowed, actor_context={"staff_id": w.actor, "auth_method": "session"})
        w.posts.append(_report(4, check, source["meal"], "家族", kind="hearsay"))
        w.confirm(4, check, portion, method="family", target=meal, scene=scene, role="none", informant=family,
                  denominator="主食のみ", condition="自宅の食事")
        w.posts.append(_report(5, check, source["check"], "薬剤師", item="medication"))
        w.confirm(5, check, family, method="self", informant="本人と" + family, target="薬の管理者", scene="other",
                  role="prepare", scale="", unit="", denominator="", condition="在宅")
        before = db.total_changes
        assert source["copy"] not in str(w.read())
        assert not w.read()["reviews"] and db.total_changes == before
        acquired = datetime.fromisoformat(copied + "T18:00+09:00").timestamp()
        w.posts.append(_report(6, days[-1], source["copy"], "看護師", kind="quoted", received=copied))
        notice = _report(7, future, source["future"], "家族", item="medication", kind="hearsay", received=copied)
        w.posts.append(dict(notice, state="plan", state_label=ITEM_STATES["plan"]))
        planned = _schedule(w, check, family, future)
        before = db.total_changes
        brief = _brief(w)
        data = w.read()
        rows = {r["source"]["message_id"]: r for r in data["items"]}
        change, = [r for r in brief["changes"] if r["item"] == "nutrition"]
        assert change["comparison"] == "not_comparable" and "退院" in change["reason"] and change["delta"] is None
        assert change["current"] == rows[4]["key"] and change["day"] == check
        assert rows[4]["source_kind"] == "hearsay" and rows[4]["confirmation"]["informant"] == family
        assert rows[4]["confirmation"]["denominator"] == "主食のみ" and rows[4]["confirmation"]["value"] == portion
        assert rows[6]["source_kind"] == "quoted" and rows[6]["confirmation"] is None
        assert rows[6]["observed_day"] == days[-1] and rows[6]["acquired_at"] == acquired
        review, = brief["reviews"]
        assert review["planned"] and review["status"] == "future" and review["day"] == future
        assert review["rows"] == [rows[5]["key"]] and not rows[5].get("recheck")
        confirmed = rows[5]["confirmation"]
        assert (confirmed["observed_at"], confirmed["actor"], confirmed["value"]) == (check, w.actor, family)
        current, = homecare_api.read(db, "pharmacy/life-support", dict(patient=w.patient, day=case["day"]),
                                     registry=REGISTRY, allowed=w.allowed)["items"]
        assert current["supporter"] == family and not current["changed"]
        assert rows[7]["state"] == "plan" and rows[7]["confirmation"] is None
        for mid in (4, 5, 6, 7):
            assert w.read(detail=rows[mid]["key"])["original"]["body_text"] == rows[mid]["text"]
        w.allowed = set()
        with TestCase().assertRaisesRegex(ValueError, "project_not_allowed"):
            w.read(detail=rows[6]["key"])
        assert db.total_changes == before
        w.allowed = {11}
        life_change(w, "change", day=future, existing=planned, status="cancelled")
        assert not _brief(w)["reviews"]


def test_a_lunch_before_and_after_discharge(db):
    _usual_and_freshness(db, "A", "昼食", "lunch", "8", "5", "長女")


def test_b_breakfast_before_and_after_discharge(db):
    _usual_and_freshness(db, "B", "朝食", "breakfast", "9", "3", "長男")


def _capture(store, mid, text, staff, posted, acquired):
    post = mcs_contract.Message(message_id=mid, project_id=11, parent_id=None, sender_id=mid, sender_name=staff,
                                sender_type="user", profession=staff, organization="", posted_at=posted,
                                body_html=text, body_state="full", is_unread=False, reply_count=0)
    with patch.object(time, "time", return_value=datetime.fromisoformat(acquired).timestamp()):
        store.save_messages([post])
    # Seed only the published extraction. The undated fragment requires checking the original before recording a time.
    quote = text.split("。")[1]
    context = [dict(category="observations", text=quote, evidence=quote, subject="patient", details=[])]
    digest, = store.db.execute("SELECT content_hash FROM messages WHERE message_id=?", (mid,)).fetchone()
    store.artifact_add("extract_v1", json.dumps(dict(patient_context=context)), project_id=11, message_id=mid,
                       meta={"hash": digest, VERSION_KEY: CURRENT_VERSION})
    return post


@contextmanager
def _published(w, path):
    snapshot = ledger.publish_snapshot(str(path), str(path.parent / "snapshots"))
    with closing(mcs_view.View(snapshot)) as view:
        def read(patient, reader, **params):
            assert patient == w.patient
            return reader(view, tuple(w.allowed), cfg={}, **params)

        w.reader.patient_read = read
        w.snapshot = view.meta
        yield view


def _pain(db, tmp_path, code, side):
    case = CASES[code]
    nurse, care, later = [case["sources"][key] for key in case["key"]["09"]["evidence"]]
    day = nurse[:10]
    morning, afternoon = day + "T09:00", day + "T16:00"
    arrival = case["day"] + "T07:30+09:00"
    w = World(db)
    path = tmp_path / "ledger.db"

    def confirm(mid, when, value):
        w.confirm(mid, when, value, method="self", informant="本人", target=side + "の痛み", scene="daytime",
                  role="none", condition="安静時", unit="", scale="有無", denominator="")

    with _frozen(case["day"]), closing(ledger.Ledger(str(path))) as store:
        store.ensure_patient(11)
        for mid, text, when in ((1, nurse, morning), (3, later, afternoon)):
            _capture(store, mid, text, "看護師", when + ":00+09:00", when + ":00+09:00")
        with _published(w, path):
            before = db.total_changes
            rows = w.read()["items"]
            assert {r["source"]["message_id"] for r in rows} == {1, 3}
            assert all(r["observed_day"] is None and not r["confirmation"] for r in rows)
            assert not _brief(w)["pairs"] and db.total_changes == before
            confirm(1, morning, "あり")
            confirm(3, afternoon, "なし")
            pair, = w.read()["pairs"]
            assert pair["relation"] == "other_time" and not pair["pending"]
        delayed = _capture(store, 2, care, "介護職", morning + ":00+09:00", arrival)
        with _published(w, path) as view:
            before = db.total_changes
            rows = {r["source"]["message_id"]: r for r in w.read()["items"]}
            assert rows[2]["acquired_at"] == datetime.fromisoformat(arrival).timestamp()
            assert rows[2]["observed_day"] is rows[2]["confirmation"] is None
            assert w.read(detail=rows[2]["key"])["original"]["body_text"] == care
            assert not _brief(w)["pairs"] and db.total_changes == before
            confirm(2, morning, "なし")
            before = db.total_changes, view.db.total_changes
            pair, = _brief(w)["pairs"]
            assert pair["pending"] and pair["relation"] == "conflict"
            assert set(pair["rows"]) == {rows[mid]["key"] for mid in (1, 2)}
            final = w.read()
            assert any(p["relation"] == "other_time" and rows[3]["key"] in p["rows"] for p in final["pairs"])
            cited = {r["profession"]: r for r in final["items"] if r["key"] in pair["rows"]}
            for staff, text, value in (("看護師", nurse, "あり"), ("介護職", care, "なし")):
                row = cited[staff]
                verified = row["confirmation"]
                assert (verified["observed_at"], verified["value"], verified["informant"]) == (morning, value, "本人")
                assert w.read(detail=row["key"])["original"]["body_text"] == text
            w.allowed = set()
            with TestCase().assertRaisesRegex(ValueError, "project_not_allowed"):
                w.read(detail=rows[2]["key"])
            assert (db.total_changes, view.db.total_changes) == before
        w.allowed = {11}
        store.save_messages([replace(delayed, body_state="deleted", body_html="")])
        with _published(w, path) as view:
            before = db.total_changes, view.db.total_changes
            with TestCase().assertRaises(homecare_store.Conflict):
                w.read(detail=rows[2]["key"])
            assert {r["source"]["message_id"] for r in w.read()["items"]} == {1, 3}
            assert w.read(detail=rows[1]["key"])["original"]["body_text"] == nurse
            assert (db.total_changes, view.db.total_changes) == before


def test_a_left_hand_in_the_same_setting(db, tmp_path):
    _pain(db, tmp_path, "A", "左手")


def test_b_right_hand_in_the_same_setting(db, tmp_path):
    _pain(db, tmp_path, "B", "右手")
