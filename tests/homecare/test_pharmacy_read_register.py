"""お薬手帳のコードから作った初期値を、通常の確認と登録で確かめて登録する（#1429 の G6）。すべて合成。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier
import time

import pytest

import homecare_api
import homecare_links
import homecare_records as records
import homecare_settings
from homecare_records import InvalidFields
from homecare_store import Conflict, transaction
from homecare_testkit import REGISTRY, connect, first_staff, patient, staff
import pharmacy_api
import pharmacy_prescriptions as prescriptions
import pharmacy_read_mappings as mappings
import pharmacy_read_session as read_session
import pharmacy_rx_products as products
from rx_separate_testkit import separate_decision
from rx_testkit import line
from techo_testkit import encode, example, oral_rp

ITEM = {"name": "合成薬A錠５ｍｇ", "unit": "錠", "form_code": "1", "generic_name": "合成成分A", "generic": False}
TWICE = "1012040400000000"  # １日２回朝夕食後　服用
THRICE = "1013044400000000"  # １日３回朝昼夕食後　服用
READ_USAGE = "【分２ 朝夕食後服用】"


def key():
    return f"{int(time.time() * 1000)}-aaaaaaaa-bbbb-4ccc-8ddd-{time.monotonic_ns() % 10 ** 12:012d}"


@pytest.fixture
def desk(tmp_path, monkeypatch):
    monkeypatch.setattr(products, "_lookup", lambda codes: {code: ITEM for code in codes if code == "690000001"})
    monkeypatch.setattr(read_session, "_candidate_lookup", lambda codes, names: {})
    monkeypatch.setattr(read_session, "STORE", read_session.Store())
    with closing(connect(tmp_path / "rx.db")) as db:
        pharmacist = first_staff(db)["staff_id"]
        clerk = staff(db, pharmacist)["staff_id"]
        pid = patient(db, pharmacist, birth_date="1955-01-01")["patient_id"]
        with transaction(db):
            homecare_settings.update_tx(db, REGISTRY, pharmacist, [
                {"key": read_session.SETTING_ENABLED, "value": True, "expected_version": 0},
                {"key": read_session.SETTING_CODE, "value": "1349000001", "expected_version": 0}],
                reason="合成の理由", admin=True, resident=True)
        yield {"db": db, "pharmacist": pharmacist, "clerk": clerk, "patient": pid}


def write(desk, op, body, *, member=None):
    member = desk["clerk"] if member is None else member
    return homecare_api.write(desk["db"], "pharmacy/" + op, {"actor": member, **body}, registry=REGISTRY,
                              allowed=None, actor_context={"staff_id": member, "resident": True,
                                                           "auth_method": "session"})


def scanned(desk, raw=None):
    answer = write(desk, "prescription.scan", {"patient_id": desk["patient"], "unreadable": 0,
                                               "symbols": [(raw or encode(example()), None)]})
    return answer["drafts"][0]


def usage_name(code):
    return mappings.master.get(code)["name"]


def reviewed(desk, draft, *, code=TWICE, **overrides):
    """人が 1 行目の用法を選び、下書きの 2・3 行目（読めなかった薬）を外した入力。"""
    record = draft["record"]
    first = line("合成薬A錠５ｍｇ", 1, amount="2", unit="錠", usage=usage_name(code), code=code, days=14,
                 selection_digest=record["lines"][0]["selection_digest"])
    values = {"patient_id": desk["patient"], "issued_on": "2024-12-01", "institution": record["institution"],
              "department": record["department"], "prescriber": record["prescriber"], "lines": [first]}
    return values, {"id": draft["read_id"], "row_ids": [1], "excluded": [2, 3],
                    "selected_usage_rows": [1], **overrides}


def preview(desk, values, read):
    return write(desk, "prescription.preview", {"values": values, "read": read})


def register(desk, values, read, *, digest=None, request_key=None, member=None, separate=False):
    if separate:
        assert digest is None
        approval = separate_decision(preview(desk, values, read))
    else:
        approval = {"expected_digest": preview(desk, values, read)["digest"] if digest is None else digest}
    return write(desk, "prescription.create", {"request_key": request_key or key(), "values": values, "read": read,
                                               **approval}, member=member)


def test_a_reviewed_read_registers_like_a_manual_entry_and_creates_the_dispensing_order(desk):
    draft = scanned(desk)
    values, read = reviewed(desk, draft)
    shown = preview(desk, values, read)
    assert shown["duplicate"] is None
    assert shown["remember"] == [{"read": READ_USAGE, "usage": usage_name(TWICE)}]
    body = {"request_key": key(), "values": values, "read": read, "expected_digest": shown["digest"]}
    saved = write(desk, "prescription.create", body)
    record = saved["record"]
    assert record["entry_method"] == "read" and record["dispensed_on"] == "2024-12-01"
    assert "read_key" not in record
    order, = pharmacy_api.read(desk["db"], "dispensing.board", {})["items"]
    assert order["prescription_id"] == record["prescription_id"] and order["step"] == "packaging"
    # 人が選んだ用法は、操作をしなくても覚える
    assert mappings.applicable(desk["db"], [READ_USAGE])[READ_USAGE]["code"] == TWICE
    # 登録したら条件を捨てる。同じ request_key の再送は保存した答え
    assert read_session.STORE._reads == {}
    assert write(desk, "prescription.create", body) == saved
    assert desk["db"].execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0] == 1
    # 別の request_key で同じ読み取りは、もう使えない
    with pytest.raises(ValueError) as caught:
        write(desk, "prescription.create", {**body, "request_key": key()})
    assert homecare_api.error_body(caught.value) == {"error": "scan_expired", "request_key_unused": True}


def test_a_notebook_requires_a_date_and_the_same_day_action_is_part_of_review(desk):
    draft = scanned(desk, encode(example(date="R081218")))
    assert draft["dispensed_on"] == "2026-12-18" and draft["record"]["issued_on"] == ""
    values, read = reviewed(desk, draft)
    values["issued_on"] = draft["dispensed_on"]
    button = {"values": values, "read": read, "use_dispensed_on": True}
    clicked = write(desk, "prescription.preview", button)
    typed = preview(desk, values, read)
    earlier = preview(desk, {**values, "issued_on": "2026-12-17"}, read)
    assert clicked["header"]["issued_on_basis"] == "same_as_dispensed"
    assert typed["header"]["issued_on_basis"] == earlier["header"]["issued_on_basis"] == "manual"
    assert len({clicked["digest"], typed["digest"], earlier["digest"]}) == 3
    with pytest.raises(InvalidFields) as wrong:
        register(desk, values, read, digest=clicked["digest"])
    assert wrong.value.fields == ["expected_digest"]
    with pytest.raises(InvalidFields) as stale:
        write(desk, "prescription.create", {**button, "request_key": key(), "expected_digest": typed["digest"]})
    assert stale.value.fields == ["expected_digest"]

    # 日付を消した場合、別日を同日とした場合、調剤日より後の交付日は、確認でも直接の登録でも通さない。
    for date, extra in (("", {}), ("2026-12-19", {}), ("2026-12-17", {"use_dispensed_on": True}),
                        ("2026-12-18", {"use_dispensed_on": 1}), ("2026-12-18", {"issued_on_basis": "manual"})):
        request = {"values": {**values, "issued_on": date}, "read": read, **extra}
        with pytest.raises(InvalidFields) as shown:
            write(desk, "prescription.preview", request)
        with pytest.raises(InvalidFields) as refused:
            write(desk, "prescription.create", {**request, "request_key": key(), "expected_digest": typed["digest"]})
        assert shown.value.fields == refused.value.fields == ["issued_on"]
    assert count(desk) == count(desk, "pharmacy_dispensing_orders") == count(desk, "write_requests") == 0
    body = {**button, "expected_digest": clicked["digest"], "request_key": key()}
    saved = write(desk, "prescription.create", body)["record"]
    assert saved["issued_on"] == saved["dispensed_on"] == "2026-12-18"
    assert saved["issued_on_basis"] == "same_as_dispensed"
    assert saved["received_at"] is saved["lines"][0]["started_on"] is saved["period_confirmed_at"] is None
    assert write(desk, "prescription.create", body)["record"] == saved
    assert count(desk) == count(desk, "pharmacy_dispensing_orders") == 1


def test_a_correction_compares_against_the_saved_dispensing_date(desk):
    draft = scanned(desk, encode(example(date="R081218")))
    values, read = reviewed(desk, draft)
    values["issued_on"] = draft["dispensed_on"]  # 同じ日を手入力
    saved = register(desk, values, read)["record"]
    assert saved["issued_on_basis"] == "manual"
    target = {"id": saved["prescription_id"], "expected_version": saved["version"]}
    for change in ({"values": {"issued_on": "2026-12-19"}},
                   {"values": {"issued_on": "2026-12-18"}, "use_dispensed_on": True}):
        for op in ("preview", "update"):
            with pytest.raises(InvalidFields) as caught:
                write(desk, f"prescription.{op}", {**target, **change})
            assert caught.value.fields == ["issued_on"]
    edit = {**target, "values": {"issued_on": "2026-12-17"}}
    checked = write(desk, "prescription.preview", edit)
    fixed = write(desk, "prescription.update", {**edit, "expected_digest": checked["digest"]})["record"]
    assert checked["header"]["issued_on_basis"] == fixed["issued_on_basis"] == "corrected"
    assert fixed["issued_on"] == "2026-12-17" and fixed["dispensed_on"] == "2026-12-18"
    assert count(desk) == count(desk, "pharmacy_dispensing_orders") == 1


def test_the_same_day_action_never_starts_or_confirms_a_course(desk):
    pharmacist = {**desk, "clerk": desk["pharmacist"]}
    values, read = reviewed(pharmacist, scanned(pharmacist))
    request = {"values": values, "read": read, "use_dispensed_on": True}
    checked = write(pharmacist, "prescription.preview", request)
    with pytest.raises(InvalidFields) as missing:
        write(pharmacist, "prescription.create", {**request, "request_key": key(), "confirm_periods": True,
                                                   "expected_digest": checked["digest"]})
    assert missing.value.fields == ["lines.1.started_on"]
    assert count(desk) == count(desk, "pharmacy_dispensing_orders") == 0
    values["lines"][0]["started_on"] = "2024-12-02"
    checked = write(pharmacist, "prescription.preview", request)
    created = write(pharmacist, "prescription.create", {**request, "request_key": key(), "confirm_periods": True,
                                                        "expected_digest": checked["digest"]})["record"]
    assert created["lines"][0]["started_on"] == "2024-12-02" and created["dispensed_on"] == "2024-12-01"
    assert created["period_confirmed_by"] == desk["pharmacist"]


def test_a_field_left_empty_is_refused_the_way_a_typed_prescription_is(desk):
    """読み取りの注意は確認を求めない。決められず空欄のまま残した薬・用法・力価は、手入力と同じ検査が断る。"""
    draft = scanned(desk)
    values, read = reviewed(desk, draft)
    values["lines"][0]["dosage"]["potency"] = ""
    with pytest.raises(InvalidFields) as caught:
        preview(desk, values, read)
    assert caught.value.fields == ["lines.1.dosage.potency"]
    with pytest.raises(InvalidFields) as caught:
        preview(desk, {**values, "lines": draft["record"]["lines"]}, {**read, "row_ids": [1, 2, 3], "excluded": []})
    assert {"lines.1.direction.code", "lines.2.drug_name", "lines.3.drug_code"} <= set(caught.value.fields)


def _mapping_audits(desk):
    return desk["db"].execute("SELECT COUNT(*) FROM audit_events WHERE kind=?", (mappings.KIND_SAVE,)).fetchone()[0]


def test_each_stage_batches_the_maximum_number_of_choices_and_counts_each_audit_once(desk, monkeypatch):
    db, n = desk["db"], prescriptions.MAX_LINES
    lookups, mapping_reads = [], []
    original = products._lookup

    def lookup(codes):
        lookups.append(set(codes))
        return original(codes)

    def trace(sql):
        if sql.lstrip().upper().startswith("SELECT") and "pharmacy_read_usage_mappings" in sql:
            mapping_reads.append(db.in_transaction)

    rows = example()[:7]
    for rp in range(1, n + 1):
        rows.extend(oral_rp(rp, usage=f"合成の用法{rp}"))
    ids = list(range(1, n + 1))
    monkeypatch.setattr(products, "_lookup", lookup)
    db.set_trace_callback(trace)
    try:
        draft = scanned(desk, encode(rows))
        values, read = reviewed(desk, draft, row_ids=ids, selected_usage_rows=ids, excluded=[])
        values["lines"] = [{**values["lines"][0], "rp_no": rp} for rp in ids]
        shown = preview(desk, values, read)
        assert len(shown["remember"]) == n and _mapping_audits(desk) == 0
        request_key = key()
        saved = register(desk, values, read, digest=shown["digest"], request_key=request_key)
        assert register(desk, values, read, digest=shown["digest"], request_key=request_key) == saved
    finally:
        db.set_trace_callback(None)
    assert lookups == [{"690000001"}] * 3 and mapping_reads == [True, True, True]
    assert len(saved["record"]["lines"]) == _mapping_audits(desk) == count(desk, "pharmacy_read_usage_mappings") == n
    assert all(row["version"] == 1 and row["usage_code"] == TWICE for row in mappings.listing(db)["items"])


def test_an_automatic_or_legacy_usage_selection_is_never_learned_or_added_after_review(desk):
    values, read = reviewed(desk, scanned(desk))
    legacy = {k: v for k, v in read.items() if k != "selected_usage_rows"}
    shown = preview(desk, values, legacy)
    assert not shown["remember"] and not preview(desk, values, {**read, "selected_usage_rows": []})["remember"]
    assert preview(desk, values, read)["remember"] == [{"read": READ_USAGE, "usage": usage_name(TWICE)}]
    with pytest.raises(InvalidFields) as caught:
        register(desk, values, read, digest=shown["digest"])
    assert caught.value.fields == ["expected_digest"]
    assert count(desk) == _mapping_audits(desk) == 0
    assert register(desk, values, legacy, digest=shown["digest"])["record"]["entry_method"] == "read"
    assert count(desk, "pharmacy_read_usage_mappings") == _mapping_audits(desk) == 0


@pytest.mark.parametrize("rows", [[2], [4], [1, 1], [True], ["1"], [None], 1, "1", None])
def test_usage_selection_can_only_refer_to_distinct_kept_source_rows(desk, rows):
    values, read = reviewed(desk, scanned(desk), selected_usage_rows=rows)
    with pytest.raises(ValueError) as caught:
        preview(desk, values, read)
    assert homecare_api.error_body(caught.value)["error"] in {"read_rows", "invalid_fields"}
    assert count(desk) == _mapping_audits(desk) == 0


def test_free_text_and_the_excluded_original_usages_are_never_learned(desk):
    values, read = reviewed(desk, scanned(desk))
    item = values["lines"][0]
    item["usage"] = "合成原文の用法"
    item["direction"]["code"] = mappings.master.DUMMY_CODE
    assert preview(desk, values, read)["remember"] == []
    register(desk, values, read)
    assert count(desk, "pharmacy_read_usage_mappings") == _mapping_audits(desk) == 0


def test_changing_master_permission_requires_review_before_any_new_mapping(desk):
    db, member = desk["db"], desk["clerk"]
    values, read = reviewed(desk, scanned(desk))
    shown = preview(desk, values, read)
    assert shown["remember"]
    records.update(db, "staff", member, {"qualifications": ["core.other"]}, actor=desk["pharmacist"],
                   expected_version=records.get(db, "staff", member)["version"], registry=REGISTRY)
    with pytest.raises(InvalidFields) as caught:
        register(desk, values, read, digest=shown["digest"])
    assert caught.value.fields == ["expected_digest"]
    assert count(desk) == _mapping_audits(desk) == 0
    assert not preview(desk, values, read)["remember"]
    assert register(desk, values, read)["record"]["entry_method"] == "read"
    assert count(desk, "pharmacy_read_usage_mappings") == _mapping_audits(desk) == 0


def test_new_product_choice_updates_identity_and_rechecks_dose_and_conversion(desk, monkeypatch):
    values, read = reviewed(desk, scanned(desk))
    old = preview(desk, values, read)
    item = {**ITEM, "name": "合成別薬散５ｍｇ", "unit": "g"}
    code = "690000005"
    monkeypatch.setattr(products, "_lookup", lambda codes: {code: item} if code in codes else {})
    first, = values["lines"]
    first.update(drug_code=code, drug_name=item["name"])
    with pytest.raises(InvalidFields) as caught:
        preview(desk, values, read)
    assert "lines.1.drug_name.selection" in caught.value.fields
    first["selection_digest"] = products.selection_digest("mhlw_medicine", code, item)
    with pytest.raises(InvalidFields) as caught:
        preview(desk, values, read)
    assert "lines.1.dosage.conversion" in caught.value.fields
    first["dosage"].update(unit="g", potency="", amount="")
    with pytest.raises(InvalidFields) as caught:
        preview(desk, values, read)
    assert {"lines.1.dosage.amount", "lines.1.dosage.potency"} <= set(caught.value.fields)
    first["dosage"].update(potency="1", amount="1")
    shown = preview(desk, values, read)
    assert shown["digest"] != old["digest"]
    item["generic_name"] = "合成変更成分"
    with pytest.raises(InvalidFields) as caught:
        register(desk, values, read, digest=shown["digest"])
    assert "lines.1.drug_name.selection" in caught.value.fields
    assert count(desk) == _mapping_audits(desk) == 0
    first["selection_digest"] = products.selection_digest("mhlw_medicine", code, item)
    assert register(desk, values, read)["record"]["lines"][0]["drug_code"] == code


def test_two_prescriptions_of_one_code_both_register_when_the_same_text_got_different_usages(desk):
    """1 つ目の登録で用法の対応が増えても、同じコードの 2 つ目の登録は止まらない（#1429）。"""
    lines = example()[:7] + oral_rp(1) + ["55,合成 皮膚科医,皮膚科,1"] + oral_rp(2)
    drafts = write(desk, "prescription.scan", {"patient_id": desk["patient"], "unreadable": 0,
                                               "symbols": [(encode(lines), None)]})["drafts"]
    for draft, code in zip(drafts, (TWICE, THRICE), strict=True):
        values, read = reviewed(desk, draft, code=code, excluded=[])
        assert register(desk, values, read)["record"]["entry_method"] == "read"
    # 2 つ目は 1 つ目より前の版を見ていたので、先に覚えた方を残す
    assert mappings.applicable(desk["db"], [READ_USAGE])[READ_USAGE]["code"] == TWICE
    # すでに有効な対応があるときは、別の用法を選んでも自動で上書きしない
    values, read = reviewed(desk, scanned(desk), code=THRICE)
    assert preview(desk, values, read)["remember"] == []
    register(desk, values, read, separate=True)
    saved_map = mappings.applicable(desk["db"], [READ_USAGE])[READ_USAGE]
    assert saved_map["code"] == TWICE
    # 一覧から外してから選び直すと、新しい対応を覚え直す
    mappings.remove(desk["db"], saved_map["mapping_id"], expected_version=saved_map["version"], actor=desk["clerk"])
    values, read = reviewed(desk, scanned(desk, encode(example(date="R061202"))), code=THRICE)
    assert preview(desk, values, read)["remember"] == [{"read": READ_USAGE, "usage": usage_name(THRICE)}]
    register(desk, values, read, separate=True)
    assert mappings.applicable(desk["db"], [READ_USAGE])[READ_USAGE]["code"] == THRICE


def test_the_same_code_cannot_be_registered_twice(desk):
    draft = scanned(desk)
    values, read = reviewed(desk, draft)
    saved = register(desk, values, read)["record"]
    again = scanned(desk)
    assert again["blocked"] == "already_registered" and again["record"] is None and again["read_id"] is None
    assert again["duplicate"] == {"prescription_id": saved["prescription_id"], "issued_on": "2024-12-01"}
    # 並んで送った登録（同じ鍵の条件が 2 つ）も、先に入った方だけが残る
    held = {"terms": {}, "dispensed_on": "2024-12-01",
            "read_key": desk["db"].execute("SELECT read_key FROM pharmacy_prescriptions").fetchone()[0]}
    approval = separate_decision(prescriptions.draft(desk["db"], values, read=held))
    with pytest.raises(Conflict, match="read_registered"), transaction(desk["db"]):
        prescriptions.create_tx(desk["db"], values, actor=desk["clerk"], read=held, **approval)
    assert desk["db"].execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0] == 1


def test_other_patient_registration_and_release_are_never_identified(desk):
    rows = example()
    data = encode([rows[0], *rows[2:]])  # 許容される患者情報の省略。別患者でも同じキーになる。
    original = register(desk, *reviewed(desk, scanned(desk, data)))["record"]
    other = patient(desk["db"], desk["pharmacist"], name="合成 次郎", kana="ゴウセイ ジロウ")["patient_id"]
    other_desk = {**desk, "patient": other}
    blocked = scanned(other_desk, data)
    assert blocked["blocked"] == "check_original" and blocked["read_id"] is None and blocked["record"] is None
    assert blocked["duplicate"] is None and not blocked["voided_before"]
    write(desk, "prescription.void", {"id": original["prescription_id"], "kind": "entry_error",
                                       "expected_version": original["version"]}, member=desk["pharmacist"])
    released = scanned(other_desk, data)
    assert released["read_id"] and not released["voided_before"] and released["duplicate"] is None
    assert scanned(desk, data)["voided_before"] is True


def test_start_requires_the_signed_in_operator_and_the_exact_current_set_and_allows_replay(desk):
    rows = example()[:7] + oral_rp(1) + ["55,合成 皮膚科医,皮膚科,1"] + oral_rp(2)
    photo = {"patient_id": desk["patient"], "symbols": [(encode(rows), None)]}
    before = desk["db"].total_changes
    answer = write(desk, "prescription.scan", photo)
    ids = [d["read_id"] for d in answer["drafts"]]
    body = {"patient_id": desk["patient"], "scan_id": answer["scan_id"], "read_ids": ids}
    member = {"staff_id": desk["clerk"], "resident": True, "auth_method": "session"}

    def start(payload, actor_context=member):
        return homecare_api.write(desk["db"], "pharmacy/prescription.scan-start", payload,
                                  registry=REGISTRY, allowed=None, actor_context=actor_context)

    with pytest.raises(ValueError, match="actor_required"):
        start({**body, "actor": desk["clerk"]}, {"resident": False})
    with pytest.raises(ValueError, match="actor_required"):
        start({**body, "actor": desk["pharmacist"]})
    for invalid in (ids[:1], ids[:1] * 2, [*ids, ids[0]], [], ["x" * 32, ids[1]]):
        with pytest.raises(ValueError, match="scan_expired"):
            start({**body, "read_ids": invalid})
    with pytest.raises(ValueError, match="scan_expired"):
        start(body, {**member, "staff_id": desk["pharmacist"]})
    assert start(body) == start({**body, "read_ids": ids[::-1]}) == {"ok": True}
    with pytest.raises(ValueError, match="scan_expired"):
        write(desk, "prescription.scan", {**photo, "scan_id": body["scan_id"]})
    assert set(read_session.STORE._reads) == set(ids) and desk["db"].total_changes == before


def test_legacy_preview_also_closes_the_scan_to_further_photos(desk):
    photo = {"patient_id": desk["patient"], "symbols": [(encode(example()), None)]}
    answer = write(desk, "prescription.scan", photo)
    values, read = reviewed(desk, answer["drafts"][0])
    digest = preview(desk, values, read)["digest"]
    with pytest.raises(ValueError, match="scan_expired"):
        write(desk, "prescription.scan", {**photo, "scan_id": answer["scan_id"]})
    assert register(desk, values, read, digest=digest)["record"]["entry_method"] == "read"


@pytest.mark.parametrize("setting,away,back", [(read_session.SETTING_ENABLED, False, True),
                                                (read_session.SETTING_CODE, "1349000002", "1349000001")])
def test_a_setting_changed_back_cannot_revive_the_read_on_save(desk, setting, away, back):
    values, read = reviewed(desk, scanned(desk))
    digest = preview(desk, values, read)["digest"]
    with transaction(desk["db"]):
        for version, value in enumerate((away, back), 1):
            homecare_settings.update_tx(desk["db"], REGISTRY, desk["pharmacist"], [
                {"key": setting, "value": value, "expected_version": version}],
                reason="合成の理由", admin=True, resident=True)
    with pytest.raises(Conflict, match="version_conflict"):
        register(desk, values, read, digest=digest)
    with pytest.raises(ValueError, match="scan_expired"):
        preview(desk, values, read)
    assert count(desk) == count(desk, "pharmacy_dispensing_orders") == 0
    assert count(desk, "pharmacy_read_usage_mappings") == 0


def test_a_voided_read_can_be_registered_again_but_not_restored_beside_it(desk):
    draft = scanned(desk)
    values, read = reviewed(desk, draft)
    first = register(desk, values, read)["record"]
    voided = write(desk, "prescription.void", {"id": first["prescription_id"], "kind": "entry_error",
                                               "expected_version": first["version"]}, member=desk["pharmacist"])["record"]
    again = scanned(desk)
    # 取り消した処方は止めず、取り消したことがあると知らせる
    assert again["blocked"] is None and again["record"] is not None and again["voided_before"] is True
    values, read = reviewed(desk, again)
    second = register(desk, values, read)["record"]
    assert second["prescription_id"] != first["prescription_id"] and second["entry_method"] == "read"
    # 取り消した方を戻すと同じコードの処方が 2 つになるので断る
    with pytest.raises(Conflict, match="read_registered"):
        write(desk, "prescription.restore", {"id": first["prescription_id"], "note": "合成の理由",
                                             "expected_version": voided["version"]}, member=desk["pharmacist"])
    # 登録し直した方を取り消せば、元の処方を戻せる
    voided_second = write(desk, "prescription.void", {"id": second["prescription_id"], "kind": "entry_error",
                                                      "expected_version": second["version"]},
                          member=desk["pharmacist"])["record"]
    assert voided_second["voided_at"] is not None
    restored = write(desk, "prescription.restore", {"id": first["prescription_id"], "note": "合成の理由",
                                                    "expected_version": voided["version"]}, member=desk["pharmacist"])
    assert restored["record"]["voided_at"] is None
    assert scanned(desk)["blocked"] == "already_registered"


# 院外処方箋（JAHIS11）の完全合成のコード。保険の欄は架空の値で、読んだ結果には残らない。
RX = ("\r\n".join([
    "JAHIS11", "1,1,9100003,13,合成診療所", "4,1,,合成科", "5,,,合成 医師", "11,,合成 花子,", "12,2", "13,3300101",
    "22,99989898", "23,TESTPOLICY,TESTID,1,01", "51,5081217", "81,1,1,合成の指示",
    "101,1,1,,14", "111,1,1,,１日２回朝夕食後　服用,2", "181,1,1,4,合成の指示,,",
    "201,1,1,1,2,690000001,合成薬A錠５ｍｇ,2,1,錠", "281,1,1,1,1,合成の指示,"]) + "\r\n\x1a").encode("cp932")


@pytest.mark.parametrize("issued, basis", [("2026-12-17", "rx_51"), ("2026-12-16", "corrected")])
def test_a_prescription_code_registers_through_the_same_review(desk, issued, basis):
    answer = write(desk, "prescription.scan", {"patient_id": desk["patient"], "unreadable": 0,
                                               "symbols": [(encode(example()), None), (RX, None)]})
    assert answer["patient"] == "match" and answer["ignored"] == answer["unreadable"] == 0
    notebook, draft = answer["drafts"]
    assert notebook["dispensed_on"] == "2024-12-01" and draft["dispensed_on"] is None
    record = draft["record"]
    assert record["issued_on"] == "2026-12-17" and "TESTPOLICY" not in repr(answer)
    assert [(group["kind"], group["positions"]) for group in record["prep_groups"]] == [("one_pack", [1]),
                                                                                        ("crush", [1])]
    # 処方全体・RP・明細の指示は、それぞれの欄のそばに出せるよう別々に返す
    scopes = {(check.get("rp"), check.get("line")) for check in draft["checks"] if check["kind"] == "instruction"}
    assert scopes == {(None, None), (1, None), (None, 1)}
    values, read = reviewed(desk, draft, excluded=[])
    values.update(issued_on=issued, prep_groups=record["prep_groups"])
    with pytest.raises(InvalidFields) as invalid:
        write(desk, "prescription.preview", {"values": values, "read": read, "use_dispensed_on": True})
    assert invalid.value.fields == ["issued_on"]
    shown = preview(desk, values, read)
    assert shown["remember"] == []  # 正式名の用法は覚える必要が無い
    saved = register(desk, values, read, digest=shown["digest"])["record"]
    assert shown["header"]["issued_on_basis"] == saved["issued_on_basis"] == basis
    assert saved["issued_on"] == issued
    assert saved["entry_method"] == "read" and saved["dispensed_on"] is None
    assert [(group["kind"], group["positions"]) for group in saved["prep_groups"]] == [("one_pack", [1]),
                                                                                       ("crush", [1])]
    again = write(desk, "prescription.scan", {"patient_id": desk["patient"], "unreadable": 0,
                                              "symbols": [(RX, None)]})["drafts"][0]
    assert again["blocked"] == "already_registered"


def test_manually_correcting_a_frequency_conflict_does_not_teach_that_conflicting_usage(desk):
    data = RX.replace(usage_name(TWICE).encode("cp932"), READ_USAGE.encode("cp932"))
    draft = scanned(desk, data)
    values, read = reviewed(desk, draft, code=THRICE, excluded=[])
    assert not preview(desk, values, read)["remember"]
    assert register(desk, values, read)["record"]["lines"][0]["direction"]["code"] == THRICE
    assert _mapping_audits(desk) == 0


def test_a_split_prescription_code_waits_for_every_piece(desk):
    parity = 0
    for byte in RX:
        parity ^= byte
    cut = len(RX) // 2
    head, tail = (RX[:cut], (0, 2, parity)), (RX[cut:], (1, 2, parity))
    begun = write(desk, "prescription.scan", {"patient_id": desk["patient"], "unreadable": 0, "symbols": [tail]})
    assert begun["missing"] == [] and begun["needs_head"] is True and begun["drafts"] == [] and begun["ignored"] == 0
    # 片だけでは完全な処方にしない。先頭を撮るとそろう
    done = write(desk, "prescription.scan", {"patient_id": desk["patient"], "unreadable": 0, "scan_id": begun["scan_id"],
                                             "symbols": [head]})
    assert done["needs_head"] is False
    draft, = done["drafts"]
    assert draft["record"]["issued_on"] == "2026-12-17"
    assert {"kind": "same_paper", "count": 2} in draft["checks"]
    together = write(desk, "prescription.scan", {"patient_id": desk["patient"], "symbols": [head, tail]})
    assert not any(c["kind"] == "same_paper" for c in together["drafts"][0]["checks"])
    other = write(desk, "prescription.scan", {"patient_id": desk["patient"], "unreadable": 0,
                                              "symbols": [head, (RX[cut:] + b"x", (1, 2, parity))]})
    assert other["drafts"] == [] and other["unreadable"] == 1


def test_same_parity_does_not_prove_two_photos_belong_to_one_prescription(desk):
    # 薬品コードの数字の順が違ってもパリティは変わらない。
    other = RX.replace(b"690000001", b"690000010")
    cut = RX.index(b"201,")
    parity = 0
    for byte in RX:
        parity ^= byte
    start = write(desk, "prescription.scan", {"patient_id": desk["patient"], "symbols": [(RX[:cut], (0, 2, parity))]})
    end = write(desk, "prescription.scan", {"patient_id": desk["patient"], "scan_id": start["scan_id"],
                                           "symbols": [(other[cut:], (1, 2, parity))]})
    draft, = end["drafts"]
    assert {"kind": "same_paper", "count": 2} in draft["checks"]
    assert any(c.get("code") == "690000010" for c in draft["checks"])


def count(desk, table="pharmacy_prescriptions"):
    return desk["db"].execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def test_two_reads_of_one_code_taken_before_either_is_registered_keep_only_one(desk):
    """登録の前に同じコードを 2 度撮って並んで確かめても、2 つ目は登録しない。"""
    first, second = scanned(desk), scanned(desk)
    assert first["read_id"] != second["read_id"] and first["blocked"] is second["blocked"] is None
    a, b = reviewed(desk, first), reviewed(desk, second)
    stale = preview(desk, *b)["digest"]
    register(desk, *a)
    # 先の登録の後は重なりの知らせが変わるので、前の確認のままでは通らない
    with pytest.raises(InvalidFields):
        register(desk, *b, digest=stale)
    # 確かめ直しても、同じコードの処方は 1 つだけ
    with pytest.raises(Conflict, match="read_registered"):
        register(desk, *b, separate=True)
    assert count(desk) == count(desk, "pharmacy_dispensing_orders") == 1


def test_concurrent_connections_register_one_copy_of_the_same_read(desk, tmp_path):
    attempts = []
    for _ in range(2):
        values, read = reviewed(desk, scanned(desk))
        attempts.append((values, read, preview(desk, values, read)["digest"], key()))
    start = Barrier(2, timeout=10)

    def submit(attempt):
        values, read, digest, request_key = attempt
        with closing(connect(tmp_path / "rx.db")) as db:
            start.wait()
            try:
                register({**desk, "db": db}, values, read, digest=digest, request_key=request_key)
            except InvalidFields as error:
                assert error.fields == ["expected_digest"]
                return "stale"
            return "saved"

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(submit, attempts)) == ["saved", "stale"]
    assert count(desk) == count(desk, "pharmacy_dispensing_orders") == count(desk, "write_requests") == 1


def test_a_manual_entry_of_the_same_prescription_is_shown_as_a_duplicate(desk):
    draft = scanned(desk)
    values, read = reviewed(desk, draft)
    manual = write(desk, "prescription.create", {
        "request_key": key(), "values": values,
        "expected_digest": write(desk, "prescription.preview", {"values": values})["digest"]})["record"]
    assert manual["entry_method"] == "manual"
    expected = {"prescription_id": manual["prescription_id"], "issued_on": "2024-12-01"}
    assert preview(desk, values, read)["duplicate"] == expected
    # 手入力と別の受付であることを明示した場合に限って登録できる。
    with pytest.raises(InvalidFields):
        register(desk, values, read)
    assert register(desk, values, read, separate=True)["record"]["entry_method"] == "read"


def test_staff_made_inactive_after_the_scan_cannot_register(desk):
    values, read = reviewed(desk, scanned(desk))
    digest = preview(desk, values, read)["digest"]
    desk["db"].execute("UPDATE staff SET active=0 WHERE staff_id=?", (desk["clerk"],))
    desk["db"].commit()
    with pytest.raises(ValueError, match="actor_required"):
        register(desk, values, read, digest=digest)
    assert count(desk) == 0


def test_a_failure_creating_the_dispensing_order_leaves_nothing_registered(desk, monkeypatch):
    values, read = reviewed(desk, scanned(desk))
    digest = preview(desk, values, read)["digest"]

    real, calls = pharmacy_api.dispensing.from_registration_tx, []

    def broken(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("synthetic failure")
        return real(*args, **kwargs)

    monkeypatch.setattr(pharmacy_api.dispensing, "from_registration_tx", broken)
    request_key = key()
    with pytest.raises(RuntimeError):
        register(desk, values, read, digest=digest, request_key=request_key)
    assert count(desk) == count(desk, "pharmacy_dispensing_orders") == 0
    assert count(desk, "write_requests") == 0
    assert mappings.applicable(desk["db"], [READ_USAGE]) == {}
    assert _mapping_audits(desk) == 0
    # 何も残らないので、同じ初期値のまま送り直せる
    assert read["id"] in read_session.STORE._reads
    saved = register(desk, values, read, digest=digest, request_key=request_key)
    assert saved["record"]["entry_method"] == "read"
    assert register(desk, values, read, digest=digest, request_key=request_key) == saved
    assert count(desk, "write_requests") == 1
    assert count(desk) == count(desk, "pharmacy_dispensing_orders") == 1
    assert _mapping_audits(desk) == 1


def scanned_fresh(desk):
    """別の調剤日の、まだ登録していない同じ形のデータ。"""
    return scanned(desk, encode(example(date="R061202")))


def test_a_manual_duplicate_is_shown_and_bound_to_the_review(desk):
    first = scanned(desk)
    values, read = reviewed(desk, first)
    saved = register(desk, values, read)["record"]
    second = scanned_fresh(desk)
    assert second["duplicate"] is None  # 手帳の調剤日から交付日の一致は判定しない
    recent, = second["matches"]
    assert (recent["kind"], recent["reason"], recent["conflict"]) == ("prescription", "recent_source", False)
    assert recent["id"] == saved["prescription_id"] and recent["version"] == saved["version"]
    assert recent["date_basis"] == "issued" and recent["issued_on"] == "2024-12-01"
    assert not second["more_matches"] and set(second).isdisjoint({"source_key", "conflicts"})
    assert set(recent) == {"kind", "reason", "conflict", "id", "version", "date_basis", "issued_on",
                           "dispensed_on", "institution", "department", "differences"}
    values, read = reviewed(desk, second)
    shown = preview(desk, values, read)
    assert shown["duplicate"] == {"prescription_id": saved["prescription_id"], "issued_on": "2024-12-01"}
    conflict, = shown["matches"]
    assert conflict["reason"] == "same_source" and conflict["conflict"] is True
    assert set(conflict) == set(recent) and set(shown).isdisjoint({"source_key", "conflicts"})
    assert conflict["id"] == recent["id"] and conflict["differences"]["drug"] == "same"
    # 重複を見ないで作った digest は通らない
    write(desk, "prescription.void", {"id": saved["prescription_id"], "kind": "entry_error",
                                      "expected_version": saved["version"]}, member=desk["pharmacist"])
    with pytest.raises(InvalidFields):
        write(desk, "prescription.create", {"request_key": key(), "values": values, "read": read,
                                            "expected_digest": shown["digest"]})


def test_another_spelling_of_the_same_source_is_still_shown_as_a_duplicate(desk):
    values, read = reviewed(desk, scanned(desk))
    saved = register(desk, values, read)["record"]
    values, read = reviewed(desk, scanned_fresh(desk))
    values["institution"] = "合成医療法人　合成病院"  # 全角の空白: 処方元の記録では同じ処方元
    assert preview(desk, values, read)["duplicate"]["prescription_id"] == saved["prescription_id"]


def test_a_review_of_one_read_cannot_register_another(desk):
    """確認の内容が同じでも、別のコードの初期値の確認として使い回させない（digest に読み取りの印が入る）。"""
    first = scanned(desk)
    other = scanned(desk, encode([line.replace("合成 薬剤師", "合成 薬剤士") for line in example()]))
    values, read = reviewed(desk, first)
    digest = preview(desk, values, read)["digest"]
    with pytest.raises(InvalidFields):
        write(desk, "prescription.create", {"request_key": key(), "values": values,
                                            "read": {**read, "id": other["read_id"]}, "expected_digest": digest})
    assert desk["db"].execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0] == 0


def scoped(desk, op, body):
    return homecare_api.write(desk["db"], "pharmacy/" + op, {"actor": desk["clerk"], **body}, registry=REGISTRY,
                              allowed={11}, actor_context={"staff_id": desk["clerk"], "resident": True,
                                                           "auth_method": "session"})


@pytest.mark.parametrize("codes", [(), ("core.other",)])
def test_staff_without_master_access_can_register_without_remembering(desk, codes):
    other = staff(desk["db"], desk["pharmacist"], name="合成 職員", codes=codes)
    desk = {**desk, "clerk": other["staff_id"]}
    values, read = reviewed(desk, scanned(desk))
    assert preview(desk, values, read)["remember"] == []
    assert register(desk, values, read)["record"]["entry_method"] == "read"
    assert mappings.applicable(desk["db"], [READ_USAGE]) == {}


def test_a_restricted_launch_registers_without_remembering_and_then_drops_the_read(desk):
    homecare_links.link(desk["db"], desk["patient"], 11, actor=desk["pharmacist"])
    draft, = scoped(desk, "prescription.scan", {"patient_id": desk["patient"], "unreadable": 0,
                                                "symbols": [(encode(example()), None)]})["drafts"]
    values, read = reviewed(desk, draft)
    # 事業所全体の用法の対応は、患者を絞った起動では覚えない（一覧・解除と同じ）
    shown = scoped(desk, "prescription.preview", {"values": values, "read": read})
    assert shown["remember"] == []
    scoped(desk, "prescription.create", {"request_key": key(), "values": values, "read": read,
                                         "expected_digest": shown["digest"]})
    assert mappings.applicable(desk["db"], [READ_USAGE]) == {}
    # 外側の取引が確定した後で、初期値の条件を捨てる
    assert draft["read_id"] not in read_session.STORE._reads


def test_a_scan_rechecks_the_launch_scope_after_reading_the_photo(desk, monkeypatch):
    homecare_links.link(desk["db"], desk["patient"], 11, actor=desk["pharmacist"])
    looked_up = products._lookup

    def unlink_meanwhile(codes):
        homecare_links.unlink(desk["db"], desk["patient"], 11, actor=desk["pharmacist"])
        return looked_up(codes)
    monkeypatch.setattr(products, "_lookup", unlink_meanwhile)
    with pytest.raises(ValueError, match="project_not_allowed"):
        scoped(desk, "prescription.scan", {"patient_id": desk["patient"], "unreadable": 0,
                                           "symbols": [(encode(example()), None)]})
    assert read_session.STORE._reads == {}


@pytest.mark.parametrize("change", ["unknown_key", "rows_missing", "rows_twice", "no_digest", "edited",
                                    "copied", "selection"])
def test_a_read_registration_needs_every_condition(desk, change):
    draft = scanned(desk)
    values, read = reviewed(desk, draft)
    digest = None
    expected = InvalidFields
    if change == "unknown_key":
        read["remember"] = [1]  # 覚える用法は画面から指定できない
    elif change == "rows_missing":
        read["excluded"] = [2]
        expected = "read_rows"
    elif change == "rows_twice":
        read["excluded"] = [1, 2, 3]
        expected = "read_rows"
    elif change == "no_digest":
        digest = prescriptions.UNREVIEWED
    elif change == "edited":
        digest = preview(desk, values, read)["digest"]
        values["lines"][0]["days"] = 7
    elif change == "copied":
        values["copied_from"] = 1
    else:
        del values["lines"][0]["selection_digest"]
    body = {"request_key": key(), "values": values, "read": read}
    if digest is not prescriptions.UNREVIEWED:
        body["expected_digest"] = digest or "0" * 64
    if isinstance(expected, str):
        with pytest.raises(ValueError) as caught:
            write(desk, "prescription.create", body)
        # 何も保存していないと示すので、画面は入力の固定を解いて直せる
        assert homecare_api.error_body(caught.value) == {"error": expected, "request_key_unused": True}
    else:
        with pytest.raises(expected):
            write(desk, "prescription.create", body)
    assert desk["db"].execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0] == 0
    # 拒んだ後も初期値の条件は残り、直して送り直せる
    assert draft["read_id"] in read_session.STORE._reads


def test_another_staff_member_or_patient_cannot_use_the_read(desk):
    draft = scanned(desk)
    values, read = reviewed(desk, draft)
    with pytest.raises(ValueError) as caught:
        write(desk, "prescription.preview", {"values": values, "read": read}, member=desk["pharmacist"])
    assert homecare_api.error_body(caught.value) == {"error": "scan_expired"}
    other = patient(desk["db"], desk["pharmacist"], name="合成 次郎", kana="ゴウセイ ジロウ")["patient_id"]
    with pytest.raises(ValueError) as caught:
        preview(desk, {**values, "patient_id": other}, read)
    assert homecare_api.error_body(caught.value) == {"error": "scan_expired"}


@pytest.mark.parametrize("change", ["patient", "institution_code", "usage_master"])
def test_a_change_after_the_scan_needs_a_new_scan(desk, monkeypatch, change):
    db = desk["db"]
    values, read = reviewed(desk, scanned(desk))
    if change == "patient":
        records.update(db, "patient", desk["patient"], {"phone": "111-1111-1111"}, actor=desk["pharmacist"],
                       expected_version=records.get(db, "patient", desk["patient"])["version"], registry=REGISTRY)
    elif change == "institution_code":
        version = db.execute("SELECT version FROM homecare_settings WHERE key=?", (read_session.SETTING_CODE,)).fetchone()[0]
        with transaction(db):
            homecare_settings.update_tx(db, REGISTRY, desk["pharmacist"], [
                {"key": read_session.SETTING_CODE, "value": "1349000002", "expected_version": version}],
                reason="合成の理由", admin=True, resident=True)
    else:
        monkeypatch.setattr(mappings.master, "EDITION", "29991231")
    with pytest.raises(Conflict, match="version_conflict"):
        preview(desk, values, read)


def test_a_mapping_changed_by_someone_else_is_kept_and_does_not_stop_the_registration(desk):
    values, read = reviewed(desk, scanned(desk))
    digest = preview(desk, values, read)["digest"]
    with transaction(desk["db"]):
        mappings.remember_tx(desk["db"], READ_USAGE, THRICE, actor=desk["pharmacist"], expected_version=None)
    assert register(desk, values, read, digest=digest)["record"]["entry_method"] == "read"
    assert mappings.applicable(desk["db"], [READ_USAGE])[READ_USAGE]["code"] == THRICE


def test_read_is_refused_on_edits(desk):
    draft = scanned(desk)
    values, read = reviewed(desk, draft)
    saved = register(desk, values, read)["record"]
    with pytest.raises(InvalidFields):
        write(desk, "prescription.update", {"id": saved["prescription_id"], "expected_version": saved["version"],
                                            "values": {"note": "合成"}, "read": read})
    with pytest.raises(InvalidFields):
        write(desk, "prescription.preview", {"id": saved["prescription_id"], "values": {"note": "合成"}, "read": read})


def test_a_manual_preview_keeps_its_answer_and_digest(desk):
    values = {"patient_id": desk["patient"], "issued_on": "2026-12-01", "lines": [line("合成薬A錠５ｍｇ", days=7)]}
    shown = write(desk, "prescription.preview", {"values": values})
    assert "duplicate" not in shown
    with pytest.raises(InvalidFields) as invalid:
        write(desk, "prescription.preview", {"values": values, "use_dispensed_on": True})
    assert invalid.value.fields == ["issued_on"]
    saved = write(desk, "prescription.create", {"values": values, "expected_digest": shown["digest"]})["record"]
    assert saved["entry_method"] == "manual" and saved["dispensed_on"] is None
    assert shown["header"]["issued_on_basis"] == saved["issued_on_basis"] == "manual"


def test_reads_keep_no_temporary_id_in_the_ledger(desk):
    draft = scanned(desk)
    values, read = reviewed(desk, draft)
    register(desk, values, read)
    db = desk["db"]
    for table, in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
        for row in db.execute(f"SELECT * FROM {table}"):
            assert not any(isinstance(value, str) and draft["read_id"] in value for value in tuple(row)), table


def test_a_restricted_launch_refuses_a_read_registration_outside_its_scope(desk):
    """範囲を絞った起動では、範囲の外の患者の確認・登録は read の有無に関わらず断る。"""
    draft = scanned(desk)
    values, read = reviewed(desk, draft)
    with pytest.raises(ValueError, match="project_not_allowed"):
        homecare_api.write(desk["db"], "pharmacy/prescription.create",
                           {"actor": desk["clerk"], "request_key": key(), "values": values, "read": read,
                            "expected_digest": "0" * 64},
                           registry=REGISTRY, allowed={99},
                           actor_context={"staff_id": desk["clerk"], "resident": True, "auth_method": "session"})
    assert desk["db"].execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0] == 0
