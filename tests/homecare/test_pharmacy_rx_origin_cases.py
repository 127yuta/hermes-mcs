"""Q01 の完全合成原本を読取・登録確認・保存後の再表示まで照合し、0047の旧キーを保つ。"""
from __future__ import annotations

from contextlib import closing
from copy import deepcopy
from dataclasses import FrozenInstanceError, fields
import json

import pytest

import homecare_store
from homecare_testkit import REGISTRY, connect, through
import pharmacy_api
import pharmacy_jahis as jahis
import pharmacy_jahis_rx as paper
import pharmacy_paper_lifecycle as lifecycle
import pharmacy_read_session as session
import pharmacy_rx_products as products
import pharmacy_techo as techo
import rx_origin_cases as origin
from rx_separate_testkit import separate_decision
from test_pharmacy_jahis_rx import raw
from test_pharmacy_read_register import count, desk as desk, key, preview, register, write
from test_pharmacy_read_session import FIXTURE
from techo_testkit import encode, example, split

CASES = origin.cases(raw)


@pytest.fixture
def counter(desk, monkeypatch):
    monkeypatch.setattr(products, "_lookup", origin.lookup)
    yield desk
    session.STORE.discard_staff(desk["clerk"])
    timer = session.STORE._timer
    if timer is not None:
        timer.cancel()
        timer.join()


def _scan(desk, symbols, scan_id=None, *, unreadable=0):
    return write(desk, "prescription.scan", {"patient_id": desk["patient"], "symbols": list(symbols),
                                             "scan_id": scan_id, "unreadable": unreadable})


def _parse(case):
    if case.format == "rx":
        return paper.parse_rx([jahis.piece(data, append) for data, append in case.symbols])
    document, = techo.assemble([techo.read_part(data) for data, _ in case.symbols])["documents"]
    return techo.parse(document)


def _private_free(*values):
    # 失敗時の報告にも、原本や検出した値を丸ごと載せない。
    if any(mark in repr(value) for value in values for mark in origin.PRIVATE):
        pytest.fail("非公開欄の値が残っています", pytrace=False)


def _visible_only(*values):
    _private_free(*values)
    for value in values:
        assert "read_key" not in repr(value)
        assert not any(digest in repr(value) for digest in origin.LEGACY_DIGESTS.values())


def _lines(rows):
    return tuple(origin.Line(row["drug_name"], row["drug_code"], row["dosage"]["amount"], row["days"],
                             row["dosage"]["unit"], row["rp_no"]) for row in rows)


def _original(parsed):
    for rx in parsed["prescriptions"]:
        for rp, block in enumerate(rx["rps"], 1):
            usage = block["usage"]
            days = usage["quantity"] if usage["unit"] == "日分" else None
            for drug in block["drugs"]:
                yield origin.Line(drug["name"], drug["code"], drug["amount"], days,
                                  drug["unit"], block.get("rp_no", rp))


@pytest.mark.parametrize("name", CASES)
def test_the_original_and_draft_are_compared_line_by_line(counter, name):
    case = CASES[name]
    assert len(case.symbols) == case.physical_count
    assert jahis.identify(case.symbols[0][0]) == case.format
    assert case.symbols[-1][0].endswith(case.terminator)
    if case.issue:
        with pytest.raises(jahis.JahisError) as error:
            _parse(case)
        _private_free(vars(error.value), str(error.value))
        assert not any(line.startswith(case.issue.encode() + b",") for line in case.symbols[0][0].splitlines())
    else:
        parsed = _parse(case)
        _private_free(parsed)
        assert parsed["version"] == case.version
        assert tuple(tuple(len(rp["drugs"]) for rp in rx["rps"]) for rx in parsed["prescriptions"]) == case.shape
        if name == "divided":
            # 旧パーサーの数量は今回分。原本にあった全量は102の指示に残る（R02）。
            assert b"102,1,7,14\r\n" in case.symbols[0][0]
            assert tuple(_original(parsed)) == case.entered
        else:
            assert tuple(_original(parsed)) == case.original

    db = counter["db"]
    before = db.total_changes
    answer = _scan(counter, case.symbols)
    _visible_only(answer)
    assert db.total_changes == before
    assert answer["patient"] == case.patient
    assert answer["unreadable"] == int(case.issue is not None)
    assert answer["blocked"] == ("patient_mismatch" if case.patient == "mismatch" else None)
    assert len(answer["drafts"]) == case.counts.reads
    assert all(draft["read_id"] for draft in answer["drafts"])
    assert _lines(row for draft in answer["drafts"] for row in draft["record"]["lines"]) == case.entered
    if name == "no_patient":
        assert {"kind": "patient"} in answer["drafts"][0]["checks"]
    if name == "unequal":
        assert {"kind": "instruction", "line": 1, "read": "不均等服用 1、2"} in answer["drafts"][0]["checks"]
    if name == "generic":
        assert any(c.get("read") == "【般】合成成分錠" for c in answer["drafts"][0]["checks"])


def test_11_and_51_and_the_two_dates_have_different_meanings():
    rx, book = _parse(CASES["paper"]), _parse(CASES["book"])
    assert rx["patient"] == {"name": "合成 花子", "kana": "", "birth_date": "1955-01-01"}  # 紙の11・13
    order, = rx["prescriptions"]
    assert order["issued_on"] == origin.ISSUED and not order.get("dispensed_on")  # 紙の51
    dispensing, = book["prescriptions"]
    assert dispensing["pharmacy"]["name"] == "合成薬局 本店"  # 手帳の11
    assert dispensing["institution"]["name"] == "合成医療法人 合成病院"  # 手帳の51
    assert dispensing["dispensed_on"] == origin.DISPENSED and not dispensing.get("issued_on")  # 手帳の5
    assert _parse(CASES["doctors"])["dispensing_count"] == 1
    assert _parse(CASES["encounters"])["dispensing_count"] == 2


@pytest.mark.parametrize("name", origin.LEGACY_DIGESTS)
def test_the_0047_keys_are_independent_of_todays_parser(name):
    parsed = _parse(CASES[name])
    assert parsed["digest"] == origin.LEGACY_DIGESTS[name]
    keys = [session.read_key(parsed["digest"], i) for i in range(len(parsed["prescriptions"]))]
    assert keys == [origin.legacy_key(name, i) for i in range(len(CASES[name].shape))]
    assert len(set(keys)) == len(keys)


@pytest.mark.parametrize("name,record,old_same", [("expiry", "52", True), ("refill", "64", True),
                                                ("residual", "62", False), ("decimal", "201", False)])
def test_only_the_old_projection_coalesces_52_and_64(name, record, old_same):
    """R01で値を分け、R07で新キーに切り替えても、旧行との照合にはこの投影を使う。"""
    baseline = "paper" if name == "decimal" else "legacy"
    first = CASES[baseline].symbols[0][0].splitlines()
    next_rows = CASES[name].symbols[0][0].splitlines()
    assert [a.split(b",")[0] for a, b in zip(first, next_rows, strict=True) if a != b] == [record.encode()]
    key = session.read_key(_parse(CASES[name])["digest"], 0)
    assert (key == origin.legacy_key(baseline)) == old_same


@pytest.mark.parametrize("name,baseline", [("paper_joined", "paper"), ("book_split", "book"),
                                           ("book_resplit", "book")])
@pytest.mark.parametrize("reverse", [False, True])
def test_both_photo_orders_preserve_the_single_document_key(counter, name, baseline, reverse):
    symbols = CASES[name].symbols
    first, second = reversed(symbols) if reverse else symbols
    waiting = _scan(counter, [first])
    assert not waiting["drafts"]
    done = _scan(counter, [second], waiting["scan_id"])
    draft, = done["drafts"]
    held = session.STORE.read(draft["read_id"], staff_id=counter["clerk"], patient_id=counter["patient"], allowed=None)
    if baseline == "paper":
        assert held.read_key == lifecycle.paper_read_key_v2(_parse(CASES[baseline]), 0)
        assert held.read_key_version == 2
        assert held.legacy_read_key == origin.legacy_key(baseline)
    else:
        assert held.read_key == origin.legacy_key(baseline)
        assert held.read_key_version is None
        assert held.legacy_read_key is None
    assert _lines(draft["record"]["lines"]) == CASES[baseline].entered
    assert count(counter) == count(counter, "pharmacy_dispensing_orders") == 0


@pytest.mark.parametrize("name", ["paper", "book", "doctors", "encounters", "topical", "divided"])
def test_read_keeps_only_immutable_source_positions_and_initial_values_until_input(counter, name):
    case = CASES[name]
    answer = _scan(counter, case.symbols)
    scan = session.STORE._scans[answer["scan_id"]]
    assert not scan.pieces
    assert not any(hasattr(scan, key) for key in ("image", "symbols", "patient", "raw"))
    doc, = scan.completed
    for entry, draft in zip(doc.drafts, answer["drafts"], strict=True):
        held = session.STORE._reads[draft["read_id"]]
        assert entry.read is held and entry.display({})["record"]["prescriber"] == ""
        _private_free(entry.shown)
        assert not any(value in entry.shown for value in ("合成 花子", "1955-01-01", "ゴウセイ", "合成 医師"))
        assert not ({"name", "kana", "birth_date", "patient", "prescriber", "insurance", "raw", "image"}
                    & {field.name for field in fields(held)})
        with pytest.raises(TypeError):
            held.mapping_versions["合成"] = 999
        for position, line in enumerate(held.source_lines, 1):
            assert line.position == position
            assert line.rp_no == (held.source_position if name == "doctors" else 1)
            assert line.amount_basis == ("unknown" if name == "topical" else "daily")
            assert line.amount == ("10" if name == "topical" else "2")
            assert line.quantity == (3 if name == "topical" else 14 if case.format == "rx" else 10)
            with pytest.raises(FrozenInstanceError):
                line.amount = "999"
        draft["record"]["lines"][0]["dosage"]["amount"] = "999"
        assert entry.display({})["record"]["lines"][0]["dosage"]["amount"] != "999"


@pytest.mark.parametrize("second", ["no_patient", "book", "paper", "book_mismatch"])
def test_a_distinct_unverified_document_is_never_bulk_assigned_to_the_patient(counter, second):
    book = CASES["no_patient"].symbols[0][0]
    first = _scan(counter, [(book, None)])
    assert first["drafts"][0]["patient"] == "unknown"
    symbols = ([(book.replace(b"R081218", b"R081219"), None)] if second == "no_patient" else CASES[second].symbols)
    answer = _scan(counter, symbols, first["scan_id"])
    assert answer["blocked"] == ("patient_mismatch" if second == "book_mismatch" else "patient_unverified")
    assert not answer["drafts"] and not session.STORE._reads and not session.STORE._scans


def test_shared_complete_and_waiting_contract(desk):
    expected = json.loads(FIXTURE.read_text(encoding="utf-8"))
    normal = _scan(desk, [(encode(example()), None)])
    waiting = _scan(desk, [(split(example(), 4)[0], None), (b"other", None)])
    head = _scan(desk, [*CASES["book"].symbols, CASES["paper_joined"].symbols[-1]])
    mixed = _scan(desk, CASES["book"].symbols, unreadable=1)
    mismatch = _scan(desk, CASES["paper_mismatch"].symbols)
    for answer, label in ((normal, "complete"), (waiting, "waiting"), (head, "head"), (mixed, "mixed"),
                          (mismatch, "patient_mismatch")):
        assert session.token(answer["scan_id"])
        answer["scan_id"] = expected[label]["scan_id"]
        if label == "complete":
            for field in ("read_id", "source_ref"):
                assert session.token(answer["drafts"][0][field])
                answer["drafts"][0][field] = expected[label]["drafts"][0][field]
        assert answer == expected[label]


def test_complete_book_waits_for_the_last_paper_head_without_parsing_or_losing_anything(counter, monkeypatch):
    db, store = counter["db"], session.STORE
    before = db.total_changes
    head, tail = CASES["paper_joined"].symbols
    book, = CASES["book"].symbols
    with monkeypatch.context() as patch:
        patch.setattr(techo, "parse", lambda *_: pytest.fail("先頭待ちで手帳を解析しました"))
        patch.setattr(paper, "parse_lines", lambda *_: pytest.fail("先頭待ちで紙の処方を解析しました"))
        first = _scan(counter, [book, tail, book, tail])
        again = _scan(counter, [tail], first["scan_id"])
    assert first["detected"] == 4 and again["detected"] == 1
    for answer in (first, again):
        assert answer["reason"] == "needs_head" and answer["needs_head"] and not answer["missing"]
        assert answer["logical_count"] == 2 and answer["drafts"] == [] and answer["prescription_count"] == 0
        _visible_only(answer)
    assert not store._reads
    done = _scan(counter, [head], again["scan_id"])
    assert done["reason"] == "complete" and done["detected"] == 1 and done["logical_count"] == 3
    assert done["prescription_count"] == done["rp_count"] == done["line_count"] == 2
    ids = {d["read_id"] for d in done["drafts"]}
    assert len(ids) == 2 and ids == set(store._reads)
    assert {read.read_key for read in store._reads.values()} == {
        lifecycle.paper_read_key_v2(_parse(CASES["paper"]), 0), origin.legacy_key("book"),
    }
    assert {read.legacy_read_key for read in store._reads.values() if read.legacy_read_key} == {
        origin.legacy_key("paper"),
    }
    assert not store._scans[done["scan_id"]].holding() and db.total_changes == before


def test_nested_qr_append_in_a_911_notebook_and_an_unrelated_paper_wait_together(counter):
    first, last = CASES["book_split"].symbols
    head, tail = origin.joined(first[0])
    waiting = _scan(counter, [*CASES["paper"].symbols, last, tail])
    assert waiting["missing"] == [] and waiting["missing_unknown"] and waiting["needs_head"]
    assert waiting["reason"] == "needs_head"
    assert waiting["drafts"] == [] and not session.STORE._reads
    done = _scan(counter, [head], waiting["scan_id"])
    assert done["logical_count"] == 4 and done["prescription_count"] == 2
    assert len(session.STORE._reads) == 2 and len(done["drafts"]) == 2
    assert {d["dispensed_on"] for d in done["drafts"]} == {None, origin.DISPENSED}
    # 連接が先にそろっても、残りの 911 が届くまで完了組を失わない。
    again = _scan(counter, [*CASES["paper"].symbols, tail, head])
    assert again["missing"] == [1] and again["reason"] == "missing" and not again["drafts"]
    final = _scan(counter, [last], again["scan_id"])
    assert final["logical_count"] == 4 and len(final["drafts"]) == 2


def test_remaining_append_may_itself_supply_the_missing_911_part(counter):
    first, last = CASES["book_split"].symbols
    head, tail = origin.joined(first[0])
    waiting = _scan(counter, [head, last])
    assert waiting["missing_unknown"] and not waiting["missing"] and not waiting["needs_head"]
    assert waiting["reason"] == "missing" and not waiting["drafts"] and not session.STORE._reads
    done = _scan(counter, [tail], waiting["scan_id"])
    assert not done["missing_unknown"] and len(done["drafts"]) == 1
    # 紙の処方箋と判別できた連接は、手帳の 911 の片ではない。
    separate = _scan(counter, [CASES["paper_joined"].symbols[0], last])
    assert not separate["missing_unknown"] and separate["missing"] == [1, 1]


@pytest.mark.parametrize("orphan", ["book_split", "paper"])
def test_missing_header_does_not_turn_orphaned_records_into_an_ignored_code(counter, orphan):
    fragment = CASES[orphan].symbols[-1][0].split(b"\r\n", 1)[1]
    answer = _scan(counter, [*CASES["book"].symbols, (fragment, None)])
    assert answer["reason"] == "mixed" and answer["ignored"] == 0 and answer["unreadable"] == 1
    assert not answer["drafts"] and not session.STORE._reads and not session.STORE._scans


def test_duplicate_symbols_and_repartitioning_do_not_duplicate_prescriptions(counter):
    book, = CASES["book"].symbols
    answer = _scan(counter, [book, book, *CASES["book_split"].symbols, *CASES["book_resplit"].symbols,
                             *CASES["paper"].symbols, *CASES["paper_joined"].symbols, (b"https://example.invalid/", None)])
    assert answer["detected"] == 10 and answer["ignored"] == 1 and answer["logical_count"] == 8
    assert answer["unreadable"] == 0 and answer["reason"] == "complete"
    assert answer["prescription_count"] == answer["rp_count"] == answer["line_count"] == len(answer["drafts"]) == 2
    assert len(session.STORE._reads) == 2 and "example.invalid" not in repr(answer)


@pytest.mark.parametrize("fault,reason", [
    ("book_version", "unsupported_version"), ("paper_version", "unsupported_version"),
    ("unreadable", "mixed"), ("encoding", "mixed"), ("book_missing", "mixed"), ("paper_missing", "mixed"),
    ("paper_mismatch", "patient_mismatch"), ("book_mismatch", "patient_mismatch"),
    ("same_number", "mixed"), ("same_parity", "mixed"),
])
def test_uncertain_or_failed_material_never_leaves_a_partial_read(counter, fault, reason):
    db, store = counter["db"], session.STORE
    before = db.total_changes
    book, = CASES["book"].symbols
    paper_raw, _ = CASES["paper"].symbols[0]
    _, tail = CASES["paper_joined"].symbols
    data, (_, _, parity) = tail
    extra = {"book_version": [(book[0].replace(b"JAHISTC08", b"JAHISTC99"), None)],
             "paper_version": [(paper_raw.replace(b"JAHIS11", b"JAHIS99"), None)],
             "unreadable": [], "encoding": [(book[0][:-2] + b"\x81\r\n", None)],
             "same_number": [tail, (data + b"x", tail[1])],
             "same_parity": [tail, (data, (1, 3, parity))]}
    symbols = extra[fault] if fault in extra else CASES[fault].symbols
    answer = _scan(counter, [book, *symbols], unreadable=int(fault == "unreadable"))
    assert answer["reason"] == reason and answer["unreadable"] == int(reason != "patient_mismatch")
    assert not answer["drafts"] and not answer["missing"] and not answer["needs_head"]
    assert not store._scans and not store._reads and db.total_changes == before
    _visible_only(answer)
    assert _scan(counter, [book])["prescription_count"] == 1


@pytest.mark.parametrize("fault", ["name", "order", "missing_repeat", "extra_repeat"])
def test_the_shared_line_comparison_detects_one_bad_field_or_row(counter, fault):
    draft, = _scan(counter, CASES["repeated_book"].symbols)["drafts"]
    rows = deepcopy(draft["record"]["lines"])
    expected = origin.repeated_lines()
    assert _lines(rows) == expected
    if fault == "name":
        rows[0]["drug_name"] = "合成別名"
    elif fault == "order":
        rows[0], rows[1] = rows[1], rows[0]
    elif fault == "missing_repeat":
        rows.pop()
    else:
        rows.append(rows[-1])
    assert _lines(rows) != expected


@pytest.mark.parametrize("name", [name for name, case in CASES.items() if case.counts.prescriptions])
def test_one_normal_review_per_prescription_and_saved_history(counter, name):
    case, db = CASES[name], counter["db"]
    answer = _scan(counter, case.symbols)
    visible = [answer]
    saved_lines = []
    for index, draft in enumerate(answer["drafts"], 1):
        record = draft["record"]
        values = {k: record[k] for k in ("institution", "department", "prescriber", "lines")}
        # 手帳の5から交付日は決めず、別の合成原本で確認して手入力。紙は51で初期化済み。
        assert record["issued_on"] == ("" if case.format == "techo" else origin.ISSUED)
        basis = "manual" if case.format == "techo" else "rx_51"
        values.update(patient_id=counter["patient"], issued_on=origin.ISSUED)
        read = {"id": draft["read_id"], "row_ids": list(range(1, len(record["lines"]) + 1)), "excluded": []}
        before = db.total_changes
        checked = session.verify(db, REGISTRY, read, values, staff_id=counter["clerk"], allowed=None)
        _private_free(checked)
        assert checked["source_kind"] == draft["source_kind"] == case.format
        assert checked["source_version"] == draft["source_version"] == case.version
        assert checked["source_position"] == index and checked["patient_match"] == draft["patient"] == case.patient
        assert checked["date_basis"] == draft["date_basis"] == ("dispensed" if case.format == "techo" else "issued")
        assert checked["source_issued_on"] == (None if case.format == "techo" else origin.ISSUED)
        assert checked["own_pharmacy"] is (True if case.format == "techo" else None)
        assert checked["source_institution_code"] == "1319100001"
        assert len(checked["source_lines"]) == draft["line_count"] == len(record["lines"])
        assert draft["rp_count"] == len(case.shape[index - 1])
        if case.format == "techo":
            assert checked["dispensing_no"] == (index if name == "encounters" else 1)
        else:
            assert checked["dispensing_no"] is None
        shown = preview(counter, values, read)
        assert db.total_changes == before
        assert shown["header"]["issued_on"] == origin.ISSUED
        # The two separate encounters share the same issue date and source. Use the decision
        # from this single preview, without approving any other unexpected conflict.
        if name == "encounters" and index == 2:
            assert shown["registration"]["count"] == 1
            saved = write(counter, "prescription.create", {"values": values, "read": read, "request_key": key(),
                                                          **separate_decision(shown)})
        else:
            assert "registration" not in shown
            saved = register(counter, values, read, digest=shown["digest"])
        rx_id = saved["record"]["prescription_id"]
        history = pharmacy_api.read(db, "prescriptions", {"patient": counter["patient"], "id": rx_id})
        reopened, = history["items"]
        visible.extend([shown, saved, history])
        assert reopened["entry_method"] == "read"
        for stage in (shown["header"], saved["record"], reopened):
            assert stage["issued_on_basis"] == basis
        assert reopened["read_source_kind"] == case.format and reopened["read_source_version"] == case.version
        assert reopened["issued_on"] == origin.ISSUED
        assert reopened["dispensed_on"] == (origin.DISPENSED if case.format == "techo" else None)
        assert _lines(shown["lines"]) == _lines(saved["record"]["lines"]) == _lines(reopened["lines"])
        saved_lines.extend(reopened["lines"])
        assert count(counter) == count(counter, "pharmacy_dispensing_orders") == index
        assert checked["read_key"] not in repr(visible)
    assert _lines(saved_lines) == case.entered
    assert count(counter) == case.counts.prescriptions
    assert count(counter, "pharmacy_dispensing_orders") == case.counts.orders
    assert count(counter, "pharmacy_read_usage_mappings") == 0
    assert db.execute("SELECT COUNT(*) FROM audit_events WHERE kind='pharmacy.prescription.create'").fetchone()[0] == (
        case.counts.prescriptions)
    for table in ("audit_events", "write_requests"):
        visible.extend(tuple(row) for row in db.execute(f"SELECT * FROM {table}"))
    _visible_only(*visible)


def test_private_columns_are_not_public_fields_or_part_of_the_paper_key():
    data = CASES["paper"].symbols[0][0]
    for mark in origin.PRIVATE[:-1]:
        original = mark.encode()
        assert original in data
        changed = data.replace(original, b"9" * len(original))
        assert changed != data
        assert paper.parse_rx(changed) == _parse(CASES["paper"])
    book = CASES["book"].symbols[0][0]
    assert origin.PRIVATE[-1].encode() in book
    _private_free(techo.summary(book))
    # 旧手帳の文書識別には住所欄も含む。照合・表示のために住所を保持する必要はない。
    altered = book.replace(b"Q01BOOK", b"OTHERBOOK")
    document, = techo.assemble([techo.read_part(altered)])["documents"]
    parsed, original = techo.parse(document), _parse(CASES["book"])
    assert parsed.pop("digest") != original.pop("digest")
    assert parsed == original


def _snapshot(db):
    return [tuple(row) for row in db.execute(
        "SELECT r.prescription_id,r.patient_id,r.entry_method,r.version,r.read_key,r.issued_on,r.dispensed_on,"
        "r.voided_at,l.drug_name,l.drug_code,l.days,l.direction,l.dosage,o.status,o.step "
        "FROM pharmacy_prescriptions r JOIN pharmacy_prescription_lines l USING(prescription_id) "
        "JOIN pharmacy_dispensing_orders o USING(prescription_id) ORDER BY r.prescription_id,l.position")]


def test_0047_active_voided_and_manual_rows_survive_upgrade(tmp_path):
    old = through(REGISTRY.modules[1], "read_prescriptions", tmp_path / "pharmacy-0047")
    path = tmp_path / "synthetic.db"
    with closing(homecare_store.connect(path, (REGISTRY.modules[0], old))) as db:
        assert db.execute("SELECT MAX(number) FROM schema_migrations WHERE module='pharmacy'").fetchone()[0] == 47
        ids = origin.seed_0047(db)
        before = _snapshot(db)
        assert [(r[0], r[2], r[4], r[7], r[-2]) for r in before] == [
            (ids["active"], "read", origin.legacy_key("legacy"), None, "open"),
            (ids["voided"], "read", origin.legacy_key("book"), 1, "cancelled"),
            (ids["manual"], "manual", None, None, "open")]
    with closing(connect(path)) as db:
        assert _snapshot(db) == before
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        effective, voided = session._registered(db, [origin.legacy_key("legacy"), origin.legacy_key("book")],
                                                patient_id=ids["patient"])
        assert set(effective) == {origin.legacy_key("legacy")}
        assert effective[origin.legacy_key("legacy")]["shown"]["prescription_id"] == ids["active"]
        assert voided == {origin.legacy_key("book")}
