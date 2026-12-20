"""処方編201・211の薬品と単位の照合を、合成コードと辞書スタブで検証する。"""
import pharmacy_rx_products as products


def _line(code="900000001", system="mhlw_medicine", *, form="1", name="合成名", unit="錠", standard="", factor=""):
    return {"drug_name": name, "drug_code": code, "code_system": system, "direction": {"form": form},
            "per_day": 1, "days": 28,
            "dosage": {"amount": "1", "unit": unit, "standard_unit": standard, "conversion": factor,
                       "potency": "1", "portions": [], "single": ""}}


def _errors(*lines):
    bad = []
    products.validate(list(lines), bad)
    return bad


def _stub(monkeypatch, known):
    import drug_catalog
    import pharmacy_drug_search
    calls = []
    config = object()

    def lookup(cfg, codes):
        assert cfg is config
        calls.append(set(codes))
        return known

    monkeypatch.setattr(pharmacy_drug_search, "config", lambda: config)
    monkeypatch.setattr(drug_catalog, "lookup_many", lookup)
    return calls


def test_one_approved_lookup_and_no_cross_system_join(monkeypatch):
    calls = _stub(monkeypatch, {"900000001": {"name": "合成名", "unit": "ｍＬ"}})
    assert _errors(_line(unit="mL"), _line(name="別規格", unit="瓶"),
                   _line(unit="瓶", standard="mL", factor="10"), _line(unit="瓶", standard="mg", factor="10"),
                   _line("900000002"), _line("900000001", "mhlw_material", form="6", name="合成材料")) == [
        "lines.2.drug_name", "lines.2.dosage.conversion", "lines.4.dosage.standard_unit"]
    assert calls == [{"900000001", "900000002"}]


def test_missing_approved_unit_stays_unverified(monkeypatch):
    _stub(monkeypatch, {"900000001": {"name": "合成名", "unit": ""},
                        "900000002": {"name": "合成名"},
                        "900000003": {"name": "合成名", "unit": "錠"}})
    bad = []
    assert products.validate([_line(), _line("900000002"), _line("900000003")], bad) == [1, 2]
    assert not bad
    assert _errors(_line(name="合成別名")) == ["lines.1.drug_name"]


def test_unavailable_billing_code_never_reaches_approval_or_name_lookup(monkeypatch):
    calls = _stub(monkeypatch, {"900000001": {"name": "合成名", "unit": "錠"}})
    monkeypatch.setattr(products.exclusions, "unavailable_codes", lambda: frozenset({"900000001"}))
    assert _errors(_line()) == ["lines.1.drug_code.patient_choice"]
    material = _line("900000001", "mhlw_material", form="6", name="合成材料")
    assert _errors(material) == ["lines.1.drug_code.patient_choice"]
    bad = []
    assert products.validate([_line("900000002", "mhlw_material", form="6")], bad) == [1]
    assert not bad
    assert not calls
    assert not _errors(_line("900000002"))
    assert calls == [{"900000002"}]


def test_transcription_without_an_approved_match(monkeypatch):
    calls = _stub(monkeypatch, {})
    assert not _errors(_line("9999999A1234", "yj"), _line("9999999A1ZZZ", "general_name"),
                       _line("9999999ABZZZ", "general_name"),
                       _line("900000003", "mhlw_material", form="6"))
    assert calls == []
    assert not _errors(_line(name="仮" * 60), _line(name="A" * 180))
    assert calls == [{"900000001"}]
    for name in ("", "仮" * 60 + "a", "A" * 181, "合,成", "合\n成", "仮\ud800", "仮\u200b"):
        assert _errors(_line(name=name)) == ["lines.1.drug_name"]


def test_codes_and_materials_are_not_interchangeable(monkeypatch):
    calls = _stub(monkeypatch, {})
    assert _errors(_line(None, None)) == ["lines.1.code_system", "lines.1.drug_code"]
    for line in (_line(form="6"), _line(system="mhlw_material"), _line("9999999A1234", "yj", form="6"),
                 _line("9999999A1ZZZ", "general_name", form="6"), _line(system="local")):
        assert _errors(line) == ["lines.1.code_system"]
    for code in (None, "", "000000000", "９０００００００１", "90000000", "9000000010", "900000001\n"):
        assert _errors(_line(code)) == ["lines.1.drug_code"]
    for code in products._UNAVAILABLE:
        assert _errors(_line(code, "yj" if len(code) == 12 else "mhlw_medicine")) == ["lines.1.drug_code"]
    for system, code in (("yj", "9999999A1ZZZ"), ("yj", "9999999a1234"), ("general_name", "9999999A1ZZ"),
                         ("general_name", "9999999A1ZZ!"), ("general_name", "9999999A1234"),
                         ("general_name", "999999901ZZZ"), ("general_name", "000000000000")):
        assert _errors(_line(code, system)) == ["lines.1.drug_code"]
    assert not calls


def test_published_unit_exceptions_take_priority_over_the_billing_unit(monkeypatch):
    code = "900000001"
    _stub(monkeypatch, {code: {"name": "合成名", "unit": "錠"}})
    monkeypatch.setattr(products, "_SHEETS", {code})
    monkeypatch.setattr(products, "_STARTER", {"9999999A1234"})
    assert not _errors(_line(unit="シート"), _line(), _line("9999999A1234", "yj", unit="カプセル"))
    assert _errors(_line(unit="シート", standard="錠", factor="28")) == ["lines.1.dosage.conversion"]
    assert _errors(_line("9999999A1234", "yj", unit="シート", standard="カプセル", factor="7")) == [
        "lines.1.dosage.conversion"]
    monkeypatch.setattr(products, "_ENZYMES", {"900000002"})
    assert not _errors(_line("900000002", unit="20000単位"), _line("900000002", unit="g", standard="20000単位", factor="2"))
    assert _errors(_line("900000002", unit="g", standard="20000単位", factor="1")) == ["lines.1.dosage.conversion"]
    monkeypatch.setattr(products, "_FIXED_UNITS", {"900000003": "枚"})
    assert not _errors(_line("900000003", unit="枚"))
    assert _errors(_line("900000003")) == ["lines.1.dosage.conversion"]


def test_whole_sheets_or_explicit_cycles(monkeypatch):
    _stub(monkeypatch, {})
    monkeypatch.setattr(products, "_SHEETS", {"900000001"})
    monkeypatch.setattr(products, "_STARTER", {"900000002"})
    for code, period, unit in (("900000001", 28, "錠"), ("900000002", 7, "カプセル"), ("900000002", 7, "錠")):
        row = _line(code, unit="シート")
        for amount in ("1", "2", "10"):
            row["dosage"]["amount"] = amount
            assert not _errors(row)
        row["dosage"]["amount"] = "0.5"
        assert _errors(row) == ["lines.1.dosage.amount.sheet"]
        row = _line(code, unit=unit)
        for days in (period, period * 2):
            assert not _errors({**row, "days": days})
        bad = [f"lines.1.dosage.amount.cycle{period}"]
        for fields in ({"days": None}, {"days": period - 1}, {"per_day": 2}, {"per_day": None},
                       {"direction": {"form": "2"}}, {"dosage": {**row["dosage"], "amount": "2"}}):
            assert _errors({**row, **fields}) == bad
    assert _errors(_line(unit="カプセル")) == ["lines.1.dosage.unit"]


def test_history_units_match_exact_products_once(monkeypatch):
    from copy import deepcopy
    calls = _stub(monkeypatch, {"900000001": {"name": "合成名", "unit": "ｍＬ"},
                                "622007102": {"name": "合成名", "unit": "瓶"}})
    records = [{"lines": [{}, _line(), _line(name="別名")]},
               {"lines": [_line("622007102")]},
               {"lines": [_line("900000001", "mhlw_material"), _line("900000002")]}]
    original = deepcopy(records)
    products.attach_product_units(records)
    assert records == [dict(original[0], product_units={"2": "ｍＬ"}),
                       dict(original[1], product_units={"1": "キット"}), original[2]]
    assert calls == [{"900000001", "622007102", "900000002"}]
    _stub(monkeypatch, {})
    products.attach_product_units(original)
    assert all("product_units" not in record for record in original)


def test_only_prescription_search_uses_annex_units(monkeypatch):
    import drug_catalog
    import pharmacy_drug_search as search
    item = dict.fromkeys(search.FIELDS, "")
    item.update(code="622007102", code_system="mhlw_medicine", name="合成名", unit="瓶",
                source_edition={"sha256": "a" * 64})
    monkeypatch.setattr(search, "preferred", lambda *args, **kwargs: {})
    monkeypatch.setattr(products, "excluded_medicines", frozenset)
    monkeypatch.setattr(drug_catalog, "search_page", lambda *args, **kwargs: {
        "items": [item], "more": False, "status": "active"})
    assert search.search(None, {}, "合成", prescription=True)["items"][0]["unit"] == "キット"
    assert search.search(None, {}, "合成")["items"][0]["unit"] == "瓶"
    assert products.prescription_unit("610444134", "g") == "20000単位"


def test_selection_checks_visible_identity_in_one_lookup(monkeypatch):
    item = {"name": "合成名", "unit": "錠", "generic_name": "合成成分", "form_code": "1", "generic": True}
    code = "900000001"
    known = {code: item}
    calls = _stub(monkeypatch, known)
    token = products.selection_digest("mhlw_medicine", code, item)
    assert len(token) == 64 and token == bytes.fromhex(token).hex()

    def check(value):
        bad = []
        products.validate([_line(), _line()], bad, selections={2: value})
        return bad

    known[code] = dict(item, source_edition={"dict_id": "別版"}, adopted=True, recent=True)
    assert not check(token)
    assert calls == [{code}]
    error = ["lines.2.drug_name.selection"]
    for invalid in (None, False, [], "", token.upper(), token[:-1], "0" * 64):
        assert check(invalid) == error
    for key, value in (("generic_name", "別成分"), ("generic", False), ("form_code", "6"), ("unit", "瓶")):
        known[code] = dict(item, **{key: value})
        assert error[0] in check(token)
    known.clear()
    assert check(token) == error
