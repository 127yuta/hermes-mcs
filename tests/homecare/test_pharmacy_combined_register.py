"""手帳先行・紙先行の新規受付と調剤資料の関連付け一括確定（Q17・#1616）を合成台帳で確かめる。"""
from __future__ import annotations

from contextlib import closing

import pytest

import homecare_api
import homecare_catalog
from homecare_records import InvalidFields
from homecare_store import Conflict
import homecare_testkit as kit
import pharmacy_dispensing_api as dispensing_api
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
    path = tmp_path / "combined.db"
    with closing(kit.connect(path)) as db, data.synthetic_ledger(db, monkeypatch) as w:
        monkeypatch.setattr(session, "STORE", w["store"])
        yield {**w, "registry": registry, "path": path}


def _ctx(w, staff=None):
    actor = w["actor"] if staff is None else staff
    return {"staff_id": actor, "resident": True, "auth_method": "session"}


def _write(w, op, body, *, staff=None):
    actor = w["actor"] if staff is None else staff
    return homecare_api.write(w["db"], "pharmacy/" + op, {"actor": actor, **body},
                              registry=w["registry"], allowed=w.get("allowed"), actor_context=_ctx(w, actor))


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


def _scan_book(w, *, staff=None):
    draft, = scan(w, [encode(data._book())], staff=staff or w["actor"], allowed=w.get("allowed"))["drafts"]
    return draft["read_id"]


def _hold_book(w):
    read_id = _scan_book(w)
    return data._create(w, read_id)


def _two_pairs():
    return [
        {"source_position": 1, "prescription_position": 1},
        {"source_position": 2, "prescription_position": 2},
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

    linked_body = {**base_body, "dispensing_link": {**base_body["dispensing_link"], "pairs": _two_pairs()}}
    before_changes = db.total_changes
    preview = _write(world, "prescription.preview", linked_body)
    assert db.total_changes == before_changes and len(preview["digest"]) == 64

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


def test_combined_registration_with_read_id_and_confirm_periods_binds_confirmed_version(world):
    db = world["db"]
    read_id = _scan_book(world)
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

    saved = _write(world, "prescription.create", {**body, "expected_digest": preview["digest"], "request_key": key()})
    rx = saved["record"]
    src = saved["dispensing_source"]
    # 期間確定で処方が版2になり、調剤資料も版2へ関連付く。
    assert rx["version"] == 2 and rx["period_confirmed_by"] == world["actor"]
    assert src["state"] == "linked" and src["prescription_id"] == rx["prescription_id"] and src["prescription_version"] == 2
    # コミット後に read_id が消費されている。
    assert read_id not in world["store"]._reads
    assert db.execute("SELECT count(*) FROM pharmacy_dispensing_sources").fetchone()[0] == 1


def test_failure_during_combined_link_rolls_back_prescription_and_dispensing_order(world, monkeypatch):
    db = world["db"]
    source_id = _hold_book(world)
    body = {
        "values": _rx_values(world),
        "expected_patient_version": 1,
        "dispensing_link": {"read_source_id": source_id, "expected_version": 1, "pairs": _two_pairs()},
    }
    preview = _write(world, "prescription.preview", body)

    def boom(*args, **kwargs):
        raise RuntimeError("synthetic_link_failure")

    monkeypatch.setattr(dispensing_api, "link_combined_tx", boom)
    with pytest.raises(RuntimeError, match="synthetic_link_failure"):
        _write(world, "prescription.create", {**body, "expected_digest": preview["digest"], "request_key": key()})
    # 処方・調剤作業・再送レシートがすべて巻き戻る。
    assert db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM pharmacy_dispensing_orders").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM write_requests").fetchone()[0] == 0
    row = db.execute("SELECT state, version FROM pharmacy_dispensing_sources WHERE read_source_id=?",
                     (source_id,)).fetchone()
    assert tuple(row) == ("pending", 1)
