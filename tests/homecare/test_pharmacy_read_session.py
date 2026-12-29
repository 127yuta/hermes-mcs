"""撮ったお薬手帳のコードをプロセスの中だけに持つ読み取り（#1429 の G5）。データ・薬・人はすべて合成。"""
from __future__ import annotations

from contextlib import contextmanager
from functools import reduce
import json
from operator import xor
from pathlib import Path
from types import MappingProxyType

import pytest

import homecare_api
import homecare_catalog
import homecare_links
import homecare_records as records
import homecare_settings
import homecare_store
import pharmacy_read_draft as read_draft
import pharmacy_read_mappings as read_mappings
import pharmacy_read_session as read_session
import pharmacy_rx_products as products
import pharmacy_usage_master as master
from homecare_document_contract import ContractError
from homecare_records import InvalidFields
from techo_testkit import PATIENT, encode, example, oral_rp, split

REGISTRY = homecare_catalog.registry(["pharmacy"])
OWN = "1349000001"
ITEM = {"name": "合成薬A錠５ｍｇ", "unit": "錠", "form_code": "1", "generic_name": "合成成分A", "generic": False}
MARK = "ZQMARKQZ"
FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "rx_read_scan.json"


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def world(db, tmp_path, monkeypatch):
    admin = records.create(db, "staff", {"name": "合成 管理者"}, actor=None, registry=REGISTRY)["staff_id"]
    clerk = records.create(db, "staff", {"name": "合成 事務", "qualifications": ["core.clerk"]},
                           actor=admin, registry=REGISTRY)["staff_id"]
    patient = records.create(db, "patient", {"name": "合成 花子", "kana": "ゴウセイ ハナコ", "birth_date": "1955-01-01",
                                             "phone": "0"}, actor=admin, registry=REGISTRY)["patient_id"]
    other = records.create(db, "patient", {"name": "合成 次郎", "kana": "ゴウセイ ジロウ", "phone": "0"},
                           actor=admin, registry=REGISTRY)["patient_id"]
    setting(db, admin, read_session.SETTING_ENABLED, True)
    setting(db, admin, read_session.SETTING_CODE, OWN)
    monkeypatch.setattr(products, "_lookup", lambda codes: {code: ITEM for code in codes if code == "690000001"})
    monkeypatch.setattr(read_session, "_candidate_lookup", lambda codes, names: {})
    clock = Clock()
    store = read_session.Store(clock=clock)
    try:
        yield {"db": db, "admin": admin, "clerk": clerk, "patient": patient, "other": other, "path": tmp_path,
               "store": store, "clock": clock}
    finally:
        # 固定時計では期限が来ない。タイマーが再設定されないよう、先に両職員の分を捨てる。
        store.discard_staff(admin)
        store.discard_staff(clerk)
        timer = store._timer
        if timer is not None and timer.is_alive():
            timer.cancel()
            timer.join()


def _held(usages):
    return read_session.Read(staff_id=1, patient_id=1, allowed=None, scan_id="s", read_key="0" * 64,
                             generation=read_session.context.Generation(1, 1, 1, OWN, "e"), patient_match="match",
                             source_kind="techo", source_version="08", source_position=1, dispensing_no=1,
                             source_issued_on=None, dispensed_on=None, source_institution=None, source_department=None,
                             source_institution_code=None, source_lines=(), mapping_versions=MappingProxyType({}),
                             line_rps=tuple(range(1, len(usages) + 1)), usages=tuple(usages),
                             usage_rules=(("1", None, None),) * len(usages),
                             expires=0.0)


@pytest.mark.parametrize("directions, remembered", [
    ([{"code": "1012040400000000"}] * 2, [("【合成の用法】", "1012040400000000", None)]),
    # 同じ文字に違う用法を選んだ時・片方が空欄の時・原文指定は、覚えずに登録へ進む
    ([{"code": "1012040400000000"}, {"code": "1013044400000000"}], []),
    ([{"code": "1012040400000000"}, {"code": ""}], []),
    ([{"code": master.DUMMY_CODE}] * 2, []),
    # 形の違う用法は、この後の登録の検査が欄の名前つきで断る
    (["1012040400000000", None], []), ([{"code": ["1012040400000000"]}] * 2, []),
])
def test_only_one_official_choice_for_a_text_is_remembered(directions, remembered):
    held = _held(["【合成の用法】", "【合成の用法】"])
    lines = []
    for item in directions:
        entry = master.get(item["code"]) if isinstance(item, dict) else None
        lines.append({"direction": {**item, "edition": master.EDITION} if entry else item,
                      "usage": entry["name"] if entry else ""})
    assert read_session._remembered(held, lines, [1, 2], {1, 2}) == remembered
    # 同じ文字を持つ別の元行に自動入力・移動が混じれば、登録する用法が同じでも覚えない。
    assert read_session._remembered(held, lines, [1, 2], {1}) == []
    assert read_session._remembered(held, lines, [1, 2], set()) == []


def test_a_text_that_is_already_an_official_name_is_not_a_key_to_remember():
    assert read_session._memorable("【合成の用法】") == "【合成の用法】"
    for text in (master.get("1012040400000000")["name"], "", None, "区切り,入り"):
        assert read_session._memorable(text) == ""


def test_a_candidate_is_offered_only_when_one_product_matches_exactly(monkeypatch):
    import drug_catalog
    import drug_search_file
    import pharmacy_drug_search
    monkeypatch.setattr(pharmacy_drug_search, "config", lambda: {})
    items = {code: {**ITEM, "code": code, "source_edition": {"dict_id": "d1"}}
             for code in ("690000001", "690000002", "690000003", "690000004")}
    rows = {"690000001": ("9990000F9999", "", False, "1"), "690000002": ("9990000F8888", "", False, "1"),
            "690000003": ("9990000F8888", "", False, "1")}
    edition = {"dict_id": "d1"}
    monkeypatch.setattr(drug_search_file, "load", lambda where=None: type("H", (), {"rows": rows, **edition})())
    monkeypatch.setattr(drug_catalog, "lookup_many", lambda cfg, codes: {c: items[c] for c in codes if c in items})
    names = {drug_catalog.exact_name_key("合成薬D錠5mg"): [items["690000004"]],
             drug_catalog.exact_name_key("合成薬B錠"): [items["690000002"], items["690000003"]]}
    monkeypatch.setattr(drug_catalog, "lookup_names", lambda cfg, wanted: names)
    codes, wanted = {"9990000F9999", "9990000F8888", "9990000F7777"}, {"合成薬Ｄ錠５ｍｇ", "合成薬B錠", "合成薬C錠"}
    # 薬価基準コードが文字どおり同じで 1 件、名前が完全に同じで 1 件のときだけ。2 件に当たるものは候補にしない
    assert read_session._candidate_lookup(codes, wanted) == {
        "code": {"9990000F9999": ("690000001", items["690000001"])},
        "name": {"合成薬Ｄ錠５ｍｇ": ("690000004", items["690000004"])}}
    edition["dict_id"] = "d0"  # 検索用ファイルが辞書と別の版ならコードでは探さない
    assert read_session._candidate_lookup(codes, set()) == {"code": {}, "name": {}}
    assert read_session._candidate_lookup(set(), set()) == {}


def setting(db, admin, key, value):
    current = db.execute("SELECT version FROM homecare_settings WHERE key=?", (key,)).fetchone()
    with homecare_store.transaction(db):
        homecare_settings.update_tx(db, REGISTRY, admin, [
            {"key": key, "value": value, "expected_version": current["version"] if current else 0}],
            reason="合成の理由", admin=True, resident=True)


def scan(world, raws, *, scan_id=None, staff=None, patient=None, allowed=None, unreadable=0, appends=None):
    staff = world["clerk"] if staff is None else staff
    body = {"patient_id": world["patient"] if patient is None else patient, "scan_id": scan_id,
            "symbols": list(zip(raws, appends or [None] * len(raws))), "unreadable": unreadable}
    return read_session.scan(world["db"], REGISTRY, body, actor=staff, staff_id=staff, allowed=allowed,
                             store=world["store"])


def code_of(call):
    with pytest.raises(ValueError) as caught:
        call()
    exc = caught.value
    return exc.code if isinstance(exc, ContractError) else str(exc)


@contextmanager
def _mapping_reads(db):
    in_transactions = []

    def trace(sql):
        if sql.lstrip().upper().startswith("SELECT") and "pharmacy_read_usage_mappings" in sql:
            in_transactions.append(db.in_transaction)

    db.set_trace_callback(trace)
    try:
        yield in_transactions
    finally:
        db.set_trace_callback(None)


def test_scan_reads_mappings_once_and_keeps_versions_even_when_not_applied(world, monkeypatch):
    db = world["db"]
    active, removed = "【分２ 朝夕食後服用】", "【分３ 毎食後服用】"
    code = "1012040400000000"
    entry = master.get(code)
    assert entry is not None
    rows = [(active, code, entry["name"], master.EDITION, None, 1),
            (removed, code, entry["name"], master.EDITION, 2, 2),
            ("合成旧版", code, entry["name"], "19000101", None, 3),
            ("合成改名", code, "合成の旧名称", master.EDITION, None, 4),
            ("合成廃止", "0000000000000000", entry["name"], master.EDITION, None, 5)]
    with homecare_store.transaction(db):
        db.executemany("INSERT INTO pharmacy_read_usage_mappings(source_text,usage_code,usage_name,edition,"
                       "removed_at,version,chosen_by,chosen_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?,1,1,1)",
                       [(*row, world["clerk"]) for row in rows])
    lines = example()
    for rp, text in enumerate(("合成旧版", "合成改名", "合成廃止", "合成未登録", active), 3):
        lines.extend(oral_rp(rp, usage=text))
    with _mapping_reads(db) as reads:
        [draft] = scan(world, [encode(lines)])["drafts"]
    assert reads == [True]
    assert [item["source"] for item in draft["checks"] if item["kind"] == "usage"] == [
        "mapping", None, None, None, None, None, "mapping"]
    held = world["store"].read(draft["read_id"], staff_id=world["clerk"], patient_id=world["patient"], allowed=None)
    assert list(held.mapping_versions.items()) == [
        (active, 1), (removed, 2), ("合成旧版", 3), ("合成改名", 4), ("合成廃止", 5), ("合成未登録", None)]
    # 版だけの照会は用法マスタを必要としない。
    monkeypatch.setattr(master, "get", lambda code: pytest.fail("unexpected master lookup"))
    assert read_mappings.versions(db, [active, removed]) == {active: 1, removed: 2}


def test_removing_a_mapping_requires_new_confirmation_on_another_scan(world, monkeypatch):
    from test_pharmacy_read_register import READ_USAGE, TWICE, preview, register, reviewed

    db = world["db"]
    monkeypatch.setattr(read_session, "STORE", world["store"])
    with homecare_store.transaction(db):
        read_mappings.remember_tx(db, READ_USAGE, TWICE, actor=world["clerk"], expected_version=None)
    old = reviewed(world, scan(world, [encode(example())])["drafts"][0])
    confirmed = preview(world, *old)
    assert confirmed["remember"] == []
    saved = read_mappings.applicable(db, [READ_USAGE])[READ_USAGE]
    read_mappings.remove(db, saved["mapping_id"], expected_version=saved["version"], actor=world["clerk"])
    # 同じ撮影で他の人の変更を上書きしない条件は変わらない。
    assert preview(world, *old)["digest"] == confirmed["digest"]
    fresh = reviewed(world, scan(world, [encode(example())])["drafts"][0])
    assert old[0] == fresh[0]
    shown = preview(world, *fresh)
    assert shown["remember"] == [{"read": READ_USAGE, "usage": master.get(TWICE)["name"]}]
    assert shown["digest"] != confirmed["digest"]
    with pytest.raises(InvalidFields) as caught:
        register(world, *fresh, digest=confirmed["digest"])
    assert caught.value.fields == ["expected_digest"] and not read_mappings.applicable(db, [READ_USAGE])
    assert register(world, *fresh, digest=shown["digest"])["record"]["entry_method"] == "read"
    assert read_mappings.applicable(db, [READ_USAGE])[READ_USAGE]["code"] == TWICE


def test_direct_api_requires_at_least_one_original_row_and_accounts_for_every_position(world, monkeypatch):
    from test_pharmacy_read_register import count, preview, register, reviewed

    monkeypatch.setattr(read_session, "STORE", world["store"])
    draft, = scan(world, [encode(example())])["drafts"]
    values, read = reviewed(world, draft, selected_usage_rows=[])
    first, = values["lines"]
    for positions, excluded, error in (
        ([], [1, 2, 3], "read_rows"), ([None], [1, 2, 3], "read_rows"),
        ([1, 1], [2, 3], "read_rows"), ([1], [2], "read_rows"),
        ([0], [2, 3], "read_rows"), ([4], [2, 3], "read_rows"),
        ([True], [2, 3], "invalid_fields"), ([2], [True, 3], "invalid_fields"),
    ):
        edited = {**values, "lines": [first] * len(positions)}
        submitted = {**read, "row_ids": positions, "excluded": excluded}
        with pytest.raises(ValueError) as shown:
            preview(world, edited, submitted)
        with pytest.raises(ValueError) as saved:
            register(world, edited, submitted, digest="0" * 64)
        for failure in (shown.value, saved.value):
            assert homecare_api.error_body(failure)["error"] == error
            if error == "invalid_fields":
                assert failure.fields == ["read"]
        assert read["id"] in world["store"]._reads
    assert count(world) == count(world, "write_requests") == 0
    # 元行を一つ残せば、新しい行も同じ入力で追加できる。
    edited = {**values, "lines": [first, {**first, "rp_no": 2}]}
    record = register(world, edited, {**read, "row_ids": [1, None]})["record"]
    assert record["entry_method"] == "read" and len(record["lines"]) == 2


def test_parts_are_held_until_complete_and_then_dropped(world):
    first, second = split(example(), 4)
    waiting = scan(world, [first, b"https://example.invalid/"])
    assert waiting["missing"] == [1] and waiting["drafts"] == [] and waiting["ignored"] == 1
    assert waiting["patient"] is None and waiting["blocked"] is None
    # 同じ片を撮り直しても数えない
    again = scan(world, [first], scan_id=waiting["scan_id"])
    assert again["missing"] == [1] and again["scan_id"] == waiting["scan_id"]
    done = scan(world, [second], scan_id=waiting["scan_id"])
    assert done["missing"] == [] and done["patient"] == "match" and done["mismatch"] == []
    [draft] = done["drafts"]
    assert read_session.token(draft["read_id"]) == draft["read_id"] and draft["blocked"] is None
    assert draft["record"]["lines"][0]["drug_code"] == "690000001" and draft["dispensed_on"] == "2024-12-01"
    # 初期値にした後は片を持たない（同じ番号で撮り足しても、もう組み立てない）
    scan_state = world["store"]._scans[done["scan_id"]]
    assert scan_state.pieces == [] and scan_state.reads == [draft["read_id"]]
    held = world["store"].read(draft["read_id"], staff_id=world["clerk"], patient_id=world["patient"], allowed=None)
    assert held.dispensed_on == "2024-12-01" and held.institution_code == OWN and len(held.line_rps) == 3
    assert held.usages == ("【分２ 朝夕食後服用】", "【分３ 毎食後服用】")
    assert {"kind": "same_paper", "count": 2} in draft["checks"]
    together, = scan(world, [first, second])["drafts"]
    assert not any(c["kind"] == "same_paper" for c in together["checks"])
    started = scan(world, [first])
    retaken, = scan(world, [first, second], scan_id=started["scan_id"])["drafts"]
    assert not any(c["kind"] == "same_paper" for c in retaken["checks"])


def test_the_answer_has_the_shape_of_the_shared_fixture(world):
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    done = scan(world, [encode(example())])
    assert set(done) == set(fixture["complete"])
    assert set(done["drafts"][0]) == set(fixture["complete"]["drafts"][0])
    assert done["drafts"][0]["record"] == fixture["complete"]["drafts"][0]["record"]
    assert done["drafts"][0]["checks"] == fixture["complete"]["drafts"][0]["checks"]
    draft, = done["drafts"]
    assert draft["matches"] == fixture["complete"]["drafts"][0]["matches"] == []
    assert draft["more_matches"] is fixture["complete"]["drafts"][0]["more_matches"] is False
    assert (draft["source_kind"], draft["date_basis"]) == ("techo", "dispensed")
    assert draft["dispensed_on"] == "2024-12-01" and draft["record"]["issued_on"] == ""
    waiting = scan(world, [split(example(), 4)[0], b"not a techo code"])
    assert {key: waiting[key] for key in waiting if key != "scan_id"} == {
        key: value for key, value in fixture["waiting"].items() if key != "scan_id"}


def test_unreadable_and_rejected_parts_are_counted_and_can_be_taken_again(world):
    first, second = split(example(), 4)
    broken = first[:-3] + b"\xff\xff\r\n"
    answer = scan(world, [broken], unreadable=2)
    assert answer["unreadable"] == 3 and answer["missing"] == []
    assert answer["scan_id"] not in world["store"]._scans
    # 同じ組の同じ連番に別の中身が来たら、撮影を破棄して新しく始める。
    changed = split([line.replace("15,合成 薬剤師", "15,合成 薬剤師二") for line in example()], 4)[0]
    assert changed != first
    answer = scan(world, [first])
    answer = scan(world, [changed], scan_id=answer["scan_id"])
    assert answer["unreadable"] == 1 and answer["missing"] == [] and answer["drafts"] == []
    assert answer["reason"] == "mixed" and answer["scan_id"] not in world["store"]._scans
    assert code_of(lambda: scan(world, [second], scan_id=answer["scan_id"])) == "scan_expired"
    answer = scan(world, [first, second])
    assert len(answer["drafts"]) == 1


def test_unknown_append_cannot_turn_the_first_rp_into_a_complete_notebook(world):
    lines = example()
    first = encode(lines[:lines.index(oral_rp(1)[1]) + 1])
    assert scan(world, [first])["drafts"]
    answer = scan(world, [first], appends=["unknown"])
    assert answer["drafts"] == [] and answer["unreadable"] == 1 and answer["ignored"] == 0


def test_a_techo_split_by_qr_append_is_joined_in_order_and_never_read_in_part(world):
    data = encode(example())
    cut = len(data) // 2
    parity = reduce(xor, data, 0)
    head, tail = data[:cut], data[cut:]
    # 先頭だけでは 1 冊として読まず、足りない片に数える
    answer = scan(world, [head], appends=[(0, 2, parity)])
    assert answer["drafts"] == [] and answer["missing"] == [1] and answer["unreadable"] == 0
    # 同じ片の撮り直しは持ち直さない
    answer = scan(world, [head], appends=[(0, 2, parity)], scan_id=answer["scan_id"])
    assert answer["missing"] == [1] and len(world["store"]._scans[answer["scan_id"]].pieces) == 1
    answer = scan(world, [tail], appends=[(1, 2, parity)], scan_id=answer["scan_id"])
    assert answer["missing"] == [] and len(answer["drafts"]) == 1
    assert answer["drafts"][0]["record"] == scan(world, [data])["drafts"][0]["record"]
    assert {"kind": "same_paper", "count": 2} in answer["drafts"][0]["checks"]
    together, = scan(world, [head, tail], appends=[(0, 2, parity), (1, 2, parity)])["drafts"]
    assert not any(c["kind"] == "same_paper" for c in together["checks"])
    started = scan(world, [head], appends=[(0, 2, parity)])
    retaken, = scan(world, [head, tail], appends=[(0, 2, parity), (1, 2, parity)],
                    scan_id=started["scan_id"])["drafts"]
    assert not any(c["kind"] == "same_paper" for c in retaken["checks"])
    # パリティの合わない組は読まずに数えて捨て、撮り直せる
    answer = scan(world, [head, tail], appends=[(0, 2, parity ^ 1), (1, 2, parity ^ 1)])
    assert answer["drafts"] == [] and answer["unreadable"] == 1
    assert answer["scan_id"] not in world["store"]._scans


def test_a_complete_code_that_cannot_be_read_is_not_counted_again(world):
    lines = example()
    usage, extra = lines.index(oral_rp(1)[1]), lines.index("311,1,一包化,1")
    lines[usage], lines[extra] = lines[extra], lines[usage]
    answer = scan(world, [encode(lines)])
    assert answer["unreadable"] == 1 and answer["drafts"] == []
    assert answer["reason"] == "malformed" and answer["scan_id"] not in world["store"]._scans
    answer = scan(world, [b"not a techo code"])
    assert answer["unreadable"] == 0 and answer["reason"] == "unrelated"


@pytest.mark.parametrize("kind", ["911", "append"])
def test_after_completion_same_number_is_idempotent_only_for_the_same_content(world, kind):
    from rx_origin_cases import joined

    def pair(date):
        rows = example(date=date)
        if kind == "911":
            return split(rows, 4), [None, None]
        return tuple(zip(*joined(encode(rows))))

    data, positions = pair("R061201")
    changed, same_positions = pair("R061210")  # 日付の最後の2桁を入れ替えるとパリティも同じ。
    assert positions == same_positions
    first = scan(world, data, appends=positions)
    store, key = world["store"], first["scan_id"]
    initial, = first["drafts"]
    expires = store._reads[initial["read_id"]].expires
    world["clock"].now += 590
    again = scan(world, data[:1], appends=positions[:1], scan_id=key)
    assert again["reason"] == "complete" and again["logical_count"] == 2 and not store._scans[key].pieces
    new, = again["drafts"]
    assert new["source_ref"] == initial["source_ref"] and initial["read_id"] not in store._reads
    assert store._reads[new["read_id"]].expires == expires
    rejected = scan(world, changed, appends=same_positions, scan_id=key)
    assert rejected["reason"] == "mixed" and rejected["unreadable"] == 1 and not rejected["drafts"]
    assert not store._scans and not store._reads


def _papers_with_conflicting_codes():
    from rx_origin_cases import cases

    paper = cases(lambda rows: encode(rows, eof=True))["paper"].symbols[0][0]
    return [paper.replace(b"111,1,1,,", b"111,1,2," + code + b",")
            for code in (b"1012040400000000", b"1013044400000000")]


@pytest.mark.parametrize("additional", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
def test_papers_with_the_same_old_key_but_conflicting_codes_are_never_coalesced(world, additional, reverse):
    papers = _papers_with_conflicting_codes()
    if reverse:
        papers.reverse()
    key = scan(world, papers[:1])["scan_id"] if additional else None
    result = scan(world, papers[1:] if additional else papers, scan_id=key)
    assert result["reason"] == "mixed" and result["unreadable"] == 1 and not result["drafts"]
    assert not world["store"]._scans and not world["store"]._reads


def test_separate_papers_keep_the_old_registration_key_but_not_the_same_review_conditions(world, monkeypatch):
    from rx_origin_cases import lookup

    monkeypatch.setattr(products, "_lookup", lookup)
    one, other = _papers_with_conflicting_codes()
    # 旧キーにも原本の用法等にも影響しない住所の違いでは同じ候補を二つにしない。
    first, = scan(world, [one, one.replace(b"Q01ADDR", b"Q01OTHER")])["drafts"]
    second, = scan(world, [other])["drafts"]
    values = {"patient_id": world["patient"], "lines": first["record"]["lines"]}
    checked = [read_session.verify(world["db"], REGISTRY, {"id": item["read_id"], "row_ids": [1]}, values,
                                   staff_id=world["clerk"], allowed=None, store=world["store"])
               for item in (first, second)]
    assert checked[0]["read_key"] == checked[1]["read_key"]
    assert checked[0]["terms"] != checked[1]["terms"]


@pytest.mark.parametrize("form", ["book_split", "eof"])
def test_reencoded_completed_book_releases_all_its_parts_while_waiting_for_a_paper(world, form):
    from rx_origin_cases import cases

    originals = cases(lambda rows: encode(rows, eof=True))
    book = originals["book"].symbols[0][0]
    repeated = originals["book_split"].symbols if form == "book_split" else [(book + b"\x1a", None)]
    head, tail = originals["paper_joined"].symbols
    first = scan(world, [book])
    key, source = first["scan_id"], first["drafts"][0]["source_ref"]
    held = world["store"]._scans[key]
    raws, appends = zip(*repeated, tail)
    waiting = scan(world, raws, appends=appends, scan_id=key)
    assert waiting["needs_head"] and not waiting["drafts"] and not world["store"]._reads
    assert waiting["logical_count"] == 2 + len(repeated)
    assert len(held.pieces) == 1 and held.pieces[0].raw == tail[0]
    done = scan(world, [head[0]], appends=[head[1]], scan_id=key)
    assert len(done["drafts"]) == 2 and done["drafts"][0]["source_ref"] == source and not held.pieces


def test_a_completed_paper_is_never_held_again_while_waiting_for_a_book(world):
    from rx_origin_cases import cases, joined

    paper = cases(lambda rows: encode(rows, eof=True))["paper"].symbols[0][0]
    first, last = split(example(), 4)
    key = scan(world, [paper])["scan_id"]
    held = world["store"]._scans[key]
    for symbols in ([(paper, None)], joined(paper)):
        world["clock"].now += 590
        raws, appends = zip(*symbols, (first, None))
        waiting = scan(world, raws, appends=appends, scan_id=key)
        assert waiting["missing"] == [1] and not waiting["drafts"] and not world["store"]._reads
        assert len(held.pieces) == 1 and held.pieces[0].raw == first
    done = scan(world, [last], scan_id=key)
    assert done["reason"] == "complete" and len(done["drafts"]) == 2 and not held.pieces
    world["store"].discard(key, staff_id=world["clerk"])
    assert not held.fingerprints and not held.book_parts and not held.assembled and not held.paper_sources


@pytest.mark.parametrize("size", [8191, 8192, 8193])
def test_unfinished_qr_fragment_is_size_checked_before_the_head_arrives(world, size):
    answer = scan(world, [encode(example()), b"x" * size], appends=[None, (1, 2, 100)])
    assert answer["reason"] == ("too_large" if size > 8192 else "needs_head")
    assert not answer["drafts"] and not world["store"]._reads
    assert bool(world["store"]._scans) == (size <= 8192)


@pytest.mark.parametrize("count", [63, 64, 65])
def test_maximum_number_of_held_fragments_counts_before_assembly(world, count):
    size = min(count, 64)
    parts = [encode([example()[0], *(example()[1:] if i == 1 else ["998,x"]),
                     f"911,12345678901234,{size},{i}"]) for i in range(1, size + 1)]
    if count > 64:
        parts.append(encode(example(date="R061202")))
    first = scan(world, parts[:24])
    second = scan(world, parts[24:48], scan_id=first["scan_id"])
    assert first["missing"] == [size - 24] and second["missing"] == [size - 48]
    answer = scan(world, parts[48:], scan_id=first["scan_id"])
    assert answer["logical_count"] == count
    assert answer["reason"] == ("too_large" if count > 64 else "complete")
    assert len(answer["drafts"]) == len(world["store"]._reads) == int(count <= 64)
    if count == 64:
        repeated = scan(world, [parts[-1]], scan_id=first["scan_id"])
        assert repeated["logical_count"] == 64 and repeated["reason"] == "complete" and len(repeated["drafts"]) == 1
    if count > 64:
        assert not world["store"]._scans
        assert scan(world, [encode(example())])["reason"] == "complete"


def test_a_scan_is_refused_as_soon_as_its_minimum_size_exceeds_capacity(world):
    first = encode([*example(), "911,12345678901234,64,1"])
    waiting = scan(world, [first])
    assert waiting["missing"] == [63]
    impossible = scan(world, [encode(example(date="R061202"))], scan_id=waiting["scan_id"])
    assert impossible["reason"] == "too_large" and impossible["missing"] == [] and not impossible["drafts"]
    assert not world["store"]._scans and not world["store"]._reads


@pytest.mark.parametrize("head", [b"JAHISTC02\r\n", b"JAHISTC07,1\r\n", b"JAHISTC08,2\r\n"])
def test_a_different_version_or_output_class_cannot_supply_a_missing_911_part(world, head):
    first = encode([*example(), "911,12345678901234,63,1"])
    result = scan(world, [first, head], appends=[None, (0, 2, 17)])
    assert result["reason"] == "too_large" and not result["missing_unknown"] and not result["drafts"]
    assert not world["store"]._scans and not world["store"]._reads


@pytest.mark.parametrize("control, possible", [
    ("12345678901235,2,2", False), ("12345678901234,62,2", False), ("12345678901234,63,1", False),
    ("12345678901234,63,2", True), (" 12345678901234　, 63,2 ", True)])
def test_a_complete_911_tail_can_only_supply_its_own_missing_slot(world, control, possible):
    from rx_origin_cases import joined

    first = encode([*example(), "911,12345678901234,63,1"])
    _, (tail, position) = joined(encode(["JAHISTC08,1", "998,合成", f"911,{control}"], eof=True))
    result = scan(world, [first, tail], appends=[None, position])
    assert result["reason"] == ("needs_head" if possible else "too_large")
    assert result["missing_unknown"] is possible and not result["drafts"] and not world["store"]._reads
    assert bool(world["store"]._scans) is possible


def test_two_tails_for_one_known_slot_do_not_shrink_the_minimum_twice(world):
    first = encode([*example(), "911,12345678901234,62,1"])
    tail = encode(["911,12345678901234,62,2"])
    result = scan(world, [first, tail, tail], appends=[None, (1, 2, 17), (1, 2, 18)])
    assert result["reason"] == "too_large" and not world["store"]._scans


def test_two_unfinished_appends_cannot_both_fill_one_matching_911_position(world):
    first = encode([*example(), "911,12345678901234,60,1"])
    second = encode(["JAHISTC08,2", "998,x", "911,12345678901235,2,1"])
    heads = [b"JAHISTC08,2\r\n", b"JAHISTC08,2\r\n"]
    appends = [None, None, (0, 2, 17), (0, 2, 18)]
    result = scan(world, [first, second, *heads], appends=appends)
    assert result["reason"] == "too_large" and not world["store"]._scans
    # 一方の出力区分がまだ不明なら、64個で完成できる可能性が残る。
    result = scan(world, [first, second, b"JAHISTC08,", heads[1]], appends=appends)
    assert result["reason"] == "missing" and result["missing_unknown"] and not result["drafts"]


@pytest.mark.parametrize("count", [59, 60, 61])
@pytest.mark.parametrize("by_rp", [False, True])
def test_rp_and_line_limits_are_per_prescription_and_never_crop_a_scan(world, count, by_rp):
    if by_rp:
        rows = [row for n in range(1, count + 1) for row in oral_rp(n)]
    else:
        drug, usage = oral_rp(1)
        rows = [drug] * count + [usage]
    answer = scan(world, [encode(example()), encode(example()[:7] + rows)])
    if count > 60:
        assert answer["reason"] == "too_many_lines" and answer["unreadable"] == 1
        assert not answer["drafts"] and not world["store"]._scans and not world["store"]._reads
    else:
        assert len(answer["drafts"]) == answer["prescription_count"] == 2
        assert answer["line_count"] == count + 3 and answer["rp_count"] == 2 + (count if by_rp else 1)


def test_conclusive_non_target_and_failed_photos_release_their_slots(world):
    for data, unreadable, reason in (([], 0, "no_codes"), ([], 1, "unreadable"),
                                     ([b"https://example.invalid/"], 0, "unrelated")):
        answer = scan(world, data, unreadable=unreadable)
        assert answer["reason"] == reason and answer["logical_count"] == 0
        assert not world["store"]._scans and not world["store"]._reads
    first, last = split(example(), 4)
    waiting = scan(world, [first])
    again = scan(world, [b"https://example.invalid/"], scan_id=waiting["scan_id"])
    assert again["reason"] == "missing" and again["ignored"] == 1
    failed = scan(world, [last], unreadable=1, scan_id=again["scan_id"])
    assert failed["reason"] == "mixed" and not world["store"]._scans and not world["store"]._reads


def test_a_joined_url_is_ignored_only_for_the_physical_symbols_in_the_current_photo(world):
    head, tail = b"https://example.invalid/", b"path"
    parity = reduce(xor, head + tail, 0)
    waiting = scan(world, [tail], appends=[(1, 2, parity)])
    assert waiting["reason"] == "needs_head"
    done = scan(world, [head, head], appends=[(0, 2, parity)] * 2, scan_id=waiting["scan_id"])
    assert done["reason"] == "unrelated" and done["logical_count"] == 0
    assert done["detected"] == done["ignored"] == 2 and not world["store"]._scans


def test_expired_scans_and_reads_are_dropped_without_another_operation(world):
    store = world["store"]
    scan(world, [split(example(), 4)[0]])
    done = scan(world, [encode(example())])
    assert store._timer is not None and done["drafts"]
    store._timer.cancel()
    world["clock"].now += read_session.READ_SECONDS + 1
    store._tick()
    assert store._scans == {} and store._reads == {} and store._timer is None


@pytest.mark.parametrize("change", ["staff", "patient", "scope", "token"])
def test_a_continuation_needs_the_same_staff_patient_and_scope(world, change):
    homecare_links.link(world["db"], world["patient"], 11, actor=world["admin"])
    first, second = split(example(), 4)
    started = scan(world, [first], allowed={11})
    kwargs = {"scan_id": started["scan_id"], "allowed": {11}}
    if change == "staff":
        kwargs["staff"] = world["admin"]
    elif change == "patient":
        kwargs["patient"] = world["other"]
    elif change == "scope":
        kwargs["allowed"] = None
    else:
        kwargs["scan_id"] = "短い"
    assert code_of(lambda: scan(world, [second], **kwargs)) == "scan_expired"
    # 元の撮影はそのまま続けられる
    assert scan(world, [second], scan_id=started["scan_id"], allowed={11})["drafts"]


def test_scans_and_reads_expire(world):
    first, second = split(example(), 4)
    started = scan(world, [first])
    world["clock"].now += read_session.SCAN_SECONDS + 1
    assert code_of(lambda: scan(world, [second], scan_id=started["scan_id"])) == "scan_expired"
    done = scan(world, [encode(example())])
    read_id = done["drafts"][0]["read_id"]
    world["clock"].now += read_session.READ_SECONDS + 1
    assert code_of(lambda: world["store"].read(read_id, staff_id=world["clerk"], patient_id=world["patient"],
                                               allowed=None)) == "scan_expired"
    assert world["store"]._scans == {} and world["store"]._reads == {}


def test_discard_and_sign_out_drop_parts_and_reads(world):
    first, _ = split(example(), 4)
    store = world["store"]
    started = scan(world, [first])
    # ほかの職員の取消は、何も捨てずに同じ答え
    assert read_session.discard({"scan_id": started["scan_id"]}, staff_id=world["admin"], store=store) == {"ok": True}
    assert started["scan_id"] in store._scans
    assert read_session.discard({"scan_id": started["scan_id"]}, staff_id=world["clerk"], store=store) == {"ok": True}
    assert read_session.discard({"scan_id": started["scan_id"]}, staff_id=world["clerk"], store=store) == {"ok": True}
    assert store._scans == {}
    done = scan(world, [encode(example())])
    store.discard_staff(world["clerk"])
    assert store._scans == {} and store._reads == {}
    assert code_of(lambda: store.read(done["drafts"][0]["read_id"], staff_id=world["clerk"],
                                      patient_id=world["patient"], allowed=None)) == "scan_expired"


def test_ten_minutes_close_photography_but_not_registration_and_thirty_minutes_expire_the_read(world):
    store, clock = world["store"], world["clock"]
    raw = encode(example())
    started = scan(world, [raw])
    scan_id, read_id = started["scan_id"], started["drafts"][0]["read_id"]
    scope = {"staff_id": world["clerk"], "patient_id": world["patient"], "allowed": None}
    expires = store.read(read_id, **scope).expires
    clock.now += 599
    assert store._scans[scan_id].completed
    clock.now += 1
    assert code_of(lambda: scan(world, [raw], scan_id=scan_id)) == "scan_expired"
    assert store.read(read_id, **scope).expires == expires
    assert not store._scans[scan_id].completed
    clock.now = expires - 0.001
    assert store.read(read_id, **scope).expires == expires
    clock.now = expires
    assert code_of(lambda: store.read(read_id, **scope)) == "scan_expired"
    assert not store._reads and not store._scans
    waiting = scan(world, [split(example(), 4)[0]])
    clock.now += 600
    assert code_of(lambda: scan(world, [raw], scan_id=waiting["scan_id"])) == "scan_expired"
    assert not store._scans


def test_additional_photos_replace_all_ids_and_preserve_the_first_expiry_per_read(world):
    store, clock = world["store"], world["clock"]
    raw = encode(example())
    started = scan(world, [raw])
    initial, = started["drafts"]
    scan_id = started["scan_id"]
    first_expiry = store._reads[initial["read_id"]].expires
    clock.now += 599
    first, last = split(example(date="R061202"), 4)
    pending = scan(world, [first], scan_id=scan_id)
    assert not store._reads and not pending["drafts"] and pending["missing"] == [1]
    clock.now += 599
    result = scan(world, [last], scan_id=scan_id)
    old, new = result["drafts"]
    assert result["logical_count"] == 3 and result["prescription_count"] == 2
    assert initial["read_id"] not in store._reads
    assert old["source_ref"] == initial["source_ref"] != new["source_ref"]
    assert old["restore_prescriber"] and not old["record"]["prescriber"] and not new["restore_prescriber"]
    assert store._reads[old["read_id"]].expires == first_expiry
    assert store._reads[new["read_id"]].expires == clock.now + 1800
    again = scan(world, [raw], scan_id=scan_id)
    assert again["logical_count"] == 3 and not {old["read_id"], new["read_id"]} & store._reads.keys()
    old, new = again["drafts"]
    assert store._reads[old["read_id"]].expires == first_expiry
    clock.now = first_expiry
    scope = {"staff_id": world["clerk"], "patient_id": world["patient"], "allowed": None}
    assert code_of(lambda: store.read(old["read_id"], **scope)) == "scan_expired"
    assert store.read(new["read_id"], **scope).dispensed_on == "2024-12-02"
    assert code_of(lambda: scan(world, [raw], scan_id=scan_id)) == "scan_expired"


def test_a_late_continuation_cannot_revive_expired_initial_values(world):
    raw = encode(example())
    scan_id = scan(world, [raw])["scan_id"]
    for seconds in (590, 590, 590):
        world["clock"].now += seconds
        assert scan(world, [raw], scan_id=scan_id)["drafts"]
    first, last = split(example(date="R061202"), 4)
    scan(world, [first], scan_id=scan_id)
    world["clock"].now += 30
    assert code_of(lambda: scan(world, [last], scan_id=scan_id)) == "scan_expired"
    assert not world["store"]._reads and not world["store"]._scans


def _many_prescriptions(count):
    rows = example()[:6]
    for number in range(1, count + 1):
        rows.extend([f"55,合成医{number},,1", *oral_rp(number, name="合成薬", usage="合成用法")])
    data = encode(rows)
    assert len(data) < 8192
    return data


@pytest.mark.parametrize("count", [63, 64, 65])
def test_every_read_must_fit_in_the_shared_capacity_or_none_are_issued(world, count):
    data = _many_prescriptions(count)
    if count > 64:
        assert code_of(lambda: scan(world, [data])) == "scan_limit"
        assert not world["store"]._reads and not world["store"]._scans
        assert scan(world, [encode(example())])["reason"] == "complete"
    else:
        answer = scan(world, [data])
        assert len(answer["drafts"]) == len(world["store"]._reads) == count
        if count == 64:
            assert code_of(lambda: scan(world, [encode(example())], staff=world["admin"])) == "scan_limit"
            assert set(world["store"]._reads) == {d["read_id"] for d in answer["drafts"]}


def test_a_registered_read_still_uses_one_slot_before_and_during_an_additional_photo(world, monkeypatch):
    def registered(db, keys, *, patient_id):
        if len(keys) == 1:
            return {}, set()
        return {keys[0]: {"patient_id": patient_id, "shown": None}}, set()

    monkeypatch.setattr(read_session, "_registered", registered)
    store = world["store"]
    assert code_of(lambda: scan(world, [_many_prescriptions(65)])) == "scan_limit"
    assert not store._scans and not store._reads
    answer = scan(world, [_many_prescriptions(64)])
    assert answer["drafts"][0]["blocked"] == "already_registered" and len(store._reads) == 63
    assert code_of(lambda: scan(world, [encode(example())], staff=world["admin"])) == "scan_limit"
    waiting = scan(world, [split(example(), 4)[0]], scan_id=answer["scan_id"])
    assert waiting["missing"] == [1] and not store._reads
    assert code_of(lambda: scan(world, [encode(example())], staff=world["admin"])) == "scan_limit"
    assert set(store._scans) == {answer["scan_id"]}


def test_a_hidden_registered_read_expires_without_extending_it_or_revoking_a_later_read(world, monkeypatch):
    store, clock = world["store"], world["clock"]
    initial = scan(world, [encode(example())])
    key = initial["scan_id"]
    entry = store._reads[initial["drafts"][0]["read_id"]]
    registered = {entry.read_key: {"patient_id": world["patient"], "shown": None}}
    monkeypatch.setattr(read_session, "_registered", lambda db, keys, *, patient_id: (registered, set()))
    extra = encode(example(date="R061202"))
    for _ in range(3):
        clock.now += 590
        old, new = scan(world, [extra], scan_id=key)["drafts"]
        assert old["read_id"] is None and new["read_id"] in store._reads
    clock.now = entry.expires
    assert store.read(new["read_id"], staff_id=world["clerk"], patient_id=world["patient"], allowed=None)
    assert not store._scans[key].completed and len(store._reads) == 1
    assert code_of(lambda: scan(world, [extra], scan_id=key)) == "scan_expired"


def test_all_32_reservations_and_the_three_per_operator_are_bounded_and_released(world):
    from contextlib import ExitStack

    store = world["store"]
    _, generation = read_session.gate(world["db"], REGISTRY, actor=world["clerk"], patient_id=world["patient"],
                                      allowed=None)

    def reserve(staff):
        return store.reserve(None, staff_id=staff, patient_id=world["patient"], allowed=None, generation=generation)

    with ExitStack() as stack:
        for index in range(32):
            stack.enter_context(reserve(1 + index // 3))
            if index == 2:
                assert code_of(lambda: stack.enter_context(reserve(1))) == "scan_limit"
        assert len(store._scans) == 32
        assert code_of(lambda: stack.enter_context(reserve(99))) == "scan_limit"
    assert not store._scans


def test_limits_per_staff_and_overall(world, monkeypatch):
    first, _ = split(example(), 4)
    ids = [scan(world, [first])["scan_id"] for _ in range(read_session.MAX_SCANS_PER_STAFF + 1)]
    # 職員ごとの上限を超えたら、その職員の古いものから捨てる
    assert ids[0] not in world["store"]._scans and all(key in world["store"]._scans for key in ids[1:])
    monkeypatch.setattr(read_session, "MAX_SCANS", len(world["store"]._scans))
    assert code_of(lambda: scan(world, [first], staff=world["admin"])) == "scan_limit"


def test_a_scan_being_processed_refuses_a_second_photo(world):
    first, second = split(example(), 4)
    started = scan(world, [first])
    world["store"]._scans[started["scan_id"]].busy = True
    assert code_of(lambda: scan(world, [second], scan_id=started["scan_id"])) == "scan_limit"


def test_a_failure_while_processing_drops_the_scan(world, monkeypatch):
    first, second = split(example(), 4)
    started = scan(world, [first])

    def broken(*args, **kwargs):
        raise RuntimeError("合成の失敗")
    monkeypatch.setattr(read_draft, "build", broken)
    with pytest.raises(RuntimeError):
        scan(world, [second], scan_id=started["scan_id"])
    assert world["store"]._scans == {}


def test_a_patient_mismatch_blocks_every_draft_and_keeps_nothing(world):
    wrong = PATIENT.replace("S300101", "S300102")
    answer = scan(world, [encode(example(patient=wrong)), encode(example(date="R061202"))])
    assert answer["blocked"] == "patient_mismatch" and answer["patient"] == "mismatch"
    assert answer["mismatch"] == ["birth_date"] and answer["drafts"] == []
    assert world["store"]._reads == {} and world["store"]._scans == {}


def test_disabled_setting_is_refused_before_anything_is_held(world):
    setting(world["db"], world["admin"], read_session.SETTING_ENABLED, False)
    assert code_of(lambda: scan(world, [encode(example())])) == "scan_unavailable"
    assert world["store"]._scans == {}
    # 画面へは符号のまま出る（モジュールの拒否の符号）
    with pytest.raises(ValueError) as caught:
        homecare_api.write(world["db"], "pharmacy/prescription.scan",
                           {"actor": world["clerk"], "patient_id": world["patient"], "symbols": [], "unreadable": 0},
                           registry=REGISTRY, allowed=None,
                           actor_context={"staff_id": world["clerk"], "resident": True, "auth_method": "session"})
    assert homecare_api.error_body(caught.value) == {"error": "scan_unavailable"}


def test_staff_deactivated_during_processing_is_refused_before_reading_mappings(world, monkeypatch):
    db = world["db"]

    def deactivate(codes, names):
        assert not db.in_transaction
        db.execute("UPDATE staff SET active=0 WHERE staff_id=?", (world["clerk"],))
        return {}

    monkeypatch.setattr(read_session, "_candidate_lookup", deactivate)
    with _mapping_reads(db) as reads:
        assert code_of(lambda: scan(world, [encode(example())])) == "actor_required"
    assert reads == []
    assert world["store"]._scans == {} and world["store"]._reads == {}


def test_only_the_photo_reader_can_supply_codes(world):
    for symbols in ("text", [["SlBISVNUQzA4LDE=", None]], [("JAHISTC08", None)]):
        with pytest.raises(InvalidFields):
            read_session.scan(world["db"], REGISTRY, {"patient_id": world["patient"], "symbols": symbols},
                              actor=world["clerk"], staff_id=world["clerk"], allowed=None, store=world["store"])
    # 職員はサインインした本人だけ
    with pytest.raises(ValueError, match="actor_required"):
        read_session.scan(world["db"], REGISTRY, {"patient_id": world["patient"], "symbols": []},
                          actor=world["clerk"], staff_id=None, allowed=None, store=world["store"])


def test_nothing_read_reaches_the_ledger(world):
    marked = [line.replace("合成薬B散", f"合成薬{MARK}散") for line in example()]
    marked = [line.replace("合成県合成市一丁目", f"合成県{MARK}") for line in marked]
    first, second = split(marked, 4)
    started = scan(world, [first])
    answer = scan(world, [second], scan_id=started["scan_id"])
    assert any(MARK in check.get("read", "") for check in answer["drafts"][0]["checks"])
    assert MARK not in json.dumps({key: value for key, value in answer.items() if key != "drafts"},
                                  ensure_ascii=False)
    world["db"].execute("PRAGMA wal_checkpoint(FULL)")
    for path in world["path"].rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            assert MARK.encode() not in data and started["scan_id"].encode() not in data, path.name
