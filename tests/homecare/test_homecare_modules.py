"""Synthetic-only module list, its start-up checks, the system audit allow-list and the inner write guards."""
from dataclasses import replace
from pathlib import Path
import re
import shutil
from types import SimpleNamespace

import pytest

import homecare_api
import homecare_catalog
import homecare_modules
import homecare_profile_fields
import homecare_records as records
import homecare_retention
import homecare_store
import homecare_visit_limits
import homecare_team as team
import mcs_config
import mcs_local_chat as chat
import mcs_util
import pharmacy_prescriptions as prescriptions
import remote_access_setup as remote
from rx_testkit import line as rx_line

REGISTRY = homecare_catalog.registry(["pharmacy"])
HOST = "mac.example.ts.net"
ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def nursing(monkeypatch):
    """A second, synthetic module so the order of a multi-module list can be seen."""
    monkeypatch.setitem(homecare_catalog.AVAILABLE, "nursing", homecare_modules.Module("nursing", "合成職種"))


def first_staff(db):
    return records.create(db, "staff", {"name": "合成 太郎", "qualifications": ["pharmacy.pharmacist"]},
                          actor=None, registry=REGISTRY)


def patient(db, actor):
    return records.create(db, "patient", {"name": "合成 花子", "kana": "ゴウセイ ハナコ", "phone": "000-0000-0000"},
                          actor=actor, registry=REGISTRY)


# --- the module list: one check, one source -------------------------------------------------------------------

@pytest.mark.parametrize("modules", [["unknown"], ["pharmacy", "unknown"], [], ["pharmacy", "pharmacy"], "pharmacy",
                                     [""], [1]])
def test_the_configuration_check_and_the_start_refuse_the_same_lists(modules):
    cfg = {"homecare": {"modules": modules}}
    errors = [error for error in mcs_config.validate_config(cfg)[0] if error.startswith("homecare")]
    assert len(errors) == 1
    with pytest.raises(ValueError, match="unknown_module|homecare_modules_invalid"):
        homecare_catalog.configured(cfg)
    if modules in (["unknown"], ["pharmacy", "unknown"]):
        assert "unknown" in errors[0] and "unknown" in homecare_catalog.refusal(cfg)


@pytest.mark.parametrize("block", [False, None, [], {"module": []}, {"modules": ["pharmacy"], "extra": 1}])
def test_bad_homecare_blocks_never_select_the_default_importer(block, tmp_path, monkeypatch):
    import run_derive
    cfg = {"remote_access": {"tailnet_host": HOST}, "homecare": block}
    monkeypatch.setattr(run_derive, "HOME", str(tmp_path))
    errors = [error for error in mcs_config.validate_config(cfg)[0] if error.startswith("homecare")]
    assert len(errors) == 1 and errors[0] in homecare_catalog.refusal(cfg)
    with pytest.raises(ValueError, match="homecare_modules_invalid"):
        chat.resident_argv(cfg, tmp_path)
    with pytest.raises(ValueError, match="homecare_modules_invalid"):
        run_derive._homecare_cooperation_target(cfg)


@pytest.mark.parametrize("cfg", [None, {}, {"homecare": {}}, {"homecare": {"modules": ["pharmacy"]}}])
def test_default_and_explicit_pharmacy_both_remain_available(cfg):
    assert homecare_catalog.configured(cfg) == ("pharmacy",)


def test_a_non_object_configuration_is_invalid_not_replaced_by_pharmacy():
    with pytest.raises(ValueError, match="homecare_modules_invalid"):
        homecare_catalog.configured("bad")


def test_a_synthetic_registry_keeps_the_order_of_its_modules(nursing):
    registry = homecare_catalog.registry(["nursing", "pharmacy"])
    assert [module.name for module in registry.modules] == ["core", "nursing", "pharmacy"]


def test_describe_exposes_only_enabled_delivered_method_declarations():
    enabled = homecare_catalog.registry(["pharmacy"])
    described = enabled.describe()
    kind = "pharmacy.emergency_contact_doc"
    assert described["delivered_methods"] == {kind: {"hand": "手渡し", "bag": "薬袋に記載", "mail": "郵送", "other": "その他"}}
    disabled = homecare_modules.Registry([], bundled=[homecare_catalog.AVAILABLE["pharmacy"]])
    described = disabled.describe()
    assert kind in described["delivered_kinds"] and "delivered_methods" not in described


def test_describe_exposes_only_enabled_visit_cause_targets_and_keeps_disabled_labels():
    described = homecare_catalog.registry(["pharmacy"]).describe()
    assert described["visit_cause_targets"]["core/visit"]["label"] == "訪問"
    assert described["visit_cause_targets"]["pharmacy/prescription"] == {
        "label": "処方", "causes": ["core.cause.rx_change"]}
    disabled = homecare_modules.Registry([], bundled=[homecare_catalog.AVAILABLE["pharmacy"]]).describe()
    assert "pharmacy/prescription" not in disabled["visit_cause_targets"]
    assert disabled["known_visit_cause_targets"]["pharmacy/prescription"]["label"] == "処方"


def test_describe_exposes_only_enabled_evidence_source_labels():
    enabled = homecare_catalog.registry(["pharmacy"]).describe()
    assert enabled["evidence_sources"] == {"records": "訪問記録", "prescriptions": "処方行"}
    disabled = homecare_modules.Registry([], bundled=[homecare_catalog.AVAILABLE["pharmacy"]]).describe()
    assert "evidence_sources" not in disabled


def test_evidence_source_name_collisions_and_reserved_names_are_refused():
    def rows(*args, **kwargs):
        return iter(())

    source = homecare_modules.EvidenceSource("合成根拠", rows)
    first = homecare_modules.Module("clinic", "合成診療", evidence_sources={"records": source})
    second = homecare_modules.Module("nursing", "合成看護", evidence_sources={"records": source})
    with pytest.raises(ValueError, match="two modules"):
        homecare_modules.Registry([first], bundled=[first, second])
    for key in ("chat", "orders", "other.orders", "clinic.orders.extra", "Orders"):
        with pytest.raises(ValueError, match="malformed evidence source"):
            homecare_modules.Module("clinic", "合成診療", evidence_sources={key: source})


def _cause_target(**changes):
    def validate(db, patient_id, target_id, version, *, self_id=None):
        return True

    values = {"label": "合成根拠", "kind": "instruction", "causes": ("core.cause.physician_order",),
              "validate": validate}
    return homecare_modules.VisitCauseTarget(**(values | changes))


@pytest.mark.parametrize("target,error", [
    (_cause_target(label=""), "malformed visit cause target"),
    (_cause_target(kind="Instruction"), "malformed visit cause target"),
    (_cause_target(causes=["core.cause.physician_order"]), "malformed visit cause target"),
    (_cause_target(causes=("core.cause.unknown",)), "malformed visit cause target"),
    (_cause_target(validate=lambda db, patient_id, target_id: True), "invalid visit cause target validation"),
    (object(), "malformed visit cause target"),
])
def test_a_malformed_visit_cause_target_is_refused(target, error):
    with pytest.raises(ValueError, match=error):
        homecare_modules.Module("clinic", "合成診療", visit_cause_targets=(target,))


def test_a_module_cannot_declare_the_same_visit_cause_target_kind_twice():
    with pytest.raises(ValueError, match="visit cause target kind twice"):
        homecare_modules.Module("clinic", "合成診療", visit_cause_targets=(_cause_target(), _cause_target(label="別")))


def test_module_resolution_separates_shipped_permitted_and_enabled(monkeypatch, nursing):
    monkeypatch.setitem(homecare_catalog.AVAILABLE, "clinic", homecare_modules.Module("clinic", "合成診療"))
    cfg = {"mcs_login_id": "u", "notify_target": "local", "homecare": {"modules": ["pharmacy", "nursing"]}}
    assert set(homecare_catalog.shipped()) == {"pharmacy", "nursing", "clinic"}
    assert homecare_catalog.permitted_modules() == {"pharmacy"}
    assert homecare_catalog.resolve(cfg)[1][0] == "homecare_modules_invalid"

    monkeypatch.setattr(homecare_catalog, "permitted_modules", lambda: frozenset({"pharmacy", "nursing"}))
    assert homecare_catalog.resolve(cfg) == (("pharmacy", "nursing"), None)
    assert homecare_catalog.configured(cfg) == ("pharmacy", "nursing")
    errors, _ = mcs_config.validate_config(cfg)
    assert not [error for error in errors if error.startswith("homecare")]

    denied = {"homecare": {"modules": ["pharmacy", "clinic"]}}
    assert homecare_catalog.resolve(denied)[1][0] == "homecare_modules_invalid"
    assert "利用を許可されていない" in homecare_catalog.resolve(denied)[1][1]
    without_installation = {"mcs_login_id": "u", "notify_target": "local", "homecare": {"modules": ["nursing"]}}
    assert homecare_catalog.resolve(without_installation) == (("nursing",), None)
    errors, _ = mcs_config.validate_config(without_installation)
    assert not [error for error in errors if error.startswith("homecare")]
    assert homecare_catalog.resolve({"homecare": {"modules": ["unknown"]}})[1][0] == "unknown_module"


def test_an_omitted_list_resolves_to_the_product_installation_not_a_pharmacy_literal(monkeypatch):
    monkeypatch.setitem(homecare_catalog.AVAILABLE, "clinic", homecare_modules.Module("clinic", "合成診療"))
    monkeypatch.setattr(mcs_config, "INSTALLATION_MODULE", "clinic")
    assert homecare_catalog.configured({}) == ("clinic",)
    assert homecare_catalog.configured({"homecare": {}}) == ("clinic",)


def test_module_resolution_does_not_rewrite_the_saved_configuration(nursing):
    cfg = {"homecare": {"modules": ["pharmacy"]}}
    before = {"homecare": {"modules": ["pharmacy"]}}
    assert homecare_catalog.resolve(cfg, permitted={"pharmacy", "nursing"}) == (("pharmacy",), None)
    mcs_config.validate_config(cfg)
    assert cfg == before


@pytest.mark.parametrize("installation,names", [
    ("nursing", ["nursing"]),
    ("clinic", ["clinic"]),
    ("caremanager", ["caremanager"]),
    ("pharmacy", ["pharmacy", "nursing"]),
    ("pharmacy", ["nursing", "pharmacy"]),
])
def test_injected_module_sets_resolve_without_occupation_branches(monkeypatch, installation, names):
    import mcs_config
    for name in ("nursing", "clinic", "caremanager"):
        monkeypatch.setitem(homecare_catalog.AVAILABLE, name, homecare_modules.Module(name, f"合成{name}"))
    monkeypatch.setattr(mcs_config, "INSTALLATION_MODULE", installation)
    monkeypatch.setattr(homecare_catalog, "permitted_modules", lambda: frozenset(names))
    cfg = {"mcs_login_id": "u", "notify_target": "local", "homecare": {"modules": names}}
    assert homecare_catalog.configured(cfg) == tuple(names)
    assert [module.name for module in homecare_catalog.registry(names).modules] == ["core", *names]
    errors, _ = mcs_config.validate_config(cfg)
    assert not [error for error in errors if error.startswith("homecare")]


@pytest.mark.parametrize("modules", [["nursing"], ["nursing", "pharmacy"], ["pharmacy", "pharmacy"]])
def test_resident_rejects_switching_or_combining_even_known_modules(nursing, modules):
    cfg = {"remote_access": {"tailnet_host": HOST}, "homecare": {"modules": modules}}
    errors, _ = mcs_config.validate_config({**cfg, "mcs_login_id": "u", "notify_target": "local"})
    assert any(error.startswith("homecare") for error in errors)
    with pytest.raises(ValueError, match="homecare_modules_invalid|unknown_module"):
        chat.resident_argv(cfg, "/合成/root")


@pytest.mark.parametrize("modules", [[], ["nursing"], ("pharmacy", "nursing"), ["pharmacy", "pharmacy"], "pharmacy"])
def test_direct_server_refuses_a_module_change_before_opening_the_ledger(nursing, modules, tmp_path):
    ledger = tmp_path / "homecare.db"
    with pytest.raises(ValueError, match="homecare_modules_invalid"):
        chat.ChatServer(tmp_path / "snapshot.db", None, homecare=ledger, modules=modules)
    assert not ledger.exists()


def test_the_server_uses_the_permitted_modules_it_was_given(monkeypatch, nursing, tmp_path):
    monkeypatch.setattr(homecare_catalog, "permitted_modules", lambda: frozenset({"pharmacy", "nursing"}))
    server = chat.ChatServer(tmp_path / "snapshot.db", None, homecare=tmp_path / "homecare.db",
                             modules=["nursing", "pharmacy"])
    try:
        assert [module.name for module in server.homecare_registry.modules] == ["core", "nursing", "pharmacy"]
    finally:
        server.server_close()


def test_the_server_serves_only_the_enabled_modules_static_assets(monkeypatch, nursing, tmp_path):
    monkeypatch.setattr(homecare_catalog, "permitted_modules", lambda: frozenset({"pharmacy", "nursing"}))
    server = chat.ChatServer(tmp_path / "snapshot.db", None, homecare=tmp_path / "homecare.db", modules=["nursing"])
    try:
        assets = chat.local_chat_assets
        html, _, _ = assets.content("", False, [], modules=server.local_chat_asset_modules)
        assert b"pharmacy_" not in html
        bundle, _, _ = assets.content("workspace.js", True, [], modules=server.local_chat_asset_modules)
        core = assets.asset_layout(())
        assert bundle == b"\n;\n".join((chat.ASSETS / name).read_bytes() for name in core.scripts)
    finally:
        server.server_close()


def test_the_resident_start_names_a_bad_module_instead_of_blaming_remote_access(monkeypatch):
    cfg = {"remote_access": {"tailnet_host": HOST}, "homecare": {"modules": ["合成不明"]}}
    monkeypatch.setattr(mcs_util, "load_config_checked", lambda *a, **k: cfg)
    with pytest.raises(SystemExit) as stopped:
        chat.main(["--resident"])
    assert "合成不明" in str(stopped.value.code) and "remote_access" not in str(stopped.value.code)
    monkeypatch.setattr(mcs_util, "load_config_checked", lambda *a, **k: {"homecare": {"modules": ["pharmacy"]}})
    with pytest.raises(SystemExit, match="remote_access が未設定です。先に mcs setup remote"):
        chat.main(["--resident"])


def test_a_manual_start_accepts_the_fixed_module_only_once(monkeypatch, nursing, tmp_path):
    started = []

    class Server:
        def __init__(self, *args, **kwargs):
            started.append(kwargs["modules"])
            raise ValueError("synthetic stop")

    monkeypatch.setattr(chat, "View", lambda path: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(chat, "ChatServer", Server)
    monkeypatch.setattr(mcs_util, "load_config_checked", lambda *a, **k: {"homecare": {"modules": ["pharmacy"]}})
    plain = ["--snapshot", str(tmp_path / "snapshot.db"), "--all-patients"]
    argv = plain + ["--homecare-db", str(tmp_path / "homecare.db")]
    for extra in ([], ["--homecare-module", "pharmacy"]):
        with pytest.raises(SystemExit):
            chat.main(argv + extra)
    for extra in (["--homecare-module", "nursing"], ["--homecare-module", "pharmacy"] * 2):
        with pytest.raises(SystemExit) as stopped:
            chat.main(argv + extra)
        assert stopped.value.code == 2
    assert started == [("pharmacy",), ("pharmacy",)]
    # Without a home-care ledger no module is used, so an unreadable config does not stop the chat viewer.
    monkeypatch.setattr(mcs_util, "load_config_checked", lambda *a, **k: None)
    with pytest.raises(SystemExit):
        chat.main(plain)
    assert started[2:] == [None]


def test_a_synthetic_permitted_list_reaches_the_manual_start_unchanged(monkeypatch, nursing, tmp_path):
    monkeypatch.setattr(homecare_catalog, "permitted_modules", lambda: frozenset({"pharmacy", "nursing"}))
    cfg = {"homecare": {"modules": ["pharmacy", "nursing"]}}
    monkeypatch.setattr(mcs_util, "load_config_checked", lambda *a, **k: cfg)
    monkeypatch.setattr(chat, "View", lambda path: SimpleNamespace(close=lambda: None))
    started = []

    class Server:
        def __init__(self, *args, **kwargs):
            started.append(kwargs["modules"])
            raise ValueError("synthetic stop")

    monkeypatch.setattr(chat, "ChatServer", Server)
    argv = ["--snapshot", str(tmp_path / "snapshot.db"), "--all-patients", "--homecare-db", str(tmp_path / "homecare.db")]
    with pytest.raises(SystemExit):
        chat.main(argv + ["--homecare-module", "pharmacy", "--homecare-module", "nursing"])
    assert started == [("pharmacy", "nursing")]
    for extra in (["--homecare-module", "pharmacy"], ["--homecare-module", "nursing", "--homecare-module", "pharmacy"]):
        with pytest.raises(SystemExit) as stopped:
            chat.main(argv + extra)
        assert stopped.value.code == 2
    assert started == [("pharmacy", "nursing")]

    resident_cfg = {**cfg, "remote_access": {"tailnet_host": HOST}}
    resident = chat.resident_argv(resident_cfg, tmp_path)
    flags = [resident[index + 1] for index, value in enumerate(resident) if value == "--homecare-module"]
    assert flags == ["pharmacy", "nursing"]

    monkeypatch.setattr(mcs_util, "load_config_checked", lambda *a, **k: resident_cfg)
    monkeypatch.setattr(chat, "_refuse_unfinished_return", lambda *a, **k: None)
    started.clear()
    with pytest.raises(SystemExit):
        chat.main(["--resident"])
    assert started == [("pharmacy", "nursing")]


@pytest.mark.parametrize("cfg, message", [({"homecare": False}, "homecare"),
                                          ({"homecare": {"modules": ["合成不明"]}}, "合成不明"),
                                          ({"homecare": {"modules": ["nursing"]}}, "homecare.modules"),
                                          ("bad", "homecare"),
                                          (None, "config.json を読めない")])
def test_a_manual_module_flag_cannot_override_an_invalid_configuration(monkeypatch, nursing, tmp_path, cfg, message):
    monkeypatch.setattr(mcs_util, "load_config_checked", lambda *a, **k: cfg)
    monkeypatch.setattr(chat, "View", lambda path: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(chat, "ChatServer", lambda *a, **k: pytest.fail("invalid configuration started a server"))
    argv = ["--snapshot", str(tmp_path / "snapshot.db"), "--all-patients", "--homecare-db", str(tmp_path / "homecare.db")]
    for extra in ([], ["--homecare-module", "pharmacy"]):
        with pytest.raises(SystemExit, match=message):
            chat.main(argv + extra)


def _enroll_ledger(tmp_path, monkeypatch, cfg):
    ledger = tmp_path / "data" / "homecare.db"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    homecare_store.connect(ledger, REGISTRY.modules).close()
    monkeypatch.setattr(homecare_store, "default_path", lambda root: ledger)
    monkeypatch.setattr(mcs_util, "load_config_checked", lambda *a, **k: cfg)
    return SimpleNamespace(first_admin=True, staff_id=None)


def test_enrollment_uses_the_configured_list(tmp_path, monkeypatch, capsys):
    args = _enroll_ledger(tmp_path, monkeypatch, {"remote_access": {"tailnet_host": HOST},
                                                  "homecare": {"modules": ["pharmacy"]}})
    assert remote.enroll_command(args) == 0
    assert f"https://{HOST}/enroll?t=" in capsys.readouterr().out


@pytest.mark.parametrize("cfg, message", [({"homecare": {"modules": ["合成不明"]}}, "合成不明"),
                                          ({"homecare": {"modules": []}}, "homecare.modules"),
                                          ({"homecare": False}, "homecare: modulesだけ"),
                                          (None, "config.json を読み取れません")])
def test_enrollment_stops_on_a_bad_or_unreadable_list(tmp_path, monkeypatch, capsys, cfg, message):
    args = _enroll_ledger(tmp_path, monkeypatch, cfg)
    assert remote.enroll_command(args) == 1
    out = capsys.readouterr().out
    assert message in out and "enroll?t=" not in out


# --- audit: one actor per row, system actors only for their declared kinds ---------------------------------------

def test_the_system_audit_writes_only_the_kinds_its_actor_declares(db):
    with homecare_store.transaction(db):
        homecare_store.system_audit(db, REGISTRY, "core.import", "import.batch", 1, None, {"state": "held"})
    for system, kind in (("core.import", "visit.create"), ("core.import", "importer"),
                         ("core.suggestions", "import.batch"), ("core.unknown", "import.batch"), ("core.import", None)):
        with pytest.raises(ValueError, match="unknown_system_actor"), homecare_store.transaction(db):
            homecare_store.system_audit(db, REGISTRY, system, kind, 1, None, {})
    assert [tuple(row) for row in db.execute("SELECT system_code,kind FROM audit_events")] == \
        [("core.import", "import.batch")]
    with pytest.raises(ValueError, match="may write nothing"):
        homecare_modules.Module("nursing", "合成職種", system_actors={"nursing.job": homecare_modules.SystemActor("合成", ())})


@pytest.mark.parametrize("first_day", [-1, 7, "6", True])
def test_a_module_week_starts_on_a_weekday(first_day):
    with pytest.raises(ValueError, match="starts on no weekday"):
        homecare_modules.Module("synthetic", "合成", week_first_day=first_day)


def test_a_staff_audit_row_never_carries_a_system_code(db):
    me = first_staff(db)
    for actor in ("core.import", None, True, 1.0):
        with pytest.raises(ValueError, match="actor_required"), homecare_store.transaction(db):
            homecare_store.audit(db, actor, "patient.update", 1, None, {})
    before = db.execute("SELECT count(*) FROM audit_events").fetchone()[0]
    with pytest.raises(ValueError, match="actor_required"):
        homecare_api.write(db, "patient.create", {"actor": "core.import", "values": {"name": "合成 花子"}},
                           registry=REGISTRY, allowed=None, mcs_patients=set())
    assert db.execute("SELECT count(*) FROM audit_events").fetchone()[0] == before
    assert db.execute("SELECT count(*) FROM audit_events WHERE system_code IS NOT NULL").fetchone()[0] == 0
    assert db.execute("SELECT actor_staff_id FROM audit_events").fetchone()[0] == me["staff_id"]


def test_the_system_audit_columns_arrive_on_a_ledger_at_0006_and_keep_its_rows(tmp_path):
    partial = tmp_path / "core-0006"
    partial.mkdir()
    for source in sorted(homecare_modules.CORE.migrations.glob("*.sql"))[:6]:
        shutil.copy(source, partial / source.name)
    path = tmp_path / "homecare.db"
    old = homecare_store.connect(path, [homecare_modules.Module("core", "共通", partial)])
    assert "system_code" not in {row[1] for row in old.execute("PRAGMA table_info(audit_events)")}
    old.execute("INSERT INTO staff(name,admin,active,version,created_at,updated_at) VALUES('合成 太郎',1,1,1,0,0)")
    old.execute("INSERT INTO audit_events(at,actor_staff_id,kind,entity_id,before_json,after_json) "
                "VALUES(1,1,'staff.create',1,NULL,'{}')")
    old.close()
    db = homecare_store.connect(path, REGISTRY.modules)
    try:
        assert [tuple(row) for row in db.execute(
            "SELECT actor_staff_id,kind,system_code,source_json FROM audit_events")] == [(1, "staff.create", None, None)]
        assert db.execute("SELECT 1 FROM schema_migrations WHERE module='core' AND number=7").fetchone() is not None
    finally:
        db.close()
    # The older code (core up to 0006) then refuses the ledger instead of writing to it.
    with pytest.raises(RuntimeError, match="newer"):
        homecare_store.connect(path, [homecare_modules.Module("core", "共通", partial)])


def test_a_wal_migration_forward_still_reaches_the_old_runner_refusal(tmp_path):
    """A resident server holds its ledger open while a newer process migrates it forward: the
    write lands in the WAL sidecar and the main file keeps its stamp, so a content key without
    the sidecar would let the old process skip the "newer than this code" refusal forever."""
    partial = tmp_path / "core-0006"
    partial.mkdir()
    for source in sorted(homecare_modules.CORE.migrations.glob("*.sql"))[:6]:
        shutil.copy(source, partial / source.name)
    old_modules = [homecare_modules.Module("core", "共通", partial)]
    path = tmp_path / "homecare.db"
    # The long-running old server: it migrated the ledger itself and keeps a connection open,
    # so the newer process's close never checkpoints the WAL back into the main file.
    runner = homecare_store.connect(path, old_modules)
    newer = None
    try:
        # The newer process migrates and stays up: its writes sit in the WAL sidecar it keeps
        # open, exactly the overlap a rolling upgrade or a newer batch job produces.
        newer = homecare_store.connect(path, REGISTRY.modules)
        assert (tmp_path / "homecare.db-wal").exists()
        with pytest.raises(RuntimeError, match="newer"):
            homecare_store.connect(path, old_modules)
    finally:
        if newer is not None:
            newer.close()
        runner.close()


# --- inner (_tx) functions make the input checks themselves -------------------------------------------------------

def test_inner_record_functions_check_their_input(db):
    me = first_staff(db)
    row = patient(db, me["staff_id"])
    with homecare_store.transaction(db):
        for bad in (None, ["name"], "合成"):
            with pytest.raises(records.InvalidFields):
                records.create_tx(db, "patient", bad, actor=me["staff_id"], registry=REGISTRY)
            with pytest.raises(records.InvalidFields):
                records.update_tx(db, "patient", row["patient_id"], bad, expected_version=1, actor=me["staff_id"],
                                  registry=REGISTRY)
        for version in (True, "1", 1.0, None):
            with pytest.raises(records.InvalidFields):
                records.update_tx(db, "patient", row["patient_id"], {"note": "合成"}, expected_version=version,
                                  actor=me["staff_id"], registry=REGISTRY)
        created = records.create_tx(db, "patient", {"name": "合成 次郎", "phone": "000-0000-0000"}, actor=me["staff_id"], registry=REGISTRY)
        updated = records.update_tx(db, "patient", created["patient_id"], {"name": "合成 三郎"}, expected_version=1,
                                    actor=me["staff_id"], registry=REGISTRY)
    assert updated["name"] == "合成 三郎" and updated["version"] == 2
    with pytest.raises(RuntimeError, match="outside transaction"):
        records.create_tx(db, "patient", {"name": "合成"}, actor=me["staff_id"], registry=REGISTRY)


def test_inner_prescription_functions_check_their_input_and_keep_the_patient(db):
    me = first_staff(db)
    one, other = patient(db, me["staff_id"]), patient(db, me["staff_id"])
    values = {"patient_id": one["patient_id"], "issued_on": "2026-11-20",
              "lines": [rx_line("合成錠A", days=7, code_system="yj", drug_code="9999999Z1001")]}
    with homecare_store.transaction(db):
        with pytest.raises(records.InvalidFields):
            prescriptions.create_tx(db, ["合成"], actor=me["staff_id"])
        rx = prescriptions.create_tx(db, values, actor=me["staff_id"])
        for bad, version in (({"patient_id": other["patient_id"]}, 1), ({"note": "合成"}, True),
                             ({"note": "合成"}, "1"), ("合成", 1)):
            with pytest.raises(records.InvalidFields):
                prescriptions.update_tx(db, rx["prescription_id"], bad, expected_version=version, actor=me["staff_id"])
        kept = prescriptions.update_tx(db, rx["prescription_id"], {"note": "合成"}, expected_version=1,
                                       actor=me["staff_id"])
    assert kept["patient_id"] == one["patient_id"] and kept["note"] == "合成" and kept["version"] == 2


def test_inner_team_functions_check_their_input(db):
    me = first_staff(db)
    row, role = patient(db, me["staff_id"]), "pharmacy.primary_pharmacist"
    with homecare_store.transaction(db):
        for bad_role, seen in ((role, None), (role, (1,)), (role, ["1"]), (role, [True]), (["x"], [])):
            with pytest.raises(ValueError, match="bad_request"):
                team.assign_tx(db, REGISTRY, row["patient_id"], me["staff_id"], bad_role,
                               expected_assignments=seen, actor=me["staff_id"])
        assignment = team.assign_tx(db, REGISTRY, row["patient_id"], me["staff_id"], role,
                                    expected_assignments=[], actor=me["staff_id"])
        with pytest.raises(ValueError, match="actor_required"):
            team.end_tx(db, REGISTRY, assignment, actor="core.import")
        team.end_tx(db, REGISTRY, assignment, actor=me["staff_id"])
    assert team.current(db, row["patient_id"]) == []


# --- how the office report sorts a module's visits (#1180) -------------------------------------------------------

@pytest.mark.parametrize("slots, message", [
    ({"regular_kinds": ("nursing.unknown",)}, "does not declare"),
    ({"record_kinds": ("nursing.unknown",)}, "does not declare"),
    ({"regular_kinds": ("nursing.visit",), "urgent_kinds": ("nursing.visit",)}, "both regular and urgent"),
    ({"visit_counting": {"clinic.weekly": ("nursing.visit",)}}, "outside its namespace"),
    ({"visit_counting": {"nursing.weekly": ("nursing.visit", "clinic.visit")}}, "does not declare"),
    ({"visit_counting": {"nursing.monthly": ("nursing.unknown",)}}, "does not declare"),
])
def test_visit_classes_name_declared_kinds_and_never_overlap(slots, message):
    with pytest.raises(ValueError, match=message):
        homecare_modules.Module("nursing", "合成職種", visit_kinds={"nursing.visit": "合成の訪問"}, **slots)


# --- shared qualifications (#1189) and declared tallies (#1187) ---------------------------------------------------

def test_pharmacy_alone_offers_the_same_qualifications_as_before():
    described = REGISTRY.describe()
    assert described["qualifications"] == {"core.clerk": "事務", "core.other": "その他", "pharmacy.pharmacist": "薬剤師"}
    # 同梱だが無効な clinic の共有資格は選べない一方、保存済みの記録の表示のためラベルは残る（#2007）
    assert described["qualification_labels"] == {**described["qualifications"], "core.physician": "医師", "core.nurse": "看護師"}
    assert REGISTRY.module("pharmacy").visit_limits == {}


def _shared(name, **slots):
    return homecare_modules.Module(name, "合成職種", shared_qualifications=("core.nurse",), **slots)


def test_a_shared_qualification_is_offered_once_and_only_while_a_module_uses_it():
    both = homecare_modules.Registry([_shared("nursing"), _shared("clinic")])
    assert list(both.qualifications) == ["core.clerk", "core.other", "core.nurse"]
    disabled = homecare_modules.Registry([], bundled=[_shared("nursing")])
    assert "core.nurse" not in disabled.qualifications
    assert disabled.describe()["qualification_labels"]["core.nurse"] == "看護師"


def test_a_stored_visit_kind_is_named_even_when_it_cannot_be_chosen():
    nursing = homecare_modules.Module("nursing", "合成職種", visit_kinds={"nursing.visit": "合成の訪問"})
    disabled = homecare_modules.Registry([], bundled=[nursing])
    assert [disabled.visit_kind_label(kind) for kind in ("nursing.visit", "core.other", "gone.visit")] == [
        "合成の訪問", "その他の訪問", "訪問"]  # 同梱にも宣言のない種類は、内部の符号を出さない
    assert list(disabled.describe()["visit_kinds"]) == ["core.other"]
    assert disabled.describe()["visit_kind_labels"]["nursing.visit"] == "合成の訪問"
    assert "visit_kind_labels" not in homecare_modules.Registry([nursing], bundled=[nursing]).describe()


@pytest.mark.parametrize("codes", [("core.unknown",), ("core.clerk",), ("nursing.nurse",), "core.nurse"])
def test_only_a_listed_shared_qualification_can_be_declared(codes):
    with pytest.raises(ValueError, match="unknown shared qualification"):
        homecare_modules.Module("nursing", "合成職種", shared_qualifications=codes)


def test_a_module_requires_only_the_qualifications_it_employs():
    kind = {"visit_kinds": {"clinic.visit": "合成の訪問"}}
    for code in ("core.nurse", "nursing.aide"):  # shared but undeclared here; another module's own
        clinic = homecare_modules.Module("clinic", "合成職種", done_requires={"clinic.visit": (code,)}, **kind)
        with pytest.raises(ValueError, match="unknown qualification"):
            homecare_modules.Registry([_shared("nursing", qualifications={"nursing.aide": "合成補助"}), clinic])
    homecare_modules.Registry([_shared("clinic", done_requires={"clinic.visit": ("core.nurse", "core.clerk")}, **kind)])


def test_two_modules_cannot_register_the_same_qualification_under_their_own_codes():
    modules = [homecare_modules.Module(name, "合成職種", qualifications={f"{name}.nurse": "合成看護職"})
               for name in ("nursing", "clinic")]
    with pytest.raises(ValueError, match="same label"):
        homecare_modules.Registry(modules)
    with pytest.raises(ValueError, match="same label"):
        homecare_modules.Registry(modules[:1], bundled=modules)


@pytest.mark.parametrize("change", [{"kinds": ()}, {"kinds": "nursing.visit"}, {"label": ""}, {"unit": "hours"},
                                    {"subject": "facility"}, {"period": "year"}, {"limit": 0}, {"limit": True}])
def test_a_malformed_count_rule_is_refused(change):
    with pytest.raises(ValueError, match="malformed count rule"):
        homecare_modules.CountRule(**{"kinds": ("nursing.visit",), "label": "訪問日数", **change})


@pytest.mark.parametrize("code,kinds,rules,message", [
    ("clinic.days", ("nursing.visit",), {}, "outside its namespace"),
    ("nursing.a.b", ("nursing.visit",), {}, "malformed visit limit"),
    ("nursing.days", ("core.other",), {"nursing_days": "合成"}, "does not declare"),
    ("nursing.days", ("nursing.visit",), {}, "check_rules label")])
def test_a_visit_limit_names_its_own_kinds_and_a_labelled_finding(code, kinds, rules, message):
    with pytest.raises(ValueError, match=message):
        homecare_modules.Module("nursing", "合成職種", visit_kinds={"nursing.visit": "合成の訪問"}, check_rules=rules,
                                visit_limits={code: homecare_modules.CountRule(kinds, "訪問日数", limit=3)})


def test_a_staff_weekly_rule_requires_its_declared_counting_group():
    rule = homecare_visit_limits.Rule("staff_weekly", "staff", 40, group="clinic.weekly")
    with pytest.raises(ValueError, match="staff weekly limit without its counting group"):
        homecare_modules.Module("clinic", "診療所", visit_kinds={"clinic.visit": "診療"},
                                visit_counting={"clinic.monthly": ("clinic.visit",)}, visit_limit_rules=(rule,))


# --- core screen text and names do not name a profession (#620) ---------------------------------------------------

_PROFESSION = re.compile(r"薬剤師|薬局")


def test_opening_settings_must_belong_to_the_module_and_be_boolean():
    module = REGISTRY.module("pharmacy")
    for kind, key in (("nursing.note", "pharmacy.report.document_form"),
                      ("pharmacy.visit_report", "pharmacy.report.footer_note"),
                      ("pharmacy.visit_report", "core.audio.recording_enabled")):
        with pytest.raises(ValueError, match="opening setting"):
            replace(module, document_open_settings={kind: key})


PHARMACY_ERRORS = ("prescription_voided", "not_voided", "pharmacist_required", "copy_not_allowed",
                   "source_merged", "episode_exists", "invalid_visit_kind",
                   "billing_on_hold", "visit_settled", "bad_transition", "episode_closed",
                   "supply_adjustment_exists", "already_cancelled", "visit_not_done", "drug_already_linked",
                   "order_exists", "audit_incomplete", "same_person_audit", "cause_already_linked",
                   "residual_duplicate", "residual_recounted", "residual_conflict", "residual_days_unavailable",
                   "office_profile_missing", "report_form_disabled", "report_form_replaced",
                   "scan_unavailable", "scan_image_invalid", "scan_expired", "scan_limit",
                   "scan_timeout", "scan_too_many", "scan_too_large",
                   "read_rows", "read_registered", "unconfirmed_instruction")


@pytest.mark.parametrize("code", PHARMACY_ERRORS)
def test_the_pharmacy_error_codes_reach_the_browser_unchanged_from_the_modules_declaration(db, monkeypatch, code):
    """The codes moved from the core list to the pharmacy declaration (#1025); their strings never change."""
    assert set(PHARMACY_ERRORS) == REGISTRY.module("pharmacy").errors
    assert not set(PHARMACY_ERRORS) & homecare_api.ERRORS

    def refuse(*_args, **_kwargs):
        raise ValueError(code)

    api = REGISTRY.module("pharmacy").api
    monkeypatch.setitem(api.READS["prescriptions"], "handler", refuse)
    monkeypatch.setitem(api.WRITES["prescription.create"], "handler", refuse)
    with pytest.raises(ValueError) as read_refusal:
        homecare_api.read(db, "pharmacy/prescriptions", {}, registry=REGISTRY)
    with pytest.raises(ValueError) as write_refusal:
        homecare_api.write(db, "pharmacy/prescription.create", {}, registry=REGISTRY, allowed=None)
    assert homecare_api.error_body(read_refusal.value) == homecare_api.error_body(write_refusal.value) == {"error": code}


_PHARMACY_MODULE_REF = re.compile(r"\bhc\.modules\s*(?:\?\.)?\s*pharmacy\b")
_PHARMACY_LITERAL = re.compile(r"""["'`]pharmacy(?:[./"'`]|$)|\bpharmacy\b""", re.IGNORECASE)
# Narrow allowlist for legacy/CSS/summary-key compatibility in non-pharmacy*.js files.
# New core JS files must use hc.registerModule / hc.enabledModules / hc.moduleForKind hooks instead.
_CORE_PHARMACY_CODE_ALLOWLIST = frozenset({
    "document_paper.js",    # shared paper CSS class default ("pharmacy-document")
    "homecare_registry.js", # backward-compatible alias showLinkedPharmacyPatient
    "summary.js",           # MCS summary API section tone key ("pharmacy")
})


def test_core_screen_text_and_names_do_not_name_a_profession():
    local_chat_dir = ROOT / "mcs/views/local_chat"
    core_scripts = sorted(p for p in local_chat_dir.glob("*.js") if not p.name.startswith("pharmacy"))
    assert core_scripts, "expected core local_chat scripts"
    text_hits = []
    module_ref_hits = []
    code_hits = []
    for path in core_scripts:
        source = path.read_text(encoding="utf-8")
        for match in re.finditer(r'"((?:[^"\\\n]|\\.)*)"|\'((?:[^\'\\\n]|\\.)*)\'', source):
            literal = match.group(1) if match.group(1) is not None else match.group(2)
            if _PROFESSION.search(literal):
                line = source.count("\n", 0, match.start()) + 1
                text_hits.append(f"{path.name}:{line}: {literal}")
        for line_no, raw in enumerate(source.splitlines(), 1):
            code = re.sub(r"//.*$", "", raw)
            if _PHARMACY_MODULE_REF.search(code):
                module_ref_hits.append(f"{path.name}:{line_no}: {code.strip()}")
            if path.name not in _CORE_PHARMACY_CODE_ALLOWLIST and _PHARMACY_LITERAL.search(code):
                code_hits.append(f"{path.name}:{line_no}: {code.strip()}")
    assert text_hits == [], f"core JS string literals must not name a profession: {text_hits}"
    assert module_ref_hits == [], f"core JS must not reference hc.modules.pharmacy directly: {module_ref_hits}"
    assert code_hits == [], f"core JS must not hardcode pharmacy identifiers/strings: {code_hits}"
    assert not _PROFESSION.search(str(homecare_profile_fields.PAGES))
    api = (ROOT / "mcs/homecare/core/homecare_api.py").read_text(encoding="utf-8")
    routes = re.findall(r'(?:op|route) == "([^"]+)"', api)
    assert routes and [name for name in routes if "pharm" in name] == []
    tables = [name for sql in homecare_modules.CORE.migrations.glob("*.sql")
              for name in re.findall(r"CREATE TABLE (?:IF NOT EXISTS )?(\w+)", sql.read_text(encoding="utf-8"))]
    assert tables and [name for name in tables if "pharm" in name] == []


# --- how long records are kept (#1191) ----------------------------------------------------------------------------

@pytest.mark.parametrize("completed_on,years,until", [
    ("2024-12-20", 2, "2026-12-20"),
    ("2024-12-31", 5, "2029-12-31"),
    ("2024-02-29", 2, "2026-02-28"),  # no February 29 two years later
    ("2024-02-29", 4, "2028-02-29"),
    ("2023-02-28", 1, "2024-02-28"),  # not moved to the 29th
    ("9999-12-31", 2, "9999-12-31"),
])
def test_a_keeping_period_ends_on_the_same_date_years_later(completed_on, years, until):
    assert homecare_retention.retention_until(completed_on, years) == until


YEARS = {"label": "合成の保存期間（年）", "type": "int", "default": None, "nullable": True, "min": 1, "max": 100}


def _keeping(name="nursing", completed_on=lambda db, patient_ids: [], **changes):
    key = f"{name}.keep_years"
    return homecare_modules.Module(name, name, settings={key: {**YEARS, **changes}}, record_retention={
        f"{name}.record": homecare_modules.RecordRetention("合成の記録", key, completed_on)})


@pytest.mark.parametrize("change", [{"type": "bool"}, {"nullable": False}, {"min": 0}, {"max": 101}, {"min": None}])
def test_a_keeping_period_is_a_setting_in_years_that_may_be_unset(change):
    assert _keeping().record_retention
    with pytest.raises(ValueError, match="1 to 100 years"):
        _keeping(**change)


@pytest.mark.parametrize("kind,label,setting,reader,message", [
    ("pharmacy.record", "合成", "nursing.keep_years", list, "namespace"),
    ("nursing.record", "合成", "core.tasks.default_due_days", list, "1 to 100 years"),
    ("nursing.record", "", "nursing.keep_years", list, "malformed"),
    ("nursing.record", "合成", "nursing.keep_years", None, "malformed"),
])
def test_a_record_retention_names_its_own_record_setting_and_reader(kind, label, setting, reader, message):
    with pytest.raises(ValueError, match=message):
        homecare_modules.Module("nursing", "合成職種", settings={"nursing.keep_years": YEARS}, record_retention={
            kind: homecare_modules.RecordRetention(label, setting, reader)})


def test_pharmacy_alone_declares_no_keeping_period(db):
    actor = first_staff(db)["staff_id"]
    row = patient(db, actor)
    assert "record_retention" not in REGISTRY.describe()
    assert homecare_api.read(db, "record-retention", {"patient": str(row["patient_id"])}, registry=REGISTRY) == {"items": []}
