"""投稿者からの関係先・担当者・交代の候補（#716）— 完全合成。"""
from datetime import date

import homecare_participant_candidates as pc

TODAY = date(2026, 6, 1)


def _row(**kw):
    base = {"poster_id": "p1", "poster_name": "山田", "org": "さくら医院", "role": "physician",
            "first_post_day": date(2026, 5, 1), "last_post_day": date(2026, 5, 30),
            "deleted_only": False, "patient_id": 1}
    base.update(kw)
    return base


def test_unknown_org_is_candidate_but_never_linked():
    found = pc.candidates([_row()], {1: []}, {}, ["自事業所"], today=TODAY)
    item = found["items"][0]
    assert item["kind"] == "org_unknown" and item["match_candidates"] == []
    assert "自動では結びません" in found["note"]


def test_own_office_and_deleted_only_excluded():
    rows = [_row(org="自事業所"), _row(poster_id="p2", deleted_only=True),
            _row(poster_id="p3", org="")]  # 所属空も候補にしない
    found = pc.candidates(rows, {1: []}, {}, ["自事業所"], today=TODAY)
    assert found["items"] == []


def test_org_normalization_matches_but_lists_candidates():
    orgs = {1: [{"organization_id": 9, "name": "株式会社さくら医院"}]}
    rows = [_row(org="さくら医院", poster_name="未知の医師")]
    found = pc.candidates(rows, orgs, {9: ["既知の医師"]}, ["自事業所"], today=TODAY)
    assert [i["kind"] for i in found["items"]] == ["contact_unknown"]
    assert found["items"][0]["match_candidates"][0]["organization_id"] == 9


def test_known_contact_no_candidate():
    orgs = {1: [{"organization_id": 9, "name": "さくら医院"}]}
    found = pc.candidates([_row()], orgs, {9: ["山田"]}, ["自事業所"], today=TODAY)
    assert found["items"] == []


def test_handover_candidate_keeps_predecessor():
    rows = [_row(poster_id="old", poster_name="前任", first_post_day=date(2025, 1, 1), last_post_day=date(2026, 1, 10)),
            _row(poster_id="new", poster_name="後任", first_post_day=date(2026, 2, 1), last_post_day=date(2026, 5, 30))]
    orgs = {1: [{"organization_id": 9, "name": "さくら医院"}]}
    contacts = {9: ["前任", "後任"]}  # 担当者の未知判定を除いて交代だけ見る
    found = pc.candidates(rows, orgs, contacts, ["自事業所"], handover_days=60, today=TODAY)
    kinds = [i["kind"] for i in found["items"]]
    assert "handover" in kinds
    hand = [i for i in found["items"] if i["kind"] == "handover"][0]
    assert hand["poster_id"] == "new" and hand["previous_poster_id"] == "old"
    assert "前の担当者は自動で外れません" in hand["note"]


def test_dedup_by_patient_kind_poster():
    rows = [_row(), dict(_row())]
    found = pc.candidates(rows, {1: []}, {}, ["自事業所"], today=TODAY)
    assert len(found["items"]) == 1
