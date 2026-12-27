"""X01 完全合成の処方指示・調剤補足・照会後の入力を別々の正解と照合する。"""
from __future__ import annotations

from copy import deepcopy
from fractions import Fraction
import json

import pytest

from homecare_records import InvalidFields
import pharmacy_api
import pharmacy_jahis_rx as paper
import pharmacy_prep
import pharmacy_prescriptions as prescriptions
import pharmacy_read_draft as draft
import pharmacy_rx_products as products
import pharmacy_techo as techo
import rx_origin_cases as origin
from rx_testkit import line
from techo_testkit import encode, split
from test_pharmacy_jahis_rx import raw
from test_pharmacy_read_draft import LEDGER, OWN
from test_pharmacy_read_register import count, desk as desk, key, write
from test_pharmacy_rx_origin_cases import counter as counter

TABLE = json.loads((origin.FIXTURES / "rx_complex_cases.json").read_text(encoding="utf-8"))
CASES = TABLE["cases"]
VARIANTS = TABLE["variants"]
PAIRS = ("crush", "one_pack", "ointment", "powder", "self_injection", "continuous",
         "crush_mix_pack", "two_sites", "continuous_rescue")
# Q01 と同じ患者・処方元・日付を使う。識別子や改行の途中で切らず、レコードの先頭で分ける。
BASE = origin.cases(raw)
PAPER_HEAD = BASE["paper"].symbols[0][0].partition(b"\r\n82,")[0].decode("shift_jis").splitlines()
BOOK_HEAD = BASE["book"].symbols[0][0].partition(b"\r\n201,")[0].decode("cp932").splitlines()


def _lookup(codes):
    return {code: {"name": name, "unit": unit, "form_code": form, "generic_name": "", "generic": False}
            for code, (name, unit, form) in TABLE["master"].items() if code in codes}


def _rows(case, source, *, omit=None, changed=False):
    """用法・薬品の直後に原本の補足を差し込む。line は処方内の通し位置。"""
    profile = TABLE["profiles"][case["profile"]]
    notes = {}
    for i, (target, record, _) in enumerate(case[source]):
        if i != omit:
            notes.setdefault(target, []).append(record)
    rows = [*(PAPER_HEAD if source == "paper" else BOOK_HEAD), *notes.pop("all", [])]
    position = 0
    for record in profile[source]:
        number, rp, _ = record.split(",", 2)
        if number == "201":
            position += 1
            if changed and position == 1:
                record = profile["change"][0]
            rows.extend([record, *notes.pop(f"line{position}", [])])
        else:
            rows.append(record)
            if number in ("111", "301"):
                rows.extend(notes.pop(f"rp{rp}", []))
    assert not notes
    return rows


def _read(rows, source):
    if source == "paper":
        parsed = paper.parse_rx(raw(rows))
        answer = paper.build(parsed, LEDGER, _lookup(TABLE["master"]), {})
    else:
        document, = techo.assemble([techo.read_part(encode(rows))])["documents"]
        parsed = techo.parse(document)
        answer = draft.build(parsed, LEDGER, OWN, _lookup(TABLE["master"]), {})
    assert answer["patient"] == "match" and not answer["blocked"]
    item, = answer["drafts"]
    rx, = parsed["prescriptions"]
    return rx, item


def _notes(rx, source):
    """紙はRPの後に薬、手帳は薬の後に用法が来る。同じ対象の中でも順序を保つ。"""
    found = [("all", value) for value in rx.get("instructions", [])]
    position = 0
    for i, rp in enumerate(rx["rps"], 1):
        if source == "paper":
            found.extend((f"rp{i}", value) for value in rp["instructions"])
        for drug in rp["drugs"]:
            position += 1
            found.extend((f"line{position}", value) for value in
                         drug["instructions" if source == "paper" else "supplements"])
        if source == "book":
            found.extend((f"rp{i}", value) for value in rp["usage"]["supplements"])
    return found


def _assert_lines(lines, profile, source, *, changed=False):
    expected = deepcopy(profile["expected"])
    if source != "manual" and "unresolved" in profile:
        expected[0][1] = ""
    if changed:
        expected[0][1] = profile["change"][1]
        assert expected != profile["expected"]
    # 紙の201の区分と人の選択は別の正解。手帳の錠・カプセル・本・袋は「1」、g・mLは未確定。
    potencies = profile["expected_potency"][source]
    for row, (rp, code, meaning, amount, unit, count_value), potency in zip(lines, expected, potencies, strict=True):
        assert row["rp_no"] == rp
        assert row["drug_code"] == code
        assert row["drug_name"] == (TABLE["master"][code][0] if code else "")
        assert row["direction"]["form"] == TABLE["meanings"][meaning]["form"]
        assert (row["dosage"]["amount"], row["dosage"]["unit"]) == (amount, unit)
        assert row["dosage"]["potency"] == potency
        assert row["days"] == (count_value if meaning == "daily" else None)
        assert row["times"] == (count_value if meaning == "single" else None)
        if meaning == "injection":
            assert row["dosage"]["single"] == "" and not row["dosage"]["portions"]


def _assert_draft(case, source, item, *, omit=None, changed=False):
    """人が直す前の値を、パーサーの出力にも手入力の正解にも依存せず照合する。"""
    profile = TABLE["profiles"][case["profile"]]
    record = item["record"]
    lines = record["lines"]
    _assert_lines(lines, profile, source, changed=changed)

    # paper_groups の先頭は根拠となる紙の指示番号（1始まり）。別包・混合の文字は印ではない。
    groups = case.get("paper_groups", []) if source == "paper" else []
    assert [(group["kind"], group["positions"]) for group in record.get("prep_groups", [])] == [
        (kind, positions) for number, kind, positions in groups if number - 1 != omit]
    assert not record.get("mixes")
    by_target = {}
    for index, (target, _, text) in enumerate(case[source]):
        if index != omit:
            by_target.setdefault(target, []).append(text)
    instructions = [c for c in item["checks"] if c["kind"] == "instruction"]
    if source == "paper":
        actual = [(f"line{c['line']}" if "line" in c else f"rp{c['rp']}" if "rp" in c else "all", c["read"])
                  for c in instructions]
        assert actual == [(target, "、".join(texts)) for target, texts in by_target.items()]
    else:
        assert not instructions
    for i, row in enumerate(lines, 1):
        # 手帳281は該当薬、311は該当RPの先頭行だけに補足。紙の注意を混ぜない。
        comments = []
        if source == "book":
            comments.extend(by_target.get(f"line{i}", []))
            if i == 1 or lines[i - 2]["rp_no"] != row["rp_no"]:
                comments.extend(by_target.get(f"rp{row['rp_no']}", []))
        assert row["comment"] == "、".join(comments)
        # R04 で紙の 221 不均等用量は dosage.portions へ構造化される。
        assert not row["direction"]["supplements"]
        if source != "paper":
            assert not row["dosage"]["portions"]
        assert not any(row.get(k) for k in ("route", "started_on", "interval_days", "mix_no", "pack_exclusion"))


@pytest.mark.parametrize("name", CASES)
def test_three_origins(name):
    case = CASES[name]
    profile = TABLE["profiles"][case["profile"]]
    manual = _manual(case, 1)
    _assert_lines(manual["lines"], profile, "manual")
    _assert_supplements(case, manual["lines"])
    assert case["check"] and all(reason and state in {"unknown", "unrecorded", "explicit_none", "not_applicable"}
                                 for state, reason in case["check"].values())
    for source in ("paper", "book"):
        rows = _rows(case, source)
        rx, item = _read(rows, source)
        expected = profile["expected"]
        drugs = [drug for rp in rx["rps"] for drug in rp["drugs"]]
        raw_codes = [row[1] for row in expected]
        if "unresolved" in profile:
            raw_codes[0] = profile["unresolved"][source][0]
        assert [drug["code"] or "" for drug in drugs] == raw_codes
        amounts = [row[3] for row in expected]
        if source == "paper":
            amounts = profile.get("paper_amounts", amounts)
            assert [drug["potency"] for drug in drugs] == [v == "2" for v in profile["expected_potency"]["paper"]]
        else:
            assert all("potency" not in drug for drug in drugs)
        assert [drug["amount"] for drug in drugs] == amounts
        _assert_draft(case, source, item)

        # 元の文字が残っていても対象の行が消えれば差。補足を消しても他の明細の値は動かない。
        notes = [(target, value) for target, _, value in case[source]]
        assert _notes(rx, source) == notes
        for index in range(len(notes)):
            missing, reduced = _read(_rows(case, source, omit=index), source)
            assert _notes(missing, source) == notes[:index] + notes[index + 1:]
            _assert_draft(case, source, reduced, omit=index)


@pytest.mark.parametrize("name,source,position,wrong", [
    ("powder", "paper", 1, "2"), ("powder", "book", 1, "2"), ("liquid", "book", 2, "1"),
    ("crush_mix_pack", "book", 1, ""), ("crush_mix_pack", "book", 3, "1"), ("separate", "book", 3, ""),
    ("continuous_rescue", "book", 1, ""), ("continuous_rescue", "book", 2, ""),
])
def test_draft_detects_a_change_to_potency_alone(name, source, position, wrong):
    case = CASES[name]
    _, item = _read(_rows(case, source), source)
    _assert_draft(case, source, item)
    item["record"]["lines"][position - 1]["dosage"]["potency"] = wrong
    with pytest.raises(AssertionError):
        _assert_draft(case, source, item)


def test_human_confirmation_resolves_the_unknown_powder_potency():
    case = CASES["powder"]
    profile = TABLE["profiles"][case["profile"]]
    lines = _manual(case, 1)["lines"]
    _assert_lines(lines, profile, "manual")
    lines[1]["dosage"]["potency"] = ""
    with pytest.raises(AssertionError):
        _assert_lines(lines, profile, "manual")


def test_group_loss_and_retargeting_are_visible_before_manual_correction():
    case = CASES["crush_mix_pack"]
    _, item = _read(_rows(case, "paper"), "paper")
    _assert_draft(case, "paper", item)
    missing = deepcopy(item)
    missing["record"]["prep_groups"] = []
    moved = deepcopy(item)
    moved["record"]["prep_groups"][0]["positions"] = [4]
    for broken in (missing, moved):
        with pytest.raises(AssertionError):
            _assert_draft(case, "paper", broken)


def test_taper_order_is_visible_in_the_original_and_draft():
    case = CASES["increase_then_taper"]
    rows = _rows(case, "paper")
    index = rows.index("181,1,1,5,漸増,,")
    rx, _ = _read(rows, "paper")
    assert _notes(rx, "paper") == [("rp1", "用法の続き：漸増"), ("rp1", "漸減")]
    rows[index:index + 2] = ["181,1,1,1,漸減,,", "181,1,2,5,漸増,,"]
    reversed_rx, item = _read(rows, "paper")
    assert _notes(reversed_rx, "paper") == [("rp1", "漸減"), ("rp1", "用法の続き：漸増")]
    with pytest.raises(AssertionError):
        _assert_draft(case, "paper", item)


@pytest.mark.parametrize("name", [name for name, case in CASES.items() if "review_supplements" in case])
def test_omitting_a_human_choice_changes_the_reviewed_direction(name):
    case = CASES[name]
    omitted = deepcopy(case)
    selected = omitted["manual"]
    del selected["sites" if "sites" in selected else "selection"]
    rows = _manual(omitted, 1)["lines"]
    assert rows != _manual(case, 1)["lines"]
    with pytest.raises(AssertionError):
        _assert_supplements(case, rows)


def test_same_text_has_four_distinct_origins(counter, monkeypatch):
    case = CASES["one_pack"]
    monkeypatch.setattr(products, "_lookup", _lookup)
    db, patient = counter["db"], counter["patient"]
    pharmacy_prep.save(db, patient, {"expected_revision": 0, "effective_on": "2020-01-01",
                                     "values": {"packs": [{"label": case["patient_default"]}]}},
                       actor=counter["pharmacist"])
    before = db.total_changes
    order = _scan(counter, [(raw(_rows(case, "paper")), None)])["record"]
    dispensed = _scan(counter, [(encode(_rows(case, "book")), None)])["record"]
    absent = _scan(counter, [(raw(_rows(case, "paper", omit=0)), None)])["record"]
    assert case["patient_default"] == case["paper"][0][2] == case["book"][0][2] == "一包化"
    assert case["manual"]["groups"] == [["one_pack", [1]]]
    assert [(group["kind"], group["positions"]) for group in order["prep_groups"]] == [("one_pack", [1])]
    assert not dispensed.get("prep_groups") and not absent.get("prep_groups")
    assert db.total_changes == before
    assert TABLE["performance"]["preparation"] == TABLE["performance"]["administration"] == "unknown"


def _manual(case, pid):
    """人が照会した既存入力欄だけを送る。未実装の追加指示は別表に残し、備考に詰めない。"""
    profile, chosen = TABLE["profiles"][case["profile"]], case["manual"]
    lines, mixes = [], []
    for rp, form, code, amount, count_value in profile["manual"]:
        name, unit, _ = TABLE["master"][code]
        route = chosen["routes"][rp - 1] if "routes" in chosen else ""
        # 人が確認した用法の続き・部位。日程、投与量、調製の可否には変換しない。
        supplements = []
        if "selection" in chosen:
            supplements.append({"kind": "5", "text": chosen["selection"]})
        if "sites" in chosen:
            supplements.append({"kind": "6", "text": chosen["sites"][rp - 1]})
        lines.append(line(name, rp, form=form, drug_code=code, amount=amount, unit=unit,
                          days=count_value if form == "1" else None, times=count_value if form == "2" else None,
                          route=route, interval_days=chosen.get("interval_days"), portions=chosen.get("portions", []),
                          supplements=supplements))
    for i, (rp, positions, ratio) in enumerate(chosen.get("mixes", []), 1):
        mixes.append({"mix_no": i, "rp_no": rp, "ratio_text": ratio})
        for pos in positions:
            lines[pos - 1]["mix_no"] = i
    if "exclude" in chosen:
        pos, reason = chosen["exclude"]
        lines[pos - 1]["pack_exclusion"] = reason
    groups = [{"group_no": i, "kind": kind, "positions": positions}
              for i, (kind, positions) in enumerate(chosen.get("groups", []), 1)]
    return {"patient_id": pid, "issued_on": origin.ISSUED, "institution": "合成医療法人 合成病院",
            "lines": lines, "prep_groups": groups, "mixes": mixes}


def _assert_supplements(case, lines):
    expected = case.get("review_supplements", [])
    for row in lines:
        assert row["direction"]["supplements"] == [{"kind": kind, "text": text}
                                                   for rp, kind, text in expected if rp == row["rp_no"]]


def _assert_review(case, result):
    chosen, lines = case["manual"], result["lines"]
    _assert_lines(lines, TABLE["profiles"][case["profile"]], "manual")
    _assert_supplements(case, lines)
    assert [[g["kind"], g["positions"]] for g in result["prep_groups"]] == chosen.get("groups", [])
    assert [[m["rp_no"], [i for i, row in enumerate(lines, 1) if row["mix_no"] == m["mix_no"]], m["ratio_text"]]
            for m in result["mixes"]] == chosen.get("mixes", [])
    assert [[i, row["pack_exclusion"]] for i, row in enumerate(lines, 1) if row["pack_exclusion"]] == (
        [chosen["exclude"]] if "exclude" in chosen else [])
    for row in lines:
        assert row["route"] == (chosen["routes"][row["rp_no"] - 1] if "routes" in chosen else "")
        assert row["interval_days"] == chosen.get("interval_days")
        assert row["dosage"]["portions"] == chosen.get("portions", [])


def _counts(counter):
    return count(counter), count(counter, "pharmacy_dispensing_orders")


def _delta(variant):
    return VARIANTS[variant]["prescriptions"], VARIANTS[variant]["orders"]


def _assert_delta(counter, before, variant):
    assert tuple(a - b for a, b in zip(_counts(counter), before, strict=True)) == _delta(variant)


def _scan(counter, symbols):
    response = write(counter, "prescription.scan", {"patient_id": counter["patient"], "unreadable": 0,
                                                     "symbols": symbols})
    item, = response["drafts"]
    return item


@pytest.mark.parametrize("name", CASES)
@pytest.mark.parametrize("source", ["manual", "paper", "book"])
def test_review_and_history(counter, monkeypatch, name, source):
    """照会後の入力は同じ通常確認へ。必須量の空欄・単位矛盾は拒否し、1回の登録に工程は1件。"""
    monkeypatch.setattr(products, "_lookup", _lookup)
    case, db = CASES[name], counter["db"]
    values = _manual(case, counter["patient"])
    body = {"values": values}
    if source != "manual":
        rows = _rows(case, source)
        data = raw(rows) if source == "paper" else encode(rows)
        item = _scan(counter, [(data, None)])
        _assert_draft(case, source, item)
        lines = values["lines"]
        for row, original in zip(lines, item["record"]["lines"], strict=True):
            code = row["drug_code"]
            if original["drug_code"] == code:
                row["selection_digest"] = original["selection_digest"]
            else:
                assert "unresolved" in TABLE["profiles"][case["profile"]] and not original["drug_code"]
                row["selection_digest"] = products.selection_digest(row["code_system"], code, _lookup([code])[code])
        body["read"] = {"id": item["read_id"], "row_ids": list(range(1, len(lines) + 1)), "excluded": []}

    for failure in ("missing", "conflict"):
        broken = deepcopy(body)
        dosage = broken["values"]["lines"][0]["dosage"]
        if failure == "missing":
            dosage["amount"] = ""
        else:
            dosage["unit"] = "g" if dosage["unit"] != "g" else "mL"
        with pytest.raises(InvalidFields) as error:
            write(counter, "prescription.preview", broken)
        assert VARIANTS[failure]["reject"] in error.value.fields

    shown = write(counter, "prescription.preview", body)
    _assert_review(case, shown)
    assert _counts(counter) == (0, 0)
    create = {**body, "expected_digest": shown["digest"], "request_key": key()}
    saved = write(counter, "prescription.create", create)
    _assert_review(case, saved["record"])
    assert _counts(counter) == _delta("normal")
    before = _counts(counter)
    assert write(counter, "prescription.create", create) == saved
    _assert_delta(counter, before, "resend")
    # 工程の入力だけが完了。手帳の補足を調製作業や服用・投与の実績にしない。
    assert [tuple(event) for event in db.execute("SELECT step,action FROM pharmacy_dispensing_events")] == [
        ("input", "done")]
    assert count(counter, "pharmacy_visit_records") == count(counter, "pharmacy_reports") == 0
    rx_id = saved["record"]["prescription_id"]
    history, = pharmacy_api.read(db, "prescriptions", {"patient": counter["patient"], "id": rx_id})["items"]
    assert history["entry_method"] == ("manual" if source == "manual" else "read")
    assert history["dispensed_on"] == (origin.DISPENSED if source == "book" else None)
    _assert_review(case, history)

    if name not in PAIRS:
        return
    if source != "manual":
        # 再印刷は連接・911の切れ目と撮影順を変える。書き直した調剤内容は別の資料。
        pieces = origin.joined(data) if source == "paper" else [(part, None) for part in split(rows, 5)]
        again = _scan(counter, list(reversed(pieces)))
        assert again["blocked"] == "already_registered" and again["duplicate"]["prescription_id"] == rx_id
        _assert_delta(counter, before, "reprint")
        if source == "book":
            changed = _scan(counter, [(encode(_rows(case, source, changed=True)), None)])
            _assert_draft(case, source, changed, changed=True)
            _assert_review(case, prescriptions.prescription(db, rx_id))
            _assert_delta(counter, before, "dispensed_change")

    # 正式な訂正で交付日だけを直す。処方の別版で同じ位置の薬と調製の対応を保つ。
    corrected = prescriptions.update(db, rx_id, {"issued_on": "2026-12-16"}, actor=counter["pharmacist"],
                                       expected_version=1)
    assert corrected["version"] == VARIANTS["correction"]["version"]
    assert corrected["issued_on"] == "2026-12-16" and history["issued_on"] == origin.ISSUED
    _assert_review(case, prescriptions.prescription(db, rx_id))
    _assert_delta(counter, before, "correction")


@pytest.mark.parametrize("name", ["ointment", "powder"])
def test_distinct_preparation_totals(name):
    case = CASES[name]
    prep = case["preparation"]
    lines = TABLE["profiles"][case["profile"]]["expected"]
    assert all(row[4] == prep["unit"] for row in lines)
    ingredients = sum(Fraction(amount) * (days if meaning == "daily" else 1)
                      for _, _, meaning, amount, _, days in lines)
    assert ingredients == Fraction(prep["ingredients"])
    if name == "ointment":
        assert ingredients == Fraction(prep["finished"]) == prep["containers"] * Fraction(prep["each"])
    else:
        assert ingredients + Fraction(prep["excipient"]) == Fraction(prep["finished"])


def test_source_table_covers_the_six_families_and_combinations():
    assert TABLE["synthetic"] is True
    assert {case["owner"] for case in CASES.values()} == {f"X{i:02}" for i in range(3, 13)}
    assert all("change" in TABLE["profiles"][CASES[name]["profile"]] for name in PAIRS)
    for source in ("paper", "book"):
        numbers = {int(row.partition(",")[0]) for case in CASES.values()
                   for row in _rows(case, source)[len(PAPER_HEAD if source == "paper" else BOOK_HEAD):]}
        assert numbers == set(TABLE["sources"][source]["records"])
