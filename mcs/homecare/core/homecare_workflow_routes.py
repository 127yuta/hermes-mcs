"""利用者ごとの工程（api/hc/patient-workflows・workflow.start・workflow.advance）の handler と登録（#1190）。

資格の要る状態へ変えるときは、homecare_workflows が署名入りのログインと資格を確かめる。
"""
import homecare_registry
import homecare_workflows as workflows
from homecare_records import record_id as _id
from homecare_store import transaction


def read_workflows(db, params, ctx):
    """1人の患者の工程。宣言したモジュールがなければ空。"""
    return {"items": workflows.of_patient(db, ctx.registry, _id(params.get("patient")))}


def write_start(db, body, op, ctx):
    """工程を1回始める。"""
    with transaction(db):
        return {"record": workflows.start_tx(db, ctx.registry, _id(body.get("patient")), body.get("values"),
                                             expected_round=body.get("expected_round"), actor=body.get("actor"))}


def write_advance(db, body, op, ctx):
    """工程を宣言された次の状態へ変える。"""
    with transaction(db):
        return {"record": workflows.advance_tx(db, ctx.registry, _id(body.get("id")), body.get("values"),
                                               expected_version=body.get("expected_version"), actor=body.get("actor"))}


READS = {"patient-workflows": homecare_registry.read(read_workflows, subject="patient")}
WRITES = {
    "workflow.start": homecare_registry.write(write_start, level="nonclinical_write"),
    "workflow.advance": homecare_registry.write(write_advance, level="nonclinical_write",
        row_refs=(("id", "patient_workflows", "workflow_id", False),)),
}
ROW_REFS = homecare_registry.row_references(WRITES)
DIRECT = frozenset({"workflow.start"})
ERRORS = frozenset()
