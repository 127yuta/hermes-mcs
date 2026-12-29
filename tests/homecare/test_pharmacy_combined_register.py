"""手帳先行・紙先行の新規受付と調剤資料の関連付け一括確定（Q17・#1616）を合成台帳で確かめる。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from threading import Barrier

import pytest

import homecare_api
import homecare_catalog
from homecare_document_contract import ContractError
from homecare_records import InvalidFields
from homecare_store import Conflict
import homecare_testkit as kit
import pharmacy_dispensing as dispensing
import pharmacy_dispensing_api as dispensing_api
import pharmacy_paper_lifecycle as paper_lifecycle
import pharmacy_prescriptions as prescriptions
import pharmacy_read_session as session
import pharmacy_rx_products as products
import rx_origin_cases as origin
from rx_testkit import line
from techo_testkit import encode
import test_pharmacy_dispensing_sources as data
from test_pharmacy_read_register import key
from test_pharmacy_read_session import scan, setting


@pytest.fixture
def world(tmp_path, monkeypatch):
    registry = homecare_catalog.registry(["pharmacy"])
    path = tmp_path / "combined.db"
    with closing(kit.connect(path)) as db, data.synthetic_ledger(db, monkeypatch) as w:
        monkeypatch.setattr(session, "STORE", w["store"])
        yield {**w, "registry": registry, "path": path}


def _ctx(w, staff=None):
    actor = w["actor"] if staff is None else staff
    return {"staff_id": actor, "resident": True, "auth_method": "session"}


def _write(w, op, body, *, staff=None, db=None):
    actor = w["actor"] if staff is None else staff
    return homecare_api.write(w["db"] if db is None else db, "pharmacy/" + op, {"actor": actor, **body},
                              registry=w["registry"], allowed=w.get("allowed"), actor_context=_ctx(w, actor))


def _history(w, prescription_id=None, *, signed=True, **params):
    if prescription_id is not None:
        params["id"] = str(prescription_id)
    return homecare_api.read(w["db"], "pharmacy/prescriptions", {"patient": str(w["patient"]), **params},
                             registry=w["registry"], allowed=w.get("allowed"),
                             actor_context=_ctx(w) if signed else None)["items"]


def _rx_values(w, *, issued_on="2026-12-17", started_on=None):
    extra = {"started_on": started_on} if started_on else {}
    return {
        "patient_id": w["patient"],
        "issued_on": issued_on,
        "institution": "合成中央病院",
        "department": "内科",
        "prescriber": "合成 医師",
        "lines": [
            line("合成先発錠５ｍｇ", 1, drug_code="690000011", amount="2", unit="錠", days=14, **extra),
            line("合成薬B錠５ｍｇ", 2, drug_code="690000002", amount="1", unit="錠", days=14, **extra),
        ],
        "prep_groups": [],
        "mixes": [],
    }


def _paper_raw(issued="5081217"):
    rows = [
        "JAHIS11", "1,1,9100001,13,合成医療法人 合成病院", "2,,Q17ADDR", "4,1,,内科",
        "5,,,合成 医師", "11,,合成 花子,", "12,2", "13,3300101", "22,Q17INSURE",
        "23,Q17POLICY,Q17MEMBER,1,01", "27,98991237,9876543", "51," + issued,
        "82,1,8976224512346777",
        "101,1,1,,14", "111,1,1,,１日２回朝夕食後　服用,2",
        "201,1,1,1,2,690000011,合成先発錠５ｍｇ,2,1,錠",
    ]
    return ("\r\n".join(rows) + "\r\n\x1a").encode("cp932")


def _completed_lines(draft):
    base = line("合成薬A錠５ｍｇ", 1, drug_code="690000001", amount="1", unit="錠", days=10)
    fallback = origin.lookup({"690000001"})["690000001"]
    out = []
    for ln in draft["record"]["lines"]:
        item = {**base, **{k: v for k, v in ln.items() if k in base or k == "selection_digest"}}
        if not item.get("drug_code"):
            item["code_system"] = "mhlw_medicine"
            item["drug_code"] = "690000001"
            item["drug_name"] = fallback["name"]
            item["selection_digest"] = products.selection_digest("mhlw_medicine", "690000001", fallback)
        if not (item.get("direction") or {}).get("code"):
            item["direction"] = dict(base["direction"])
            item["usage"] = base["usage"]
            item["per_day"] = 1
        if not (item.get("dosage") or {}).get("potency"):
            item["dosage"] = {**item["dosage"], "potency": "1"}
        out.append(item)
    return out


def _scan_book(w, *, date="R081218", staff=None):
    draft, = scan(w, [encode(data._book(date))], staff=staff or w["actor"], allowed=w.get("allowed"))["drafts"]
    return draft


def _scan_paper(w, *, issued="5081217", staff=None):
    draft, = scan(w, [_paper_raw(issued)], staff=staff or w["actor"], allowed=w.get("allowed"))["drafts"]
    return draft


def _hold_book(w, *, date="R081218"):
    return data._create(w, _scan_book(w, date=date)["read_id"])


def _two_pairs():
    return [
        {"source_position": 1, "prescription_position": 1},
        {"source_position": 2, "prescription_position": 2},
        {"source_position": 3, "unmatched_reason": "added"},
        {"source_position": 4, "unmatched_reason": "added"},
    ]


def _one_line_pairs():
    return [
        {"source_position": 1, "prescription_position": 1},
        {"source_position": 2, "unmatched_reason": "added"},
        {"source_position": 3, "unmatched_reason": "added"},
        {"source_position": 4, "unmatched_reason": "added"},
    ]


def test_pending_dispensing_source_links_with_new_prescription_in_one_transaction(world):
    db = world["db"]
    source_id = _hold_book(world)
    values = _rx_values(world)
    base_body = {
        "values": values,
        "expected_patient_version": 1,
        "dispensing_link": {"read_source_id": source_id, "expected_version": 1},
    }
    # pairs なしの preview は比較候補だけ返し、確定ダイジェストを発行しない。
    suggested = _write(world, "prescription.preview", base_body)
    assert suggested["digest"] is None and "dispensing_link" in suggested
    assert suggested["dispensing_link"]["source"]["read_source_id"] == source_id
    assert suggested["three_layer"]["comparisons"]["registered_vs_dispensed"] is None
    assert suggested["three_layer"]["workflow"]["projected_counts"] == {
        "prescriptions": 1, "orders": 1, "dispensing_documents": 0}
    with pytest.raises(InvalidFields) as err:
        _write(world, "prescription.create", {**base_body, "expected_digest": "a" * 64, "request_key": key()})
    assert err.value.fields == ["dispensing_link.pairs"]

    linked_body = {**base_body, "dispensing_link": {**base_body["dispensing_link"], "pairs": _two_pairs()}}
    before_changes = db.total_changes
    preview = _write(world, "prescription.preview", linked_body)
    assert db.total_changes == before_changes and len(preview["digest"]) == 64
    # Even a valid alternative cannot reuse the first reviewed selection.
    moved = _two_pairs()
    moved[0]["prescription_position"], moved[1]["prescription_position"] = 2, 1
    different = {**base_body, "dispensing_link": {**base_body["dispensing_link"], "pairs": moved}}
    other = _write(world, "prescription.preview", different)
    assert other["digest"] != preview["digest"]
    first = other["three_layer"]["comparisons"]["registered_vs_dispensed"]["rows"][0]
    assert (first["source_position"], first["prescription_position"]) == (1, 2)
    with pytest.raises(InvalidFields) as err:
        _write(world, "prescription.create", {**different, "expected_digest": preview["digest"], "request_key": key()})
    assert err.value.fields == ["expected_digest"]

    # request_key なしの一括登録は拒否される。
    with pytest.raises(InvalidFields) as err:
        _write(world, "prescription.create", {**linked_body, "expected_digest": preview["digest"]})
    assert err.value.fields == ["request_key"]

    # 事務職員は一括関連付けできない（処方も調剤作業も増えない）。
    req = {**linked_body, "expected_digest": preview["digest"], "request_key": key()}
    with pytest.raises(ValueError, match="pharmacist_required"):
        _write(world, "prescription.create", req, staff=world["clerk"])
    assert db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM pharmacy_dispensing_orders").fetchone()[0] == 0

    # 薬剤師が確定すると処方1・調剤作業1・既存保留資料の増分0で一括確定する。
    created = _write(world, "prescription.create", req)
    rx = created["record"]
    src = created["dispensing_source"]
    assert rx["version"] == 1
    assert src["read_source_id"] == source_id and src["state"] == "linked" and src["version"] == 2
    assert src["prescription_id"] == rx["prescription_id"] and src["prescription_version"] == 1
    assert db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM pharmacy_dispensing_orders").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM pharmacy_dispensing_sources").fetchone()[0] == 1

    # 同じ request_key の再送は同じ結果を返し、件数を増やさない。
    replayed = _write(world, "prescription.create", req)
    assert replayed["record"]["prescription_id"] == rx["prescription_id"]
    assert replayed["dispensing_source"] == src
    assert db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0] == 1

    # 処方が訂正されて版が上がると、旧レシートの再送は version_conflict で拒否される。
    prescriptions.update(db, rx["prescription_id"], {"note": "訂正"}, expected_version=1, actor=world["actor"])
    with pytest.raises(Conflict, match="version_conflict"):
        _write(world, "prescription.create", req)


def test_separate_registration_requires_the_selected_reason_with_the_reviewed_edges(world):
    db = world["db"]
    prescriptions.create(db, _rx_values(world), actor=world["actor"])
    link = {"read_id": _scan_book(world)["read_id"], "pairs": _two_pairs()}
    body = {"values": _rx_values(world), "expected_patient_version": 1, "dispensing_link": link}
    initial = _write(world, "prescription.preview", body)
    assert initial["digest"] is None and initial["registration"]["count"] == 1
    choice = {"action": "separate", "reason": "distinct", "review": initial["registration"]["review"]}
    explicit = {**body, "registration_choice": choice}
    checked = _write(world, "prescription.preview", explicit)
    assert checked["digest"] and checked["digest"] != initial["registration"]["digests"]["distinct"]
    for changed in (body, {**body, "registration_choice": {**choice, "reason": "additional"}}):
        with pytest.raises(InvalidFields) as err:
            _write(world, "prescription.create", {**changed, "expected_digest": checked["digest"], "request_key": key()})
        assert err.value.fields == ["expected_digest"]
    assert db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM pharmacy_dispensing_sources").fetchone()[0] == 0
    _write(world, "prescription.create", {**explicit, "expected_digest": checked["digest"], "request_key": key()})
    assert db.execute("SELECT count(*) FROM pharmacy_dispensing_sources").fetchone()[0] == 1


def test_combined_registration_with_read_id_and_confirm_periods_binds_confirmed_version(world):
    db = world["db"]
    read_id = _scan_book(world)["read_id"]
    values = _rx_values(world, started_on="2026-12-18")
    body = {
        "values": values,
        "confirm_periods": True,
        "expected_patient_version": 1,
        "dispensing_link": {"read_id": read_id, "pairs": _two_pairs()},
    }
    preview = _write(world, "prescription.preview", body)
    assert len(preview["digest"]) == 64
    assert read_id in world["store"]._reads
    with pytest.raises(InvalidFields) as err:
        _write(world, "prescription.preview", {
            **body, "dispensing_link": {**body["dispensing_link"], "patient_confirmed": False}})
    assert err.value.fields == ["dispensing_link.patient_confirmed"]
    with pytest.raises(InvalidFields) as err:
        _write(world, "prescription.create", {
            **body, "confirm_periods": False, "expected_digest": preview["digest"], "request_key": key()})
    assert err.value.fields == ["expected_digest"]

    saved = _write(world, "prescription.create", {**body, "expected_digest": preview["digest"], "request_key": key()})
    rx = saved["record"]
    src = saved["dispensing_source"]
    # 期間確定で処方が版2になり、調剤資料も版2へ関連付く。
    assert rx["version"] == 2 and rx["period_confirmed_by"] == world["actor"]
    assert src["state"] == "linked" and src["prescription_id"] == rx["prescription_id"] and src["prescription_version"] == 2
    linked, = _history(world, rx["prescription_id"])[0]["three_layer"]["dispensing_sources"]
    assert linked["prescription_version"] == 2 and linked["read_source_id"] == src["read_source_id"]
    # コミット後に read_id が消費されている。
    assert read_id not in world["store"]._reads
    assert db.execute("SELECT count(*) FROM pharmacy_dispensing_sources").fetchone()[0] == 1


def test_techo_standalone_new_registration_shares_read_source_id(world):
    db = world["db"]
    draft = _scan_book(world, date="R081220")
    rid = draft["read_id"]
    body = {
        "values": {
            "patient_id": world["patient"], "issued_on": "2026-12-20",
            "institution": "合成医療法人 合成病院", "department": "内科", "prescriber": "合成 医師",
            "lines": _completed_lines(draft), "prep_groups": [], "mixes": [],
        },
        "read": {"id": rid, "row_ids": [1, 2, 3, 4], "excluded": []},
        "use_dispensed_on": True,
        "expected_patient_version": 1,
        "dispensing_link": {"read_id": rid,
                            "pairs": [{"source_position": i, "prescription_position": i} for i in range(1, 5)]},
    }
    other = _scan_book(world, date="R081221")
    with pytest.raises(InvalidFields) as err:
        _write(world, "prescription.preview", {**body, "dispensing_link": {"read_id": other["read_id"]}})
    assert err.value.fields == ["dispensing_link"]
    preview = _write(world, "prescription.preview", body)
    assert len(preview["digest"]) == 64
    saved = _write(world, "prescription.create", {**body, "expected_digest": preview["digest"], "request_key": key()})
    rx, src = saved["record"], saved["dispensing_source"]
    shared = db.execute("SELECT read_source_id FROM pharmacy_read_prescriptions WHERE prescription_id=?",
                        (rx["prescription_id"],)).fetchone()[0]
    assert shared == src["read_source_id"]
    assert db.execute("SELECT count(*) FROM pharmacy_read_sources").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM pharmacy_dispensing_orders").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM pharmacy_dispensing_sources").fetchone()[0] == 1
    assert rid not in world["store"]._reads
    assert preview["three_layer"]["layers"]["dispensed"]["present"]
    assert not preview["three_layer"]["layers"]["paper_origin"]["present"]
    assert preview["three_layer"]["layers"]["registered"]["source_kind"] == "techo"
    assert preview["three_layer"]["workflow"]["projected_counts"] == {
        "prescriptions": 1, "orders": 1, "dispensing_documents": 1}

    # 後着の紙では同じ患者・処方元・施設コード・明示された期限が揃っても候補に限る。
    def candidates(expires, institution=b"9100001", issued="5081217"):
        raw = _paper_raw(issued).replace(b"9100001", institution)
        if expires:
            raw = raw.replace(b"82,1", b"52," + expires + b"\r\n82,1")
        entry, = scan(world, [raw], staff=world["actor"])["drafts"]
        return entry["matches"]

    before = db.total_changes
    later, = candidates(b"5081220")
    assert later["id"] == rx["prescription_id"] and later["version"] == rx["version"]
    assert later["read_source_kind"] == "techo" and later["reason"] == "later_dispensed" and not later["conflict"]
    assert not candidates(b"5081219") and not candidates(None)
    assert not candidates(b"5081224", b"9100002")
    same, = candidates(None, issued="5081220")
    assert same["read_source_kind"] == "techo" and same["conflict"]
    assert db.total_changes == before


def test_paper_read_and_issued_techo_read_consume_both_reads_with_distinct_sources(world):
    db = world["db"]
    paper = _scan_paper(world, issued="5081217")
    book = _scan_book(world, date="R081218")
    body = {
        "values": {
            "patient_id": world["patient"], "issued_on": "2026-12-17",
            "institution": "合成医療法人 合成病院", "department": "内科", "prescriber": "合成 医師",
            "lines": _completed_lines(paper), "prep_groups": [], "mixes": [],
        },
        "read": {"id": paper["read_id"], "row_ids": [1], "excluded": []},
        "expected_patient_version": 1,
        "dispensing_link": {"read_id": book["read_id"], "pairs": _one_line_pairs()},
    }
    preview = _write(world, "prescription.preview", body)
    view = preview["three_layer"]
    assert view["workflow"]["projected_counts"] == {"prescriptions": 1, "orders": 1, "dispensing_documents": 1}
    assert view["layers"]["paper_origin"]["lines"][0]["days"] == 14
    assert view["layers"]["registered"]["source_kind"] == "rx"
    assert view["layers"]["dispensed"]["lines"][0]["days"] == 10
    assert view["layers"]["dispensed"]["header"]["institution"] == "合成医療法人 合成病院"
    forged = {**body["values"], "paper_origin": {**preview["paper_origin"], "issued_on": "2026-12-01"}}
    with pytest.raises(InvalidFields) as err:
        _write(world, "prescription.preview", {**body, "values": forged})
    assert err.value.fields == ["paper_origin"]
    saved = _write(world, "prescription.create", {**body, "expected_digest": preview["digest"], "request_key": key()})
    paper_src = db.execute("SELECT read_source_id FROM pharmacy_read_prescriptions WHERE prescription_id=?",
                           (saved["record"]["prescription_id"],)).fetchone()[0]
    assert paper_src != saved["dispensing_source"]["read_source_id"]
    assert db.execute("SELECT count(*) FROM pharmacy_read_sources").fetchone()[0] == 2
    assert db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM pharmacy_dispensing_orders").fetchone()[0] == 1
    assert paper["read_id"] not in world["store"]._reads
    assert book["read_id"] not in world["store"]._reads

    rid = saved["record"]["prescription_id"]
    # A metadata-only correction retains the original edition and the actual reviewed prescription version.
    values = {"note": "合成訂正", "paper_origin": saved["record"]["paper_origin"]}
    edit = {"id": rid, "expected_version": 1, "values": values}
    review = _write(world, "prescription.preview", edit)
    assert review["paper_origin"] == preview["paper_origin"]
    corrected = _write(world, "prescription.update", {**edit, "expected_digest": review["digest"]})["record"]
    assert corrected["version"] == 2 and corrected["paper_origin"]["version"] == 1
    assert len(paper_lifecycle.history_for_prescription(db, rid)) == 1
    setting(db, world["actor"], session.SETTING_ENABLED, False)
    changes = db.total_changes
    item, = _history(world)
    assert item["has_linked_dispensing"] and "three_layer" not in item
    detail, = _history(world, rid)
    view = detail["three_layer"]
    assert view["workflow"]["projected_counts"] == {"prescriptions": 0, "orders": 0, "dispensing_documents": 0}
    assert view["layers"]["registered"]["header"]["version"] == 2
    source, = view["dispensing_sources"]
    assert source["read_source_id"] == saved["dispensing_source"]["read_source_id"]
    assert source["version"] == 2 and source["prescription_id"] == rid and source["prescription_version"] == 1
    assert source["pairs"] == _one_line_pairs() and source["layer"] == view["layers"]["dispensed"]
    assert source["comparisons"] == preview["dispensing_link"]["comparisons"]
    assert not any(text in json.dumps(detail, ensure_ascii=False) for text in
                   (paper["read_id"], book["read_id"], "Q17ADDR", "Q17MEMBER", "Q13ADDR", "read_key", "line_digest"))
    assert _history(world, rid, signed=False, actor=str(world["actor"])) == [detail]
    anonymous, = _history(world, rid, signed=False)
    assert not anonymous["three_layer"]["dispensing_sources"] and "has_linked_dispensing" not in anonymous
    with pytest.raises(ValueError, match="not_found"):
        _history(world, rid, patient=str(world["other"]))
    assert db.total_changes == changes


def test_history_never_auto_selects_between_current_documents_or_follows_an_unlinked_one(world):
    source_id = _hold_book(world)
    link = {"read_source_id": source_id, "expected_version": 1, "pairs": _two_pairs()}
    body = {"values": _rx_values(world), "expected_patient_version": 1, "dispensing_link": link}
    preview = _write(world, "prescription.preview", body)
    saved = _write(world, "prescription.create", {**body, "expected_digest": preview["digest"], "request_key": key()})
    rid = saved["record"]["prescription_id"]
    other = _hold_book(world, date="R081219")
    data._append(world, other, 1, "linked", prescription_id=rid, prescription_version=1, pairs=_two_pairs())
    view = _history(world, rid)[0]["three_layer"]
    assert not view["layers"]["dispensed"]["present"]
    assert [entry["read_source_id"] for entry in view["dispensing_sources"]] == [source_id, other]
    data._append(world, other, 2, "pending")
    remaining, = _history(world, rid)[0]["three_layer"]["dispensing_sources"]
    assert remaining["read_source_id"] == source_id
    data._append(world, source_id, 2, "stale")
    record, = _history(world, rid)
    assert "has_linked_dispensing" not in record and "three_layer" not in record


def test_paper_read_with_pending_dispensing_source_keeps_source_count_and_consumes_paper(world):
    db = world["db"]
    source_id = _hold_book(world, date="R081219")
    paper = _scan_paper(world, issued="5081218")
    body = {
        "values": {
            "patient_id": world["patient"], "issued_on": "2026-12-18",
            "institution": "合成医療法人 合成病院", "department": "内科", "prescriber": "合成 医師",
            "lines": _completed_lines(paper), "prep_groups": [], "mixes": [],
        },
        "read": {"id": paper["read_id"], "row_ids": [1], "excluded": []},
        "expected_patient_version": 1,
        "dispensing_link": {"read_source_id": source_id, "expected_version": 1, "pairs": _one_line_pairs()},
    }
    preview = _write(world, "prescription.preview", body)
    saved = _write(world, "prescription.create", {**body, "expected_digest": preview["digest"], "request_key": key()})
    assert saved["dispensing_source"]["read_source_id"] == source_id
    assert saved["dispensing_source"]["state"] == "linked"
    assert db.execute("SELECT count(*) FROM pharmacy_dispensing_sources").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM pharmacy_dispensing_orders").fetchone()[0] == 1
    assert paper["read_id"] not in world["store"]._reads


@pytest.mark.parametrize("stage", ["confirm_periods", "dispensing_order", "link_combined"])
def test_failure_at_each_stage_rolls_back_all_writes_and_keeps_reads_unconsumed(world, monkeypatch, stage):
    db = world["db"]
    paper = _scan_paper(world, issued="5081217")
    book = _scan_book(world, date="R081218")
    lines = _completed_lines(paper)
    lines[0]["started_on"] = "2026-12-18"
    body = {
        "values": {
            "patient_id": world["patient"], "issued_on": "2026-12-17",
            "institution": "合成医療法人 合成病院", "department": "内科", "prescriber": "合成 医師",
            "lines": lines, "prep_groups": [], "mixes": [],
        },
        "read": {"id": paper["read_id"], "row_ids": [1], "excluded": []},
        "confirm_periods": True,
        "expected_patient_version": 1,
        "dispensing_link": {"read_id": book["read_id"], "pairs": _one_line_pairs()},
    }
    preview = _write(world, "prescription.preview", body)

    def boom(*args, **kwargs):
        raise RuntimeError(f"synthetic_{stage}_failure")

    if stage == "confirm_periods":
        monkeypatch.setattr(prescriptions, "confirm_periods_tx", boom)
    elif stage == "dispensing_order":
        monkeypatch.setattr(dispensing, "from_registration_tx", boom)
    else:
        monkeypatch.setattr(dispensing_api, "link_combined_tx", boom)

    with pytest.raises(RuntimeError, match=f"synthetic_{stage}_failure"):
        _write(world, "prescription.create", {**body, "expected_digest": preview["digest"], "request_key": key()})

    # 処方・調剤作業・調剤資料・読取由来・再送レシートがすべて巻き戻り、両 read_id も未消費のまま。
    assert db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM pharmacy_dispensing_orders").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM pharmacy_dispensing_sources").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM pharmacy_read_sources").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM write_requests").fetchone()[0] == 0
    assert paper["read_id"] in world["store"]._reads
    assert book["read_id"] in world["store"]._reads


def test_combined_rejects_issued_after_dispensed_and_other_patient_source(world):
    book = _scan_book(world, date="R081210")
    with pytest.raises(Conflict, match="version_conflict"):
        _write(world, "prescription.preview", {
            "values": _rx_values(world, issued_on="2026-12-15"),
            "expected_patient_version": 1,
            "dispensing_link": {"read_id": book["read_id"]},
        })

    # 別患者の調剤資料は参照・結合できない。
    source_id = _hold_book(world, date="R081218")
    other_values = {**_rx_values(world), "patient_id": world["other"]}
    with pytest.raises(ValueError, match="not_found"):
        _write(world, "prescription.preview", {
            "values": other_values,
            "expected_patient_version": 1,
            "dispensing_link": {"read_source_id": source_id, "expected_version": 1, "pairs": _two_pairs()},
        })


def test_concurrent_hold_and_new_registration_on_same_read_id_allow_only_one(world):
    draft = _scan_book(world, date="R081220")
    rid = draft["read_id"]
    hold_body = {"patient_id": world["patient"], "expected_patient_version": 1, "read_id": rid, "action": "hold"}
    hold_prev = _write(world, "prescription.reconcile-preview", hold_body)
    create_body = {
        "values": {
            "patient_id": world["patient"], "issued_on": "2026-12-20",
            "institution": "合成医療法人 合成病院", "department": "内科", "prescriber": "合成 医師",
            "lines": _completed_lines(draft), "prep_groups": [], "mixes": [],
        },
        "read": {"id": rid, "row_ids": [1, 2, 3, 4], "excluded": []},
        "use_dispensed_on": True,
        "expected_patient_version": 1,
        "dispensing_link": {"read_id": rid,
                            "pairs": [{"source_position": i, "prescription_position": i} for i in range(1, 5)]},
    }
    create_prev = _write(world, "prescription.preview", create_body)
    barrier = Barrier(2)

    def run_op(which):
        with closing(kit.connect(world["path"])) as conn:
            barrier.wait(timeout=5)
            try:
                if which == "hold":
                    _write(world, "prescription.reconcile",
                           {**hold_body, "expected_digest": hold_prev["digest"], "request_key": key()}, db=conn)
                else:
                    _write(world, "prescription.create",
                           {**create_body, "expected_digest": create_prev["digest"], "request_key": key()}, db=conn)
                return ("ok", which)
            except (Conflict, ContractError) as exc:
                return ("rejected", str(exc))

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(run_op, ("hold", "create")))
    assert sum(status == "ok" for status, _ in outcomes) == 1
    assert sum(status == "rejected" for status, _ in outcomes) == 1
    assert world["db"].execute("SELECT count(*) FROM pharmacy_read_sources").fetchone()[0] == 1
    assert world["db"].execute("SELECT count(*) FROM pharmacy_dispensing_sources").fetchone()[0] == 1


def test_concurrent_two_pharmacists_linking_same_pending_source_allow_only_one(world):
    second = kit.staff(world["db"], world["actor"], qualifications=["pharmacy.pharmacist"])["staff_id"]
    source_id = _hold_book(world, date="R081218")
    rx = data._prescription(world)
    link_body = {
        "patient_id": world["patient"], "expected_patient_version": 1,
        "read_source_id": source_id, "expected_version": 1,
        "action": "link", "prescription_id": rx["prescription_id"],
        "prescription_version": rx["version"], "pairs": list(data.PAIRS),
    }
    link_prev = _write(world, "prescription.reconcile-preview", link_body, staff=second)
    create_body = {
        "values": _rx_values(world), "expected_patient_version": 1,
        "dispensing_link": {"read_source_id": source_id, "expected_version": 1, "pairs": _two_pairs()},
    }
    create_prev = _write(world, "prescription.preview", create_body)
    barrier = Barrier(2)

    def run_op(which):
        with closing(kit.connect(world["path"])) as conn:
            barrier.wait(timeout=5)
            try:
                if which == "link":
                    _write(world, "prescription.reconcile",
                           {**link_body, "expected_digest": link_prev["digest"], "request_key": key()},
                           staff=second, db=conn)
                else:
                    _write(world, "prescription.create",
                           {**create_body, "expected_digest": create_prev["digest"], "request_key": key()}, db=conn)
                return ("ok", which)
            except Conflict as exc:
                return ("conflict", str(exc))

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(run_op, ("link", "create")))
    assert sum(status == "ok" for status, _ in outcomes) == 1
    assert sum(status == "conflict" for status, _ in outcomes) == 1
    row = world["db"].execute("SELECT state, version FROM pharmacy_dispensing_sources WHERE read_source_id=?",
                              (source_id,)).fetchone()
    assert tuple(row) == ("linked", 2)


def test_concurrent_void_and_new_registration_on_same_pending_source_allow_only_one(world):
    source_id = _hold_book(world, date="R081218")
    void_body = {
        "patient_id": world["patient"], "expected_patient_version": 1,
        "read_source_id": source_id, "expected_version": 1,
        "action": "void", "reason": "duplicate",
    }
    void_prev = _write(world, "prescription.reconcile-preview", void_body)
    create_body = {
        "values": _rx_values(world), "expected_patient_version": 1,
        "dispensing_link": {"read_source_id": source_id, "expected_version": 1, "pairs": _two_pairs()},
    }
    create_prev = _write(world, "prescription.preview", create_body)
    barrier = Barrier(2)

    def run_op(which):
        with closing(kit.connect(world["path"])) as conn:
            barrier.wait(timeout=5)
            try:
                if which == "void":
                    _write(world, "prescription.reconcile",
                           {**void_body, "expected_digest": void_prev["digest"], "request_key": key()}, db=conn)
                else:
                    _write(world, "prescription.create",
                           {**create_body, "expected_digest": create_prev["digest"], "request_key": key()}, db=conn)
                return ("ok", which)
            except Conflict as exc:
                return ("conflict", str(exc))

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(run_op, ("void", "create")))
    winners = [which for status, which in outcomes if status == "ok"]
    assert len(winners) == 1 and sum(status == "conflict" for status, _ in outcomes) == 1
    row = world["db"].execute("SELECT state, version FROM pharmacy_dispensing_sources WHERE read_source_id=?",
                              (source_id,)).fetchone()
    rx_count = world["db"].execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0]
    if winners[0] == "void":
        assert tuple(row) == ("voided", 2) and rx_count == 0
    else:
        assert tuple(row) == ("linked", 2) and rx_count == 1
