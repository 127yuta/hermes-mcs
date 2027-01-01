"""外部で発行済みの指示書の版の管理（#2013）— 完全合成。

発行原本・受領記録・版・適用時刻は本件が正本。事務の仮登録と医師の確認を分け、
確認待ちの版を旧版の自動解決に使わない。診療録の正本や自動発行・算定は扱わない。
"""
import time

import pytest

import homecare_api
import homecare_catalog
import homecare_store

TODAY = "2026-06-10"


class Office:
    def __init__(self, root, names):
        self.path = homecare_store.default_path(root)
        self.registry = homecare_catalog.registry(names)
        self.db = homecare_store.connect(self.path, self.registry.modules)
        self.actor = None

    def post(self, op, **body):
        session = {"staff_id": self.actor, "auth_method": "session", "resident": True}
        return homecare_api.write(self.db, op, {"actor": self.actor, **body}, registry=self.registry, allowed=None,
                                  mcs_patients=list, actor_context=session, room_posts=lambda *a: {"state": "ok", "posts": []})

    def saved(self, op, **body):
        return self.post(op, **body)["record"]

    def read(self, route, **params):
        return homecare_api.read(self.db, route, {key: str(value) for key, value in params.items()},
                                 registry=self.registry, allowed=None, mcs_patients=list)

    def refused(self, code, op, **body):
        try:
            self.post(op, **body)
        except ValueError as error:
            assert homecare_api.error_body(error)["error"] == code, error
        else:
            raise AssertionError(f"{op} was not refused")


@pytest.fixture
def permit(monkeypatch):
    monkeypatch.setattr(homecare_catalog, "permitted_modules", lambda: frozenset(("pharmacy", "clinic")))
    monkeypatch.setattr(homecare_catalog, "profession_permitted", lambda name: name in homecare_catalog.AVAILABLE)
    return monkeypatch


def _key(tag):
    return f"{int(time.time() * 1000)}-{tag}-synthetic-key-2013"


def _staff(office, name, qualifications):
    return office.saved("staff.create", values={"name": name, "qualifications": qualifications})["staff_id"]


def _office(tmp_path, names=("clinic",)):
    office = Office(tmp_path, names)
    ids = type("Ids", (), {})()
    ids.doctor = _staff(office, "合成 医師", ["core.physician"])
    office.actor = ids.doctor
    ids.clerk = _staff(office, "合成 事務", ["core.clerk"])
    ids.patient = office.saved("patient.create", values={"name": "合成 花子", "phone": "0"})["patient_id"]
    ids.second = office.saved("patient.create", values={"name": "合成 次郎", "phone": "0"})["patient_id"]
    return office, ids


def _values(patient, **extra):
    values = {"patient_id": patient, "kind": "clinic.nursing", "issuer_name": "合成 医師",
              "source_ref": "合成の原本番号", "issued_on": "2027-01-01",
              "valid_from": "2027-01-01", "valid_until": "2027-06-30"}
    return {**values, **extra}


def _confirm(office, row):
    office.saved("clinic/order.confirm", series=row["series_id"], version_no=row["version_no"])
    return row


def test_registration_starts_unconfirmed_and_physician_confirms(tmp_path, permit):
    office, ids = _office(tmp_path)
    # 事務の仮登録: 確認待ち。確認待ちの版は期限の対象にも現行版にもならない。
    office.actor = ids.clerk
    row = office.saved("clinic/order.register", values=_values(ids.patient), request_key=_key("rg"))
    assert row["event"] == "issue" and row["version_no"] == 1
    item = office.read("clinic/order", series=row["series_id"])["item"]
    assert item["current"] is None and len(item["pending"]) == 1
    assert item["versions"][0]["status"] == "unconfirmed"
    # 医師以外は確認できない。医師の確認で現行版になる。
    office.actor = ids.clerk
    office.refused("not_qualified", "clinic/order.confirm", series=row["series_id"], version_no=row["version_no"])
    office.actor = ids.doctor
    _confirm(office, row)
    item = office.read("clinic/order", series=row["series_id"])["item"]
    assert item["current"]["version_no"] == 1 and item["versions"][0]["status"] == "valid"
    office.db.close()


def test_period_validation_and_date_edges(tmp_path, permit):
    office, ids = _office(tmp_path)
    office.actor = ids.clerk
    # 開始終了の逆転は拒否。欠落日・月末・閏日は形の検査を通る。
    office.refused("invalid_fields", "clinic/order.register",
                   values=_values(ids.patient, valid_from="2026-06-10", valid_until="2026-06-01"),
                   request_key=_key("pe"))
    office.refused("invalid_fields", "clinic/order.register",
                   values=_values(ids.patient, valid_from="2026-02-30"), request_key=_key("pe2"))
    same_day = office.saved("clinic/order.register",
                            values=_values(ids.patient, valid_from="2026-06-10", valid_until="2026-06-10"),
                            request_key=_key("pe3"))
    leap = office.saved("clinic/order.register",
                        values=_values(ids.patient, valid_from="2024-02-29", valid_until="2024-03-01",
                                       kind="clinic.special"),
                        request_key=_key("pe4"))
    assert same_day["valid_from"] == same_day["valid_until"] == "2026-06-10"
    assert leap["valid_from"] == "2024-02-29"
    # 空白の期間は未確認。別患者の系列は参照できない。
    blank = office.saved("clinic/order.register",
                         values=_values(ids.patient, valid_from="", valid_until="", kind="clinic.infusion"),
                         request_key=_key("pe5"))
    office.actor = ids.doctor
    _confirm(office, blank)
    item = office.read("clinic/order", series=blank["series_id"])["item"]
    assert item["current"]["status"] == "unconfirmed"  # 期限不明は未確認
    office.refused("not_found", "clinic/order.register",
                   values={"patient_id": ids.second, "series_id": same_day["series_id"] + 100,
                           "valid_until": "2026-12-31"}, request_key=_key("pe6"))
    office.db.close()


def test_reissue_inherits_and_pending_version_never_displaces_current(tmp_path, permit):
    office, ids = _office(tmp_path)
    office.actor = ids.clerk
    first = office.saved("clinic/order.register", values=_values(ids.patient), request_key=_key("ri"))
    office.actor = ids.doctor
    _confirm(office, first)
    # 再発行は変更分だけ入力: 期限だけを変えると残りは前の版を引き継ぐ。
    office.actor = ids.clerk
    second = office.saved("clinic/order.register",
                          values={"patient_id": ids.patient, "series_id": first["series_id"],
                                  "valid_until": "2027-12-31", "valid_from": "2027-07-01"},
                          request_key=_key("ri2"))
    assert second["version_no"] == 2 and second["issuer_name"] == "合成 医師"
    assert second["source_ref"] == "合成の原本番号" and second["supersedes_version"] == 1
    # 確認待ちの新版は現行版を押しのけない（旧版の自動解決に使わない）。
    item = office.read("clinic/order", series=first["series_id"])["item"]
    assert item["current"]["version_no"] == 1 and len(item["pending"]) == 1
    office.actor = ids.doctor
    office.saved("clinic/order.confirm", series=first["series_id"], version_no=2)
    item = office.read("clinic/order", series=first["series_id"])["item"]
    assert item["current"]["version_no"] == 2
    office.db.close()


def test_replayed_registration_and_concurrent_revision(tmp_path, permit):
    office, ids = _office(tmp_path)
    office.actor = ids.clerk
    key = _key("rp")
    body = {"values": _values(ids.patient), "request_key": key}
    first = office.post("clinic/order.register", **body)["record"]
    again = office.post("clinic/order.register", **body)["record"]
    assert first["row_id"] == again["row_id"]
    count = office.db.execute("SELECT COUNT(*) FROM clinic_instructions WHERE event='issue'").fetchone()[0]
    assert count == 1  # 同じ原本の再送で版は増えない
    # 2端末の同時改訂: 元にした版を名指し、一方だけが進む。
    office.actor = ids.doctor
    _confirm(office, first)
    office.actor = ids.clerk
    ahead = office.saved("clinic/order.register",
                         values={"patient_id": ids.patient, "series_id": first["series_id"],
                                 "expected_version": 1, "valid_until": "2027-08-31"},
                         request_key=_key("rp2"))
    assert ahead["version_no"] == 2
    office.refused("version_conflict", "clinic/order.register",
                   values={"patient_id": ids.patient, "series_id": first["series_id"],
                           "expected_version": 1, "valid_until": "2027-09-30"},
                   request_key=_key("rp3"))
    office.db.close()


def test_cancellation_and_successor_expiry(tmp_path, permit):
    office, ids = _office(tmp_path)
    office.actor = ids.clerk
    first = office.saved("clinic/order.register", values=_values(ids.patient), request_key=_key("cc"))
    office.actor = ids.doctor
    _confirm(office, first)
    # 旧版の遅い取消: 確定済みは医師だけ。取消しで現行版は消え、版そのものは履歴に残る（消失0）。
    office.actor = ids.clerk
    office.refused("not_qualified", "clinic/order.cancel", series=first["series_id"], version_no=1,
                   cancel_reason="合成の理由")
    office.actor = ids.doctor
    office.saved("clinic/order.cancel", series=first["series_id"], version_no=1, cancel_reason="合成の差替え")
    item = office.read("clinic/order", series=first["series_id"])["item"]
    assert item["current"] is None and item["versions"][0]["status"] == "cancelled"
    assert len(item["versions"]) == 1
    # 二重の取消は拒否。取消は版を消さず状態だけが変わる。
    office.refused("state_conflict", "clinic/order.cancel", series=first["series_id"], version_no=1,
                   cancel_reason="合成の再取消")
    count = office.db.execute("SELECT COUNT(*) FROM clinic_instructions").fetchone()[0]
    assert count == 3  # issue + confirm + cancel
    office.db.close()


def test_same_day_multiple_kinds_stay_independent(tmp_path, permit):
    office, ids = _office(tmp_path)
    office.actor = ids.clerk
    nursing = office.saved("clinic/order.register", values=_values(ids.patient), request_key=_key("mk"))
    infusion = office.saved("clinic/order.register",
                            values=_values(ids.patient, kind="clinic.infusion", source_ref="合成の別原本"),
                            request_key=_key("mk2"))
    assert nursing["series_id"] != infusion["series_id"]
    office.actor = ids.doctor
    _confirm(office, nursing)
    _confirm(office, infusion)
    # 同時に有効な別種の指示は上書きしない: それぞれの系列に現行版が残る。
    items = office.read("clinic/orders", patient=ids.patient)["items"]
    assert len(items) == 2 and all(item["current"] is not None for item in items)
    office.db.close()


def test_expiry_check_and_outlook_never_duplicate(tmp_path, permit):
    office, ids = _office(tmp_path)
    office.actor = ids.clerk
    soon = office.saved("clinic/order.register",
                        values=_values(ids.patient, valid_from="2026-06-01", valid_until="2026-06-20"), request_key=_key("ex"))
    expired = office.saved("clinic/order.register",
                           values=_values(ids.second, valid_from="2026-05-01", valid_until="2026-05-31", source_ref="合成の原本2"),
                           request_key=_key("ex2"))
    office.actor = ids.doctor
    _confirm(office, soon)
    _confirm(office, expired)
    import clinic_orders
    findings = office.read("clinic/orders")["items"]  # sanity
    assert len(findings) == 2
    rows = clinic_orders.deviations(office.db, "2026-06-01", "2026-06-30", today=TODAY)
    keys = [row["target_key"] for row in rows]
    assert len(keys) == len(set(keys))  # 同じ期限の重複通知0
    assert any(row["detail"]["standing"] == "soon" for row in rows)
    assert any(row["detail"]["standing"] == "expired" and row["patient_id"] == ids.second for row in rows)
    # outlook: 現行版の期限だけを返す。
    out = clinic_orders.outlook(office.db, [ids.patient, ids.second], TODAY)
    assert sorted((row["patient_id"], row["date"]) for row in out) == [
        (ids.patient, "2026-06-20"), (ids.second, "2026-05-31")]
    office.db.close()


def test_disabled_clinic_keeps_orders_readable(tmp_path, permit):
    office, ids = _office(tmp_path)
    office.actor = ids.clerk
    row = office.saved("clinic/order.register", values=_values(ids.patient), request_key=_key("dc"))
    office.actor = ids.doctor
    _confirm(office, row)
    office.db.close()
    # 切り戻し: 追記と通知を止めても、版履歴と期限の読取りは残る。
    office = Office(tmp_path, ("pharmacy",))
    try:
        rows = [dict(r) for r in office.db.execute("SELECT * FROM clinic_instructions ORDER BY row_id")]
        assert len(rows) == 2 and rows[0]["event"] == "issue" and rows[1]["event"] == "confirm"
        assert rows[0]["valid_until"] == "2027-06-30" and rows[0]["source_ref"] == "合成の原本番号"
    finally:
        office.db.close()
