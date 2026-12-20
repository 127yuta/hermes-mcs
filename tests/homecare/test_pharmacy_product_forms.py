"""処方編別表13と医薬品マスターの剤形区分を合成薬で照合する。"""
import pytest

import drug_catalog
import pharmacy_drug_search
import pharmacy_rx_products as products


@pytest.mark.parametrize(("master", "conflicts"), [
    ("1", [3, 5]), ("4", [1, 3, 4]), ("6", [1, 4, 5]),
    ("3", []), ("8", []), ("", []), (None, []),
])
def test_only_explicit_route_conflicts(monkeypatch, master, conflicts):
    code = "900000001"
    item = {"name": "合成薬", "unit": "本", "form_code": master}
    monkeypatch.setattr(pharmacy_drug_search, "config", lambda: {})
    monkeypatch.setattr(drug_catalog, "lookup_many", lambda config, codes: {code: item})
    monkeypatch.setattr(products.exclusions, "unavailable_codes", frozenset)
    lines = [{"code_system": "mhlw_medicine", "drug_code": code, "drug_name": "合成薬",
              "direction": {"form": form},
              "dosage": {"unit": "本", "standard_unit": "", "conversion": ""}}
             for form in ("1", "2", "3", "4", "5", "9")]
    bad = []
    assert products.validate(lines, bad) == []
    assert bad == [f"lines.{position}.direction.form.product" for position in conflicts]
