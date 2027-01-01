"""訪問診療クリニックの職種モジュール登録（#2007）— 完全合成。

役割×操作×担当の許可表:
| 操作 | 事務 | 看護師 | 担当医（主治医） | 期間内の代医 | 資格だけ | 担当外の医師 | 交代後の医師 |
|---|---|---|---|---|---|---|---|
| 患者の受付・予定の登録 | ○ | ○ | ○ | ○ | ○ | ○ | ○ |
| 診療の完了（done の書込み） | × | × | ○ | ○ | × | × | × |
| 役割の割当て | — | 資格なしは× | — | — | — | — | — |
"""
import pytest

import homecare_api
import homecare_catalog
import homecare_store

TODAY = "2026-06-10"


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
    """Permit the shipped clinic in this synthetic distribution, never through config or environment."""
    monkeypatch.setattr(homecare_catalog, "permitted_modules", lambda: frozenset(("pharmacy", "clinic")))
    monkeypatch.setattr(homecare_catalog, "profession_permitted", lambda name: name in homecare_catalog.AVAILABLE)
    return monkeypatch


def _staff(office, name, qualifications):
    return office.saved("staff.create", values={"name": name, "qualifications": qualifications})["staff_id"]


def _clinic_office(tmp_path, names=("clinic",)):
    office = Office(tmp_path, names)
    ids = type("Ids", (), {})()
    ids.doctor = _staff(office, "合成 医師", ["core.physician"])
    office.actor = ids.doctor  # the first staff member is the administrator who registers the rest
    ids.deputy = _staff(office, "合成 代医", ["core.physician"])
    ids.other_doctor = _staff(office, "合成 他院医", ["core.physician"])
    ids.nurse = _staff(office, "合成 看護", ["core.nurse"])
    ids.clerk = _staff(office, "合成 事務", ["core.clerk"])
    ids.patient = office.saved("patient.create", values={"name": "合成 花子", "phone": "0"})["patient_id"]
    ids.outside = office.saved("patient.create", values={"name": "合成 外子", "phone": "0"})["patient_id"]
    office.actor = ids.doctor
    office.post("team.assign", patient=ids.patient, staff=ids.doctor, role="clinic.attending", assignments=[])
    return office, ids


def _visit_values(patient, staff, status="planned"):
    return {"patient_id": patient, "staff_id": staff, "kind": "clinic.regular", "visit_date": TODAY,
            "start_time": "10:00", "status": status}


def test_clinic_only_ledger_creates_and_restarts_without_pharmacy(tmp_path, permit):
    office, ids = _clinic_office(tmp_path)
    # 薬局の表・別職種の初期データは0。core の資格だけがある。
    assert not office.db.execute("SELECT 1 FROM sqlite_master WHERE name LIKE 'pharmacy_%'").fetchone()
    assert not office.db.execute("SELECT 1 FROM sqlite_master WHERE name LIKE 'prescription%'").fetchone()
    assert not office.db.execute("SELECT 1 FROM sqlite_master WHERE name LIKE 'nursing_%'").fetchone()
    assert "pharmacy" not in {module["name"] for module in office.read("meta")["modules"]}
    office.db.close()
    # 再開: 同じ台帳を開き直して読める。
    office.db = homecare_store.connect(office.path, office.registry.modules)
    assert office.read("meta")["visit_kind_labels"]["clinic.regular"] == "定期診療"
    office.db.close()


def test_shared_qualifications_appear_once_and_staff_registration_uses_them(tmp_path, permit):
    office, ids = _clinic_office(tmp_path)
    meta = office.read("meta")
    labels = meta["qualification_labels"]
    # core.physician・core.nurse は共有資格として1度だけ現れ、職員の登録にそのまま使える。
    assert labels.get("core.physician") == "医師" and labels.get("core.nurse") == "看護師"
    assert len([code for code in labels if code == "core.nurse"]) == 1
    nurse = office.db.execute("SELECT s.name FROM staff s WHERE staff_id=?", (ids.nurse,)).fetchone()[0]
    assert nurse == "合成 看護"
    office.db.close()


def test_completion_requires_the_assigned_role_in_period(tmp_path, permit):
    office, ids = _clinic_office(tmp_path)
    # 事務は受付（患者登録・予定の登録）ができる。
    office.actor = ids.clerk
    visit = office.saved("visit.create", values=_visit_values(ids.patient, ids.doctor))
    assert visit["status"] == "planned"
    # 事務も看護師も診療を完了できない（資格がない）。
    office.refused("visit_not_qualified", "visit.create", values=_visit_values(ids.patient, ids.clerk, "done"))
    office.actor = ids.nurse
    office.refused("visit_not_qualified", "visit.create", values=_visit_values(ids.patient, ids.nurse, "done"))
    # 主治医は担当患者の診療を完了できる。
    office.actor = ids.doctor
    done = office.saved("visit.create", values=_visit_values(ids.patient, ids.doctor, "done"))
    assert done["status"] == "done"
    # 資格だけ（担当でない医師）は完了できない。
    office.actor = ids.other_doctor
    office.refused("visit_not_qualified", "visit.create", values=_visit_values(ids.patient, ids.other_doctor, "done"))
    # 担当外: 主治医でも担当でない患者の診療は完了できない。
    office.actor = ids.doctor
    office.refused("visit_not_qualified", "visit.create", values=_visit_values(ids.outside, ids.doctor, "done"))
    # 医師不在を黙って代替しない: 担当のいない患者は誰も完了できない。
    office.actor = ids.other_doctor
    office.refused("visit_not_qualified", "visit.create", values=_visit_values(ids.outside, ids.other_doctor, "done"))
    office.db.close()


def test_deputy_in_period_and_stale_input_after_handover(tmp_path, permit):
    office, ids = _clinic_office(tmp_path)
    # 期間内の代医は完了できる。割当てには医師資格が要る（役割だけは作れない）。
    office.actor = ids.doctor
    office.refused("not_qualified", "team.assign", patient=ids.patient, staff=ids.clerk, role="clinic.deputy",
                   assignments=[])
    office.post("team.assign", patient=ids.patient, staff=ids.deputy, role="clinic.deputy", assignments=[])
    office.actor = ids.deputy
    done = office.saved("visit.create", values=_visit_values(ids.patient, ids.deputy, "done"))
    assert done["status"] == "done"
    # 代医の終了（交代）後の古い入力は拒否。黙って主治医へ代替もしない。
    deputy_assignment = office.db.execute(
        "SELECT assignment_id FROM care_team WHERE patient_id=? AND role='clinic.deputy' AND ended_at IS NULL",
        (ids.patient,)).fetchone()[0]
    office.actor = ids.doctor
    office.post("team.end", assignment=deputy_assignment)
    office.actor = ids.deputy
    office.refused("visit_not_qualified", "visit.create", values=_visit_values(ids.patient, ids.deputy, "done"))
    # 予定のままの診療を後から完了に変える変更にも同じ照合が効く。
    office.actor = ids.deputy
    planned = office.saved("visit.create", values=_visit_values(ids.patient, ids.deputy))
    office.refused("visit_not_qualified", "visit.update", id=planned["visit_id"],
                   expected_version=planned["version"], values={"status": "done"})
    office.actor = ids.doctor
    finished = office.saved("visit.update", id=planned["visit_id"], expected_version=planned["version"],
                            values={"status": "done", "staff_id": ids.doctor})
    assert finished["status"] == "done"
    office.db.close()


def test_production_config_can_not_enable_clinic_by_name_alone(tmp_path):
    """許可を合成差替えしない既定の導入では、clinic の指定は無効にならない。"""
    problem = homecare_catalog._check(["clinic"])
    assert problem is not None and problem[0] == "homecare_modules_invalid"
    assert homecare_catalog._check(["pharmacy", "clinic"]) is not None
    # 未知の符号・重複は従来どおり拒否。
    assert homecare_catalog._check(["midwifery"])[0] == "unknown_module"
    assert homecare_catalog._check(["clinic", "clinic"])[0] == "homecare_modules_invalid"


def test_disabled_clinic_keeps_history_and_reenable_resumes(tmp_path, permit):
    office, ids = _clinic_office(tmp_path)
    office.actor = ids.doctor
    office.saved("visit.create", values=_visit_values(ids.patient, ids.doctor, "done"))
    office.db.close()
    # 無効化: 新しい診療は選べず、履歴は表示名つきで読める。
    del office
    office = Office(tmp_path, ("pharmacy",))
    office.actor = ids.doctor
    try:
        assert "clinic.regular" not in office.read("meta")["visit_kinds"]
        assert office.read("meta")["visit_kind_labels"]["clinic.regular"] == "定期診療"
        office.refused("invalid_fields", "visit.create", values=_visit_values(ids.patient, ids.doctor, "done"))
    finally:
        office.db.close()
    # 再有効化で続きから使える。
    office = Office(tmp_path, ("clinic",))
    office.actor = ids.doctor
    try:
        again = office.saved("visit.create", values=_visit_values(ids.patient, ids.doctor, "done"))
        assert again["status"] == "done"
    finally:
        office.db.close()


def test_clinic_only_startup_needs_no_pharmacy_api(tmp_path, permit):
    """薬局の API 操作は clinic 単独の構成に登録されず、処方入力の入口はない。"""
    office, ids = _clinic_office(tmp_path)
    office.actor = ids.doctor
    office.refused("bad_request", "pharmacy/prescription.create", values={})
    office.db.close()


def test_the_server_serves_clinic_static_assets_only_when_clinic_is_enabled(tmp_path, permit):
    import mcs_local_chat as chat
    assets = chat.local_chat_assets
    clinic_script = (chat.ASSETS / "clinic.js").read_bytes()
    clinic_style = (chat.ASSETS / "clinic.css").read_bytes()
    assert b"registerModule(\"clinic\"" in clinic_script

    server = chat.ChatServer(tmp_path / "snapshot.db", None, homecare=tmp_path / "homecare.db", modules=["clinic"])
    try:
        bundle, _, _ = assets.content("workspace.js", True, [], modules=server.local_chat_asset_modules)
        assert clinic_script in bundle
        styles, _, _ = assets.content("workspace.css", True, [], modules=server.local_chat_asset_modules)
        assert clinic_style in styles
    finally:
        server.server_close()

    server = chat.ChatServer(tmp_path / "snapshot2.db", None, homecare=tmp_path / "homecare2.db", modules=["pharmacy"])
    try:
        bundle, _, _ = assets.content("workspace.js", True, [], modules=server.local_chat_asset_modules)
        assert clinic_script not in bundle
        styles, _, _ = assets.content("workspace.css", True, [], modules=server.local_chat_asset_modules)
        assert clinic_style not in styles
    finally:
        server.server_close()

    # 薬局だけの既定レイアウトは、clinic の宣言があってもバイト単位で変わらない。
    default_layout = assets.asset_layout(("pharmacy",))
    assert "clinic.js" not in default_layout.scripts and "clinic.css" not in default_layout.styles
    owners = assets.asset_layout(("clinic",)).owners
    assert owners["clinic.js"] == "clinic" and owners["clinic.css"] == "clinic"
