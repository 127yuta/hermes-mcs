"""電子お薬手帳の全経路通し検証（Q20・#1619）：新規・参照・保留・関連・解除・競合・停止復帰を合成台帳で確かめる。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

import pytest

import homecare_api
import homecare_catalog
import homecare_settings
from homecare_store import Conflict, transaction
import homecare_testkit as kit
import pharmacy_prescriptions as prescriptions
import pharmacy_read_session as session
from rx_testkit import line
from techo_testkit import encode
import test_pharmacy_dispensing_sources as data
from test_pharmacy_read_register import key
from test_pharmacy_read_session import scan


@pytest.fixture
def world(tmp_path, monkeypatch):
    registry = homecare_catalog.registry(["pharmacy"])
    path = tmp_path / "q20_e2e.db"
    with closing(kit.connect(path)) as db, data.synthetic_ledger(db, monkeypatch) as w:
        monkeypatch.setattr(session, "STORE", w["store"])
        yield {**w, "registry": registry, "path": path}


def _ctx(w, staff=None):
    actor = w["actor"] if staff is None else staff
    return {"staff_id": actor, "resident": True, "auth_method": "session"}


def _read(w, route, params, *, staff=None):
    actor = w["actor"] if staff is None else staff
    return homecare_api.read(w["db"], "pharmacy/" + route, params,
                             registry=w["registry"], allowed=w.get("allowed"), actor_context=_ctx(w, actor))


def _write(w, op, body, *, staff=None):
    actor = w["actor"] if staff is None else staff
    return homecare_api.write(w["db"], "pharmacy/" + op, {"actor": actor, **body},
                              registry=w["registry"], allowed=w.get("allowed"), actor_context=_ctx(w, actor))


def _counts(db):
    return {
        "prescriptions": db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0],
        "orders": db.execute("SELECT count(*) FROM pharmacy_dispensing_orders").fetchone()[0],
        "sources": db.execute("SELECT count(*) FROM pharmacy_dispensing_sources").fetchone()[0],
    }


def test_q20_full_techo_lifecycle_counts_permissions_and_history_after_disable(world):
    db = world["db"]
    # 1. 事務職員が手帳を撮影して保留する（処方0・調剤作業0・資料+1）。
    draft, = scan(world, [encode(data._book())], staff=world["clerk"])["drafts"]
    hold_body = {"patient_id": world["patient"], "expected_patient_version": 1,
                 "read_id": draft["read_id"], "action": "hold"}
    prev = _write(world, "prescription.reconcile-preview", hold_body, staff=world["clerk"])
    held = _write(world, "prescription.reconcile",
                  {**hold_body, "expected_digest": prev["digest"], "request_key": key()},
                  staff=world["clerk"])["record"]
    assert held["state"] == "pending" and _counts(db) == {"prescriptions": 0, "orders": 0, "sources": 1}

    # 2. 既存処方を登録し、薬剤師が保留資料を関連付け→解除→取消→復元する（処方/作業は増えない）。
    rx = data._prescription(world)
    assert _counts(db) == {"prescriptions": 1, "orders": 0, "sources": 1}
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
    assert _counts(db) == {"prescriptions": 1, "orders": 0, "sources": 1}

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

    # 3. 読取設定を停止しても、保存済み調剤資料の履歴閲覧と通常の手入力・訂正は継続できる。
    with transaction(db):
        homecare_settings.update_tx(db, world["registry"], world["actor"], [
            {"key": session.SETTING_ENABLED, "value": False, "expected_version": 1}],
            reason="合成停止", admin=True, resident=True)
    history = _read(world, "dispensing-sources", {"patient": str(world["patient"])})
    assert len(history["items"]) == 1 and history["items"][0]["read_source_id"] == held["read_source_id"]
    detail = _read(world, "dispensing-sources",
                   {"patient": str(world["patient"]), "id": str(held["read_source_id"])})
    assert len(detail["record"]["versions"]) == 5
    manual = prescriptions.create(db, {
        "patient_id": world["patient"], "issued_on": "2026-12-25", "institution": "合成医院",
        "lines": [line("合成薬C錠5mg", 1, amount="1", unit="錠", days=7)],
        "prep_groups": [], "mixes": [],
    }, actor=world["actor"])
    assert manual["prescription_id"] != rx["prescription_id"]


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
