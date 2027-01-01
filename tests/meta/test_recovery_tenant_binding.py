"""The shared tenant-binding acceptance examples (#2018) against the standalone recovery.

The recovery tool runs without the application, so this suite builds the marker rows with bare SQL;
the verdicts must match tests/fixtures/tenant_binding_cases.json exactly as the runtime suite does."""
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from ops_testkit import _load

CASES = json.loads((Path(__file__).resolve().parents[1] / "fixtures/tenant_binding_cases.json").read_text())
TENANTS = CASES["tenants"]

SCHEMA = {
    "ledger": "CREATE TABLE artifacts(kind TEXT, content TEXT, created_at REAL, project_id INTEGER,"
              " message_id INTEGER, model TEXT, meta TEXT)",
    "homecare": "CREATE TABLE homecare_settings(key TEXT, module TEXT, value_json TEXT, version INTEGER,"
                " updated_by INTEGER, updated_at REAL, created_at REAL)",
}


def _document(case):
    mark = case["mark"]
    if mark is None:
        return None
    if mark == "not_json":
        return "not-json"
    if mark == "json_list":
        return "[]"
    if mark == "duplicate_industry":
        return '{"industry":"pharmacy","tenant_id":"%s","industry":"clinic"}' % TENANTS[case["record"]["tenant"]]
    obj = {}
    if "industry" in mark:
        obj["industry"] = mark["industry"]
    if "tenant" in mark:
        tenant = mark["tenant"]
        if tenant in TENANTS:
            tenant = TENANTS[tenant]
        elif tenant == "first_upper":
            tenant = TENANTS["first"].upper()
        obj["tenant_id"] = tenant
    for key in sorted(set(mark) - {"industry", "tenant"}):
        obj[key] = mark[key]
    return json.dumps(obj, separators=(",", ":"))


def _marked(db, kind, document):
    if document is None:
        return
    now = 1700000000
    if kind == "ledger":
        db.execute("INSERT INTO artifacts(kind,content,created_at) VALUES('tenant_binding_v1',?,?)", (document, now))
    else:
        db.execute("INSERT INTO homecare_settings(key,module,value_json,version,updated_at,created_at) "
                   "VALUES('internal.tenant_binding_v1','internal',?,1,?,?)", (document, now, now))


@pytest.fixture(params=["ledger", "homecare"])
def kind(request):
    return request.param


@pytest.mark.parametrize("case", CASES["cases"], ids=lambda case: case["name"])
def test_shared_acceptance_example(case, kind):
    recovery = _load()
    database = recovery.mcs_recovery_database
    record = case["record"]
    pair = None if record is None else (record["profession"], TENANTS[record["tenant"]])
    database.configure(None, lambda: pair, recovery._strict_json)
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        db.execute(SCHEMA[kind])
        _marked(db, kind, _document(case))
        try:
            database._verify_restore_tenant(db, kind)
            verdict = "accept"
        except OSError:
            verdict = "reject"
    assert verdict == case["verdict"]


def test_no_occupation_name_remains_in_recovery():
    """Adding an occupation must never edit recovery: no comparison pins one (#2018 exit condition)."""
    root = Path(__file__).resolve().parents[2]
    for name in ("mcs_recover.py", "mcs_recovery_database.py"):
        text = (root / "deployment" / "recovery" / name).read_text()
        for occupation in ("pharmacy", "clinic", "nursing"):
            assert f'"{occupation}"' not in text and f"'{occupation}'" not in text, (name, occupation)
