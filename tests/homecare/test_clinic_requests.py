"""訪問クリニックの往診要請（#2009）— 完全合成。

受付が聞いた内容を、当番医の折返し、実際に往診した場合の記録、翌朝の未対応確認に使い回す。
受電しただけでは出動扱いにしない。新規患者を自動作成せず、曖昧な同姓や施設部屋で自動紐付けしない。
"""
import time

import pytest

import homecare_api
import homecare_catalog
import homecare_store

NIGHT = "2026-06-10T21:40"


def _key(tag):
    return f"{int(time.time() * 1000)}-{tag}-synthetic-key-2009"


class Office:
    """One synthetic office's ledger behind the browser's own routes."""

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


def _staff(office, name, qualifications):
    return office.saved("staff.create", values={"name": name, "qualifications": qualifications})["staff_id"]


def _office(tmp_path, names=("clinic",)):
    office = Office(tmp_path, names)
    ids = type("Ids", (), {})()
    ids.doctor = _staff(office, "合成 医師", ["core.physician"])
    office.actor = ids.doctor
    ids.deputy = _staff(office, "合成 代医", ["core.physician"])
    ids.nurse = _staff(office, "合成 看護", ["core.nurse"])
    ids.clerk = _staff(office, "合成 事務", ["core.clerk"])
    ids.patient = office.saved("patient.create", values={"name": "合成 花子", "phone": "0"})["patient_id"]
    ids.second = office.saved("patient.create", values={"name": "合成 次郎", "phone": "0"})["patient_id"]
    office.post("team.assign", patient=ids.patient, staff=ids.doctor, role="clinic.attending", assignments=[])
    office.post("team.assign", patient=ids.second, staff=ids.doctor, role="clinic.attending", assignments=[])
    return office, ids


def _request_values(patient=None, **extra):
    values = {"source": "phone", "source_ref": "", "occurred_at": "2026-06-10T21:35", "received_at": NIGHT,
              "requester": "合成 家族", "reason": "合成の発熱の様子"}
    if patient is not None:
        values["patient_id"] = patient
    return {**values, **extra}


def test_replayed_reception_then_callback_and_phone_done_leaves_no_visit(tmp_path, permit):
    office, ids = _office(tmp_path)
    # 夜間に同じ要請を2回受信（再送）: 台帳には1件だけ。
    office.actor = ids.clerk
    key = _key("night")
    body = {"values": _request_values(ids.patient), "request_key": key}
    first = office.post("clinic/request.create", **body)["record"]
    again = office.post("clinic/request.create", **body)["record"]
    assert first["request_id"] == again["request_id"]
    assert office.db.execute("SELECT COUNT(*) FROM clinic_requests").fetchone()[0] == 1
    assert first["state"] == "triage"  # 受電しただけでは出動扱いにしない
    assert office.db.execute("SELECT COUNT(*) FROM visits").fetchone()[0] == 0
    # 翌朝、代医が折返し待ちへ → 電話完結。判断は医師だけが確定する。
    office.actor = ids.deputy
    waiting = office.saved("clinic/request.decide", id=first["request_id"], decision="callback",
                           expected_version=first["version"])
    assert waiting["state"] == "callback"
    done = office.saved("clinic/request.decide", id=first["request_id"], decision="phone_done",
                        expected_version=waiting["version"])
    assert done["state"] == "phone_done"
    # 訪問0・未回答0・原文転記0（要請の行だけが事実を持つ）。
    assert office.db.execute("SELECT COUNT(*) FROM visits").fetchone()[0] == 0
    remaining = office.read("clinic/requests", open="1")["items"]
    assert remaining == []
    # 新しい別の用件は残る。
    other = office.saved("clinic/request.create", values=_request_values(ids.second, reason="合成の別件"),
                         request_key=_key("night3"))
    open_items = office.read("clinic/requests", open="1")["items"]
    assert [row["request_id"] for row in open_items] == [other["request_id"]]
    office.db.close()


def test_non_physician_can_not_decide(tmp_path, permit):
    office, ids = _office(tmp_path)
    office.actor = ids.clerk
    request = office.saved("clinic/request.create", values=_request_values(ids.patient),
                           request_key=_key("np"))
    office.actor = ids.nurse
    office.refused("not_qualified", "clinic/request.decide", id=request["request_id"], decision="phone_done",
                   expected_version=request["version"])
    office.actor = ids.clerk
    office.refused("not_qualified", "clinic/request.dispatch", id=request["request_id"],
                   values={"visit_date": "2026-06-10", "staff_id": ids.doctor, "status": "planned"},
                   expected_version=request["version"], request_key=_key("np2"))
    office.db.close()


def test_dispatch_links_visit_atomically_and_replay_returns_same(tmp_path, permit):
    office, ids = _office(tmp_path)
    office.actor = ids.clerk
    request = office.saved("clinic/request.create", values=_request_values(ids.patient),
                           request_key=_key("dp0"))
    # 人が往診を選んだ時だけ、要請と clinic.house_call を同一操作で結ぶ。患者・時刻・理由の再入力はない。
    office.actor = ids.doctor
    key = _key("dp")
    body = {"id": request["request_id"], "expected_version": request["version"],
            "values": {"visit_date": "2026-06-10", "staff_id": ids.doctor, "start_time": "22:10",
                       "status": "planned"}, "request_key": key}
    first = office.post("clinic/request.dispatch", **body)
    again = office.post("clinic/request.dispatch", **body)
    assert first["record"]["request_id"] == again["record"]["request_id"]
    assert first["visit"]["visit_id"] == again["visit"]["visit_id"]
    assert office.db.execute("SELECT COUNT(*) FROM visits").fetchone()[0] == 1  # 二重予定0
    linked = first["visit"]
    assert linked["kind"] == "clinic.house_call" and linked["patient_id"] == ids.patient
    # 出動中は未処理として翌朝へ渡る。往診の完了で visited になる。
    open_items = office.read("clinic/requests", open="1")["items"]
    assert [row["request_id"] for row in open_items] == [request["request_id"]]
    office.saved("visit.update", id=linked["visit_id"], expected_version=linked["version"],
                 values={"status": "done", "actual_start_time": "22:20", "actual_end_time": "22:50"})
    item = office.read("clinic/request", id=request["request_id"])["item"]
    assert item["effective_state"] == "visited"
    assert office.read("clinic/requests", open="1")["items"] == []
    office.db.close()


def test_unmatched_patient_stays_matching_and_never_auto_links(tmp_path, permit):
    office, ids = _office(tmp_path)
    # 患者不明（同姓や施設部屋だけでは結ばない）: 照合待ちに残り、台帳の患者は増えない。
    office.actor = ids.clerk
    before = office.db.execute("SELECT COUNT(*) FROM patients").fetchone()[0]
    request = office.saved("clinic/request.create",
                           values=_request_values(patient_hint="合成 同姓", source_ref="合成の施設 204号室"),
                           request_key=_key("um"))
    assert request["state"] == "matching" and request["patient_id"] is None
    assert office.db.execute("SELECT COUNT(*) FROM patients").fetchone()[0] == before
    # 照合待ちのまま往診へは進めない。人が患者を結ぶと医師確認待ちへ。
    office.actor = ids.doctor
    office.refused("state_conflict", "clinic/request.dispatch", id=request["request_id"],
                   values={"visit_date": "2026-06-10", "staff_id": ids.doctor, "status": "planned"},
                   expected_version=request["version"], request_key=_key("um2"))
    matched = office.saved("clinic/request.match", id=request["request_id"], patient=ids.patient,
                           expected_version=request["version"])
    assert matched["state"] == "triage" and matched["patient_id"] == ids.patient
    office.db.close()


def test_same_day_regular_plus_two_requests_one_dispatch(tmp_path, permit):
    office, ids = _office(tmp_path)
    # 同日の定期は済み。往診要請は2件で、1件だけ往診。定期とは独立で、別件・別人の完了は0。
    office.actor = ids.doctor
    office.saved("visit.create", values={"patient_id": ids.patient, "staff_id": ids.doctor, "kind": "clinic.regular",
                                         "visit_date": "2026-06-10", "status": "done"})
    office.actor = ids.clerk
    first = office.saved("clinic/request.create", values=_request_values(ids.patient),
                         request_key=_key("sd"))
    second = office.saved("clinic/request.create", values=_request_values(ids.second, reason="合成の別の様子"),
                          request_key=_key("sd2"))
    office.actor = ids.doctor
    answer = office.post("clinic/request.dispatch", id=first["request_id"], expected_version=first["version"],
                         values={"visit_date": "2026-06-10", "staff_id": ids.doctor, "status": "done",
                                 "actual_start_time": "22:05", "actual_end_time": "22:40"},
                         request_key=_key("sd3"))
    assert answer["visit"]["kind"] == "clinic.house_call"
    # 定期1件と往診1件。2件目の要請は未処理のまま残り、別件・別人の完了は0。
    kinds = sorted(row[0] for row in office.db.execute("SELECT kind FROM visits WHERE status='done'"))
    assert kinds == ["clinic.house_call", "clinic.regular"]
    open_items = office.read("clinic/requests", open="1")["items"]
    assert [row["request_id"] for row in open_items] == [second["request_id"]]
    office.db.close()


def test_handover_carries_assignee_elapsed_and_next_action(tmp_path, permit):
    office, ids = _office(tmp_path)
    office.actor = ids.clerk
    # 元の連絡に応答を結ぶ: 受付の要請は連絡の記録を指せる。連絡の記録は追記専用なので、
    # 合成の検査では最初の行を直接挿す（thread_id は自分自身）。
    office.db.execute(
        "INSERT INTO contact_logs(contact_id,thread_id,patient_id,purpose,recipient_kind,recipient_id,recipient_name,"
        "channel,direction,result,contacted_at,actor,created_at) VALUES(1,1,?,'core.other','family',1,'合成 家族',"
        "'phone','in','answered',?,?,0.0)", (ids.patient, NIGHT, ids.clerk))
    office.db.commit()
    request = office.saved("clinic/request.create",
                           values=_request_values(ids.patient, assignee_id=ids.deputy, next_action="折り返しの確認",
                                                  deadline="2026-06-11T08:00", contact_id=1),
                           request_key=_key("ho"))
    assert request["contact_id"] == 1
    # 存在しない連絡は拒否する。
    office.refused("invalid_fields", "clinic/request.create",
                   values=_request_values(ids.patient, contact_id=999), request_key=_key("ho2"))
    # 担当交代は版を上げて残る。
    office.actor = ids.doctor
    handed = office.saved("clinic/request.assign", id=request["request_id"], expected_version=request["version"],
                          values={"assignee_id": ids.doctor})
    assert handed["assignee_id"] == ids.doctor and handed["version"] == request["version"] + 1
    audits = [row[0] for row in office.db.execute(
        "SELECT kind FROM audit_events WHERE kind LIKE 'clinic.request.%' ORDER BY event_id")]
    assert "clinic.request.create" in audits and "clinic.request.assign" in audits
    # 翌朝の引継ぎ: 担当・経過時間・次の一手。現在の受電時刻に対する経過は分で返る。
    item = office.read("clinic/request", id=request["request_id"])["item"]
    assert item["assignee_name"] == "合成 医師" and item["next_action"] == "折り返しの確認"
    assert item["elapsed_minutes"] is not None and item["elapsed_minutes"] >= 0
    office.db.close()


def test_stale_version_and_concurrent_takeover_are_refused(tmp_path, permit):
    office, ids = _office(tmp_path)
    office.actor = ids.clerk
    request = office.saved("clinic/request.create", values=_request_values(ids.patient),
                           request_key=_key("sv"))
    # 2端末の同時引受け: 一方が先に進めるともう一方の古い版は拒否。
    office.actor = ids.deputy
    office.saved("clinic/request.decide", id=request["request_id"], decision="callback",
                 expected_version=request["version"])
    office.actor = ids.doctor
    office.refused("version_conflict", "clinic/request.decide", id=request["request_id"], decision="phone_done",
                   expected_version=request["version"])
    # 新しい版なら進められる。
    current = office.read("clinic/request", id=request["request_id"])["item"]
    done = office.saved("clinic/request.decide", id=request["request_id"], decision="phone_done",
                        expected_version=current["version"])
    assert done["state"] == "phone_done"
    # 確定後の変更は state_conflict。未保存を完了表示しない: 消えた要請はない。
    office.refused("state_conflict", "clinic/request.assign", id=request["request_id"],
                   expected_version=done["version"], values={"assignee_id": ids.deputy})
    assert office.db.execute("SELECT COUNT(*) FROM clinic_requests").fetchone()[0] == 1
    office.db.close()


def test_disabled_clinic_keeps_requests_readable(tmp_path, permit):
    office, ids = _office(tmp_path)
    office.actor = ids.clerk
    request = office.saved("clinic/request.create",
                           values=_request_values(ids.patient, source_ref="合成の原文参照"),
                           request_key=_key("dc"))
    office.db.close()
    # 切り戻し: 新規の受付を止めても（clinic 無効化）、既存の未処理・担当・原文と確定済み訪問は読み取れる。
    office = Office(tmp_path, ("pharmacy",))
    office.actor = ids.doctor
    try:
        row = office.db.execute("SELECT state,source_ref FROM clinic_requests WHERE request_id=?",
                                (request["request_id"],)).fetchone()
        assert row["state"] == "triage" and row["source_ref"] == "合成の原文参照"
    finally:
        office.db.close()
