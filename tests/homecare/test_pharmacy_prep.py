"""調剤のグループ・混合・包外の検査と、剤の形の写す文字・前回との違い（#1084 グループ①）。

設計 rx_design_v4 の 2.6・2.11・2.12。データはすべて完全合成。"""
from contextlib import closing

import pytest

import homecare_records as records
from homecare_testkit import REGISTRY, connect, first_staff, patient
import pharmacy_api
from rx_testkit import historical, line as rx_line
import pharmacy_copy as copying
import pharmacy_prescriptions as rx
import pharmacy_previsit
import pharmacy_rp


@pytest.fixture
def ledger(tmp_path):
    with closing(connect(tmp_path / "homecare.db")) as db:
        actor = first_staff(db)["staff_id"]
        yield db, actor, patient(db, actor)["patient_id"]


def _line(name, rp, **fields):
    return rx_line(name, rp, **{"usage": "1日1回 朝食後", "timings": ["morning"], "per_day": 1,
                                "days": 14, "started_on": "2026-12-02", **fields})


def _topical(name, rp, **fields):
    return rx_line(name, rp, form="3", usage="1日2回 患部に塗布", started_on="2026-12-02",
                   **{"amount": "50", "unit": "g", **fields})


def _group(number, kind, positions, label="", timings=(), note=""):
    return {"group_no": number, "kind": kind, "label": label, "timings": list(timings), "note": note,
            "positions": list(positions)}


def _values(pid, lines, groups=(), mixes=()):
    return {"patient_id": pid, "issued_on": "2026-12-01", "institution": "合成クリニック", "lines": lines,
            "prep_groups": list(groups), "mixes": list(mixes)}


def _sample(pid):
    """Rp1 three tablets (one kept out of the pack), Rp2 an as-needed tablet, Rp3 two mixed ointments, Rp4 an infusion."""
    return _values(pid, [
        _line("見本錠A", 1), _line("見本錠B", 1), _line("見本錠C", 1, pack_exclusion="moisture"),
        rx_line("見本頓用錠", 2, form="2", usage="疼痛時", times=10, started_on="2026-12-02"),
        _topical("見本軟膏L", 3, mix_no=1), _topical("見本クリームM", 3, mix_no=1),
        rx_line("見本注射液", 4, form="5", unit="袋", usage="点滴", route="central_venous",
                administration="持続 40mL/時", days=14, started_on="2026-12-02")],
        groups=[_group(1, "one_pack", (1, 2), "包A", ("morning",)), _group(2, "crush", (1,))],
        mixes=[{"mix_no": 1, "rp_no": 3, "ratio_text": "1:1", "note": ""}])


def test_groups_and_mixes_are_saved_with_the_marks_the_server_writes(ledger):
    db, actor, pid = ledger
    saved = rx.create(db, _sample(pid), actor=actor)
    assert saved["prep_groups"] == [_group(1, "one_pack", (1, 2), "包A", ("morning",)), _group(2, "crush", (1,))]
    assert saved["mixes"] == [{"mix_no": 1, "rp_no": 3, "ratio_text": "1:1", "note": ""}]
    assert [line["one_pack"] for line in saved["lines"]] == [True, True, None, None, None, None, None]
    assert [line["mixing"] for line in saved["lines"]] == [None, None, None, None, True, True, None]
    assert [line["mix_no"] for line in saved["lines"]] == [None, None, None, None, 1, 1, None]
    assert rx.prescription(db, saved["prescription_id"]) == saved
    # The read shape goes back in unchanged; groups and mixes are rewritten with the lines in one transaction.
    again = rx.update(db, saved["prescription_id"], {k: saved[k] for k in ("lines", "prep_groups", "mixes")},
                      expected_version=1, actor=actor)
    assert {k: again[k] for k in ("lines", "prep_groups", "mixes")} == {k: saved[k] for k in ("lines", "prep_groups", "mixes")}
    fewer = rx.update(db, saved["prescription_id"], {"lines": saved["lines"][:2], "prep_groups": [saved["prep_groups"][0]],
                                                     "mixes": []}, expected_version=2, actor=actor)
    assert fewer["prep_groups"] == [saved["prep_groups"][0]] and fewer["mixes"] == []
    assert db.execute("SELECT count(*) FROM pharmacy_prescription_prep_members").fetchone()[0] == 2
    assert db.execute("SELECT count(*) FROM pharmacy_prescription_mixes").fetchone()[0] == 0


def _broken(pid, change):
    values = _sample(pid)
    change(values)
    return values


@pytest.mark.parametrize("change, field", [
    (lambda v: v["prep_groups"][0].update(positions=[1, 9]), "prep_groups.1.positions"),   # 無い行
    (lambda v: v["prep_groups"][0].update(positions=[]), "prep_groups.1.positions"),
    (lambda v: v["prep_groups"][1].update(group_no=3), "prep_groups.2.group_no"),           # 欠番
    (lambda v: v["prep_groups"][0].update(kind="bag"), "prep_groups.1.kind"),
    (lambda v: v["prep_groups"][0].update(timings=["midnight"]), "prep_groups.1.timings"),
    (lambda v: v["prep_groups"][0].update(label="仮" * 21), "prep_groups.1.label"),
    (lambda v: v["prep_groups"][0].update(positions=[1, 2, 3]), "lines.3.pack_exclusion"),  # 包外の行は一包化に入れない
    (lambda v: v["lines"][5].update(mix_no=None), "mixes.1"),                                # 混合は2行以上
    (lambda v: v["lines"][3].update(mix_no=1), "lines.4.mix_no"),                           # 混合は同じ剤の中だけ
    (lambda v: v["mixes"][0].update(rp_no=2), "mixes.1.rp_no"),
    (lambda v: v["lines"][0].update(mix_no=2), "lines.1.mix_no"),                           # 組みの無い番号
    (lambda v: v["mixes"].append({"mix_no": 3, "rp_no": 3, "ratio_text": "", "note": ""}), "mixes.2.mix_no"),
    (lambda v: v["mixes"][0].update(ratio_text="仮" * 41), "mixes.1.ratio_text"),
    (lambda v: v.update(prep_groups={"group_no": 1}), "prep_groups"),
])
def test_groups_mixes_and_exclusions_are_checked(ledger, change, field):
    db, actor, pid = ledger
    with pytest.raises(records.InvalidFields) as error:
        rx.create(db, _broken(pid, change), actor=actor)
    assert field in error.value.fields, error.value.fields
    assert db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0] == 0


def test_one_pack_supplement_needs_a_packable_drug_in_the_same_rp(ledger):
    db, actor, pid = ledger
    supplements = [{"kind": "2", "text": "一包化"}]
    excluded = _line("見本錠B", 2, supplements=supplements, pack_exclusion="moisture")
    values = _values(pid, [_line("見本錠A", 1), excluded])
    for submit in (lambda: rx.draft(db, values), lambda: rx.create(db, values, actor=actor)):
        with pytest.raises(records.InvalidFields) as error:
            submit()
        assert "lines.2.pack_exclusion" in error.value.fields

    values["lines"].append(_line("見本錠C", 2, supplements=supplements))
    saved = rx.create(db, values, actor=actor)
    assert copying.full_text(saved).count("一包化") == 1
    key = saved["prescription_id"]
    correction = {k: saved[k] for k in ("lines", "prep_groups", "mixes")}
    correction["lines"] = [*saved["lines"][:2], dict(saved["lines"][2], pack_exclusion="light")]
    with pytest.raises(records.InvalidFields) as error:
        rx.update(db, key, correction, expected_version=1, actor=actor)
    assert "lines.3.pack_exclusion" in error.value.fields
    with pytest.raises(records.InvalidFields) as error:
        rx.create(db, dict(values, **correction, copied_from=key), expected_source_version=1, actor=actor)
    assert "lines.2.pack_exclusion" in error.value.fields
    assert rx.prescription(db, key) == saved


def test_groups_need_the_rp_form(ledger):
    db, actor, pid = ledger
    values = {"patient_id": pid, "issued_on": "2026-12-01", "lines": [rx_line("合成錠", None, days=7)],
              "prep_groups": [_group(1, "one_pack", (1,))]}
    with pytest.raises(records.InvalidFields) as error:
        rx.create(db, values, actor=actor)
    assert "lines.1.rp_no" in error.value.fields
    # The electronic API now rejects the missing number before group validation.
    errors = []
    pharmacy_rp.clean_prep(values["prep_groups"], [], values["lines"], errors)
    assert "prep_groups" in errors


def test_old_marks_stay_marks_and_never_become_groups(ledger):
    db, actor, pid = ledger
    legacy = historical(db, {"patient_id": pid, "issued_on": "2026-12-01", "lines": [
        {"drug_name": "合成錠A", "days": 7, "one_pack": True}, {"drug_name": "合成軟膏", "mixing": True}]}, actor=actor)
    assert legacy["prep_groups"] == [] and legacy["mixes"] == []
    assert legacy["rp_numbers"] == [1, 2]
    lines = [rx_line("合成錠A", 1, days=7, one_pack=legacy["lines"][0]["one_pack"]),
             rx_line("合成軟膏", 2, form="3", unit="g", mixing=legacy["lines"][1]["mixing"])]
    saved = rx.update(db, legacy["prescription_id"], {"lines": lines, "prep_groups": [], "mixes": []},
                      expected_version=1, actor=actor)
    assert [(line["one_pack"], line["mixing"]) for line in saved["lines"]] == [(True, None), (None, True)]
    assert saved["prep_groups"] == [] and saved["mixes"] == []


def test_the_copy_text_of_the_rp_form(ledger):
    db, actor, pid = ledger
    saved = rx.create(db, _sample(pid), actor=actor)
    assert copying.full_text(saved) == "\n".join([
        "処方日 2026-12-01",
        "合成クリニック",
        "Rp1 見本錠A 1日量 1錠、見本錠B 1日量 1錠、見本錠C 1日量 1錠／内服 1日1回 朝食後 14日分",
        "Rp2 見本頓用錠 1回量 1錠／頓服 疼痛時 10回分（10錠）",
        "Rp3 見本軟膏L 総量 50g、見本クリームM 総量 50g／外用 1日2回 患部に塗布",
        "Rp4 見本注射液 総量 1袋／注射 点滴 中心静脈 持続 40mL/時 14日間",
        "一包化: 包A(朝) 見本錠A・見本錠B",
        "粉砕: 粉砕2 見本錠A",
        "包外: 見本錠C（吸湿）",
        "混合: 混1 見本軟膏L＋見本クリームM 1:1"])
    assert copying.line_text(saved, 4) == "見本頓用錠 1回量 1錠 頓服 疼痛時 10回分（10錠）"


def test_the_old_form_copies_as_before_except_an_old_prn_count(ledger):
    db, actor, pid = ledger
    legacy = historical(db, {"patient_id": pid, "issued_on": "2026-12-01", "institution": "合成病院", "lines": [
        {"drug_name": "合成錠", "dose": "1錠", "usage": "朝食後", "days": 14},
        {"drug_name": "合成頓用錠", "dose": "1錠", "usage": "疼痛時"},
        {"drug_name": "合成外用薬", "usage": "塗布", "days": 30}]}, actor=actor)
    db.execute("UPDATE pharmacy_prescription_lines SET line_kind='prn', days=10 WHERE position=2")
    text = copying.full_text(rx.prescription(db, legacy["prescription_id"]))
    assert text == "処方日 2026-12-01\n合成病院\n合成錠 1錠 朝食後 14日分\n合成頓用錠 1錠 疼痛時 10回分\n合成外用薬 塗布 30日分"


def test_differences_name_counts_totals_route_and_exclusions():
    blank = {"rp_no": None, "times": None, "total_quantity": None, "total_unit": "", "route": "", "administration": "",
             "mix_no": None, "pack_exclusion": "", "pack_exclusion_note": "", "kind_source": "", "line_kind": ""}
    prn = dict(blank, drug_name="見本頓用錠", dose="1錠", usage="疼痛時", days=None, line_kind="prn", times=10,
               total_quantity=10.0, total_unit="錠")
    drip = dict(blank, drug_name="見本注射液", dose="1袋", usage="", days=14, line_kind="injection",
                route="central_venous", administration="持続 40mL/時")
    tablet = dict(blank, drug_name="見本錠", dose="1錠", usage="朝食後", days=14)
    after = [dict(prn, times=20, total_quantity=20.0), dict(drip, route="subcutaneous"),
             dict(tablet, pack_exclusion="moisture")]
    assert copying.compare_lines([prn, drip, tablet], after) == [
        "変更 見本頓用錠（回数 10 → 20、総量 10錠 → 20錠）",
        "変更 見本注射液（経路 中心静脈 → 皮下）",
        "変更 見本錠（包外 （空） → 吸湿）"]
    assert copying.compare_lines([prn, drip, tablet], [prn, drip, tablet]) == []


@pytest.mark.parametrize("before, after, old_text, new_text", [
    ((1, "25mL瓶"), (12, "5mL瓶"), "1 25mL瓶", "12 5mL瓶"),
    ((1, ".5g"), (1.5, "g"), "1 .5g", "1.5g"),
    ((1.2, "5g"), (1.25, "g"), "1.2 5g", "1.25g"),
    ((2, "０．５g包"), (2, "．５g包"), "2 0.5g包", "2 .5g包"),
])
def test_numeric_units_stay_separate_from_the_quantity(ledger, before, after, old_text, new_text):
    db, _, pid = ledger
    old, new = [rx.draft(db, _values(pid, [_topical("合成薬", 1, amount=str(amount), unit=unit)]))["lines"][0]
                for amount, unit in (before, after)]
    assert copying.line_text({"voided_at": None, "lines": [old]}, 1) == f"合成薬 総量 {old_text} 外用 1日2回 患部に塗布"
    assert copying.compare_lines([old], [new]) == [f"変更 合成薬（総量 {old_text} → {new_text}）"]


def test_legacy_numeric_unit_spelling_is_preserved():
    old = dict(drug_name="合成薬", dose="", usage="", total_quantity=2, total_unit="０．５g包")
    new = dict(old, total_unit="．５g包")
    assert copying.compare_lines([old], [new]) == ["変更 合成薬（総量 2 ０．５g包 → 2 ．５g包）"]


@pytest.mark.parametrize("before, after, expected", [
    ((None, "mg"), (None, "錠"), "数量未入力（mg） → 数量未入力（錠）"),
    ((None, "錠"), (None, ""), "数量未入力（錠） → （空）"),
    ((1.000001, "g"), (1.000002, "g"), "1.000001g → 1.000002g"),
    ((0.0000001, "g"), (None, ""), "0.0000001g → （空）"),
])
def test_historical_quantities_outside_the_current_format(ledger, monkeypatch, before, after, expected):
    db, actor, pid = ledger
    monkeypatch.setattr(copying, "generic_resolver", lambda: None)
    old, new = [{"drug_name": "合成薬", "daily_quantity": amount, "quantity_unit": unit, "usage_read": "manual"}
                for amount, unit in (before, after)]
    first = historical(db, _values(pid, [old]), actor=actor)
    second = historical(db, dict(_values(pid, [new]), issued_on="2026-12-02"), actor=actor)
    result = copying.comparison(db, second)
    assert result["previous"]["prescription_id"] == first["prescription_id"]
    assert result["prescription_diff"].endswith(f"\n変更 合成薬（1日量 {expected}）")
    assert copying.compare_lines([old, new], [new, old]) == []
    # A historical value outside 201 must not silently become a rounded new prescription.
    amount, unit = before
    line = _line("合成薬", 1, amount="" if amount is None else f"{amount:.7f}", unit=unit)
    with pytest.raises(records.InvalidFields) as error:
        rx.draft(db, _values(pid, [line]))
    assert "lines.1.dosage.amount" in error.value.fields


@pytest.mark.parametrize("before, after, expected", [
    ((2, "mg"), (2, "g"), "2mg → 2g"),
    ((1, "25mL瓶"), (12, "5mL瓶"), "1 25mL瓶 → 12 5mL瓶"),
    ((1.00001, "g"), (1.00002, "g"), "1.00001g → 1.00002g"),
    (("0.00001", "g"), (1, "g"), "0.00001g → 1g"),
])
def test_daily_quantity_in_preview_and_saved_difference(ledger, monkeypatch, before, after, expected):
    db, actor, pid = ledger
    monkeypatch.setattr(copying, "generic_resolver", lambda: None)
    old, new = [_line("合成薬", 1, amount=str(amount), unit=unit, usage_read="manual")
                for amount, unit in (before, after)]
    first = rx.create(db, _values(pid, [old]), actor=actor)
    values = dict(_values(pid, [new]), issued_on="2026-12-02")
    preview = pharmacy_api.write(db, "prescription.preview", {"values": values}, actor=actor, registry=REGISTRY)
    change = f"変更 合成薬（1日量 {expected}）"
    assert preview["differences"] == [change] and preview["previous"]["prescription_id"] == first["prescription_id"]
    assert preview["marks"]["lines"][0]["fields"][0]["key"] == "daily"
    second = rx.create(db, values, actor=actor)
    assert copying.comparison(db, second)["prescription_diff"].endswith("\n" + change)
    assert copying.compare_lines([old, new], [new, old]) == []


@pytest.mark.parametrize("field, label, before, after", [
    ("usage", "用法", "朝・昼 1・11錠", "朝・昼 11・1錠"),
    ("dose", "用量", "1 1/2錠", "11/2錠"),
    ("dose", "用量", "１（２）錠", "１２錠"),
])
def test_numeric_boundaries_in_preview_copy_and_previsit(ledger, monkeypatch, field, label, before, after):
    db, actor, pid = ledger
    monkeypatch.setattr(copying, "generic_resolver", lambda: None)
    if field == "dose":
        # Free-text doses are read only. Preserve their old comparison and use 181 for new instructions.
        legacy = [{"drug_name": "合成薬", "dose": text} for text in (before, after)]
        assert copying.compare_lines(legacy[:1], legacy[1:]) == [f"変更 合成薬（用量 {before} → {after}）"]
        # Keep 201 constant and leave the frequency unspecified so both 181 doses fit the daily amount.
        old, new = [rx_line("合成薬", days=14, amount="12", supplements=[{"kind": "7", "text": text}])
                    for text in (before, after)]
        label, before, after = "用法補足", "1回使用量 " + before, "1回使用量 " + after
    else:
        old, new = [_line("合成薬", 1, usage=text) for text in (before, after)]
    rx.create(db, _values(pid, [old]), actor=actor)
    values = dict(_values(pid, [new]), issued_on="2026-12-02")
    preview = pharmacy_api.write(db, "prescription.preview", {"values": values}, actor=actor, registry=REGISTRY)
    change = f"変更 合成薬（{label} {before} → {after}）"
    assert preview["differences"] == [change]
    saved = rx.create(db, values, actor=actor)
    assert copying.copy_text(db, saved["prescription_id"], "diff", actor=actor)["text"].endswith("\n" + change)
    assert pharmacy_previsit.sheet(db, pid)["prescription_diff"]["items"] == [change]
    assert copying.compare_lines([old, new], [new, old]) == []


def test_instruction_spacing_and_width_alone_do_not_change_the_numbers():
    old = dict(drug_name="合成薬", dose="１　１／２錠", usage="朝・昼 １ ・ １１錠")
    new = dict(drug_name="合成薬", dose="1  1/2 錠", usage="朝・昼1・11錠")
    assert copying.compare_lines([old], [new]) == []


def test_structured_usage_changes_even_with_the_same_instructions(ledger, monkeypatch):
    db, actor, pid = ledger
    monkeypatch.setattr(copying, "generic_resolver", lambda: None)
    original = _line("合成錠", 1, usage="指示どおり", usage_read="manual")
    rx.create(db, _values(pid, [original]), actor=actor)
    for changed, text in [
        ({"timings": ["evening"]}, "服用時点 朝 → 夕"),
        ({"per_day": 2}, "1日の回数 1回 → 2回"),
        ({"interval_days": 2}, "間隔 （空） → 2日"),
        ({"line_kind": "other", "direction": {**original["direction"], "form": "4"}},
         "区分 内服 → 内服滴剤、1日量 1錠 → （空）、総量 （空） → 1錠"),
    ]:
        draft = dict(_values(pid, [{**original, **changed}]), issued_on="2026-12-02")
        preview = pharmacy_api.write(db, "prescription.preview", {"values": draft}, actor=actor, registry=REGISTRY)
        assert preview["differences"] == [f"変更 合成錠（{text}）"]
    assert copying.compare_lines([{**original, "timings": ["morning", "evening"]}],
                                 [{**original, "timings": ["evening", "morning"]}]) == []


def test_exclusion_note_alone_is_a_difference():
    before = dict(drug_name="合成錠", dose="", usage="", pack_exclusion="other", pack_exclusion_note="理由甲")
    after = dict(before, pack_exclusion_note="理由乙")
    assert copying.compare_lines([before], [after]) == ["変更 合成錠（包外 その他・理由甲 → その他・理由乙）"]
    assert copying.compare_lines([before, after], [after, before]) == []


@pytest.fixture
def prep_ledger(ledger, monkeypatch):
    import drug_catalog
    import pharmacy_drug_search

    monkeypatch.setattr(pharmacy_drug_search, "config", lambda: {})
    monkeypatch.setattr(drug_catalog, "lookup_many", lambda *_: {})
    return ledger


@pytest.mark.parametrize("missing", ["mix_no", "pack_exclusion", "pack_exclusion_note"])
def test_product_instructions_survive_renaming_or_form_change(prep_ledger, missing):
    db, actor, pid = prep_ledger
    if missing == "mix_no":
        lines = [_line(name, 1, drug_code=str(690000001 + i), mix_no=1) for i, name in enumerate("ABC")]
        values = _values(pid, lines, mixes=[{"mix_no": 1, "rp_no": 1}])
        replacement = dict(lines[1], drug_name="Ｂ", mixing=True)
    else:
        values = _values(pid, [_line("B", 1, pack_exclusion="moisture", pack_exclusion_note="合成指示")])
        replacement = _topical("B", 1, pack_exclusion="moisture") if missing == "pack_exclusion_note" else _topical("B", 1)
    saved = rx.create(db, values, actor=actor)
    key = saved["prescription_id"]
    replacement.pop(missing, None)
    values["lines"][1 if missing == "mix_no" else 0] = replacement
    patch = {field: values[field] for field in ("lines", "prep_groups", "mixes")}
    copy = dict(values, copied_from=key)
    with pytest.raises(ValueError, match="stale_client"):
        rx.draft(db, patch, prescription_id=key)
    with pytest.raises(ValueError, match="stale_client"):
        rx.update(db, key, patch, actor=actor, expected_version=1)
    with pytest.raises(ValueError, match="stale_client"):
        rx.draft(db, copy, expected_source_version=1)
    with pytest.raises(ValueError, match="stale_client"):
        rx.create(db, copy, actor=actor, expected_source_version=1)
    assert rx.prescription(db, key) == saved


def test_pack_move_requires_lines_but_note_edit_does_not(prep_ledger):
    db, actor, pid = prep_ledger
    values = _values(pid, [_line("A", 1), _line("B", 1)], [_group(1, "one_pack", [1])])
    saved = rx.create(db, values, actor=actor)
    key = saved["prescription_id"]
    move = {"prep_groups": [_group(1, "one_pack", [2])]}
    with pytest.raises(ValueError, match="stale_client"):
        rx.draft(db, move, prescription_id=key)
    with pytest.raises(ValueError, match="stale_client"):
        rx.update(db, key, move, actor=actor, expected_version=1)
    assert rx.prescription(db, key) == saved
    note = {"prep_groups": [_group(1, "one_pack", [1], note="合成指示")]}
    edited = rx.update(db, key, note, actor=actor, expected_version=1)
    assert edited["prep_groups"] == note["prep_groups"]
    move.update(lines=[dict(values["lines"][0], one_pack=False), values["lines"][1]], mixes=[])
    moved = rx.update(db, key, move, actor=actor, expected_version=2)
    assert [line["one_pack"] for line in moved["lines"]] == [None, True]
