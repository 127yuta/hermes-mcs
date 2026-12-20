"""The cross-patient drug search says which dictionary actually answered."""
from types import SimpleNamespace

import local_chat_view
import notify_drug_views


def test_catalog_fallback_names_the_dictionary_state_and_master_state(monkeypatch):
    view = SimpleNamespace(db=None, meta={})
    monkeypatch.setattr(local_chat_view, "_settings", lambda: ({}, None))
    monkeypatch.setattr(notify_drug_views, "drug_search_view", lambda *args: {
        "head": [], "items": [], "more": 0,
        "empty": "医薬品辞書が設定されていないため、候補は表示できません。"})
    monkeypatch.setattr(local_chat_view, "_catalog_products", lambda cfg, query: {
        "status": "active", "more": 10, "items": [{"text": "合成薬"}]})

    result = local_chat_view.drug_search(view, "合成薬")

    assert result["source"] == "catalog"
    assert result["more"] == 10
    assert result["head"] == [
        "薬剤辞書の状態: 医薬品辞書が設定されていないため、候補は表示できません。この検索は医薬品マスター側を使いました。",
        "医薬品マスター: 承認済み辞書を使用しています。"]
    assert result["items"] == [{"text": "合成薬"}]


def test_an_unusable_master_is_named_instead_of_reading_as_a_plain_empty_result(monkeypatch):
    view = SimpleNamespace(db=None, meta={})
    monkeypatch.setattr(local_chat_view, "_settings", lambda: ({}, None))
    monkeypatch.setattr(notify_drug_views, "drug_search_view", lambda *args: {
        "head": [], "items": [], "more": 0,
        "empty": "医薬品辞書が有効化されていないか切替中のため、候補は表示できません。"})
    monkeypatch.setattr(local_chat_view, "_catalog_products", lambda cfg, query: {"status": "unapproved", "items": [], "more": 0})

    result = local_chat_view.drug_search(view, "合成薬")

    assert result["items"] == []
    assert "検索していません" in result["empty"]
    assert all("使いました" not in line for line in result["head"])
    assert "医薬品マスター: 未承認のため、候補は表示できません。" in result["head"]


def test_a_query_without_a_searchable_drug_name_is_not_a_server_error(monkeypatch):
    view = SimpleNamespace(db=None, meta={})
    monkeypatch.setattr(local_chat_view, "_settings", lambda: ({}, None))
    monkeypatch.setattr(notify_drug_views, "drug_search_view", lambda *args: {
        "head": [], "items": [], "more": 0, "empty": "検索する薬名を入力してください。"})
    def unusable(cfg, query):
        raise ValueError("drug_catalog_query")
    monkeypatch.setattr(local_chat_view, "_catalog_products", unusable)

    result = local_chat_view.drug_search(view, "!!!")

    assert result["source"] == "none"
    assert result["items"] == [] and result["empty"] == "検索する薬名を入力してください。"

def test_unreadable_settings_are_not_a_no_match(monkeypatch):
    monkeypatch.setattr(local_chat_view, "_settings", lambda: (None, "unreadable"))
    result = local_chat_view.drug_search(SimpleNamespace(db=None), "合成薬")
    assert result["items"] == [] and result["source"] == "none"
    assert "設定を読み取れない" in result["empty"]
