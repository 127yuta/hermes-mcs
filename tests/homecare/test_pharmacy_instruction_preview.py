"""処方プレビューの追加指示を、同じ確認内容で保存した合成台帳の応答と照合する。"""
import pytest

from homecare_records import InvalidFields
from homecare_testkit import REGISTRY, staff_and_patient
import pharmacy_api
import pharmacy_rx_products as products
from test_pharmacy_instructions import _crush, _packing_item, _qty, _schedule_item, _two_lines
from test_pharmacy_instructions_x13_x17 import _confirmed_block, _inst
import test_pharmacy_read_register as reads
from test_pharmacy_read_register import desk as desk
import test_pharmacy_rx_complex_cases as x01
from test_pharmacy_x16_acceptance import _complex_instructions, _previous


def _preview(db, request, *, allowed=None):
    before = db.total_changes
    shown = pharmacy_api.write(db, "prescription.preview", request, actor=None, registry=REGISTRY, allowed=allowed)
    assert db.total_changes == before
    return shown


def _save(db, actor, request, shown):
    op = "prescription.update" if "id" in request else "prescription.create"
    return pharmacy_api.write(db, op, {**request, "expected_digest": shown["digest"]},
                              actor=actor, registry=REGISTRY)["record"]


@pytest.mark.parametrize("name,count", [("crush_mix_pack", 4), ("two_sites", 2), ("continuous_rescue", 2)])
def test_x16_preview_and_previous_do_match_their_own_saved_instructions(db, monkeypatch, name, count):
    monkeypatch.setattr(products, "_lookup", x01._lookup)
    actor, pid = staff_and_patient(db)
    values = x01._manual(x01.CASES[name], pid)
    values["instructions"] = _complex_instructions(name)
    request = {"values": values}
    shown = _preview(db, request)
    assert len(shown["instructions"]) == count
    saved = _save(db, actor, request, shown)
    assert shown["instructions"] == values["instructions"] == saved["instructions"]

    previous = _previous(saved)
    checked = _preview(db, previous)
    copied = _save(db, actor, previous, checked)
    assert checked["instructions"] == previous["values"]["instructions"] == copied["instructions"]


def test_previous_do_clears_pca_only_on_the_original_drug_without_reusing_checks(db, monkeypatch):
    monkeypatch.setattr(products, "_lookup", x01._lookup)
    actor, pid = staff_and_patient(db)
    values = x01._manual(x01.CASES["continuous_rescue"], pid)
    pca, rescue = _complex_instructions("continuous_rescue")
    pca["value"]["confirmation"] = _confirmed_block(actor)
    request = {"values": {**values, "instructions": [pca, rescue]}}
    saved = _save(db, actor, request, _preview(db, request))
    previous = _previous(saved)
    draft = previous["values"]
    drug, diluent, tablet = draft["lines"]
    draft["lines"] = [diluent, drug, tablet]
    pending, prn = draft["instructions"]
    moved = dict(pending, targets=[{"scope": "line", "number": 2}])
    for order, field in (
        (pending, "targets"),  # 元の行番号は希釈液に変わった。
        (dict(moved, targets=prn["targets"]), "targets"),
        (dict(moved, timings=["morning"]), "targets"),
        (dict(moved, status="none"), "reconfirm"),
        (dict(moved, starts_on=draft["issued_on"]), "reconfirm"),
        (dict(moved, status="confirmed", value=pca["value"]), "reconfirm"),
        (dict(pending, kind=prn["kind"], targets=prn["targets"]), "reconfirm"),
    ):
        draft["instructions"] = [order]
        with pytest.raises(InvalidFields) as error:
            _preview(db, previous)
        assert error.value.fields == [f"instructions.1.{field}"]
        with pytest.raises(InvalidFields) as error:
            _save(db, actor, previous, {"digest": "invalid"})
        assert error.value.fields == [f"instructions.1.{field}"]
    draft["instructions"] = [moved, prn]
    shown = _preview(db, previous)
    copied = _save(db, actor, previous, shown)
    assert shown["instructions"] == copied["instructions"] == [moved, prn]
    assert moved["status"] == "unknown" and "value" not in moved


@pytest.mark.parametrize("history", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
def test_two_drugs_clear_an_applied_infusion_independently(db, monkeypatch, history, reverse):
    monkeypatch.setattr(products, "_lookup", x01._lookup)
    actor, pid = staff_and_patient(db)
    values = x01._manual(x01.CASES["continuous_rescue"], pid)
    values["lines"] = values["lines"][:2]
    targets = [[{"scope": "line", "number": n}] for n in (1, 2)]
    flow = {"route": "continuous_iv", "rate": {"amount": "1", "numerator_unit": "mL", "time_unit": "hour"}}
    values["instructions"] = [
        _inst("continuous_infusion", targets[0], dict(flow, applied_at="2026-12-20T09:00")),
        _inst("continuous_infusion", targets[1], status="unknown"),
    ]
    request = {"values": values}
    saved = _save(db, actor, request, _preview(db, request))
    copy = _previous(saved)
    if history:
        del copy["expected_previous_key"]
    first, second = copy["values"]["instructions"]
    cleared = dict(second, targets=first["targets"])
    orders = [second, cleared] if reverse else [cleared, second]
    for duplicate in (cleared, second):
        copy["values"]["instructions"] = [duplicate, duplicate]
        with pytest.raises(InvalidFields) as error:
            _preview(db, copy)
        assert error.value.fields == ["instructions.2.duplicate"]
    copy["values"]["instructions"] = orders
    shown = _preview(db, copy)
    assert shown["instructions"] == orders
    assert _save(db, actor, copy, shown)["instructions"] == orders


@pytest.mark.parametrize("history", [False, True])
def test_repeated_injection_rows_require_explicit_corrections_when_copied(db, history):
    from rx_testkit import line

    actor, pid = staff_and_patient(db)
    drug = line("合成注射薬", form="5", unit="管", route="continuous_sc")
    flow = {"route": "continuous_sc", "rate": {"amount": "1", "numerator_unit": "mL", "time_unit": "hour"}}
    targets = [[{"scope": "line", "number": n}] for n in (1, 2)]
    orders = [_inst("continuous_infusion", target, dict(flow, applied_at=f"2026-12-20T{time}+09:00"))
              for target, time in zip(targets, ("18:00:12", "19:30:15"), strict=True)]
    request = {"values": {"patient_id": pid, "issued_on": "2026-12-20", "institution": "合成医院",
                          "lines": [drug, dict(drug)], "instructions": orders}}
    saved = _save(db, actor, request, _preview(db, request))
    copy = _previous(saved)
    if history:
        del copy["expected_previous_key"]
    copied = copy["values"]["instructions"]
    for item in copied:
        item.pop("value")
        item["status"] = "unknown"
    with pytest.raises(InvalidFields) as error:
        _preview(db, copy)
    assert error.value.fields == ["instructions.1.targets"]
    for item in copied:
        item["origin"] = {"kind": "corrected"}
    shown = _preview(db, copy)
    created = _save(db, actor, copy, shown)
    assert created["copied_from"] == saved["prescription_id"]
    assert created["instructions"] == shown["instructions"] == copied
    assert saved["instructions"] == orders


def test_history_copy_can_keep_or_clear_one_applied_infusion_only_once(db, monkeypatch):
    monkeypatch.setattr(products, "_lookup", x01._lookup)
    actor, pid = staff_and_patient(db)
    values = x01._manual(x01.CASES["continuous"], pid)
    target = [{"scope": "line", "number": 1}]
    flow = {"route": "continuous_sc", "rate": {"amount": "1", "numerator_unit": "mL", "time_unit": "hour"}}
    values["instructions"] = [_inst("continuous_infusion", target, dict(flow, applied_at="2026-12-20T09:00"))]
    request = {"values": values}
    saved = _save(db, actor, request, _preview(db, request))
    history = _previous(saved)
    del history["expected_previous_key"]
    origin = history["values"]["instructions"][0]["origin"]
    kept = dict(_inst("continuous_infusion", target, flow), origin=origin)
    pending = dict(_inst("continuous_infusion", target, status="unknown"), origin=origin)
    for order in (kept, pending):
        history["values"]["instructions"] = [order]
        assert _preview(db, history)["instructions"] == [order]
    history["values"]["instructions"] = [pending, kept]
    with pytest.raises(InvalidFields) as error:
        _preview(db, history)
    assert error.value.fields == ["instructions.2.targets"]


def test_preview_normalizes_values_but_preserves_instruction_and_target_order(db):
    actor, pid = staff_and_patient(db)
    targets = [{"scope": "line", "number": n} for n in (2, 1)]
    packing = _packing_item(targets, {"method": "one_pack", "group_label": "　合成包 "}, timings=["morning", "evening"])
    schedule = _schedule_item(1, {"pattern": "weekdays", "weekdays": ["sun", "mon"], "quantity": _qty("０００．５０")})
    request = {"values": _two_lines(pid, instructions=[schedule, packing])}
    shown = _preview(db, request)
    assert shown["instructions"] == [
        _schedule_item(1, {"pattern": "weekdays", "weekdays": ["mon", "sun"], "quantity": _qty("0.5")}),
        _packing_item(targets, {"method": "one_pack", "group_label": "合成包"}, timings=["evening", "morning"]),
    ]
    assert _save(db, actor, request, shown)["instructions"] == shown["instructions"]
    duplicate = _preview(db, request)
    assert duplicate["registration"]["count"] == 1
    assert duplicate["instructions"] == shown["instructions"]
    assert not {"selection", "source_id", "instruction_version", "instruction_drafts"} & duplicate.keys()


def test_preview_rejects_conflicting_instructions_before_registration(db):
    _, pid = staff_and_patient(db)
    target = [{"scope": "line", "number": 1}]
    items = [_packing_item(target, {"method": method}, timings=["morning"]) for method in ("one_pack", "excluded")]
    before = db.total_changes
    with pytest.raises(InvalidFields) as error:
        _preview(db, {"values": _two_lines(pid, instructions=items)})
    assert error.value.fields == ["instructions.2.conflict"]
    assert db.total_changes == before


def test_correction_carries_over_only_in_scope_and_requires_review_of_changes(db):
    actor, pid = staff_and_patient(db)
    paper = {"issued_on": "2026-12-20", "split": {"total": 2, "current": 1}}
    request = {"values": _two_lines(pid, instructions=[_crush(1)], paper_origin=paper)}
    saved = _save(db, actor, request, _preview(db, request))
    edit = {"id": saved["prescription_id"], "expected_version": saved["version"]}
    header = {**edit, "values": {"note": "合成訂正"}}
    with pytest.raises(ValueError, match="project_not_allowed"):
        _preview(db, header, allowed=set())
    shown = _preview(db, header)
    assert shown["instructions"] == saved["instructions"]
    assert shown["paper_origin"]["split"] == paper["split"]
    assert shown["three_layer"]["layers"]["paper_origin"]["present"]
    rows = {key: saved[key] for key in ("lines", "prep_groups", "mixes")}
    with pytest.raises(ValueError, match="stale_client"):
        _preview(db, {**edit, "values": rows})
    previous = _previous(saved)
    del previous["values"]["instructions"]
    with pytest.raises(ValueError, match="stale_client"):
        _preview(db, previous)

    change = {**edit, "values": {**header["values"], "instructions": [_crush(2, amount="０１／０２")]}}
    revised = _preview(db, change)
    assert revised["instructions"] == [_crush(2, amount="1/2")]
    with pytest.raises(InvalidFields) as error:
        _save(db, actor, change, shown)
    assert error.value.fields == ["expected_digest"]
    updated = _save(db, actor, change, revised)
    assert updated["instructions"] == revised["instructions"]
    clear = {**edit, "expected_version": updated["version"], "values": {"instructions": []}}
    empty = _preview(db, clear)
    assert "instructions" not in empty
    assert "instructions" not in _save(db, actor, clear, empty)


def test_no_instructions_keeps_the_optional_response_field_absent(db):
    actor, pid = staff_and_patient(db)
    request = {"values": _two_lines(pid)}
    shown = _preview(db, request)
    assert "instructions" not in shown
    assert _preview(db, {"values": _two_lines(pid, instructions=[])}) == shown
    with pytest.raises(InvalidFields) as error:
        _preview(db, {"values": _two_lines(pid, instructions=None)})
    assert error.value.fields == ["instructions"]
    assert "instructions" not in _save(db, actor, request, shown)


def test_book_supplements_do_not_replace_an_explicit_omitted_status_or_its_receipt(desk):
    values, read = reads.reviewed(desk, reads.scanned(desk))
    plain = reads.preview(desk, values, read)
    assert "instructions" not in plain
    values["instructions"] = [_schedule_item(1, None, status="omitted")]
    shown = reads.preview(desk, values, read)
    assert shown["digest"] != plain["digest"]
    request = {"values": values, "read": read, "expected_digest": shown["digest"], "request_key": reads.key()}
    saved = reads.write(desk, "prescription.create", request)["record"]
    assert shown["instructions"] == values["instructions"] == saved["instructions"]
    assert reads.write(desk, "prescription.create", request)["record"] == saved
