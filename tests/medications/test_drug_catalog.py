"""Synthetic contracts for the shared medicine catalog entry point."""
import hashlib
import json
from copy import deepcopy

import pytest

import drug_catalog
from mcs_util import search_fold
from medications_testkit import DOCUMENT, _source_document


def _cfg(tmp_path, document, approved=True):
    document = deepcopy(document)
    if not approved:
        document["source"].pop("approved_by")
    raw = json.dumps(document, ensure_ascii=False).encode()
    path = tmp_path / "catalog.json"
    path.write_bytes(raw)
    path.chmod(0o600)
    return {"drug_map": {"path": str(path), "sha256": hashlib.sha256(raw).hexdigest()}}


def _with_products():
    document = _source_document()
    document["entries"][0]["products"] = [
        {"medicine": "900000001", "name": "架空製品錠5mg", "unit": "錠", "form_code": "1"}]
    document["entries"][1]["products"] = [
        {"medicine": "900000002", "name": "架空後発錠5mg", "unit": "錠", "form_code": "1"}]
    return document


def test_search_returns_official_codes_with_edition(tmp_path):
    cfg = _cfg(tmp_path, _with_products())
    items = drug_catalog.search(cfg, "架空")
    assert [item["code"] for item in items] == ["900000002", "900000001"]
    first = items[0]
    assert first["code_system"] == "mhlw_medicine" and first["unit"] == "錠"
    assert first["generic_name"] == "【般】架空5mg錠"
    assert first["source_edition"]["sha256"] == cfg["drug_map"]["sha256"]
    assert drug_catalog.search(cfg, "900000001")[0]["name"] == "架空製品錠5mg"
    assert drug_catalog.search(cfg, "架空", limit=1) == items[:1]
    assert drug_catalog.status(cfg) == "active"


def test_alias_matches_beyond_the_reference_search_cap_are_returned(tmp_path):
    document = _source_document()
    document["entries"] = []
    for n in range(205):
        code = f"9{n:08d}"
        # the last identity sorts after the old 200-item cap but its product name sorts first
        name = "あ架空製品" if n == 204 else f"ん架空製品{n:03d}"
        document["entries"].append({
            "id": f"mhlw:medicine:{code}", "kind": "product", "display": name,
            "aliases": [f"共通別名{n:03d}"], "codes": {"medicine": code}, "forms": [],
            "source_codes": [{"medicine": code, "drug_price": f"DRG{n:09d}", "general_name": None}],
            "products": [{"medicine": code, "name": name, "unit": "錠", "form_code": "1"}]})
    cfg = _cfg(tmp_path, document)
    items = drug_catalog.search(cfg, "共通別名", limit=200)
    assert items[0]["name"] == "あ架空製品" and len(items) == 200


def test_lookup_by_code_and_unknown(tmp_path):
    cfg = _cfg(tmp_path, _with_products())
    assert drug_catalog.lookup(cfg, "900000001")["name"] == "架空製品錠5mg"
    assert drug_catalog.lookup(cfg, "999999999") is None


def test_listed_product_matches_only_its_own_approved_metadata(tmp_path):
    cfg = _cfg(tmp_path, _with_products())
    find, status = drug_catalog.listed_product_matcher(cfg, "架空ブランド 5mg")
    assert status == "active"
    assert find("mhlw_medicine", "900000002", "旧名")["unit"] == "錠"
    assert find("mhlw_material", "900000002", "旧名") is None
    assert find("mhlw_medicine", "900000001", "架空ブランド 5mg") is None
    unapproved = _cfg(tmp_path, _with_products(), approved=False)
    find, status = drug_catalog.listed_product_matcher(unapproved, "5mg")
    assert status == "unapproved"
    assert find("mhlw_medicine", "900000002", "旧名") is None
    assert find("mhlw_medicine", "900000002", "合成 2.5mg") is None
    assert find("mhlw_medicine", "900000002", "合成 5.0mg") == {
        "name": "合成 5.0mg", "unit": "", "generic_name": None, "in_master": None}


def test_product_without_metadata_keeps_its_official_code(tmp_path):
    cfg = _cfg(tmp_path, _source_document())
    assert [item["code"] for item in drug_catalog.search(cfg, "架空製品")] == ["900000001"]
    assert drug_catalog.lookup(cfg, "900000001")["unit"] == ""


@pytest.mark.parametrize("case", ["unconfigured", "unapproved", "invalid", "legacy"])
def test_no_approved_official_dictionary_returns_nothing(tmp_path, case):
    cfg = ({} if case == "unconfigured" else _cfg(tmp_path, _with_products(), approved=False)
           if case == "unapproved" else _cfg(tmp_path, DOCUMENT) if case == "legacy"
           else {"drug_map": {"path": str(tmp_path / "absent.json"), "sha256": "f" * 64}})
    assert drug_catalog.search(cfg, "架空") == []
    assert drug_catalog.lookup(cfg, "900000001") is None
    assert drug_catalog.status(cfg) == ("active" if case == "legacy" else case)


@pytest.mark.parametrize("args", [("",), ("架空", 0), ("架空", 201)])
def test_arguments_are_strict(tmp_path, args):
    with pytest.raises(ValueError):
        drug_catalog.search({}, args[0], **({"limit": args[1]} if len(args) > 1 else {}))


def _products_document(products):
    """A /2 dictionary of bare product identities: [(code, name), ...]."""
    document = _source_document()
    document["entries"] = [{
        "id": f"mhlw:medicine:{code}", "kind": "product", "display": name, "aliases": [],
        "codes": {"medicine": code}, "forms": [],
        "source_codes": [{"medicine": code, "drug_price": None, "general_name": None}],
        "products": [{"medicine": code, "name": name, "unit": "錠", "form_code": "1"}]}
        for code, name in products]
    return document


def _codes(items):
    return [item["code"] for item in items]


STRENGTHS = [("900000101", "見本錠2.5mg"), ("900000102", "見本錠5mg"),
             ("900000103", "見本錠50mg"), ("900000104", "別物錠5mg")]


def test_every_word_must_hit_and_a_number_is_a_strength_or_a_code_head(tmp_path):
    cfg = _cfg(tmp_path, _products_document(STRENGTHS))
    assert _codes(drug_catalog.search(cfg, "見本 5")) == ["900000102"]
    assert _codes(drug_catalog.search(cfg, "見本　５")) == ["900000102"]   # full-width space and digit
    assert sorted(_codes(drug_catalog.search(cfg, "5"))) == ["900000102", "900000104"]
    assert _codes(drug_catalog.search(cfg, "2.5")) == ["900000101"]
    assert _codes(drug_catalog.search(cfg, "見本 50")) == ["900000103"]
    # a code is found by its head, never by a piece of its middle
    assert len(drug_catalog.search(cfg, "9000001")) == 4
    assert _codes(drug_catalog.search(cfg, "見本 900000103")) == ["900000103"]
    assert drug_catalog.search(cfg, "0000010") == []
    assert drug_catalog.search(cfg, "見本 別物") == []


def test_strength_with_unit_is_matched_before_ranking_and_limit(tmp_path):
    other = [(f"9000002{n:02d}", f"見本錠{n}5mg") for n in range(1, 25)]
    cfg = _cfg(tmp_path, _products_document(STRENGTHS + other + [("900000105", "見本錠5.00mg")]))
    preferred = {"adopted": {code for code, _ in other} | {"900000105"}, "recent": {"900000101": 10}}
    for query in ("見本 5mg", "見本　５．０ｍｇ", "見本錠5.00mg", "見本 5"):
        page = drug_catalog.search_page(cfg, query, preferred=preferred)
        assert _codes(page["items"]) == ["900000105", "900000102"]
        assert page["more"] == 0
    assert _codes(drug_catalog.search(cfg, "見本 2.50mg")) == ["900000101"]
    assert drug_catalog.search(cfg, "見本 5g") == []


def test_search_units_of_identically_named_products_and_compound_strengths(tmp_path):
    document = _products_document([("900000111", "見本液"), ("900000112", "見本液"),
                                   ("900000113", "見本液"), ("900000114", "見本液")])
    for entry, unit in zip(document["entries"], ("5mg/10mL1瓶", "5mg/20mL1瓶", "15mg/10mL1瓶", "0.5％1瓶")):
        entry["products"][0]["unit"] = unit
    cfg = _cfg(tmp_path, document)
    assert _codes(drug_catalog.search(cfg, "見本液 10")) == ["900000111", "900000113"]
    assert _codes(drug_catalog.search(cfg, "見本液 5mg/10mL")) == ["900000111"]
    assert _codes(drug_catalog.search(cfg, "見本液 ５ｍｇ ２０ｍＬ")) == ["900000112"]
    assert _codes(drug_catalog.search(cfg, "見本液 0.50%")) == ["900000114"]
    assert drug_catalog.search(cfg, "見本液 5%") == []
    assert len(drug_catalog.lookup_names(cfg, ["見本液"])["見本液"]) == 4


def test_spaces_join_a_strength_to_its_own_unit_and_preserve_leading_decimal_points(tmp_path):
    cfg = _cfg(tmp_path, _products_document([
        ("900000121", "架空液15mg/5mL"), ("900000122", "架空液5mg/10mL"),
        ("900000123", "架空液.5mg"), ("900000124", "架空液0.50mg")]))
    for query in ("5 mg", "５　ｍｇ", "5.00 mg", "架空液5 mg/10 mL"):
        assert _codes(drug_catalog.search(cfg, query)) == ["900000122"], query
    assert _codes(drug_catalog.search(cfg, "5 ml")) == ["900000121"]
    for query in (".5mg", "0.5 mg", "．５０ｍｇ"):
        assert sorted(_codes(drug_catalog.search(cfg, query))) == ["900000123", "900000124"], query


def test_a_number_shorter_than_four_digits_is_a_strength_never_a_code_head(tmp_path):
    cfg = _cfg(tmp_path, _products_document([("100000401", "試験錠1mg"), ("100000402", "試験錠2mg"),
                                             ("600000403", "試験錠3mg")]))
    assert _codes(drug_catalog.search(cfg, "試験 1")) == ["100000401"]
    assert drug_catalog.search(cfg, "試験 6") == []
    assert drug_catalog.search(cfg, "試験 600") == []
    assert sorted(_codes(drug_catalog.search(cfg, "試験 1000"))) == ["100000401", "100000402"]


def test_hiragana_half_width_kana_and_full_width_letters_fold_alike(tmp_path):
    cfg = _cfg(tmp_path, _products_document([("900000201", "ミホンカプセル10mg"),
                                             ("900000202", "ミホン錠OD20mg")]))
    for query in ("みほん かぷせる", "ﾐﾎﾝ ｶﾌﾟｾﾙ", "ミホン １０"):
        assert _codes(drug_catalog.search(cfg, query)) == ["900000201"], query
    assert _codes(drug_catalog.search(cfg, "ＯＤ")) == ["900000202"]
    assert _codes(drug_catalog.search(cfg, "od ２０ＭＧ")) == ["900000202"]


def test_the_default_order_stays_by_name_and_the_api_fields_are_unchanged(tmp_path):
    cfg = _cfg(tmp_path, _products_document([("900000301", "見本錠"), ("900000302", "別見本錠")]))
    items = drug_catalog.search(cfg, "見本")
    assert _codes(items) == ["900000302", "900000301"]      # 別 sorts before 見
    assert set(items[0]) == {"code", "code_system", "name", "generic_name", "unit",
                             "form_code", "source_edition"}
    page = drug_catalog.search_page(cfg, "見本")
    assert set(page) == {"items", "more"}
    assert drug_catalog.search_page(cfg, "該当なし", include_status=True) == {
        "items": [], "more": 0, "status": "active"}
    assert _codes(page["items"]) == _codes(items) and page["more"] == 0
    assert not any(item["adopted"] or item["recent"] for item in page["items"])
    # ranked (even with nothing adopted): a word at the head of the name first
    ranked = drug_catalog.search_page(cfg, "見本", preferred={"adopted": set(), "recent": {}})
    assert _codes(ranked["items"]) == ["900000301", "900000302"]


def test_adopted_then_recent_by_count_lead_before_the_cut(tmp_path):
    products = [(f"9000004{n:02d}", f"見本錠{n:02d}") for n in range(30)]
    cfg = _cfg(tmp_path, _products_document(products))
    last, few, many = "900000429", "900000425", "900000427"
    page = drug_catalog.search_page(cfg, "見本", limit=20, preferred={
        "adopted": {last}, "recent": {few: 1, many: 5}})
    codes = _codes(page["items"])
    assert codes[:3] == [last, many, few] and len(codes) == 20 and page["more"] == 10
    assert codes[3:] == [code for code, _ in products if code not in (last, few, many)][:17]
    first = page["items"][0]
    assert first["adopted"] is True and first["recent"] is False and first["generic"] is None
    assert page["items"][1]["recent"] is True
    # a removed adopted drug is simply not passed: it falls back to the name order, past the cut
    page = drug_catalog.search_page(cfg, "見本", limit=20, preferred={"adopted": set(), "recent": {}})
    assert last not in _codes(page["items"]) and page["more"] == 10
    # without preferred, search_page keeps the default order and counts the rest
    assert _codes(drug_catalog.search_page(cfg, "見本", limit=20)["items"]) == \
        [code for code, _ in products][:20]


@pytest.mark.parametrize("preferred", [[], {"adopted": "900000101"}, {"other": set()},
                                        {"recent": {"900000101": -1}}, {"recent": ["900000101"]}])
def test_preferred_shape_is_strict(tmp_path, preferred):
    cfg = _cfg(tmp_path, _products_document(STRENGTHS))
    with pytest.raises(ValueError):
        drug_catalog.search_page(cfg, "見本", preferred=preferred)


def test_ranked_search_without_an_approved_dictionary_is_empty(tmp_path):
    cfg = _cfg(tmp_path, _products_document(STRENGTHS), approved=False)
    assert drug_catalog.search_page(cfg, "見本", preferred={"adopted": {"900000101"}}) == {
        "items": [], "more": 0}


def test_general_name_does_not_spread_brand_aliases_across_products(tmp_path):
    document = _source_document()
    entry = document["entries"][1]
    document["entries"] = [entry]
    products = [{"medicine": f"9000000{n}", "name": f"合成錠5mg「社{n}」", "unit": "錠", "form_code": "1"}
                for n in range(10, 31)]
    entry["products"] = products
    entry["source_codes"] = [{"medicine": p["medicine"], "drug_price": None, "general_name": "GEN000000001"}
                             for p in products]
    entry["aliases"] = [p["name"] for p in products] + ["合成固有別名"]
    cfg = _cfg(tmp_path, document)
    preferred = {"adopted": frozenset(p["medicine"] for p in products[:-1]), "recent": {}}
    page = drug_catalog.search_page(cfg, products[-1]["name"], preferred=preferred)
    assert _codes(page["items"]) == ["900000030"]
    assert drug_catalog.search(cfg, "合成固有別名") == []
    assert drug_catalog.search_page(cfg, entry["display"])["more"] == 1


def test_exact_product_precedes_adopted_prefix_matches(tmp_path):
    cfg = _cfg(tmp_path, _products_document([("900000001", "合成錠「甲」"), ("900000002", "合成錠")]))
    preferred = {"adopted": frozenset({"900000001"}), "recent": {}}
    page = drug_catalog.search_page(cfg, "合成錠", preferred=preferred, limit=1)
    assert _codes(page["items"]) == ["900000002"] and page["more"] == 1


@pytest.mark.parametrize("name", ["合成錠1（5mg）", "合成錠１　５ｍｇ", "合成錠1 ( 5mg )"])
def test_separate_numbers_do_not_form_an_adopted_exact_match(tmp_path, name):
    cfg = _cfg(tmp_path, _products_document([
        ("900000001", name), ("900000002", "合成錠15mg"), ("900000003", "合成錠15mg")]))
    page = drug_catalog.search_page(cfg, "合成錠１５ｍｇ", preferred={"adopted": ["900000001"]},
                                    display_key=lambda row: row.product.name, limit=1)
    assert _codes(page["items"]) == ["900000002"]
    assert page["items"][0]["ambiguous"] and page["more"] == 1
    for query in ("5mg", "５", "合成錠1（5mg）", "合成錠1 5mg"):
        assert _codes(drug_catalog.search(cfg, query)) == ["900000001"]


def test_grouped_strength_requires_complete_thousands(tmp_path):
    cfg = _cfg(tmp_path, _products_document([
        ("900000001", "合成錠１，５００．０mg"), ("900000002", "合成錠1,50mg")]))
    for query in ("1500mg", "1,500", "１５００"):
        assert _codes(drug_catalog.search(cfg, query)) == ["900000001"]
    assert drug_catalog.search(cfg, "150mg") == []
    assert drug_catalog.search(cfg, "500") == []


@pytest.mark.parametrize("query,text,marked", [
    ("5mg", "合成15mg・2.5mg・５．０ｍｇ・5mg/10mL", ["５．０ｍｇ", "5mg"]),
    ("5 mg", "𠮷薬５．００㎎", ["５．００㎎"]),
    ("5mg/10ml", "合成液５ｍｇ／１０ｍＬ", ["５ｍｇ／１０ｍＬ"]),
    ("1,005mg", "合成1005mg 005mg", ["1005mg"]),
    (".5g", "合成０．５g 5g", ["０．５g"]),
    ("ｶﾞﾗｽ 5", "見本ガラス15・ｶﾞﾗｽ5", ["ガラス", "ｶﾞﾗｽ5"]),
    ("5mg", "合成15mg", []), ("5mg", "", [])])
def test_highlight_marks_whole_amounts_in_the_displayed_spelling(query, text, marked):
    found = drug_catalog.amount_highlight(query).spans(text, search_fold)
    assert [text[start:end] for start, end in found] == marked


def test_a_search_without_a_number_has_no_amount_highlight():
    assert drug_catalog.amount_highlight("合成錠") is None


def test_lookup_caches_hit_and_invalidate_on_dictionary_change(tmp_path):
    first = _products_document([
        ("900000602", "重複合成錠5mg"),
        ("900000601", "重複合成錠5mg"),
        ("900000603", "表記揺れ錠 10mg"),
    ])
    v1_dir = tmp_path / "v1"
    v1_dir.mkdir()
    cfg1 = _cfg(v1_dir, first)
    assert drug_catalog.lookup(cfg1, "900000601")["name"] == "重複合成錠5mg"
    assert drug_catalog.lookup(cfg1, "900000601")["source_edition"]["sha256"] == cfg1["drug_map"]["sha256"]
    cached_products_id = id(drug_catalog._PRODUCTS[1])
    assert drug_catalog.lookup(cfg1, "900000602")["name"] == "重複合成錠5mg"
    assert id(drug_catalog._PRODUCTS[1]) == cached_products_id
    assert drug_catalog.lookup(cfg1, "999999999") is None
    assert drug_catalog.lookup_many(cfg1, []) == {}
    found_many = drug_catalog.lookup_many(cfg1, ["900000601", "999999999", "900000603"])
    assert set(found_many) == {"900000601", "900000603"}
    assert found_many["900000603"]["name"] == "表記揺れ錠 10mg"

    assert drug_catalog.lookup_names(cfg1, []) == {}
    by_name = drug_catalog.lookup_names(cfg1, ["重複合成錠５ｍｇ", "表記揺れ錠　１０ｍｇ", "存在しない錠"])
    cached_names_id = id(drug_catalog._EXACT_NAMES[1])
    dup_key = drug_catalog.exact_name_key("重複合成錠5mg")
    norm_key = drug_catalog.exact_name_key("表記揺れ錠 10mg")
    assert set(by_name) == {dup_key, norm_key}
    # duplicate names preserve _index order: (folded name, official code)
    assert _codes(by_name[dup_key]) == ["900000601", "900000602"]
    assert _codes(by_name[norm_key]) == ["900000603"]

    # mutating returned list must not corrupt cached name index, and cache hits on second call
    by_name[dup_key].clear()
    assert _codes(drug_catalog.lookup_names(cfg1, ["重複合成錠5mg"])[dup_key]) == ["900000601", "900000602"]
    assert id(drug_catalog._EXACT_NAMES[1]) == cached_names_id

    # replacing dictionary with a different sha256 invalidates all lookup caches
    second = _products_document([
        ("900000601", "改定後合成錠5mg"),
        ("900000604", "新設合成錠20mg"),
    ])
    v2_dir = tmp_path / "v2"
    v2_dir.mkdir()
    cfg2 = _cfg(v2_dir, second)
    assert cfg2["drug_map"]["sha256"] != cfg1["drug_map"]["sha256"]
    updated = drug_catalog.lookup(cfg2, "900000601")
    assert updated["name"] == "改定後合成錠5mg"
    assert updated["source_edition"]["sha256"] == cfg2["drug_map"]["sha256"]
    assert id(drug_catalog._PRODUCTS[1]) != cached_products_id
    assert drug_catalog.lookup(cfg2, "900000602") is None
    assert set(drug_catalog.lookup_many(cfg2, ["900000601", "900000602", "900000604"])) == {
        "900000601", "900000604"}
    assert drug_catalog.lookup_names(cfg2, ["重複合成錠5mg"]) == {}
    assert id(drug_catalog._EXACT_NAMES[1]) != cached_names_id
    v2_names = drug_catalog.lookup_names(cfg2, ["改定後合成錠５ｍｇ", "新設合成錠２０ｍｇ"])
    assert _codes(v2_names[drug_catalog.exact_name_key("改定後合成錠5mg")]) == ["900000601"]
    assert _codes(v2_names[drug_catalog.exact_name_key("新設合成錠20mg")]) == ["900000604"]

    # unapproved dictionary returns None / empty
    unapproved_dir = tmp_path / "unapproved"
    unapproved_dir.mkdir()
    unapproved = _cfg(unapproved_dir, second, approved=False)
    assert drug_catalog.lookup(unapproved, "900000601") is None
    assert drug_catalog.lookup_many(unapproved, ["900000601"]) == {}
    assert drug_catalog.lookup_names(unapproved, ["改定後合成錠5mg"]) == {}


@pytest.mark.parametrize("bad_code", [None, 123, "", "a" * 65])
def test_lookup_rejects_invalid_code(bad_code):
    with pytest.raises(ValueError, match="drug_catalog_code"):
        drug_catalog.lookup({}, bad_code)


@pytest.mark.parametrize("bad_codes", ["900000001", b"900000001", [""], ["a" * 65], [123], ["900000001", None]])
def test_lookup_many_rejects_invalid_codes(bad_codes):
    with pytest.raises(ValueError, match="drug_catalog_code"):
        drug_catalog.lookup_many({}, bad_codes)
