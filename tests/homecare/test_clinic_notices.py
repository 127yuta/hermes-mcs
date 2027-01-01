"""指示書の版の宛先別の連絡（#2014）— 完全合成。

誰にどの版を伝えたか・誰の何を待つかを1件ずつ追え、対応後に一覧・通知・翌日引継ぎが一致する。
外部事業所のモジュールを導入せず、相手の台帳への書込み0・実送信0。
"""
import time

import pytest

import homecare_api
import homecare_catalog
import homecare_organizations as organizations
import homecare_store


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
    return f"{int(time.time() * 1000)}-{tag}-synthetic-key-2014"


def _staff(office, name, qualifications):
    return office.saved("staff.create", values={"name": name, "qualifications": qualifications})["staff_id"]


def _office(tmp_path, names=("clinic",)):
    office = Office(tmp_path, names)
    ids = type("Ids", (), {})()
    ids.doctor = _staff(office, "合成 医師", ["core.physician"])
    office.actor = ids.doctor
    ids.clerk = _staff(office, "合成 事務", ["core.clerk"])
    ids.patient = office.saved("patient.create", values={"name": "合成 花子", "phone": "0"})["patient_id"]
    ids.nursing_org = organizations.create(office.db, {"name": "合成訪問看護", "kind": "nursing", "phone": "001"},
                                           actor=ids.doctor)["organization_id"]
    ids.pharmacy_org = organizations.create(office.db, {"name": "合成薬局", "kind": "pharmacy", "phone": "002"},
                                            actor=ids.doctor)["organization_id"]
    from homecare_store import transaction
    with transaction(office.db):
        for org, relation in ((ids.nursing_org, "nursing"), (ids.pharmacy_org, "other")):
            organizations.link_tx(office.db, {"patient_id": ids.patient, "organization_id": org,
                                              "started_on": "2027-01-01", "relation": relation}, actor=ids.doctor)
    return office, ids


def _order(office, ids, tag):
    """確認済みの版1を持つ系列。"""
    office.actor = ids.clerk
    row = office.saved("clinic/order.register",
                       values={"patient_id": ids.patient, "kind": "clinic.nursing", "issuer_name": "合成 医師",
                               "source_ref": "合成の原本", "issued_on": "2027-01-01",
                               "valid_from": "2027-01-01", "valid_until": "2027-06-30"},
                       request_key=_key(tag))
    office.actor = ids.doctor
    office.saved("clinic/order.confirm", series=row["series_id"], version_no=1)
    return row


def _notice(office, ids, series_id, org, tag, **extra):
    office.actor = ids.clerk
    values = {"series_id": series_id, "patient_id": ids.patient, "organization_id": org,
              "matter": "合成の要点", **extra}
    return office.saved("clinic/notice.create", values=values, request_key=_key(tag))


def test_nursing_answer_needed_pharmacy_not_one_remains_then_zero(tmp_path, permit):
    office, ids = _office(tmp_path)
    order = _order(office, ids, "na")
    nursing = _notice(office, ids, order["series_id"], ids.nursing_org, "na2", answer_needed=True)
    pharmacy = _notice(office, ids, order["series_id"], ids.pharmacy_org, "na3")
    # 看護は受領済み・回答必要、薬局は回答不要の確認済み → 残り1。
    for notice, told in ((nursing, "2027-01-02"), (pharmacy, "2027-01-02")):
        office.saved("clinic/notice.record", id=notice["notice_id"], expected_version=notice["version"],
                     values={"told_on": told, "confirmed_on": told})
    open_items = office.read("clinic/notices", open="1")["items"]
    assert [row["notice_id"] for row in open_items] == [nursing["notice_id"]]
    # 看護の回答後0。回答は確認とは別の事実。
    office.saved("clinic/notice.record", id=nursing["notice_id"], expected_version=nursing["version"] + 1,
                 values={"answered_on": "2027-01-03"})
    assert office.read("clinic/notices", open="1")["items"] == []
    done = office.read("clinic/notice", id=nursing["notice_id"])["item"]
    assert done["confirmed_on"] and done["answered_on"] and not done["open"]
    office.db.close()


def test_unconfirmed_notice_stays_open_and_facts_are_separate(tmp_path, permit):
    office, ids = _office(tmp_path)
    order = _order(office, ids, "uc")
    notice = _notice(office, ids, order["series_id"], ids.nursing_org, "uc2", answer_needed=True)
    # 伝えただけでは未確認。既読やスタンプなしの事実だけが進める。
    office.saved("clinic/notice.record", id=notice["notice_id"], expected_version=notice["version"],
                 values={"told_on": "2027-01-02"})
    item = office.read("clinic/notice", id=notice["notice_id"])["item"]
    assert item["open"] and not item["confirmed_on"]
    # 回答だけ先に来ても受領の確認がなければ残件。
    office.saved("clinic/notice.record", id=notice["notice_id"], expected_version=item["version"],
                 values={"answered_on": "2027-01-02"})
    item = office.read("clinic/notice", id=notice["notice_id"])["item"]
    assert item["open"] and item["answered_on"]
    office.saved("clinic/notice.record", id=notice["notice_id"], expected_version=item["version"],
                 values={"confirmed_on": "2027-01-02"})
    assert not office.read("clinic/notice", id=notice["notice_id"])["item"]["open"]
    office.db.close()


def test_new_version_returns_only_carried_or_changed_recipients(tmp_path, permit):
    office, ids = _office(tmp_path)
    order = _order(office, ids, "nv")
    nursing = _notice(office, ids, order["series_id"], ids.nursing_org, "nv2", answer_needed=True)
    pharmacy = _notice(office, ids, order["series_id"], ids.pharmacy_org, "nv3")
    for notice in (nursing, pharmacy):
        office.saved("clinic/notice.record", id=notice["notice_id"], expected_version=notice["version"],
                     values={"told_on": "2027-01-02", "confirmed_on": "2027-01-02"})
    # 版2の確認で、開いている宛先だけが再確認へ戻る。薬局は回答不要で閉じているので対象外。
    office.actor = ids.clerk
    second = office.saved("clinic/order.register",
                          values={"patient_id": ids.patient, "series_id": order["series_id"],
                                  "valid_until": "2027-12-31"},
                          request_key=_key("nv4"))
    office.actor = ids.doctor
    office.saved("clinic/order.confirm", series=order["series_id"], version_no=2)
    # 看護は閉じていないので再確認待ち、薬局は閉じているので対象外（無関係な相手への再確認0）。
    item = office.read("clinic/notice", id=nursing["notice_id"])["item"]
    assert item["needs_reconfirm"] is True
    item_p = office.read("clinic/notice", id=pharmacy["notice_id"])["item"]
    assert item_p["needs_reconfirm"] is False
    # 看護へは要点が変わる相手として進める: 確認と回答はやり直し。
    office.actor = ids.clerk
    carried = office.saved("clinic/notice.carry", id=nursing["notice_id"], expected_version=item["version"],
                           values={"matter": "合成の変わった要点"})
    assert carried["version_no"] == 2 and not carried["confirmed_on"] and not carried["answered_on"]
    # 薬局も新版を伝える場合は要点そのままで進められ、確認状態は保つ。
    carried_p = office.saved("clinic/notice.carry", id=pharmacy["notice_id"], expected_version=item_p["version"],
                             values={})
    assert carried_p["version_no"] == 2 and carried_p["confirmed_on"] == "2027-01-02"
    office.db.close()


def test_replayed_creation_and_stale_version_refused(tmp_path, permit):
    office, ids = _office(tmp_path)
    order = _order(office, ids, "rp")
    key = _key("rp2")
    body = {"values": {"series_id": order["series_id"], "patient_id": ids.patient,
                       "organization_id": ids.nursing_org, "matter": "合成の要点"}, "request_key": key}
    office.actor = ids.clerk
    first = office.post("clinic/notice.create", **body)["record"]
    again = office.post("clinic/notice.create", **body)["record"]
    assert first["notice_id"] == again["notice_id"]
    assert office.db.execute("SELECT COUNT(*) FROM clinic_order_notices").fetchone()[0] == 1
    # 古い版の記録は拒否。
    office.saved("clinic/notice.record", id=first["notice_id"], expected_version=first["version"],
                 values={"told_on": "2027-01-02"})
    office.refused("version_conflict", "clinic/notice.record", id=first["notice_id"],
                   expected_version=first["version"], values={"confirmed_on": "2027-01-02"})
    office.db.close()


def test_withdraw_hold_and_reassign_keep_the_record(tmp_path, permit):
    office, ids = _office(tmp_path)
    order = _order(office, ids, "wh")
    notice = _notice(office, ids, order["series_id"], ids.nursing_org, "wh2", answer_needed=True)
    # 返信先不明は保留。保留は残件のまま。
    office.saved("clinic/notice.record", id=notice["notice_id"], expected_version=notice["version"],
                 values={"held": True})
    item = office.read("clinic/notice", id=notice["notice_id"])["item"]
    assert item["held"] == 1 and item["open"]
    # 窓口変更: 宛先の安定IDは変わらず、変更は監査に残る。
    reassigned = office.saved("clinic/notice.reassign", id=notice["notice_id"], expected_version=item["version"],
                              values={"assignee_id": ids.doctor})
    assert reassigned["organization_id"] == ids.nursing_org and reassigned["assignee_id"] == ids.doctor
    kinds = [row[0] for row in office.db.execute(
        "SELECT kind FROM audit_events WHERE kind LIKE 'clinic.notice.%' ORDER BY event_id")]
    assert "clinic.notice.reassign" in kinds
    # 中止は残件から外れ、行は消えない。二重の中止は拒否。
    done = office.saved("clinic/notice.withdraw", id=notice["notice_id"], expected_version=reassigned["version"],
                        withdrawn_reason="合成の中止")
    assert done["withdrawn_reason"] == "合成の中止"
    assert office.read("clinic/notices", open="1")["items"] == []
    office.refused("state_conflict", "clinic/notice.withdraw", id=notice["notice_id"],
                   expected_version=done["version"], withdrawn_reason="合成の再中止")
    assert office.db.execute("SELECT COUNT(*) FROM clinic_order_notices").fetchone()[0] == 1
    office.db.close()


def test_communication_subject_uses_the_current_confirmed_version(tmp_path, permit):
    office, ids = _office(tmp_path)
    order = _order(office, ids, "cs")
    # #1185 の伝達は clinic.order の対象版で記録できる。digest は版ごとに変わる。
    import hashlib  # noqa: F401  (digest の一致ではなく状態の区別を見る)
    office.actor = ids.clerk
    item = office.read("clinic/order", series=order["series_id"])["item"]
    import clinic_orders
    subjects = clinic_orders.communication_subjects(office.db, "clinic.order", {ids.patient})
    assert subjects[order["series_id"]]["version"] == 1
    digest1 = subjects[order["series_id"]]["digest"]
    today = "2027-01-01"
    told = office.saved("communication.record",
                        expected={"version": 1, "digest": digest1},
                        values={"patient_id": ids.patient, "recipient_type": "organization",
                                "recipient_id": ids.nursing_org, "subject_kind": "clinic.order",
                                "subject_id": order["series_id"], "method": "phone", "told_on": today,
                                "summary": "合成の指示の要点"})
    assert told["subject_version"] == 1
    # 版1への受領確認を記録してから改訂すると、その確認は前の版への確認に変わる。
    (item,) = office.read("communications", patient=ids.patient)["items"]
    assert item["state"] == "none"
    office.saved("communication.confirm", target="communication", id=told["communication_id"],
                 expected=item["current"],
                 values={"confirmed_by": "合成 看護", "confirmed_role": "看護師", "confirmed_on": today})
    (item,) = office.read("communications", patient=ids.patient)["items"]
    assert item["state"] == "current"
    second = office.saved("clinic/order.register",
                          values={"patient_id": ids.patient, "series_id": order["series_id"],
                                  "valid_until": "2027-12-31"},
                          request_key=_key("cs2"))
    office.actor = ids.doctor
    office.saved("clinic/order.confirm", series=order["series_id"], version_no=2)
    subjects2 = clinic_orders.communication_subjects(office.db, "clinic.order", {ids.patient})
    assert subjects2[order["series_id"]]["version"] == 2 and subjects2[order["series_id"]]["digest"] != digest1
    (item,) = office.read("communications", patient=ids.patient)["items"]
    assert item["state"] == "previous"  # 確認は消えず、前の版への確認として残る
    office.db.close()


def test_disabled_clinic_keeps_notices_readable(tmp_path, permit):
    office, ids = _office(tmp_path)
    order = _order(office, ids, "dc")
    notice = _notice(office, ids, order["series_id"], ids.nursing_org, "dc2", answer_needed=True)
    office.db.close()
    # 切り戻し: 新しい候補生成を止めても、伝達履歴と未回答の一覧は参照できる。
    office = Office(tmp_path, ("pharmacy",))
    try:
        row = office.db.execute("SELECT matter,answer_needed,organization_id FROM clinic_order_notices "
                                "WHERE notice_id=?", (notice["notice_id"],)).fetchone()
        assert row["matter"] == "合成の要点" and row["answer_needed"] == 1
        assert row["organization_id"] == ids.nursing_org
    finally:
        office.db.close()
