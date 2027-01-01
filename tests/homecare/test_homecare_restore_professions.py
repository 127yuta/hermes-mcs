"""#1116 の残り受入: 診療単独・複数職種の退避で、指示書の版と宛先別連絡が復旧後も同じ — 完全合成。

退避（日次バックアップ）からの復旧 drill のあと、#2013 の失効・差替えと #2014 の片方だけ回答した状態が
変わらないこと、復旧後に勝手な再送・再生成が起きないことを固定する。
"""
import shutil
import sqlite3
from contextlib import closing

import pytest

import homecare_store
import local_backup
from test_clinic_notices import _key, _notice, _office, _order, permit  # noqa: F401  (permit is a fixture)
from test_mcs_backup import world  # noqa: F401
from test_mcs_backup_homecare import _resumed_grouped_restore


def _clinic_states(office, ids):
    """#2013 の版の状態3種（確認済み現行＋確認待ち・差替えで失効）と #2014 の片方だけ回答を作る。"""
    # 系列1: 版1確認済み・版2は確認待ちのまま（#2013: 確認待ちは現行を押し退けない）
    first = _order(office, ids, "ra")
    office.actor = ids.clerk
    office.saved("clinic/order.register",
                 values={"patient_id": ids.patient, "series_id": first["series_id"],
                         "valid_from": "2027-02-01", "valid_until": "2027-06-30"},
                 request_key=_key("ra2"))
    # 系列2: 確認後に取消（失効）。差替えの履歴は残る
    second = _order(office, ids, "rb")
    office.actor = ids.doctor
    office.saved("clinic/order.cancel", series=second["series_id"], version_no=1, cancel_reason="合成の差替え")
    # #2014: 看護は伝達・受領まで（回答待ちで open）、薬局は回答不要で完結
    nursing = _notice(office, ids, first["series_id"], ids.nursing_org, "rc", answer_needed=True)
    pharmacy_notice = _notice(office, ids, first["series_id"], ids.pharmacy_org, "rd")
    for notice, told in ((nursing, "2027-01-02"), (pharmacy_notice, "2027-01-02")):
        office.saved("clinic/notice.record", id=notice["notice_id"], expected_version=notice["version"],
                     values={"told_on": told, "confirmed_on": told})
    return first, second, nursing, pharmacy_notice


def _snapshot_rows(path):
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        out = {}
        for table in ("clinic_instructions", "clinic_order_notices", "clinic_requests"):
            try:
                out[table] = [dict(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY 1")]
            except sqlite3.OperationalError:
                out[table] = None
        return out


@pytest.mark.parametrize("names", [("clinic",), ("clinic", "pharmacy")])
def test_instructions_and_notices_survive_evacuation_and_restore(tmp_path, world, monkeypatch, permit, names):  # noqa: F811
    office, ids = _office(tmp_path / "office", names)
    first, second, nursing, pharmacy_notice = _clinic_states(office, ids)
    open_before = office.read("clinic/notices", open="1")["items"]
    item_before = office.read("clinic/order", series=first["series_id"])["item"]
    assert item_before["current"]["version_no"] == 1 and len(item_before["pending"]) == 1
    assert [row["notice_id"] for row in open_before] == [nursing["notice_id"]]
    cancelled_before = office.read("clinic/order", series=second["series_id"])["item"]
    assert cancelled_before["current"] is None and cancelled_before["versions"][0]["status"] == "cancelled"
    office.db.close()

    # 退避: 画面と同じ日次バックアップの経路で、live の場所へ写して取る
    live = world[0].parent.parent / "homecare.db"
    shutil.copyfile(office.path, live)
    monkeypatch.setattr(local_backup, "HOMECARE_DB", str(live))
    assert local_backup.daily_homecare_backup() is None
    before_rows = _snapshot_rows(live)

    target, _receipt, _approval = _resumed_grouped_restore(world, tmp_path, "restored-prof")
    restored = target / "homecare.db"
    assert _snapshot_rows(restored) == before_rows

    # 復旧後の読取り: 版の現行・確認待ち・失効、片方だけ回答の状態が同じ
    with closing(homecare_store.connect(restored, office.registry.modules)) as db:
        office.db = db
        item = office.read("clinic/order", series=first["series_id"])["item"]
        assert item["current"]["version_no"] == 1 and len(item["pending"]) == 1
        cancelled = office.read("clinic/order", series=second["series_id"])["item"]
        assert cancelled["current"] is None and cancelled["versions"][0]["status"] == "cancelled"
        open_after = office.read("clinic/notices", open="1")["items"]
        assert [row["notice_id"] for row in open_after] == [nursing["notice_id"]]
        done = office.read("clinic/notice", id=pharmacy_notice["notice_id"])["item"]
        assert done["confirmed_on"] and not done["open"]
        # 勝手な再送・再生成0: 読取りの往復では行が増えない
        office.read("clinic/notices", open="1")
        assert _snapshot_rows(restored) == before_rows
