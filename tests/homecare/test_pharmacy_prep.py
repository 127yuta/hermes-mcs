"""調剤のグループ・混合・包外の検査と、剤の形の写す文字・前回との違い（#1084 グループ①）。

設計 rx_design_v4 の 2.6・2.11・2.12。データはすべて完全合成。"""
from contextlib import closing

import pytest

import homecare_records as records
from homecare_testkit import REGISTRY, connect, first_staff, patient
import pharmacy_api
import pharmacy_copy as copying
import pharmacy_prescriptions as rx
import pharmacy_previsit


@pytest.fixture
def ledger(tmp_path):
    with closing(connect(tmp_path / "homecare.db")) as db:
        actor = first_staff(db)["staff_id"]
        yield db, actor, patient(db, actor)["patient_id"]


def _line(name, rp, **fields):
    return {"drug_name": name, "rp_no": rp, "dose": "1錠", "usage": "1日1回 朝食後", "line_kind": "regular",
            "timings": ["morning"], "per_day": 1, "days": 14, "started_on": "2026-12-02", **fields}


def _topical(name, rp, **fields):
    return {"drug_name": name, "rp_no": rp, "usage": "1日2回 患部に塗布", "line_kind": "topical", "total_quantity": 50,
            "total_unit": "g", "started_on": "2026-12-02", **fields}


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
        {"drug_name": "見本頓用錠", "rp_no": 2, "dose": "1錠", "usage": "疼痛時", "line_kind": "prn", "times": 10,
         "total_quantity": 10, "total_unit": "錠", "started_on": "2026-12-02"},
        _topical("見本軟膏L", 3, mix_no=1), _topical("見本クリームM", 3, mix_no=1),
        {"drug_name": "見本注射液", "rp_no": 4, "dose": "1袋", "line_kind": "injection", "route": "central_venous",
         "administration": "持続 40mL/時", "days": 14, "started_on": "2026-12-02"}],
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


def test_groups_need_the_rp_form(ledger):
    db, actor, pid = ledger
    values = {"patient_id": pid, "issued_on": "2026-12-01", "lines": [{"drug_name": "合成錠", "days": 7}],
              "prep_groups": [_group(1, "one_pack", (1,))]}
    with pytest.raises(records.InvalidFields) as error:
        rx.create(db, values, actor=actor)
    assert "prep_groups" in error.value.fields


def test_old_marks_stay_marks_and_never_become_groups(ledger):
    db, actor, pid = ledger
    legacy = rx.create(db, {"patient_id": pid, "issued_on": "2026-12-01", "lines": [
        {"drug_name": "合成錠A", "days": 7, "one_pack": True}, {"drug_name": "合成軟膏", "mixing": True}]}, actor=actor)
    assert legacy["prep_groups"] == [] and legacy["mixes"] == []
    lines = [dict(line, rp_no=number) for line, number in zip(legacy["lines"], legacy["rp_numbers"])]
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
        "Rp1 見本錠A 1錠、見本錠B 1錠、見本錠C 1錠／1日1回 朝食後 14日分",
        "Rp2 見本頓用錠 1錠／疼痛時 10回分（10錠）",
        "Rp3 見本軟膏L、見本クリームM／1日2回 患部に塗布 見本軟膏L 50g、見本クリームM 50g",
        "Rp4 見本注射液 1袋／中心静脈 持続 40mL/時 14日分",
        "一包化: 包A(朝) 見本錠A・見本錠B",
        "粉砕: 粉砕2 見本錠A",
        "包外: 見本錠C（吸湿）",
        "混合: 混1 見本軟膏L＋見本クリームM 1:1"])
    assert copying.line_text(saved, 4) == "見本頓用錠 1錠 疼痛時 10回分（10錠）"


def test_the_old_form_copies_as_before_except_an_old_prn_count(ledger):
    db, actor, pid = ledger
    legacy = rx.create(db, {"patient_id": pid, "issued_on": "2026-12-01", "institution": "合成病院", "lines": [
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
    ((2, "０．５g包"), (2, "．５g包"), "2 ０．５g包", "2 ．５g包"),
])
def test_numeric_units_stay_separate_from_the_quantity(ledger, before, after, old_text, new_text):
    db, _, pid = ledger
    old, new = [rx.draft(db, _values(pid, [_topical("合成薬", 1, total_quantity=amount, total_unit=unit)]))["lines"][0]
                for amount, unit in (before, after)]
    assert copying.line_text({"voided_at": None, "lines": [old]}, 1).endswith(" " + old_text)
    assert copying.compare_lines([old], [new]) == [f"変更 合成薬（総量 {old_text} → {new_text}）"]


@pytest.mark.parametrize("before, after, expected", [
    ((2, "mg"), (2, "g"), "2mg → 2g"),
    ((None, "mg"), (None, "錠"), "数量未入力（mg） → 数量未入力（錠）"),
    ((None, "錠"), (None, ""), "数量未入力（錠） → （空）"),
    ((1.000001, "g"), (1.000002, "g"), "1.000001g → 1.000002g"),
    ((1, "25mL瓶"), (12, "5mL瓶"), "1 25mL瓶 → 12 5mL瓶"),
    ((0.0000001, "g"), (None, ""), "0.0000001g → （空）"),
])
def test_daily_quantity_in_preview_and_saved_difference(ledger, monkeypatch, before, after, expected):
    db, actor, pid = ledger
    monkeypatch.setattr(copying, "generic_resolver", lambda: None)
    old, new = [_line("合成薬", 1, dose="", daily_quantity=amount, quantity_unit=unit, usage_read="manual")
                for amount, unit in (before, after)]
    first = rx.create(db, _values(pid, [old]), actor=actor)
    values = dict(_values(pid, [new]), issued_on="2026-12-02")
    preview = pharmacy_api.write(db, "prescription.preview", {"values": values}, actor=actor, registry=REGISTRY)
    change = f"変更 合成薬（1日量 {expected}）"
    assert preview["differences"] == [change] and preview["previous"]["prescription_id"] == first["prescription_id"]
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
    old, new = [_line("合成薬", 1, **{field: text}) for text in (before, after)]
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
    old = _line("合成薬", 1, dose="１　１／２錠", usage="朝・昼 １ ・ １１錠")
    new = _line("合成薬", 1, dose="1  1/2 錠", usage="朝・昼1・11錠")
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
        ({"line_kind": "other"}, "区分 内服 → その他"),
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
