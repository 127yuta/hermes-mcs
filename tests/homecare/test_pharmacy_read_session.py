"""撮ったお薬手帳のコードをプロセスの中だけに持つ読み取り（#1429 の G5）。データ・薬・人はすべて合成。"""
from __future__ import annotations

from functools import reduce
import json
from operator import xor
from pathlib import Path

import pytest

import homecare_api
import homecare_catalog
import homecare_links
import homecare_records as records
import homecare_settings
import homecare_store
import pharmacy_read_draft as read_draft
import pharmacy_read_session as read_session
import pharmacy_rx_products as products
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
def world(tmp_path, monkeypatch):
    db = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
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
    yield {"db": db, "admin": admin, "clerk": clerk, "patient": patient, "other": other, "path": tmp_path,
           "store": read_session.Store(clock=clock), "clock": clock}
    db.close()


def _held(usages):
    return read_session.Read(staff_id=1, patient_id=1, patient_version=1, allowed=None, scan_id="s", read_key="0" * 64,
                             dispensed_on=None, edition="e", institution_code="", checks=frozenset(),
                             line_rps=tuple(range(1, len(usages) + 1)), usages=tuple(usages),
                             sources=(None,) * len(usages), mapping_versions={}, expires=0.0)


def _lines(*codes):
    return [{"direction": code if not isinstance(code, str) else {"code": code}} for code in codes]


def test_the_same_usage_text_is_remembered_once_and_different_choices_are_refused():
    held = _held(["【合成の用法】", "【合成の用法】"])
    remembered = read_session._remembered(held, _lines("1012040400000000", "1012040400000000"), [1, 2], [1, 2])
    assert remembered == [("【合成の用法】", "1012040400000000", None)]
    with pytest.raises(ContractError, match="read_remember_conflict"):
        read_session._remembered(held, _lines("1012040400000000", "1013040400000000"), [1, 2], [1, 2])


@pytest.mark.parametrize("direction", ["1012040400000000", ["1012040400000000"]])
def test_a_usage_of_the_wrong_shape_is_refused_as_a_field(direction):
    lines = [{"direction": direction}] if isinstance(direction, str) else [{"direction": {"code": direction}}]
    with pytest.raises(InvalidFields) as caught:
        read_session._remembered(_held(["【合成の用法】"]), lines, [1], [1])
    assert caught.value.fields == ["lines.1.direction"]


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
    assert scan_state.parts == [] and scan_state.reads == [draft["read_id"]]
    held = world["store"].read(draft["read_id"], staff_id=world["clerk"], patient_id=world["patient"], allowed=None)
    assert held.dispensed_on == "2024-12-01" and held.institution_code == OWN and len(held.line_rps) == 3
    assert ("usage", "rp", 1) in held.checks and ("issued_on", "", 0) in held.checks
    assert ("same_paper", "", 0) in held.checks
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
    waiting = scan(world, [split(example(), 4)[0], b"not a techo code"])
    assert {key: waiting[key] for key in waiting if key != "scan_id"} == {
        key: value for key, value in fixture["waiting"].items() if key != "scan_id"}


def test_unreadable_and_rejected_parts_are_counted_and_can_be_taken_again(world):
    first, second = split(example(), 4)
    broken = first[:-3] + b"\xff\xff\r\n"
    answer = scan(world, [broken], unreadable=2)
    assert answer["unreadable"] == 3 and answer["missing"] == []
    # 同じ組の同じ連番に別の中身: その組は捨て、撮り直せる
    changed = split([line.replace("15,合成 薬剤師", "15,合成 薬剤師二") for line in example()], 4)[0]
    assert changed != first
    answer = scan(world, [first], scan_id=answer["scan_id"])
    answer = scan(world, [changed], scan_id=answer["scan_id"])
    assert answer["unreadable"] == 1 and answer["missing"] == [] and answer["drafts"] == []
    assert world["store"]._scans[answer["scan_id"]].parts == []
    answer = scan(world, [first, second], scan_id=answer["scan_id"])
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
    assert world["store"]._scans[answer["scan_id"]].pieces == []


def test_a_complete_code_that_cannot_be_read_is_not_counted_again(world):
    lines = example()
    usage, extra = lines.index(oral_rp(1)[1]), lines.index("311,1,一包化,1")
    lines[usage], lines[extra] = lines[extra], lines[usage]
    answer = scan(world, [encode(lines)])
    assert answer["unreadable"] == 1 and answer["drafts"] == []
    assert world["store"]._scans[answer["scan_id"]].parts == []
    answer = scan(world, [b"not a techo code"], scan_id=answer["scan_id"])
    assert answer["unreadable"] == 0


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
    assert world["store"]._reads == {} and world["store"]._scans[answer["scan_id"]].parts == []


def test_disabled_setting_and_inactive_staff_are_refused_before_anything_is_held(world):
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
