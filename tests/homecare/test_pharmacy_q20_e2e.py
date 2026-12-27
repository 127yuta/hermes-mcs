"""電子お薬手帳の全経路通し検証（Q20・#1619）：バイナリPOST受付・全経路件数・後発分割・競合・応答喪失・職員無効化・再起動を合成台帳で確かめる。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from email.message import Message
import io
from threading import Barrier
from types import SimpleNamespace

import pytest

import homecare_api
import homecare_catalog
from homecare_document_contract import ContractError
import homecare_links
import homecare_records
import homecare_settings
from homecare_store import Conflict, transaction
import homecare_testkit as kit
import local_chat_homecare as hc
import local_chat_pharmacy_read as read_route
import local_chat_qr
import mcs_local_chat as chat
import pharmacy_prescriptions as prescriptions
import pharmacy_read_session as session
import pharmacy_rx_products as products
import rx_origin_cases as origin
from rx_testkit import line
from techo_testkit import encode
import test_pharmacy_dispensing_sources as data
from test_pharmacy_read_register import key
from test_pharmacy_read_session import scan

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64


@pytest.fixture
def world(tmp_path, monkeypatch):
    registry = homecare_catalog.registry(["pharmacy"])
    path = tmp_path / "q20_e2e.db"
    with closing(kit.connect(path)) as db, data.synthetic_ledger(db, monkeypatch) as w:
        homecare_links.link(db, w["patient"], 11, actor=w["actor"])
        monkeypatch.setattr(session, "STORE", w["store"])
        yield {**w, "registry": registry, "path": path}


def _ctx(w, staff=None):
    actor = w["actor"] if staff is None else staff
    return {"staff_id": actor, "resident": True, "auth_method": "session"}


def _read(w, route, params, *, staff=None, db=None):
    actor = w["actor"] if staff is None else staff
    return homecare_api.read(w["db"] if db is None else db, "pharmacy/" + route, params,
                             registry=w["registry"], allowed=w.get("allowed"), actor_context=_ctx(w, actor))


def _write(w, op, body, *, staff=None, db=None):
    actor = w["actor"] if staff is None else staff
    return homecare_api.write(w["db"] if db is None else db, "pharmacy/" + op, {"actor": actor, **body},
                              registry=w["registry"], allowed=w.get("allowed"), actor_context=_ctx(w, actor))


def _counts(db):
    return {
        "prescriptions": db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0],
        "orders": db.execute("SELECT count(*) FROM pharmacy_dispensing_orders").fetchone()[0],
        "sources": db.execute("SELECT count(*) FROM pharmacy_dispensing_sources").fetchone()[0],
        "mappings": db.execute("SELECT count(*) FROM pharmacy_read_usage_mappings").fetchone()[0],
        "stats": db.execute("SELECT count(*) FROM pharmacy_rx_entry_stats").fetchone()[0],
    }


def _binary_post_scan(w, raw_symbols, monkeypatch, *, staff=None, scan_id=None):
    """完全合成のバイナリ JPEG POST から local_chat_pharmacy_read.scan を通す。"""
    actor = w["actor"] if staff is None else staff
    monkeypatch.setattr(local_chat_qr, "extract", lambda image: ([local_chat_qr.Symbol(raw, None) for raw in raw_symbols], 0))
    obj = chat.ChatHandler.__new__(chat.ChatHandler)
    obj.server = SimpleNamespace(tailnet_host="unit.test.ts.net", csrf="synthetic-token",
                                 homecare=str(w["path"]), homecare_registry=w["registry"], allowed=w.get("allowed"),
                                 snapshot=w["path"].parent / "unused", route_settings=None)
    obj.user = {"staff_id": actor}
    obj.rfile = io.BytesIO(JPEG)
    obj.headers = Message()
    obj.headers["Content-Length"] = str(len(JPEG))
    obj.headers["Content-Type"] = "application/octet-stream"
    obj.headers["Cookie"] = f"{hc.SESSION_COOKIE}=synthetic-browser"
    obj.headers["X-MCS-CSRF"] = hc.browser_csrf("synthetic-token", "synthetic-browser", obj.user)
    obj.headers["X-MCS-Patient"] = str(w["patient"])
    if scan_id is not None:
        obj.headers["X-MCS-Scan"] = scan_id
    answers = []
    obj._send = lambda *args, **kw: answers.append((args[0], {}))
    obj._json = lambda code, payload, headers=(), **kw: answers.append((code, payload))
    obj._error = lambda code, text: answers.append((code, {"error": text}))
    read_route.scan(obj)
    return answers[-1]


def _paper_raw(issued="5081217"):
    rows = [
        "JAHIS11", "1,1,9100001,13,合成医療法人 合成病院", "2,,Q20ADDR", "4,1,,内科",
        "5,,,合成 医師", "11,,合成 花子,", "12,2", "13,3300101", "22,Q20INSURE",
        "23,Q20POLICY,Q20MEMBER,1,01", "27,98991237,9876543", "51," + issued,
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


def test_q20_full_techo_lifecycle_counts_permissions_and_history_after_disable(world):
    db = world["db"]
    # 1. 事務職員が手帳を撮影して保留する（処方0・調剤作業0・資料+1・用法記憶0・統計0）。
    draft, = scan(world, [encode(data._book())], staff=world["clerk"])["drafts"]
    hold_body = {"patient_id": world["patient"], "expected_patient_version": 1,
                 "read_id": draft["read_id"], "action": "hold"}
    prev = _write(world, "prescription.reconcile-preview", hold_body, staff=world["clerk"])
    held = _write(world, "prescription.reconcile",
                  {**hold_body, "expected_digest": prev["digest"], "request_key": key()},
                  staff=world["clerk"])["record"]
    assert held["state"] == "pending"
    assert _counts(db) == {"prescriptions": 0, "orders": 0, "sources": 1, "mappings": 0, "stats": 0}

    # 2. 既存処方を登録し、薬剤師が保留資料を関連付け→解除→取消→復元する（処方/作業は増えない）。
    rx = data._prescription(world)
    assert _counts(db) == {"prescriptions": 1, "orders": 0, "sources": 1, "mappings": 0, "stats": 0}
    link_body = {"patient_id": world["patient"], "expected_patient_version": 1,
                 "read_source_id": held["read_source_id"], "expected_version": 1,
                 "action": "link", "prescription_id": rx["prescription_id"],
                 "prescription_version": rx["version"], "pairs": list(data.PAIRS)}
    # 事務職員は関連付けできない。
    with pytest.raises(ValueError, match="pharmacist_required"):
        _write(world, "prescription.reconcile-preview", link_body, staff=world["clerk"])
    lp = _write(world, "prescription.reconcile-preview", link_body)
    linked = _write(world, "prescription.reconcile",
                    {**link_body, "expected_digest": lp["digest"], "request_key": key()})["record"]
    assert linked["state"] == "linked" and linked["version"] == 2
    assert _counts(db) == {"prescriptions": 1, "orders": 0, "sources": 1, "mappings": 0, "stats": 0}

    for action, reason, expected_state, ver in (
        ("unlink", "wrong_link", "pending", 2),
        ("void", "duplicate", "voided", 3),
        ("restore", "voided_in_error", "pending", 4),
    ):
        req = {"patient_id": world["patient"], "expected_patient_version": 1,
               "read_source_id": held["read_source_id"], "expected_version": ver,
               "action": action, "reason": reason}
        p = _write(world, "prescription.reconcile-preview", req)
        res = _write(world, "prescription.reconcile",
                     {**req, "expected_digest": p["digest"], "request_key": key()})["record"]
        assert res["state"] == expected_state and res["version"] == ver + 1

    # 3. 読取設定を停止しても、保存済み調剤資料の履歴閲覧と解除/取消/復元、通常の手入力・訂正は継続できる。
    with transaction(db):
        homecare_settings.update_tx(db, world["registry"], world["actor"], [
            {"key": session.SETTING_ENABLED, "value": False, "expected_version": 1}],
            reason="合成停止", admin=True, resident=True)
    history = _read(world, "dispensing-sources", {"patient": str(world["patient"])})
    assert len(history["items"]) == 1 and history["items"][0]["read_source_id"] == held["read_source_id"]
    detail = _read(world, "dispensing-sources",
                   {"patient": str(world["patient"]), "id": str(held["read_source_id"])})
    assert len(detail["record"]["versions"]) == 5
    # 読取停止中でも誤登録の取消は継続可能（新規取込だけ停止）。
    void_req = {"patient_id": world["patient"], "expected_patient_version": 1,
                "read_source_id": held["read_source_id"], "expected_version": 5,
                "action": "void", "reason": "entry_error"}
    vp = _write(world, "prescription.reconcile-preview", void_req)
    assert _write(world, "prescription.reconcile",
                  {**void_req, "expected_digest": vp["digest"], "request_key": key()})["record"]["state"] == "voided"
    manual = prescriptions.create(db, {
        "patient_id": world["patient"], "issued_on": "2026-12-25", "institution": "合成医院",
        "lines": [line("合成薬A錠５ｍｇ", 1, amount="1", unit="錠", days=7)],
        "prep_groups": [], "mixes": [],
    }, actor=world["actor"])
    assert manual["prescription_id"] != rx["prescription_id"]


def test_q20_binary_post_through_scan_start_to_ledger(world, monkeypatch):
    """完全合成バイナリ POST（local_chat_pharmacy_read）→ scan-start → 保留・照合・新規の通し検証。"""
    db = world["db"]
    status, payload = _binary_post_scan(world, [encode(data._book("R081218"))], monkeypatch)
    assert status == 200 and payload["reason"] == "complete" and len(payload["drafts"]) == 1
    draft = payload["drafts"][0]
    start_res = _write(world, "prescription.scan-start", {
        "patient_id": world["patient"], "scan_id": payload["scan_id"], "read_ids": [draft["read_id"]],
    })
    assert start_res["ok"] is True

    # バイナリ POST 経由の read_id で保留→既存処方照合まで完遂する。
    hold_body = {"patient_id": world["patient"], "expected_patient_version": 1,
                 "read_id": draft["read_id"], "action": "hold"}
    hp = _write(world, "prescription.reconcile-preview", hold_body)
    held = _write(world, "prescription.reconcile",
                  {**hold_body, "expected_digest": hp["digest"], "request_key": key()})["record"]
    assert held["state"] == "pending" and draft["read_id"] not in world["store"]._reads
    assert _counts(db) == {"prescriptions": 0, "orders": 0, "sources": 1, "mappings": 0, "stats": 0}


def test_q20_all_paths_counts_matrix_and_complex_comparisons(world):
    """手帳単独・既存手入力・前回Do・既登録紙・同日別処方・別日保留・後発変更・分割・未対応行を網羅検証。"""
    db = world["db"]

    # (A) 手帳単独新規（同一 read_id で処方+1 / 作業+1 / 資料+1 / read_sources 共有）
    d_alone, = scan(world, [encode(data._book("R081218"))], staff=world["actor"])["drafts"]
    alone_body = {
        "values": {
            "patient_id": world["patient"], "issued_on": "2026-12-18",
            "institution": "合成医療法人 合成病院", "department": "内科", "prescriber": "合成 医師",
            "lines": _completed_lines(d_alone), "prep_groups": [], "mixes": [],
        },
        "read": {"id": d_alone["read_id"], "row_ids": [1, 2, 3, 4], "excluded": []},
        "use_dispensed_on": True,
        "expected_patient_version": 1,
        "dispensing_link": {"read_id": d_alone["read_id"],
                            "pairs": [{"source_position": i, "prescription_position": i} for i in range(1, 5)]},
    }
    ap = _write(world, "prescription.preview", alone_body)
    alone = _write(world, "prescription.create",
                   {**alone_body, "expected_digest": ap["digest"], "request_key": key()})
    assert alone["dispensing_source"]["state"] == "linked"
    assert _counts(db) == {"prescriptions": 1, "orders": 1, "sources": 1, "mappings": 0, "stats": 0}

    # (B) 既存手入力処方 + 後発品変更・1対2分割・未対応行（unlisted/missing）の比較差分と照合（処方+0 / 作業+0 / 資料+1）
    manual_rx = data._prescription(world)
    assert _counts(db)["prescriptions"] == 2
    d_manual, = scan(world, [encode(data._book("R081219"))], staff=world["actor"])["drafts"]
    # まず pairs なしでプレビューし、後発変更・分割・未対応行が比較結果に現れることを検証。
    suggest = _write(world, "prescription.reconcile-preview", {
        "patient_id": world["patient"], "expected_patient_version": 1,
        "read_id": d_manual["read_id"], "action": "link",
        "prescription_id": manual_rx["prescription_id"], "prescription_version": manual_rx["version"],
    })
    assert suggest["digest"] is None and len(suggest["unmatched"]) >= 1
    link_body = {
        "patient_id": world["patient"], "expected_patient_version": 1,
        "read_id": d_manual["read_id"], "action": "link",
        "prescription_id": manual_rx["prescription_id"], "prescription_version": manual_rx["version"],
        "pairs": list(data.PAIRS),
    }
    lp = _write(world, "prescription.reconcile-preview", link_body)
    assert lp["comparisons"][0]["fields"]["brand"]["status"] == "different"
    linked = _write(world, "prescription.reconcile",
                    {**link_body, "expected_digest": lp["digest"], "request_key": key()})["record"]
    assert linked["state"] == "linked"
    assert _counts(db) == {"prescriptions": 2, "orders": 1, "sources": 2, "mappings": 0, "stats": 0}

    # (C) 前回Do（copied_from）で作成した処方への別日保留資料の関連付け（処方+1/作業+1→照合時は処方+0/作業+0）
    do_values = {
        "patient_id": world["patient"], "issued_on": "2026-12-20", "copied_from": manual_rx["prescription_id"],
        "institution": "合成医院", "department": "内科",
        "lines": [line("合成先発錠５ｍｇ", 1, drug_code="690000011", amount="2", unit="錠", days=14),
                  line("合成薬B錠５ｍｇ", 2, drug_code="690000002", amount="1", unit="錠", days=14)],
        "prep_groups": [], "mixes": [],
    }
    do_prev = _write(world, "prescription.preview", {"values": do_values, "expected_source_version": manual_rx["version"]})
    do_rx = _write(world, "prescription.create", {
        "values": do_values, "expected_source_version": manual_rx["version"],
        "expected_digest": do_prev["digest"], "request_key": key(),
    })["record"]
    assert do_rx["entry_method"] == "copy"
    d_later, = scan(world, [encode(data._book("R081222"))], staff=world["actor"])["drafts"]
    held_later = data._create(world, d_later["read_id"])
    later_link = {
        "patient_id": world["patient"], "expected_patient_version": 1,
        "read_source_id": held_later, "expected_version": 1, "action": "link",
        "prescription_id": do_rx["prescription_id"], "prescription_version": do_rx["version"],
        "pairs": [
            {"source_position": 1, "prescription_position": 1},
            {"source_position": 2, "prescription_position": 2},
            {"source_position": 3, "unmatched_reason": "added"},
            {"source_position": 4, "unmatched_reason": "added"},
        ],
    }
    llp = _write(world, "prescription.reconcile-preview", later_link)
    _write(world, "prescription.reconcile", {**later_link, "expected_digest": llp["digest"], "request_key": key()})
    assert _counts(db) == {"prescriptions": 3, "orders": 2, "sources": 3, "mappings": 0, "stats": 0}

    # (D) 既登録紙処方への照合 → 紙処方訂正で stale 遷移 → 再照合（relinked）
    paper, = scan(world, [_paper_raw("5081223")], staff=world["actor"])["drafts"]
    paper_body = {
        "values": {
            "patient_id": world["patient"], "issued_on": "2026-12-23",
            "institution": "合成医療法人 合成病院", "department": "内科", "prescriber": "合成 医師",
            "lines": _completed_lines(paper), "prep_groups": [], "mixes": [],
        },
        "read": {"id": paper["read_id"], "row_ids": [1], "excluded": []},
    }
    pp = _write(world, "prescription.preview", paper_body)
    paper_rx = _write(world, "prescription.create",
                      {**paper_body, "expected_digest": pp["digest"], "request_key": key()})["record"]
    d_paper_book, = scan(world, [encode(data._book("R081224"))], staff=world["actor"])["drafts"]
    pb_pairs = [
        {"source_position": 1, "prescription_position": 1},
        {"source_position": 2, "unmatched_reason": "added"},
        {"source_position": 3, "unmatched_reason": "added"},
        {"source_position": 4, "unmatched_reason": "added"},
    ]
    pb_link = {
        "patient_id": world["patient"], "expected_patient_version": 1,
        "read_id": d_paper_book["read_id"], "action": "link",
        "prescription_id": paper_rx["prescription_id"], "prescription_version": paper_rx["version"],
        "pairs": pb_pairs,
    }
    pbp = _write(world, "prescription.reconcile-preview", pb_link)
    pb_src = _write(world, "prescription.reconcile",
                    {**pb_link, "expected_digest": pbp["digest"], "request_key": key()})["record"]
    # 紙処方の薬品内容を訂正すると調剤資料が自動で stale（要再照合）になる。
    orig = paper_rx["lines"][0]
    edited_line = {
        **line("合成先発錠５ｍｇ", 1, drug_code="690000011", amount="3", unit="錠", days=14),
        "direction": orig["direction"], "usage": orig["usage"], "per_day": orig["per_day"],
    }
    revised = prescriptions.update(db, paper_rx["prescription_id"], {
        "lines": [edited_line],
        "prep_groups": [], "mixes": [],
    }, expected_version=paper_rx["version"], actor=world["actor"])
    stale_detail = _read(world, "dispensing-sources",
                         {"patient": str(world["patient"]), "id": str(pb_src["read_source_id"])})["record"]
    assert stale_detail["state"] == "stale" and stale_detail["versions"][0]["reason"] == "prescription_changed"
    # 新しい処方版へ再照合する。
    relink = {
        "patient_id": world["patient"], "expected_patient_version": 1,
        "read_source_id": pb_src["read_source_id"], "expected_version": stale_detail["version"],
        "action": "link", "prescription_id": revised["prescription_id"], "prescription_version": revised["version"],
        "pairs": pb_pairs,
    }
    rlp = _write(world, "prescription.reconcile-preview", relink)
    relinked = _write(world, "prescription.reconcile",
                      {**relink, "expected_digest": rlp["digest"], "request_key": key()})["record"]
    assert relinked["state"] == "linked" and relinked["prescription_version"] == revised["version"]

    # (E) 同日別処方（registration_choice: separate）＋調剤資料関連付け
    same_day_values = {
        "patient_id": world["patient"], "issued_on": "2026-12-23",
        "institution": "合成医療法人 合成病院", "department": "内科", "prescriber": "合成 医師",
        "lines": [line("合成薬B錠５ｍｇ", 1, drug_code="690000002", amount="1", unit="錠", days=7)],
        "prep_groups": [], "mixes": [],
    }
    sep_prev = _write(world, "prescription.preview", {"values": same_day_values})
    assert "registration" in sep_prev
    reg = sep_prev["registration"]
    sep_rx = _write(world, "prescription.create", {
        "values": same_day_values,
        "registration_choice": {"action": "separate", "reason": "additional", "review": reg["review"]},
        "expected_digest": reg["digests"]["additional"],
        "request_key": key(),
    })["record"]
    assert sep_rx["prescription_id"] != paper_rx["prescription_id"]


def test_q20_lost_reply_staff_deactivation_setting_change_and_restart(world, monkeypatch):
    """応答喪失（同一 request_key 再送）・職員無効化・設定変更とプロセス再起動の安全性を検証する。"""
    db = world["db"]
    # 1. 応答喪失シミュレーション：同一 request_key の再送は件数を増やさず同じ結果を返す。
    d1, = scan(world, [encode(data._book("R081218"))], staff=world["actor"])["drafts"]
    hold_body = {"patient_id": world["patient"], "expected_patient_version": 1,
                 "read_id": d1["read_id"], "action": "hold"}
    hp = _write(world, "prescription.reconcile-preview", hold_body)
    req = {**hold_body, "expected_digest": hp["digest"], "request_key": key()}
    first = _write(world, "prescription.reconcile", req)["record"]
    replayed = _write(world, "prescription.reconcile", req)["record"]
    assert replayed == first and _counts(db)["sources"] == 1

    # 2. プロセス再起動（Store の初期化）で未確定 read_id は scan_expired、確定済み資料は保持。
    d2, = scan(world, [encode(data._book("R081219"))], staff=world["actor"])["drafts"]
    fresh_store = session.Store(clock=world["clock"])
    monkeypatch.setattr(session, "STORE", fresh_store)
    with pytest.raises(ContractError, match="scan_expired"):
        _write(world, "prescription.reconcile-preview", {
            "patient_id": world["patient"], "expected_patient_version": 1,
            "read_id": d2["read_id"], "action": "hold",
        })
    assert len(_read(world, "dispensing-sources", {"patient": str(world["patient"])})["items"]) == 1

    # 3. 患者情報変更でプレビュー済みの操作は version_conflict になる。
    world["store"] = fresh_store
    d3, = scan(world, [encode(data._book("R081220"))], staff=world["actor"])["drafts"]
    p3 = _write(world, "prescription.reconcile-preview", {
        "patient_id": world["patient"], "expected_patient_version": 1,
        "read_id": d3["read_id"], "action": "hold",
    })
    homecare_records.update(db, "patient", world["patient"], {"phone": "090"},
                            expected_version=1, actor=world["actor"], registry=world["registry"])
    with pytest.raises(Conflict, match="version_conflict"):
        _write(world, "prescription.reconcile", {
            "patient_id": world["patient"], "expected_patient_version": 1,
            "read_id": d3["read_id"], "action": "hold",
            "expected_digest": p3["digest"], "request_key": key(),
        })

    # 4. 職員無効化後は再送・新規操作ともに actor_required で拒否される。
    with transaction(db):
        db.execute("UPDATE staff SET active=0 WHERE staff_id=?", (world["actor"],))
    with pytest.raises(ValueError, match="actor_required"):
        _write(world, "prescription.reconcile", req)
    with pytest.raises(ValueError, match="actor_required"):
        _read(world, "dispensing-sources", {"patient": str(world["patient"])})


def test_q20_two_connections_racing_on_same_pending_source_allow_only_one_winner(world):
    draft, = scan(world, [encode(data._book())], staff=world["actor"])["drafts"]
    source_id = data._create(world, draft["read_id"])
    rx = data._prescription(world)
    link_body = {"patient_id": world["patient"], "expected_patient_version": 1,
                 "read_source_id": source_id, "expected_version": 1,
                 "action": "link", "prescription_id": rx["prescription_id"],
                 "prescription_version": rx["version"], "pairs": list(data.PAIRS)}
    preview = _write(world, "prescription.reconcile-preview", link_body)
    barrier = Barrier(2)

    def worker(_):
        with closing(kit.connect(world["path"])) as conn:
            barrier.wait(timeout=5)
            try:
                res = homecare_api.write(
                    conn, "pharmacy/prescription.reconcile",
                    {"actor": world["actor"], **link_body, "expected_digest": preview["digest"],
                     "request_key": key()},
                    registry=world["registry"], allowed=None, actor_context=_ctx(world))
                return ("ok", res["record"]["version"])
            except Conflict as exc:
                return ("conflict", str(exc))

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(worker, range(2)))
    assert sorted(outcomes) == [("conflict", "version_conflict"), ("ok", 2)]
