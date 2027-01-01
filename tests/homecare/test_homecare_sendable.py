"""送信先に使ってよい部屋の読取り（#726）。完全合成の部屋証跡と一時台帳だけを使う。"""
import pytest

import homecare_api
import homecare_catalog
import homecare_links as links
import homecare_records as records
import homecare_store

REGISTRY = homecare_catalog.registry(["pharmacy"])
ROOM = {"project_id": 11, "patient_name": "合成 花子", "project_type": "patient", "is_archived": 0,
        "fetch_state": "ok"}


def _staff(db):
    return records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
                          actor=None, registry=REGISTRY)["staff_id"]


def _patient(db, actor, name="合成 花子", kana="ゴウセイ ハナコ"):
    return records.create(db, "patient", {"name": name, "kana": kana, "phone": "0"}, actor=actor,
                          registry=REGISTRY)["patient_id"]


@pytest.fixture
def world(db):
    actor = _staff(db)
    pid = _patient(db, actor)
    return actor, pid


def answer(db, pid, rooms, allowed=frozenset({11})):
    return homecare_api.read(db, "sendable-rooms", {"patient": str(pid)}, registry=REGISTRY,
                             allowed=allowed, mcs_patients=lambda: rooms)


def test_a_confirmed_active_room_is_sendable_and_binds_the_generation(db, world):
    actor, pid = world
    links.link(db, pid, 11, actor=actor)
    got = answer(db, pid, [ROOM])
    assert got["generation"] == links.history_heads(db, patient_id=pid)[pid]
    assert got["rooms"] == [{"project_id": 11, "kind": "patient_room", "sendable": True, "reasons": []}]


def test_a_never_linked_patient_has_no_rooms(db, world):
    _, pid = world
    assert answer(db, pid, [ROOM], allowed=None) == {"generation": 0, "rooms": []}
    # 制限付きの起動範囲では、結びつきのない患者は範囲外として拒否される（#1206 と同じ決め）
    with pytest.raises(ValueError, match="project_not_allowed"):
        answer(db, pid, [ROOM])


def test_an_archived_or_inaccessible_room_is_inactive_and_not_sendable(db, world):
    actor, pid = world
    links.link(db, pid, 11, actor=actor)
    for change in ({"is_archived": 1}, {"fetch_state": "forbidden"}, {"fetch_reason": "access_revoked"}):
        got = answer(db, pid, [{**ROOM, **change}])
        assert got["rooms"][0]["sendable"] is False
        assert "inactive" in got["rooms"][0]["reasons"]


def test_a_room_that_cannot_be_observed_is_unverifiable_not_absent(db, world):
    actor, pid = world
    links.link(db, pid, 11, actor=actor)
    got = answer(db, pid, [])
    assert got["rooms"][0]["sendable"] is False
    assert got["rooms"][0]["reasons"] == ["unverifiable"]


def test_a_room_gaining_a_chart_after_the_confirmation_is_unconfirmed(db, world):
    """承認後の対応変更: 確かめたときカルテ番号のなかった部屋に番号が付くと、確かめはその対応を証明しない。"""
    actor, pid = world
    links.link(db, pid, 11, actor=actor)
    assert answer(db, pid, [ROOM])["rooms"][0]["sendable"] is True
    charted = answer(db, pid, [{**ROOM, "karte_id": 90}])
    assert charted["rooms"][0]["sendable"] is False
    assert "unconfirmed" in charted["rooms"][0]["reasons"]


def test_a_disputed_room_is_not_sendable(db, world):
    actor, pid = world
    links.link(db, pid, 11, actor=actor)
    db.execute("INSERT INTO mcs_chart_reviews(karte_id,project_id) VALUES(90,11)")
    # 係争中の部屋は制限付きの範囲では患者を範囲外にするため、事業所全体の起動で確かめる
    got = answer(db, pid, [ROOM], allowed=None)
    assert got["rooms"][0]["sendable"] is False
    assert "disputed" in got["rooms"][0]["reasons"]


def test_unlink_and_relink_bumps_the_generation_and_stale_drafts_fail_the_recheck(db, world):
    """解除や再参加だけで古い下書きを送出しない: 世代が進み、送信直前の再検査が拒否する。"""
    actor, pid = world
    links.link(db, pid, 11, actor=actor)
    generation = answer(db, pid, [ROOM])["generation"]
    homecare_api.read  # noop
    links.check_history(db, pid, generation)  # 変わっていなければ通る
    links.unlink(db, pid, 11, actor=actor, reason="合成の取り違え")
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        links.check_history(db, pid, generation)
    links.link(db, pid, 11, actor=actor, reason="合成のやり直し")
    # 同じ部屋へ戻しても世代は戻らない。古い下書きは送出できない
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        links.check_history(db, pid, generation)
    renewed = answer(db, pid, [ROOM])
    assert renewed["generation"] > generation and renewed["rooms"][0]["sendable"] is True
    links.check_history(db, pid, renewed["generation"])


def test_one_family_two_patients_withdrawal_is_isolated(db, world):
    """同じ家族の部屋が2人の患者に結ばれていても、片方の解除は他方に触れない（連携の受入）。"""
    actor, pid = world
    other = _patient(db, actor, "合成 太郎", "ゴウセイ タロウ")
    links.link(db, pid, 11, actor=actor)
    # 同じ部屋を2人目へ結ぶことは台帳上は別の行（患者ごとの対応）。ここでは別室でも同じ構造になることを確かめる
    links.link(db, other, 12, actor=actor)
    before = answer(db, other, [ROOM], allowed={11, 12})
    links.unlink(db, pid, 11, actor=actor, reason="合成の撤回")
    after = answer(db, other, [ROOM], allowed={11, 12})
    # 他方の許可（結びつき）も同時に解除・流用しない: 世代も答えも変わらない
    assert after == before
    # 片方の旧案は再確認となる: 世代が進み、部屋はもう答えに出ない
    withdrawn = answer(db, pid, [ROOM], allowed=None)
    assert withdrawn["generation"] > 0 and withdrawn["rooms"] == []
