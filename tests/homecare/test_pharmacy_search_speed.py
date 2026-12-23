"""処方候補の繰り返し検索とページ外の同名判定。"""
from types import SimpleNamespace

import drug_catalog
import drug_map
import pharmacy_drug_search as picker


def test_warm_picker_rechecks_dictionary_and_ranks(monkeypatch):
    dictionary = SimpleNamespace(dict_id="test", sha256="a" * 64, source=SimpleNamespace(as_of="2026-01-01"))
    rows = {}
    for i in range(22):
        code = str(900000000 + i)
        product = drug_map.Product(code, "合成あ" if i == 21 else "合成ア", "錠", "1")
        name = drug_catalog._search_fold(product.name)
        rows[code] = drug_catalog._Row(product, None, name, "", name, frozenset(), (code,), False)
    monkeypatch.setattr(drug_catalog, "_dictionary", lambda cfg: (dictionary, "active"))
    monkeypatch.setattr(drug_catalog, "_index", lambda d: rows)
    adopted = set()
    monkeypatch.setattr(picker, "preferred", lambda *a, **kw: {"adopted": adopted, "recent": {"900000020": 2}})
    first = picker.search(None, {}, "合成")
    assert first["more"] == 2
    assert first["items"][0]["code"] == "900000020"
    adopted.add("900000021")
    assert picker.search(None, {}, "合成")["items"][0]["code"] == "900000021"
    page = drug_catalog.search_page({}, "合成", limit=1, display_key=picker._display_key,
                                    exclude={str(900000000 + i) for i in range(1, 21)})
    assert page["more"] == 1 and page["items"][0]["ambiguous"]
    product = drug_map.Product("900000000", "合成イ", "錠", "1")
    name = drug_catalog._search_fold(product.name)
    rows[product.medicine] = rows[product.medicine]._replace(product=product, name=name, text=name)
    updated = picker.search(None, {}, "合成")["items"]
    assert [item["code"] for item in updated[:2]] == ["900000021", "900000020"]
    by_code = {item["code"]: item for item in updated}
    assert by_code["900000000"]["ambiguous"] is False
    assert by_code["900000020"]["ambiguous"] is True
    monkeypatch.setattr(drug_catalog, "_dictionary", lambda cfg: (None, "unapproved"))
    assert picker.search(None, {}, "合成") == {"status": "unapproved", "items": [], "more": 0}


def test_single_text_matches_extra_unit_and_respects_exclusion(monkeypatch):
    product = drug_map.Product("900000001", "合成薬", "錠", "1")
    row = drug_catalog._Row(product, None, "合成薬", "", "合成薬", frozenset(), (), None)
    monkeypatch.setattr(drug_catalog, "_dictionary", lambda cfg: (object(), "active"))
    monkeypatch.setattr(drug_catalog, "_index", lambda d: {product.medicine: row})

    def unit(code, original):
        return "キット"

    for query in ("合成", "キット", "別名"):
        for exclude in (set(), {product.medicine}):
            expected = product.medicine not in exclude and drug_catalog._matches(row, drug_catalog._words(query), unit)
            assert drug_catalog._search({}, query, 1, None, exclude, unit)[1] == ([row] if expected else [])
