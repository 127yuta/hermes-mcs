"""The permission matrix (#457): every registered route against every kind of launch. Synthetic temporary ledger only.

The routes come from the registries, so a new route is covered as soon as it is registered.
"""
from __future__ import annotations

from email.message import Message
import io
import json
import sys
from types import CodeType, FunctionType, ModuleType, SimpleNamespace

import pytest

import homecare_api
import homecare_auth
import homecare_files
import homecare_links
import homecare_outputs
import homecare_registry
import homecare_testkit
from homecare_testkit import REGISTRY
import local_chat_files
import local_chat_homecare as hc
import mcs_local_chat as chat

NORMAL = {"staff_id": None, "resident": False, "auth_method": "none"}
PRINT = "pharmacy/drug-timeline.print"
WINDOW = {"from": "2026-09-01", "to": "2026-12-31"}
# launch -> (who acts, whether they signed in, how far that launch may go under the default settings)
LAUNCHES = {
    "normal": ("pharmacist", False, "nonclinical_write"),
    "normal_admin": ("admin", False, "nonclinical_write"),
    "unqualified": ("clerk", True, "clinical_confirm"),
    "qualified": ("pharmacist", True, "clinical_confirm"),
    "admin": ("admin", True, "clinical_confirm"),
}


class World:
    """Three staff members, and two patients whose rooms are 11 and 12."""

    def __init__(self, db):
        self.db = db
        admin = homecare_testkit.first_staff(db, name="合成 管理者", qualifications=[])["staff_id"]
        self.staff = {"admin": admin,
                      "pharmacist": homecare_testkit.staff(db, admin, "合成 薬剤師", ("pharmacy.pharmacist",))["staff_id"],
                      "clerk": homecare_testkit.staff(db, admin)["staff_id"]}
        self.patient, self.other = (homecare_testkit.patient(db, admin, name=name)["patient_id"]
                                    for name in ("合成 花子", "合成 次郎"))
        homecare_links.link(db, self.patient, 11, actor=admin)
        homecare_links.link(db, self.other, 12, actor=admin)

    def context(self, who, signed_in):
        return {"staff_id": self.staff[who], "resident": True, "auth_method": "session"} if signed_in else NORMAL

    def write(self, op, body, who="pharmacist", *, signed_in=True, allowed=None):
        return homecare_api.write(self.db, op, {**body, "actor": self.staff[who]}, registry=REGISTRY, allowed=allowed,
                                  actor_context=self.context(who, signed_in))

    def read(self, route, params, who="pharmacist", *, signed_in=True, allowed=None):
        return homecare_api.read(self.db, route, params, registry=REGISTRY, allowed=allowed,
                                 actor_context=self.context(who, signed_in))

    def change_staff(self, who, values):
        version = self.db.execute("SELECT version FROM staff WHERE staff_id=?", (self.staff[who],)).fetchone()[0]
        self.write("staff.update", {"id": self.staff[who], "expected_version": version, "values": values}, "admin")

    def change_setting(self, key, value, who="admin", **launch):
        return self.write("settings.update", {"reason": "合成の理由", "changes": [
            {"key": key, "value": value, "expected_version": 0}]}, who, **launch)

    def ledger(self):
        tables = [name for (name,) in self.db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND sql NOT LIKE 'CREATE VIRTUAL%'")]
        return {name: [tuple(row) for row in self.db.execute(f'SELECT * FROM "{name}"')] for name in tables}

    def refused(self, code, op, body, who="pharmacist", **launch):
        """Refused with exactly that code, so with no text and no name, and nothing at all was written."""
        before = self.ledger()
        with pytest.raises(ValueError) as error:
            self.write(op, body, who, **launch)
        assert str(error.value) == code
        assert self.ledger() == before


@pytest.fixture
def world(tmp_path):
    db = homecare_testkit.connect(tmp_path / "homecare.db")
    yield World(db)
    db.close()


def declared(kind):
    """Every route of the core and of each module, as ``name -> its registry entry``."""
    found = dict(getattr(homecare_api, kind))
    for module in REGISTRY.modules:
        found |= {f"{module.name}/{name}": entry for name, entry in getattr(module.api, kind, {}).items()}
    return found


@pytest.fixture
def reached(monkeypatch):
    """Replace every handler, so only what stands before it runs; the list collects each arrival."""
    arrivals = []
    for kind in ("READS", "WRITES"):
        for entry in declared(kind).values():
            monkeypatch.setitem(entry, "handler", lambda *args: arrivals.append(args) or {})
    return arrivals


def arrives(reached, call):
    """Whether the call got to its handler, or the code it was refused with."""
    reached.clear()
    try:
        call()
    except ValueError as error:
        assert not reached
        return str(error)
    assert len(reached) == 1
    return True


# ---- every route against every launch ----

@pytest.mark.parametrize("launch", LAUNCHES)
def test_every_write_runs_exactly_up_to_the_bound_of_the_launch(world, reached, launch):
    who, signed_in, bound = LAUNCHES[launch]
    within = homecare_auth.LEVELS[:homecare_auth.LEVELS.index(bound) + 1]
    writes = declared("WRITES")
    assert {op: arrives(reached, lambda op=op: world.write(op, {}, who, signed_in=signed_in)) for op in writes} == {
        op: True if entry["level"] in within else "auth_required" for op, entry in writes.items()}


@pytest.mark.parametrize("launch", LAUNCHES)
@pytest.mark.parametrize("setting", ["read_only", "nonclinical_write"])
def test_every_read_is_open_to_every_launch(world, reached, launch, setting):
    who, signed_in, _bound = LAUNCHES[launch]
    homecare_api.WRITES["settings.update"]["handler"] = homecare_api._write_settings_update
    world.change_setting("core.security.normal_mode_write_level", setting)
    assert {route: arrives(reached, lambda route=route: world.read(route, {}, who, signed_in=signed_in))
            for route in declared("READS")} == dict.fromkeys(declared("READS"), True)


def test_every_read_of_a_patient_outside_the_scope_follows_its_subject(world, reached):
    params = {"patient": str(world.patient)}
    reads = declared("READS")
    assert {route: arrives(reached, lambda route=route: world.read(route, params, allowed={12})) for route in reads} == {
        route: True if entry["subject"] == "self" else "project_not_allowed" for route, entry in reads.items()}


@pytest.mark.parametrize("route", ["stats", "audio-clip", "pharmacy/drug-timeline"])
def test_a_read_that_asks_for_more_is_refused_before_its_handler(world, reached, monkeypatch, route):
    monkeypatch.setitem(declared("READS")[route], "level", "clinical_draft")
    assert arrives(reached, lambda: world.read(route, {}, signed_in=False)) == "auth_required"
    assert arrives(reached, lambda: world.read(route, {})) is True


def test_a_read_that_asks_for_more_cannot_ride_along_with_a_page(world):
    raised = homecare_registry.read(lambda *args: {}, subject="patient", level="clinical_draft")
    with pytest.raises(RuntimeError, match="^invalid_initial_read$"):
        homecare_registry.initial_reads(world.db, None, {"raised": raised}, {"raised": {}})


# ---- what the level leaves to the operation: qualification and administration ----

@pytest.mark.parametrize(("launch", "done_visit", "protected_setting", "new_staff"), [
    ("normal", "auth_required", "admin_required", "admin_required"),
    ("normal_admin", "auth_required", "resident_required", None),
    ("unqualified", "visit_not_qualified", "admin_required", "admin_required"),
    ("qualified", None, "admin_required", "admin_required"),
    ("admin", "visit_not_qualified", None, None),
])
def test_qualification_and_administration_are_asked_for_by_the_operation(world, launch, done_visit, protected_setting,
                                                                       new_staff):
    who, signed_in, _bound = LAUNCHES[launch]
    visit = {"values": {"patient_id": world.patient, "staff_id": world.staff["pharmacist"], "status": "done",
                        "kind": "pharmacy.home_visit", "visit_date": "2026-11-20"}}
    setting = {"reason": "合成の理由", "changes": [
        {"key": "core.security.output_retention_days", "value": 40, "expected_version": 0}]}
    for op, body, code in (("visit.create", visit, done_visit), ("settings.update", setting, protected_setting),
                           ("staff.create", {"values": {"name": "合成 新人"}}, new_staff)):
        if code:
            world.refused(code, op, body, who, signed_in=signed_in)
        else:
            world.write(op, body, who, signed_in=signed_in)


# ---- what the screen was showing is no longer what this person may do ----

@pytest.fixture
def draft(world):
    """A visit record drafted while the pharmacist was qualified: the body the open screen would confirm it with."""
    visit = world.write("visit.create", {"values": {
        "patient_id": world.patient, "staff_id": world.staff["pharmacist"], "kind": "pharmacy.home_visit",
        "visit_date": "2026-11-20", "status": "done"}})["record"]
    record = world.write("pharmacy/visit-record.create", {"choices": {"support": ["family"]}, "values": {
        "visit_id": visit["visit_id"], "patient_id": world.patient, "patient_specific": "合成の確認"}})["record"]
    return {"id": record["record_id"], "expected_version": record["version"]}


def test_a_draft_cannot_be_confirmed_from_the_old_screen_once_the_qualification_is_gone(world, draft):
    world.change_staff("pharmacist", {"qualifications": []})
    world.refused("pharmacist_required", "pharmacy/visit-record.confirm", draft)


def test_a_draft_cannot_be_confirmed_once_the_session_is_gone(world, draft):
    world.refused("auth_required", "pharmacy/visit-record.confirm", draft, signed_in=False)


def test_an_old_screen_cannot_confirm_for_a_patient_the_launch_has_left(world, draft):
    world.refused("project_not_allowed", "pharmacy/visit-record.confirm", draft, allowed={12})
    assert world.write("pharmacy/visit-record.confirm", draft, allowed={11})["record"]["status"] == "confirmed"


@pytest.fixture
def previewed(world):
    """The body that prints the drug timeline the screen has just shown."""
    query = {"patient": str(world.patient), **WINDOW}
    shown = world.read("pharmacy/drug-timeline", query)["timeline"]
    return {**query, "expected_revision": shown["history_revision"]}


def test_a_previewed_sheet_is_not_output_once_the_person_or_the_launch_may_not(world, previewed):
    world.refused("project_not_allowed", PRINT, previewed, allowed={12})
    world.change_setting("core.security.normal_mode_write_level", "read_only")
    world.refused("auth_required", PRINT, previewed, signed_in=False)
    assert world.write(PRINT, previewed)["timeline"]["history_revision"] == previewed["expected_revision"]
    world.change_staff("pharmacist", {"active": False})
    world.refused("actor_required", PRINT, previewed)


# ---- outputs ----

def functions_called(function):
    """The functions of this repository that ``function`` names, directly or through a module it names."""
    names, codes = set(), [function.__code__]
    while codes:
        code = codes.pop()
        names.update(code.co_names)
        codes += [constant for constant in code.co_consts if isinstance(constant, CodeType)]
    found = [function.__globals__.get(name, sys.modules.get(name)) for name in names]
    found += [vars(value).get(name) for value in found if isinstance(value, ModuleType) for name in names]
    return {value for value in found if isinstance(value, FunctionType)}


def records_an_output(handler):
    seen, todo = set(), {handler}
    while todo:
        seen |= todo
        todo = {called for function in todo for called in functions_called(function)} - seen
    return homecare_outputs.record_output in seen


def test_a_route_that_leaves_an_output_record_is_declared_as_an_output():
    """Read from the code, not from a list of names. One handler may serve several ops, so at least one op of a handler
    that reaches ``record_output`` carries the effect. A call made through a table or a method is not followed."""
    routes = [*declared("READS").values(), *declared("WRITES").values()]
    marked = {entry["handler"] for entry in routes if entry["effect"] == "output"}
    assert marked
    assert marked == {handler for handler in {entry["handler"] for entry in routes} if records_an_output(handler)}


def test_a_route_cannot_be_registered_with_an_unknown_level_or_effect():
    with pytest.raises(ValueError, match="unknown route level"):
        homecare_registry.read(print, subject="office", level="clinical")
    with pytest.raises(ValueError, match="unknown route effect"):
        homecare_registry.read(print, subject="office", effect="print")
    with pytest.raises(ValueError, match="unknown route effect"):
        homecare_registry.write(print, level="nonclinical_write", effect="print")


# ---- #457 non-JSON file routes & acceptance synthetic scenarios ----

def _synthetic_jpeg():
    out = bytearray(b"\xff\xd8")
    out += b"\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sos = b"\x01\x01\x00\x00\x3f\x00"
    out += b"\xff\xda" + (len(sos) + 2).to_bytes(2, "big") + sos
    out += b"\x11\x22\xff\xd9"
    return bytes(out)


def _file_handler(ledger_path, staff_id, *, tailnet=True, user=True, body=b"", allowed=None):
    obj = chat.ChatHandler.__new__(chat.ChatHandler)
    obj.server = SimpleNamespace(
        tailnet_host="unit.test.ts.net" if tailnet else None,
        csrf="synthetic-csrf", homecare=str(ledger_path), homecare_registry=REGISTRY, allowed=allowed,
    )
    obj.user = {"staff_id": staff_id} if user else None
    obj.rfile = io.BytesIO(body)
    obj.headers = Message()
    obj.headers["Content-Length"] = str(len(body))
    obj.headers["Content-Type"] = "application/octet-stream"
    obj.headers["Cookie"] = f"{hc.SESSION_COOKIE}=synthetic-browser"
    obj.headers["X-MCS-CSRF"] = hc.browser_csrf("synthetic-csrf", "synthetic-browser", obj.user) or "invalid"
    sent, jsoned, errors = [], [], []
    obj._send = lambda *args, **kw: sent.append(args)
    obj._json = lambda code, payload: jsoned.append((code, payload))
    obj._error = lambda code, text: errors.append((code, text))
    return obj, sent, jsoned, errors


def test_non_json_upload_and_file_enforce_write_level_scope_and_no_leak(world, tmp_path):
    """#457: non-JSON upload/file paths enforce homecare_auth, normal_mode_write_level, scope and leak-free refusal."""
    secret_body = _synthetic_jpeg()
    values = {"patient_id": world.patient, "kind": "document", "title": "合成の患者書類", "taken_on": "2026-11-20"}

    # read_only in normal mode blocks upload_file before any DB or disk write.
    world.change_setting("core.security.normal_mode_write_level", "read_only")
    before = world.ledger()
    with pytest.raises(ValueError) as exc:
        local_chat_files.upload_file(
            world.db, REGISTRY, values, secret_body,
            actor=world.staff["pharmacist"], actor_context=NORMAL, allowed={11},
        )
    assert str(exc.value) == "auth_required"
    assert world.ledger() == before
    assert not homecare_files.of_patient(world.db, world.patient)

    # Out-of-scope patient is refused with project_not_allowed and leaves no DB/disk record or patient name.
    before = world.ledger()
    with pytest.raises(ValueError) as exc:
        local_chat_files.upload_file(
            world.db, REGISTRY, values, secret_body,
            actor=world.staff["pharmacist"], actor_context=world.context("pharmacist", True), allowed={12},
        )
    assert str(exc.value) == "project_not_allowed"
    assert "合成 花子" not in str(exc.value) and "合成 次郎" not in str(exc.value)
    assert world.ledger() == before

    # In-scope signed-in upload succeeds; serve_file hides out-of-scope id as not_found with no bytes/audit written.
    saved = local_chat_files.upload_file(
        world.db, REGISTRY, values, secret_body,
        actor=world.staff["pharmacist"], actor_context=world.context("pharmacist", True), allowed={11},
    )
    file_id = saved["file_id"]
    before_serve = world.ledger()
    with pytest.raises(ValueError) as exc:
        local_chat_files.serve_file(
            world.db, REGISTRY, file_id,
            actor=world.staff["pharmacist"], actor_context=world.context("pharmacist", True), allowed={12},
        )
    assert str(exc.value) == "not_found"
    assert "合成 花子" not in str(exc.value) and "合成 次郎" not in str(exc.value)
    assert world.ledger() == before_serve

    # Elevated required_level under read_only normal launch refuses serve_file without recording file.view.
    with pytest.raises(ValueError) as exc:
        local_chat_files.serve_file(
            world.db, REGISTRY, file_id,
            actor=world.staff["pharmacist"], actor_context=NORMAL, allowed={11}, required_level="clinical_draft",
        )
    assert str(exc.value) == "auth_required"
    assert world.ledger() == before_serve

    # HTTP handler level: local_chat_files.file refuses normal launch (404), unauthenticated (403),
    # and out-of-scope patient (400 not_found, zero bytes, zero patient name), then serves in-scope.
    ledger_path = tmp_path / "homecare.db"
    obj, sent, jsoned, errors = _file_handler(ledger_path, world.staff["pharmacist"], tailnet=False)
    local_chat_files.file(obj, f"id={file_id}")
    assert sent == [(404,)] and not jsoned and not errors

    obj, sent, jsoned, errors = _file_handler(ledger_path, world.staff["pharmacist"], user=False)
    local_chat_files.file(obj, f"id={file_id}")
    assert sent == [(403,)] and not jsoned and not errors

    obj, sent, jsoned, errors = _file_handler(ledger_path, world.staff["pharmacist"], allowed={12})
    local_chat_files.file(obj, f"id={file_id}")
    assert not sent and not errors and jsoned == [(400, {"error": "not_found"})]

    obj, sent, jsoned, errors = _file_handler(ledger_path, world.staff["pharmacist"], allowed={11})
    local_chat_files.file(obj, f"id={file_id}")
    assert not errors and not jsoned and sent[0][0] == 200 and sent[0][1].startswith(b"\xff\xd8")


def test_acceptance_refusals_never_leak_body_or_other_patient_and_leave_no_writes(world, tmp_path):
    """#457 acceptance: revocation re-display, stale-screen confirm, patient switch and output permission change."""
    secret_note = "合成の秘密所見テキスト999"
    visit = world.write("visit.create", {"values": {
        "patient_id": world.patient, "staff_id": world.staff["pharmacist"], "kind": "pharmacy.home_visit",
        "visit_date": "2026-11-20", "status": "done"}})["record"]
    record = world.write("pharmacy/visit-record.create", {"choices": {"support": ["family"]}, "values": {
        "visit_id": visit["visit_id"], "patient_id": world.patient, "patient_specific": secret_note}})["record"]
    confirm_body = {"id": record["record_id"], "expected_version": record["version"]}
    timeline_query = {"patient": str(world.patient), **WINDOW}
    shown = world.read("pharmacy/drug-timeline", timeline_query)["timeline"]
    print_body = {**timeline_query, "expected_revision": shown["history_revision"]}

    def assert_clean_refusal(code, call):
        before = world.ledger()
        with pytest.raises(ValueError) as exc:
            call()
        message = str(exc.value)
        assert message == code
        body = json.dumps(homecare_api.error_body(exc.value), ensure_ascii=False)
        for forbidden in (secret_note, "合成 花子", "合成 次郎"):
            assert forbidden not in message and forbidden not in body
        assert world.ledger() == before

    # 1. Qualification revoked -> re-display reflects loss of qualification, stale-screen confirm is refused cleanly.
    world.change_staff("pharmacist", {"qualifications": []})
    staff_rows = {row["staff_id"]: row for row in world.read("staff", {})["items"]}
    assert staff_rows[world.staff["pharmacist"]]["qualifications"] == []
    assert_clean_refusal("pharmacist_required",
                         lambda: world.write("pharmacy/visit-record.confirm", confirm_body))

    # Restore qualification for the patient-switch and output-permission-change checks.
    world.change_staff("pharmacist", {"qualifications": ["pharmacy.pharmacist"]})

    # 2. Switch launch scope to another patient (room 12 = 合成 次郎): stale confirm, read, and file upload are refused.
    assert_clean_refusal("project_not_allowed",
                         lambda: world.write("pharmacy/visit-record.confirm", confirm_body, allowed={12}))
    assert_clean_refusal("project_not_allowed",
                         lambda: world.read("pharmacy/drug-timeline", timeline_query, allowed={12}))
    ledger_path = tmp_path / "homecare.db"
    wire = json.dumps({"patient_id": world.patient, "kind": "document", "title": secret_note,
                       "taken_on": "2026-11-20"}, ensure_ascii=False).encode() + b"\n" + _synthetic_jpeg()
    before_upload = world.ledger()
    obj, sent, jsoned, errors = _file_handler(ledger_path, world.staff["pharmacist"], body=wire, allowed={12})
    local_chat_files.upload(obj, "")
    assert not sent and not errors and jsoned == [(400, {"error": "project_not_allowed"})]
    assert secret_note not in json.dumps(jsoned, ensure_ascii=False)
    assert "合成 花子" not in json.dumps(jsoned, ensure_ascii=False)
    assert world.ledger() == before_upload

    # 3. Permission changes at output time: read_only in normal mode, scope switch, and staff deactivation.
    world.change_setting("core.security.normal_mode_write_level", "read_only")
    assert_clean_refusal("auth_required",
                         lambda: world.write(PRINT, print_body, signed_in=False))
    assert_clean_refusal("project_not_allowed",
                         lambda: world.write(PRINT, print_body, allowed={12}))
    world.change_staff("pharmacist", {"active": False})
    assert_clean_refusal("actor_required",
                         lambda: world.write(PRINT, print_body))
    assert world.db.execute("SELECT count(*) FROM output_events").fetchone()[0] == 0
