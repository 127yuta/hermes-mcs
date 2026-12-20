"""処方編の用法・分量を一つの経路で確認し、合成台帳で保存から前回Doまで検証する。"""
from contextlib import closing
from copy import deepcopy

import pytest

import drug_catalog
from homecare_records import InvalidFields
from homecare_testkit import connect, first_staff, patient
import pharmacy_directions as directions
import pharmacy_drug_search
import pharmacy_prescriptions as rx
import pharmacy_usage_master as master
from rx_testkit import historical, line


@pytest.fixture
def desk(tmp_path, monkeypatch):
    monkeypatch.setattr(pharmacy_drug_search, "config", lambda: {})
    monkeypatch.setattr(drug_catalog, "lookup_many", lambda cfg, codes: {})
    with closing(connect(tmp_path / "homecare.db")) as db:
        actor = first_staff(db)["staff_id"]
        yield db, actor, patient(db, actor)["patient_id"]


def _values(pid, *lines):
    return {"patient_id": pid, "issued_on": "2026-12-19", "lines": list(lines), "prep_groups": [], "mixes": []}


def _rejected(db, pid, entry, *fields):
    with pytest.raises(InvalidFields) as exc:
        rx.draft(db, _values(pid, entry))
    assert set(exc.value.fields) >= {"lines.1." + field for field in fields}


def test_history_restores_fixed_master_counts_without_changing_lines(desk):
    import pharmacy_api
    db, actor, pid = desk
    official = master.get("1011000400000000")
    first = line(days=7, code=official["code"], usage=official["name"])
    second = line("合成薬B", 2, days=7)
    created = rx.create(db, _values(pid, first, second), actor=actor)
    page = pharmacy_api.read(db, "prescriptions", {"patient": str(pid), "previous": "1"})
    detail = pharmacy_api.read(db, "prescriptions", {"patient": str(pid), "id": str(created["prescription_id"])})
    for record in (page["items"][0], detail["items"][0]):
        assert record["direction_masters"] == {official["code"]: official}
        assert record["lines"] == created["lines"]
        assert rx.draft(db, _values(pid, *record["lines"]))["lines"] == created["lines"]


def test_quantity_basis_and_stored_precision_for_all_forms(desk):
    db, actor, pid = desk
    lines = [line(form="1", days=999, amount="2.000", single="2/3", per_day=3),
             line("合成薬B", 2, form="2", times=999, amount="0.00001", unit="粒"),
             *[line("合成品" + form, pos, form=form, amount="999999.99999", unit="mL", days=13)
               for pos, form in enumerate("34569", 3)]]
    values = _values(pid, *lines)
    draft = rx.draft(db, values)
    assert not db.execute("SELECT 1 FROM pharmacy_prescriptions").fetchone()
    assert draft["unverified_products"] == list(range(1, 8))
    created = rx.create(db, values, actor=actor)
    assert draft["lines"] == created["lines"]
    assert [directions.dispensing_quantity(row) for row in created["lines"]] == [999, 999, 1, 1, 1, 1, 1]
    oral, prn, *rest = created["lines"]
    assert oral["daily_quantity"] == 2 and oral["dose"] == "2/3錠" and oral["dosage"]["amount"] == "2"
    assert prn["dose"] == "0.00001粒" and prn["total_quantity"] == 0.00999 and prn["days"] is None
    assert all(row["total_quantity"] == 999999.99999 and row["dose"] == "" for row in rest)
    assert [row["direction"]["form"] for row in rest] == list("34569")
    updated = rx.update(db, created["prescription_id"], {"note": "合成追記"}, expected_version=1, actor=actor)
    assert updated["lines"] == created["lines"]
    copied = rx.create(db, _values(pid, *updated["lines"]) | {"copied_from": updated["prescription_id"]},
                       expected_source_version=2, actor=actor)
    assert copied["lines"] == updated["lines"] and copied["entry_method"] == "copy"


def test_standalone_supplements_cannot_contradict_explicit_values(desk):
    db, actor, pid = desk
    for days in (1, 3, 31):
        for text in ("隔日", "１日おき", "2日ごと"):
            _rejected(db, pid, line(days=7, interval_days=days, supplements=[{"kind": "3", "text": text}]),
                      "interval_days")
    for supplements in ([{"kind": "5", "text": "１日３回"}],
                        [{"kind": "5", "text": "1日1回"}, {"kind": "5", "text": "1日2回"}]):
        _rejected(db, pid, line(days=7, per_day=1, supplements=supplements), "direction.extra")
    for fields in ({"days": 7, "amount": "3", "single": "1"},
                   {"days": 7, "amount": "3", "per_day": 3},
                   {"days": 7, "amount": "3", "portions": ["1", "2"]},
                   {"days": 7}, {"form": "2", "times": 10}):
        for text in ("２錠", "１回２錠", "2.0 錠", "4/2錠", "1/0錠"):
            supplements = [{"kind": "2", "text": "一包化"}, {"kind": "7", "text": text}]
            _rejected(db, pid, line(supplements=supplements, **fields), "direction.single.2")
    assert not db.execute("SELECT 1 FROM pharmacy_prescriptions").fetchone()

    def oral(text):
        return line(days=7, amount="1", single="1/2", per_day=2,
                    supplements=[{"kind": "5", "text": "1日2回まで"}, {"kind": "7", "text": text}])

    for text in ("０．５錠", "1回量 1/2錠", "0.5 g", "合成薬の指示", "朝は2錠の記載を参照"):
        assert rx.draft(db, _values(pid, oral(text)))["lines"][0]["direction"]["supplements"][1]["text"] == text
    # A dose for the group is not a dose of each drug. Check singularity again on a correction.
    first, second = oral("1錠"), {**oral("1錠"), "drug_name": "合成薬B"}
    record = rx.create(db, _values(pid, first, second), actor=actor)
    patch = {"lines": [first], "prep_groups": [], "mixes": []}
    with pytest.raises(InvalidFields) as exc:
        rx.update(db, record["prescription_id"], patch, expected_version=1, actor=actor)
    assert exc.value.fields == ["lines.1.direction.single.2"]
    assert rx.prescription(db, record["prescription_id"]) == record
    dose = line(days=7, supplements=[{"kind": "5", "text": "1日2回"}])
    assert rx.draft(db, _values(pid, dose))["lines"][0]["per_day"] is None


def test_official_names_are_exact_and_missing_supplements_stop_each_entry(desk):
    db, _, pid = desk
    required = 0
    for code in master._index():
        entry = master.get(code)
        supplements = []
        if entry["site"] in (2, 3):
            supplements.append({"kind": "6", "text": "左側" if entry["site"] == 2 else "合成部位"})
        if entry["guide"] or entry["condition"] or entry["timing"] or entry["interval"] or entry["clock"]:
            clock = "・".join(f"{hour + 7}時" for hour in range(entry["per_day"] or 0))
            supplements.append({"kind": "5", "text": "1日11回" if entry["specify_count"] else
                                clock if entry["clock"] else "合成の条件"})
        form = {"1": "1", "2": "3", "3": "5", "4": "5"}[code[0]]
        if code[0] == "1" and code[2] == "5":
            form = "2"
        drug = line(form=form, code=code, usage=entry["name"], supplements=supplements,
                    days=7 if form == "1" else None, times=7 if form == "2" else None,
                    per_day=11 if entry["specify_count"] else None)
        result = rx.draft(db, _values(pid, drug))["lines"][0]
        assert result["usage"] == entry["name"] and result["direction"]["code"] == code
        assert result["direction"]["supplements"] == supplements
        if supplements:
            required += 1
            for i, omitted in enumerate(supplements):
                other = deepcopy(drug)
                other["direction"]["supplements"].pop(i)
                _rejected(db, pid, other, "direction.site" if omitted["kind"] == "6" else "direction.extra")
    assert required == 595


def test_official_version_counts_and_sites(desk):
    db, _, pid = desk
    oral = line(code="1013044400000000", usage="１日３回朝昼夕食後　服用", days=7)
    accepted = rx.draft(db, _values(pid, oral))["lines"][0]
    assert accepted["per_day"] == 3
    _rejected(db, pid, oral | {"per_day": 2}, "per_day")
    _rejected(db, pid, oral | {"usage": oral["usage"].replace("　", " ")}, "usage")
    _rejected(db, pid, line(usage="1日3回 朝昼夕食後 服用", days=7), "direction.code")
    for key, value in (("edition", "20251031"), ("code", "3211100000000000"), ("code", "101"), ("code", [])):
        _rejected(db, pid, oral | {"direction": {**oral["direction"], key: value}}, "direction." + key)
    entry = next(row for row in master.search("点眼", 50) if row["site"] == 2 and not row["guide"] and not row["condition"])
    incomplete = line(form="3", usage=entry["name"], code=entry["code"], supplements=[{"kind": "6", "text": "眼"}])
    _rejected(db, pid, incomplete, "direction.side")
    guide = line(form="3", code="2K7Z000000000000", usage="１日○回　うがい", per_day=12,
                 supplements=[{"kind": "5", "text": "1日11回"}])
    _rejected(db, pid, guide, "direction.extra")
    assert rx.draft(db, _values(pid, guide | {"per_day": 11}))["lines"][0]["usage"] == guide["usage"]


def test_rp_supplements_and_derived_fields_cannot_diverge(desk):
    db, actor, pid = desk
    left = line("合成甲", days=7, supplements=[{"kind": "5", "text": "合成 朝"}])
    right = line("合成乙", days=7, supplements=[{"kind": "5", "text": "合成 昼"}])
    with pytest.raises(InvalidFields) as exc:
        rx.create(db, _values(pid, left, right), actor=actor)
    assert "lines.2.direction" in exc.value.fields
    for key, value in (("dose", "1錠"), ("daily_quantity", 2), ("daily_quantity", True), ("total_unit", "袋"),
                       ("total_quantity", 1), ("line_kind", "other"), ("usage_read", "rule")):
        _rejected(db, pid, left | {key: value}, key)
    prn = line(form="2", times=3, amount="0.25", unit="a" * 18)
    _rejected(db, pid, prn | {"total_quantity": 0.5}, "total_quantity")
    assert rx.draft(db, _values(pid, prn))["lines"][0]["total_quantity"] == 0.75
    _rejected(db, pid, line(), "days")
    _rejected(db, pid, line(form="2", days=5), "times")
    _rejected(db, pid, line(form="2", days=5, times=2), "days")


def test_limits_and_malformed_inputs_are_field_errors(desk):
    db, _, pid = desk
    for label in ("あ" * 50, "a" * 150):
        assert rx.draft(db, _values(pid, line(usage=label, days=1)))["lines"][0]["usage"] == label
        _rejected(db, pid, line(usage=label + "a", days=1), "usage")
    for label in (" 合成", "合成\n", "合成,末", "合成\udc01", "合成\x00", None, False, []):
        _rejected(db, pid, line(usage=label, days=1), "usage")
    for bad in (None, 3, {}, [False], [{"kind": "9", "text": "部位"}], [{"kind": "5", "text": "あ" * 51}],
                [{"kind": "6", "text": "合成"}] * 2, [{"kind": "7", "text": str(i)} for i in range(100)]):
        drug = line(days=1)
        drug["direction"]["supplements"] = bad
        with pytest.raises(InvalidFields) as exc:
            rx.draft(db, _values(pid, drug))
        assert any(field.startswith("lines.1.direction.supplements") for field in exc.value.fields)


def test_old_lines_can_be_read_but_not_saved_or_copied_as_free_text(desk):
    db, actor, pid = desk
    plain = _values(pid, {"drug_name": "合成旧薬", "usage": "合成用法", "dose": "合成自由欄", "days": 3})
    old = historical(db, plain, actor=actor)
    for data in (plain, {**plain, "copied_from": old["prescription_id"]}):
        with pytest.raises(InvalidFields):
            rx.create(db, data, actor=actor)
        with pytest.raises(InvalidFields):
            rx.draft(db, data)
    assert rx.prescription(db, old["prescription_id"])["lines"][0]["dose"] == "合成自由欄"
    fixed = rx.update(db, old["prescription_id"], {"lines": [line(days=3)], "prep_groups": [], "mixes": []},
                      expected_version=1, actor=actor)
    with pytest.raises(ValueError, match="stale_client"):
        rx.update(db, old["prescription_id"], {"lines": plain["lines"]}, expected_version=2, actor=actor)
    assert rx.prescription(db, old["prescription_id"]) == fixed


def test_copy_and_update_need_explicit_clear_of_details(desk):
    db, actor, pid = desk
    first = line("合成甲", days=14, amount="4", portions=["1", "1", "2"],
                 supplements=[{"kind": "3", "text": "隔日"}])
    second = line("合成乙", 2, days=3, amount="2", single="2/3", per_day=3, unit="包")
    second["dosage"].update(standard_unit="g", conversion="0.5")
    third = line("合成丙", 3, form="9")
    third["direction"]["form_name"] = "合成"
    source = rx.create(db, _values(pid, first, second, third), actor=actor)
    key = source["prescription_id"]
    for index, field, name in ((0, "direction", "supplements"), (0, "dosage", "portions"), (1, "dosage", "single"),
                               (1, "dosage", "conversion"), (1, "dosage", "standard_unit"), (2, "direction", "form_name")):
        drug = deepcopy([first, second, third][index])
        del drug[field][name]
        # Clear the other half to keep a valid conversion pair: the missing key itself must still block the write.
        if name in ("conversion", "standard_unit"):
            drug[field]["conversion" if name == "standard_unit" else "standard_unit"] = ""
        patch = {"lines": [first, second, third], "prep_groups": [], "mixes": []}
        patch["lines"][index] = drug
        copy = _values(pid, *patch["lines"]) | {"copied_from": key}
        with pytest.raises(ValueError, match="stale_client"):
            rx.draft(db, patch, prescription_id=key)
        with pytest.raises(ValueError, match="stale_client"):
            rx.update(db, key, patch, expected_version=1, actor=actor)
        with pytest.raises(ValueError, match="stale_client"):
            rx.create(db, copy, expected_source_version=1, actor=actor)
    assert rx.prescription(db, key) == source
    assert db.execute("SELECT COUNT(*) FROM pharmacy_prescriptions").fetchone()[0] == 1
    raw = _values(pid, line("合成甲", days=14, amount="4")) | {"copied_from": key}
    clear = rx.create(db, raw, expected_source_version=1, actor=actor)["lines"][0]
    assert clear["dosage"]["portions"] == [] and clear["direction"]["supplements"] == []


def test_copy_and_update_require_an_explicit_schedule_when_previously_recorded(desk):
    db, actor, pid = desk
    original = line(days=14, per_day=2, timings=["morning", "evening"], interval_days=2)
    source = rx.create(db, _values(pid, original), actor=actor)
    key = source["prescription_id"]
    for field in ("timings", "per_day", "interval_days"):
        incomplete = {k: v for k, v in original.items() if k != field}
        patch = {"lines": [incomplete], "prep_groups": [], "mixes": []}
        with pytest.raises(ValueError, match="stale_client"):
            rx.draft(db, patch, prescription_id=key)
        with pytest.raises(ValueError, match="stale_client"):
            rx.update(db, key, patch, expected_version=1, actor=actor)
        with pytest.raises(ValueError, match="stale_client"):
            rx.create(db, {**_values(pid, incomplete), "copied_from": key}, expected_source_version=1, actor=actor)
    assert rx.prescription(db, key) == source
    clear = dict(original, timings=[], per_day=None, interval_days=None)
    copied = rx.create(db, {**_values(pid, clear), "copied_from": key}, expected_source_version=1, actor=actor)
    saved = copied["lines"][0]
    assert saved["timings"] == [] and saved["per_day"] is None and saved["interval_days"] is None
    # Reusing a master entry with a fixed count always supplies that count, even without a second copy.
    fixed = line(days=14, usage="１日３回朝昼夕食後　服用", code="1013044400000000")
    first = rx.create(db, _values(pid, fixed), actor=actor)
    values = {"lines": [fixed], "prep_groups": [], "mixes": []}
    corrected = rx.update(db, first["prescription_id"], values, expected_version=1, actor=actor)
    assert corrected["lines"][0]["per_day"] == 3


def test_empty_sibling_cannot_mask_a_missing_schedule_on_a_retained_drug(desk):
    db, actor, pid = desk
    first = line(days=7, per_day=2, interval_days=2, timings=["morning", "evening"])
    second = line(rp_no=2, days=7, per_day=None, interval_days=None, timings=[])
    before = rx.create(db, _values(pid, first, second), actor=actor)
    key = before["prescription_id"]
    audit_count = db.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0]
    for field in ("per_day", "timings", "interval_days"):
        missing = {k: v for k, v in first.items() if k != field}
        for sent in ([missing, second], [dict(second, rp_no=1), dict(missing, rp_no=2)], [missing]):
            patch = {"lines": sent, "prep_groups": [], "mixes": []}
            copy = {**_values(pid, *sent), "copied_from": key}
            with pytest.raises(ValueError, match="stale_client"):
                rx.draft(db, patch, prescription_id=key)
            with pytest.raises(ValueError, match="stale_client"):
                rx.draft(db, copy, expected_source_version=1)
            with pytest.raises(ValueError, match="stale_client"):
                rx.update(db, key, patch, expected_version=1, actor=actor)
            with pytest.raises(ValueError, match="stale_client"):
                rx.create(db, copy, actor=actor, expected_source_version=1)
    assert rx.prescription(db, key) == before
    assert db.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0] == audit_count
    switched = {"lines": [dict(second, rp_no=1), dict(first, rp_no=2)], "prep_groups": [], "mixes": []}
    edited = rx.update(db, key, switched, expected_version=1, actor=actor)
    assert [row["interval_days"] for row in edited["lines"]] == [None, 2]
    cleared = {**_values(pid, dict(second, rp_no=1)), "copied_from": key}
    assert rx.create(db, cleared, actor=actor, expected_source_version=2)["lines"][0]["interval_days"] is None
    # A different coded medicine with the same display name need not repeat the first medicine's fields.
    other = line(rp_no=2, days=7, drug_code="690000002")
    source = rx.create(db, _values(pid, first, other), actor=actor)
    separate = {"lines": [first, other], "prep_groups": [], "mixes": []}
    assert rx.draft(db, separate, prescription_id=source["prescription_id"])["lines"][1]["timings"] == []
