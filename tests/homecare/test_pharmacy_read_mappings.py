"""読み取った用法の文字 → 正式な用法の、事業所の対応（#1429 の G4）。合成の一時台帳だけを使う。"""
from __future__ import annotations

import pytest

import homecare_catalog
import homecare_records as records
import pharmacy_api
import pharmacy_read_mappings as mappings
import pharmacy_usage_master as master
from homecare_records import InvalidFields
from homecare_store import Conflict, transaction

REGISTRY = homecare_catalog.registry(["pharmacy"])
TWICE = "1012040400000000"  # １日２回朝夕食後　服用
THRICE = "1013044400000000"  # １日３回朝昼夕食後　服用
TEXT = "【分２ 朝夕食後服用】"


@pytest.fixture
def people(db):
    admin = records.create(db, "staff", {"name": "合成 管理者", "qualifications": []},
                           actor=None, registry=REGISTRY)["staff_id"]

    def one(name, codes):
        return records.create(db, "staff", {"name": name, "qualifications": list(codes)},
                              actor=admin, registry=REGISTRY)["staff_id"]
    return {"admin": admin, "clerk": one("合成 事務", ["core.clerk"]), "other": one("合成 その他", ["core.other"])}


CURRENT = object()


def remember(db, text, code, actor, *, version=CURRENT):
    """``version`` は撮った時の行の版（行が無ければ None）。省けば今の版を使う（続けて選んだ場合）。"""
    with transaction(db):
        seen = mappings.versions(db, [text]).get(text) if version is CURRENT else version
        return mappings.remember_tx(db, text, code, actor=actor, expected_version=seen)


def audits(db):
    return [dict(row) for row in db.execute(
        "SELECT kind, entity_id, before_json, after_json FROM audit_events WHERE kind LIKE 'pharmacy.read-mapping.%' "
        "ORDER BY event_id")]


def test_a_chosen_usage_applies_to_the_same_text_next_time(db, people):
    assert mappings.applicable(db, [TEXT]) == {}
    outcome, mapping_id = remember(db, TEXT, TWICE, people["clerk"])
    assert outcome == "added"
    assert mappings.applicable(db, [TEXT, "【分３ 毎食後服用】", ""]) == {
        TEXT: {"mapping_id": mapping_id, "code": TWICE, "name": master.get(TWICE)["name"], "version": 1}}
    # 文字が少しでも違えば当てない（表記の揺れから推定しない）
    assert mappings.applicable(db, ["【分２ 朝夕食後服用】 ", "【分2 朝夕食後服用】"]) == {}
    assert remember(db, TEXT, TWICE, people["clerk"]) == ("unchanged", mapping_id)
    # すでに有効な対応があるときは自動で上書きせずそのまま残す
    assert remember(db, TEXT, THRICE, people["clerk"]) == ("kept", mapping_id)
    assert mappings.applicable(db, [TEXT])[TEXT]["code"] == TWICE
    assert len(audits(db)) == 1


def test_removing_stops_it_and_choosing_again_brings_it_back(db, people):
    _, mapping_id = remember(db, TEXT, TWICE, people["clerk"])
    removed = mappings.remove(db, mapping_id, expected_version=1, actor=people["clerk"])
    assert removed["removed_at"] is not None and removed["removed_by"] == people["clerk"]
    assert mappings.applicable(db, [TEXT]) == {}
    with pytest.raises(Conflict):
        mappings.remove(db, mapping_id, expected_version=2, actor=people["clerk"])
    assert remember(db, TEXT, TWICE, people["clerk"]) == ("added", mapping_id)
    assert mappings.applicable(db, [TEXT])[TEXT]["code"] == TWICE
    assert db.execute("SELECT COUNT(*) FROM pharmacy_read_usage_mappings").fetchone()[0] == 1


def test_a_stale_version_or_an_unqualified_person_cannot_remove(db, people):
    with pytest.raises(ValueError, match="not_qualified"):
        remember(db, TEXT, TWICE, people["other"])
    assert not mappings.applicable(db, [TEXT])
    _, mapping_id = remember(db, TEXT, TWICE, people["clerk"])
    with pytest.raises(Conflict):
        mappings.remove(db, mapping_id, expected_version=2, actor=people["clerk"])
    with pytest.raises(ValueError, match="not_qualified"):
        mappings.remove(db, mapping_id, expected_version=1, actor=people["other"])
    with pytest.raises(ValueError, match="not_found"):
        mappings.remove(db, mapping_id + 1, expected_version=1, actor=people["clerk"])
    assert mappings.applicable(db, [TEXT]) != {}


def test_another_master_edition_is_not_applied_until_chosen_again(db, people, monkeypatch):
    _, mapping_id = remember(db, TEXT, TWICE, people["clerk"])
    monkeypatch.setattr(master, "EDITION", "29991231")
    assert mappings.applicable(db, [TEXT]) == {}
    [row] = mappings.listing(db)["items"]
    assert row["current"] is False and row["mapping_id"] == mapping_id
    assert remember(db, TEXT, TWICE, people["clerk"]) == ("added", mapping_id)
    assert mappings.applicable(db, [TEXT])[TEXT]["code"] == TWICE


@pytest.mark.parametrize("text, code, field", [
    (TEXT, master.DUMMY_CODE, "usage_code"),  # 原文指定は覚えない
    (TEXT, "0000000000000000", "usage_code"),
    ("", TWICE, "usage_text"), (" 前に空白", TWICE, "usage_text"), ("区切り,入り", TWICE, "usage_text"),
    ("改行\n入り", TWICE, "usage_text"), ("あ" * 101, TWICE, "usage_text"),
])
def test_only_a_listed_official_usage_for_a_plain_text_is_remembered(db, people, text, code, field):
    with pytest.raises(InvalidFields) as caught:
        remember(db, text, code, people["clerk"])
    assert caught.value.fields == [field]
    assert mappings.listing(db)["items"] == []


def test_remembering_only_happens_inside_the_registration_transaction(db, people):
    with pytest.raises(RuntimeError):
        mappings.remember_tx(db, TEXT, TWICE, actor=people["clerk"], expected_version=None)
    assert mappings.listing(db)["items"] == []


def test_a_failed_registration_leaves_no_mapping(db, people):
    with pytest.raises(ZeroDivisionError):
        with transaction(db):
            mappings.remember_tx(db, TEXT, TWICE, actor=people["clerk"], expected_version=None)
            1 / 0
    assert mappings.listing(db)["items"] == [] and audits(db) == []


def test_the_audit_keeps_ids_and_codes_but_not_the_read_text(db, people):
    _, mapping_id = remember(db, TEXT, TWICE, people["clerk"])
    mappings.remove(db, mapping_id, expected_version=1, actor=people["clerk"])
    rows = audits(db)
    assert [row["kind"] for row in rows] == ["pharmacy.read-mapping.save", "pharmacy.read-mapping.remove"]
    assert all(row["entity_id"] == mapping_id for row in rows)
    assert not any("朝夕食後服用" in (row["before_json"] or "") + (row["after_json"] or "") for row in rows)


def test_the_list_and_removal_are_for_the_whole_office_only(db, people):
    _, mapping_id = remember(db, TEXT, TWICE, people["clerk"])
    assert pharmacy_api.READS["read-mappings"]["subject"] == "office"
    listed = pharmacy_api.read(db, "read-mappings", {}, registry=REGISTRY)
    assert [(row["source_text"], row["current"], row["chosen_by_name"]) for row in listed["items"]] == [
        (TEXT, True, "合成 事務")]
    with pytest.raises(ValueError, match="project_not_allowed"):
        pharmacy_api.read(db, "read-mappings", {}, registry=REGISTRY, allowed={11})
    assert "read-mapping.remove" in pharmacy_api._OFFICE_WIDE_WRITES
    body = {"id": mapping_id, "expected_version": 1}
    removed = pharmacy_api.write(db, "read-mapping.remove", body, actor=people["clerk"], registry=REGISTRY)
    assert removed["record"]["removed_at"] is not None


def test_a_change_made_after_the_scan_is_kept_as_it_is(db, people):
    # 撮った時には行が無かった、または別の版だったが、その間にほかの人が覚えた
    _, mapping_id = remember(db, TEXT, TWICE, people["admin"])
    for version in (None, 0):
        assert mappings.upcoming(db, [(TEXT, THRICE, version)]) == []
        assert remember(db, TEXT, THRICE, people["clerk"], version=version) == ("kept", mapping_id)
    assert mappings.applicable(db, [TEXT])[TEXT]["code"] == TWICE
    # ほかの人が外した後に、外す前の版で選び直しても戻さない
    mappings.remove(db, mapping_id, expected_version=1, actor=people["clerk"])
    assert remember(db, TEXT, THRICE, people["clerk"], version=1) == ("kept", mapping_id)
    assert mappings.applicable(db, [TEXT]) == {} and len(audits(db)) == 2
    # 外した後の版を見て選び直すと戻る
    assert remember(db, TEXT, THRICE, people["clerk"], version=2) == ("added", mapping_id)
    assert mappings.applicable(db, [TEXT])[TEXT] == {"mapping_id": mapping_id, "code": THRICE,
                                                    "name": master.get(THRICE)["name"], "version": 3}
    assert mappings.versions(db, [TEXT, "【分３ 毎食後服用】"]) == {TEXT: 3}


def test_the_review_lists_only_what_the_registration_adds(db, people):
    def shown(code, version):
        return mappings.upcoming(db, [(TEXT, code, version)])
    assert mappings.upcoming(db, []) == []
    assert shown(TWICE, None) == [{"read": TEXT, "usage": master.get(TWICE)["name"]}]
    _, mapping_id = remember(db, TEXT, TWICE, people["clerk"])
    assert shown(TWICE, 1) == []  # 同じ用法を選んだだけ
    assert shown(THRICE, 1) == []  # 有効な対応は自動で上書きしない
    mappings.remove(db, mapping_id, expected_version=1, actor=people["clerk"])
    assert shown(THRICE, 2) == [{"read": TEXT, "usage": master.get(THRICE)["name"]}]


def test_preview_and_registration_group_identical_choices_and_skip_ambiguous_ones(db, people):
    chosen = [(TEXT, TWICE, None), (TEXT, THRICE, None), ("合成別用法", TWICE, None), ("合成別用法", TWICE, None)]
    assert mappings.upcoming(db, chosen) == [{"read": "合成別用法", "usage": master.get(TWICE)["name"]}]
    assert not audits(db)
    with transaction(db):
        [(outcome, mapping_id)] = mappings.remember_many_tx(db, chosen, actor=people["clerk"])
    assert outcome == "added" and len(audits(db)) == 1
    assert mappings.get(db, mapping_id)["source_text"] == "合成別用法"
    assert mappings.upcoming(db, chosen) == [] and not mappings.applicable(db, [TEXT])


@pytest.mark.parametrize("code", [master.DUMMY_CODE, "", "0000000000000000", None])
def test_unlisted_choices_cannot_be_promised_by_the_review(db, people, code):
    with pytest.raises(InvalidFields) as reviewed:
        mappings.upcoming(db, [(TEXT, code, None)])
    with pytest.raises(InvalidFields) as saved:
        remember(db, TEXT, code, people["clerk"])
    assert reviewed.value.fields == saved.value.fields == ["usage_code"]
    assert not audits(db)
