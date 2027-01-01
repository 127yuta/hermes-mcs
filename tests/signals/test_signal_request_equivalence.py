"""Pin that the shared unanswered-request and inquiry detectors keep the pharmacy results (synthetic data only).

The ``original_*`` functions are the bodies before the occupation became an argument.
"""
import json

import pytest

import mcs_signals
import signal_detectors
import pharmacy_unanswered
import signal_policy
from addressee import own_target_words, target_sql
from inference_version import CURRENT_VERSION, VERSION_KEY
from mcs_queries import DAY_S
from medication_queries import JSON_OBJECT_SQL
from extraction_predicates import json_or_null
from ops_testkit import DAY, NOW, _msg
from self_identity import record_self_profile, self_sets
from signal_detector_testkit import _capture, _stamp, led as led
from signal_evidence_queries import (
    SharedReads,
    _engagement_checker,
    _member_sql,
    _request_rows,
    _self_author_pred,
    _self_post_pred,
    _self_reaction_response,
)

OWN = "合成薬局"
_key = signal_detectors._key


def original_pharmacist_request(db, now, th, sig_cfg, reads=None):
    orgs, profs, _targets = self_sets(sig_cfg, db)
    self_reaction = (isinstance(sig_cfg, dict)
                     and sig_cfg.get("self_reaction_response") is True)
    target = target_sql(f"json_extract({JSON_OBJECT_SQL},'$.to')",
                        own_target_words(sig_cfg, db))
    # Empty/不明 targets never count as own-office-addressed.
    rows = _request_rows(
        db, now - th["fyi_max_age_d"] * DAY_S,
        until=now - th["request_response_days"] * DAY_S,
        fields=f"json_extract({JSON_OBJECT_SQL},'$.action') AS act",
        where=target.sql, params=target.params,
        project_ids=reads.project_ids if reads is not None else None)
    groups = {}
    for pid, mid, ts, act in rows:
        groups.setdefault((pid, mid, ts), []).append(act)
    engaged = _engagement_checker(db, groups, profs, orgs)
    for (pid, mid, ts), acts in groups.items():
        if engaged(pid, mid, ts):
            continue
        if self_reaction and _self_reaction_response(db, mid):
            continue
        days = int((now - ts) / DAY_S)
        acts = [a for a in acts if isinstance(a, str) and a]
        if not acts:
            continue                 # an action-less request is too thin
        yield _key("pharmacist_request_unanswered", pid, mid), {
            "type": "pharmacist_request_unanswered", "project_id": pid,
            "evidence": {"message_ids": [mid], "request_actions": acts},
            "context": {"days_unanswered": days},
            "note": f"薬剤師宛の依頼・相談の言及（「{'」「'.join(acts)}」）"
                    f"から{th['request_response_days']}日以上経過し、記録上"
                    "の応答を確認できませんでした"}


def original_inquiry_replied(db, pid, mid, ts, orgs):
    other, other_params = _self_author_pred(orgs, "reply")
    return db.execute(
        "SELECT 1 FROM messages reply, messages m WHERE m.message_id=? "
        "AND reply.project_id=? AND reply.posted_at_ts>? "
        "AND reply.body_state IS NOT 'deleted' "
        # one profession element, so 歯科医師 is not a physician
        f"AND ({_member_sql('reply.profession')}>0 "
        "OR (reply.parent_id=COALESCE(m.parent_id,m.message_id) "
        "AND reply.sender_id IS NOT m.sender_id "
        "AND TRIM(COALESCE(reply.organization,''))<>''" + other + ")) LIMIT 1",
        (mid, pid, ts, "医師", *other_params)).fetchone() is not None


def original_pharmacist_inquiry(db, now, th, sig_cfg, reads=None):
    orgs, _, _ = self_sets(sig_cfg, db)
    if not orgs:
        return
    # The exact PHYSICIAN_TARGETS check below is the whole target filter;
    # own-office words are not consulted for outgoing inquiries.
    own, own_params = _self_post_pred((), orgs, "m")
    rows = _request_rows(
        db, now - th["fyi_max_age_d"] * DAY_S,
        until=now - th["request_response_days"] * DAY_S,
        fields=f"""json_extract({JSON_OBJECT_SQL},'$.to') AS target,
                   json_extract({JSON_OBJECT_SQL},'$.action') AS act,
                   json_extract({JSON_OBJECT_SQL},'$.evidence') AS quote,
                   json_extract({json_or_null('a.content')},'$.meds') AS meds""",
        where=own, params=own_params,
        project_ids=reads.project_ids if reads is not None else None)
    groups = {}
    for pid, mid, ts, target, act, quote, meds in rows:
        if not isinstance(target, str) or target.strip() not in pharmacy_unanswered.PHYSICIAN_TARGETS:
            continue
        if signal_detectors._medication_inquiry(act, quote, signal_detectors._med_names(meds)):
            groups.setdefault((pid, mid, ts), []).append(act)
    for (pid, mid, ts), acts in groups.items():
        acts = [a for a in acts if isinstance(a, str) and a]
        if not acts or original_inquiry_replied(db, pid, mid, ts, orgs):
            continue
        days = int((now - ts) / DAY_S)
        yield _key("pharmacist_inquiry_unanswered", pid, mid), {
            "type": "pharmacist_inquiry_unanswered", "project_id": pid,
            "evidence": {"message_ids": [mid], "request_actions": acts},
            "context": {"days_unanswered": days},
            "note": f"薬局から医師への照会・提案の言及（「{'」「'.join(acts)}」）から"
                    f"{th['request_response_days']}日以上経過し、記録上の返答を確認できませんでした"
                    "（電話・FAXなど記録外の返答は含みません。MCSの外で対応済みなら記録できます）"}


TARGETS = ("薬剤師", "薬局さま", "管理薬剤師", "看護師", "訪問看護ステーション", "医師", "主治医", " 往診医 ",
           "医療事務", "ケアマネ", "家族", "本人", "合成窓口", "", "不明", None)
ACTIONS = ("処方変更の提案", "訪問日の変更", "アセスの継続確認", "薬剤師の同席", "", None)
REPLIES = (None, {"prof": "看護師", "org": "合成訪看"}, {"prof": "医師", "org": "合成医院"},
           {"prof": "薬剤師", "org": OWN}, {"prof": "歯科医師", "org": ""})
CONFIGS = (
    None,
    {},
    {"self_organizations": [OWN]},
    {"self_organizations": [OWN], "self_professions": ["薬剤師"], "self_reaction_response": True},
    {"self_organizations": [OWN], "self_professions": ["管理薬剤師"], "request_targets": ["合成窓口"]},
    {"self_organizations": [OWN], "self_professions": ["看護師"]},
    {"self_organizations": [OWN], "self_professions": ["薬剤師", "看護師"]},
    {"self_organizations": [OWN], "self_professions": ["医療事務"]},
    {"self_organizations": [OWN], "self_professions": []},
    {"self_organizations": [], "self_professions": ["薬剤師"]},
)
PAIRS = ((mcs_signals._pharmacist_request, original_pharmacist_request),
         (mcs_signals._pharmacist_inquiry, original_pharmacist_inquiry))


def _seed(db):
    """Every target, action, reply, author and age in rooms of their own, plus the edge posts."""
    mid = 0

    def post(requests, *, org, age=5.0, reply=None, in_thread=True, meds=()):
        nonlocal mid
        mid += 1
        _msg(db, mid, pid=mid, ts=NOW - age * DAY, chash=f"h{mid}", body="合成の投稿です。",
             prof="薬剤師" if org == OWN else "看護師", org=org)
        db.execute("INSERT INTO artifacts(kind,message_id,content,meta) VALUES('extract_llm',?,?,?)",
                   (mid, json.dumps({"requests": requests, "meds": [{"name": name} for name in meds]}),
                    json.dumps({VERSION_KEY: CURRENT_VERSION, "hash": f"h{mid}"})))
        if reply is not None:
            _msg(db, 10000 + mid, pid=mid, ts=NOW - (age - 1) * DAY, chash=f"r{mid}",
                 parent=mid if in_thread else None, **reply)
            db.execute("UPDATE messages SET sender_id=2 WHERE message_id=?", (10000 + mid,))
        return mid

    for org in (OWN, "合成訪看"):
        for to in TARGETS:
            for action in ACTIONS:
                post([{"to": to, "action": action, "evidence": "合成の引用"}], org=org, meds=("アセス",))
        for to in ("薬剤師", "主治医", "看護師"):
            for reply in REPLIES:
                for in_thread in (True, False):
                    post([{"to": to, "action": "残薬の照会"}], org=org, reply=reply, in_thread=in_thread)
            for age in (0, 2.99, 3, 3.01, 13, 29, 45, 200):
                post([{"to": to, "action": "用量の照会"}], org=org, age=age)
        several = post([{"to": "薬剤師", "action": "一包化の相談"}, {"to": "医師", "action": "減薬の提案"},
                        {"to": "薬剤師", "action": "残薬の確認"}, {"to": "医師", "action": "頓服の照会"}], org=org)
        _capture(db, several, [_stamp("accepted", True)])
        deleted = post([{"to": "薬剤師", "action": "薬の確認"}, {"to": "医師", "action": "薬の確認"}], org=org)
        db.execute("UPDATE messages SET body_state='deleted' WHERE message_id=?", (deleted,))
        archived = post([{"to": "薬剤師", "action": "薬の確認"}, {"to": "医師", "action": "薬の確認"}], org=org)
        db.execute("UPDATE patients SET is_archived=1 WHERE project_id=?", (archived,))
    db.commit()
    return mid


def _dump(found):
    # unsorted: the yield order and the field order are part of the result
    return json.dumps(list(found), ensure_ascii=False)


@pytest.mark.parametrize("profile", [None, ["薬剤師"], ["看護師"], []])
def test_pharmacy_candidates_are_unchanged(led, profile):
    db = led.db
    last = _seed(db)
    if profile is not None:
        with db:
            record_self_profile(db, {"sender_id": 1, "name": "synthetic", "professions": profile,
                                     "organizations": [OWN], "stations": []})
    th = signal_policy.resolved_thresholds(db)
    for current, original in PAIRS:
        total = 0
        for cfg in CONFIGS:
            expected = list(original(db, NOW, th, cfg))
            total += len(expected)
            assert _dump(current(db, NOW, th, cfg)) == _dump(expected), (original.__name__, cfg)
            for rooms in ((), tuple(range(1, last, 3))):
                assert (_dump(current(db, NOW, th, cfg, SharedReads(db, NOW, th, project_ids=rooms)))
                        == _dump(original(db, NOW, th, cfg, SharedReads(db, NOW, th, project_ids=rooms))))
        assert total


def test_pharmacy_candidates_keep_their_type_and_wording(led):
    _msg(led.db, 1, ts=NOW - 5 * DAY, chash="h1", prof="看護師", org="合成訪看")
    _msg(led.db, 2, pid=2, ts=NOW - 5 * DAY, chash="h2", prof="薬剤師", org=OWN)
    for mid, to in ((1, "薬剤師"), (2, "医師")):
        led.db.execute("INSERT INTO artifacts(kind,message_id,content,meta) VALUES('extract_llm',?,?,?)",
                       (mid, json.dumps({"requests": [{"to": to, "action": "残薬の確認"}]}),
                        json.dumps({VERSION_KEY: CURRENT_VERSION, "hash": f"h{mid}"})))
    led.db.commit()
    th, cfg = signal_policy.resolved_thresholds(led.db), {"self_organizations": [OWN]}
    [request] = mcs_signals._pharmacist_request(led.db, NOW, th, cfg)
    [inquiry] = mcs_signals._pharmacist_inquiry(led.db, NOW, th, cfg)
    assert request == ("pharmacist_request_unanswered:1:1", {
        "type": "pharmacist_request_unanswered", "project_id": 1,
        "evidence": {"message_ids": [1], "request_actions": ["残薬の確認"]},
        "context": {"days_unanswered": 5},
        "note": "薬剤師宛の依頼・相談の言及（「残薬の確認」）から3日以上経過し、記録上の応答を確認できませんでした"})
    assert inquiry == ("pharmacist_inquiry_unanswered:2:2", {
        "type": "pharmacist_inquiry_unanswered", "project_id": 2,
        "evidence": {"message_ids": [2], "request_actions": ["残薬の確認"]},
        "context": {"days_unanswered": 5},
        "note": "薬局から医師への照会・提案の言及（「残薬の確認」）から3日以上経過し、記録上の返答を確認できませんでした"
                "（電話・FAXなど記録外の返答は含みません。MCSの外で対応済みなら記録できます）"})


def test_no_other_occupation_is_registered():
    """The shared detectors run for the pharmacy only until an occupation module turns its own on."""
    assert [name for name, _ in mcs_signals.DETECTORS if name.endswith("_unanswered")] == [
        "pharmacist_request_unanswered", "pharmacist_inquiry_unanswered"]


def test_the_occupation_is_an_argument_of_the_shared_detectors(led):
    """Type, wording, targets, condition and the awaited replier all come from the caller."""
    for mid, org, to in ((1, "合成医院", "看護師"), (2, "合成医院", "薬剤師"), (3, OWN, "看護師"), (4, OWN, "医師"),
                         (5, OWN, "看護師")):
        _msg(led.db, mid, pid=mid, ts=NOW - 5 * DAY, chash=f"h{mid}", prof="医師", org=org)
        led.db.execute("INSERT INTO artifacts(kind,message_id,content,meta) VALUES('extract_llm',?,?,?)",
                       (mid, json.dumps({"requests": [{"to": to, "action": "創部の観察"}]}),
                        json.dumps({VERSION_KEY: CURRENT_VERSION, "hash": f"h{mid}"})))
    # a later nurse post answers room 5; the physician's later post in room 3 does not
    _msg(led.db, 13, pid=3, ts=NOW - 4 * DAY, chash="h13", prof="医師", org=OWN)
    _msg(led.db, 15, pid=5, ts=NOW - 4 * DAY, chash="h15", prof="看護師", org=OWN)
    led.db.commit()
    th = signal_policy.resolved_thresholds(led.db)
    cfg = {"self_organizations": [OWN], "self_professions": ["看護師"]}
    [(key, request)] = signal_detectors._unanswered_request(
        led.db, NOW, th, cfg, None, signal_type="synthetic_request", occupation="看護師",
        words=own_target_words(cfg, led.db))
    assert (key, request["type"]) == ("synthetic_request:1:1", "synthetic_request")
    assert request["note"].startswith("看護師宛の依頼・相談の言及（「創部の観察」）")
    [(key, inquiry)] = signal_detectors._unanswered_inquiry(
        led.db, NOW, th, cfg, None, signal_type="synthetic_inquiry", sender="診療所", addressee="看護師",
        targets=frozenset(("看護師",)), is_inquiry=lambda action, _quote, _meds: "観察" in action)
    assert (key, inquiry["type"]) == ("synthetic_inquiry:3:3", "synthetic_inquiry")
    assert inquiry["note"].startswith("診療所から看護師への照会・提案の言及（「創部の観察」）")
    assert not list(signal_detectors._unanswered_inquiry(
        led.db, NOW, th, cfg, None, signal_type="synthetic_inquiry", sender="診療所", addressee="看護師",
        targets=frozenset(("看護師",)), is_inquiry=lambda *_: False))
