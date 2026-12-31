"""Shared synthetic occupation, database migration and catalog probes for module contract tests."""
from types import SimpleNamespace

import homecare_api
import homecare_catalog
import homecare_modules
import homecare_records as records
import homecare_registry
import homecare_schema_contract as contract
import pharmacy_module


def all_modules():
    """Test every occupation shipped with this build, including ones disabled by default."""
    return homecare_catalog.registry(list(homecare_catalog.AVAILABLE))


def route_tables(registry):
    """Route prefixes and API objects in the same order as the enabled modules."""
    yield "", homecare_api
    for module in registry.modules[1:]:
        if module.api is not None:
            yield module.name + "/", module.api


NURSING_SQL = """-- The synthetic module's one table: a mutable root satisfying the schema contract without exemptions.
CREATE TABLE nursing_case_notes (
  note_id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  note TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 500),
  version INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX nursing_case_notes_patient ON nursing_case_notes(patient_id);
"""


def nursing_module(folder=None):
    """The synthetic second module: one qualification, one role, one visit kind, one table, a minimal api."""
    def read(db, route, params, **context):
        if route == "ping":
            return {"synthetic": "pong"}
        if route in ("refuse", "leak"):
            raise ValueError("nursing_synthetic_refusal" if route == "refuse" else "nursing_undeclared_refusal")
        raise ValueError("bad_request")

    def write(db, op, body, **context):
        if op == "ping":
            return context["actor"], context["staff_id"], context["allowed"]
        raise ValueError("bad_request")

    def sheet(db, patient_id):
        return {"synthetic": True}

    api = SimpleNamespace(read=read, write=write, sheet=sheet,
                          WRITES={"ping": homecare_registry.write(write, level="nonclinical_write")})

    return homecare_modules.Module(
        "nursing", "合成職種",
        migrations=folder,
        qualifications={"nursing.nurse": "合成看護職"},
        roles={"nursing.lead": homecare_modules.Role("合成リーダー", ("nursing.nurse",))},
        visit_kinds={"nursing.home_visit": "合成の訪問"},
        done_requires={"nursing.home_visit": ("nursing.nurse",)},
        event_kinds={"nursing.station_shift": "合成勤務"},
        meeting_kinds={"nursing.service_meeting": "合成の会議"},
        tables={"nursing_case_notes": contract.Table(contract.MUTABLE_ROOT, audit="audited as nursing.case_note.*")},
        settings={"nursing.notes.max_per_visit": {"label": "合成の上限", "type": "int", "default": 3, "min": 1,
                                                  "max": 9, "admin_only": True, "implemented": True}},
        errors=frozenset({"nursing_synthetic_refusal"}),
        api=api)


def nursing_migrations(tmp_path):
    """A one-migration folder for the synthetic module, numbered from 0001 without gaps."""
    folder = tmp_path / "nursing_migrations"
    folder.mkdir(exist_ok=True)
    (folder / "0001_case_notes.sql").write_text(NURSING_SQL, encoding="utf-8")
    return folder


def composed(folder=None):
    """A synthetic registry with the core, pharmacy and nursing, in that order."""
    return homecare_modules.Registry([pharmacy_module.MODULE, nursing_module(folder)])


def first_staff(db, registry, codes, name):
    """One staff row; the first in a ledger needs no actor and becomes the administrator, the rest are its work."""
    count = db.execute("SELECT count(*) FROM staff").fetchone()[0]
    actor = db.execute("SELECT staff_id FROM staff ORDER BY staff_id LIMIT 1").fetchone()[0] if count else None
    return records.create(db, "staff", {"name": name, "qualifications": list(codes)}, actor=actor, registry=registry)


def patient(db, registry, actor):
    return records.create(db, "patient", {"name": "合成 花子", "kana": "ゴウセイ ハナコ", "phone": "000-0000-0000"},
                          actor=actor, registry=registry)
