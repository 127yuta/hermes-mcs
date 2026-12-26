"""記録の保存期間の読取り（api/hc/record-retention）の handler と登録（#1191）。

表示だけで、書込みと削除の経路は持たない。登録は homecare_routes_extensions が homecare_api の表へ合流させる（#1198）。
"""
import homecare_registry
import homecare_retention
from homecare_records import record_id as _id


def read_retention(db, params, ctx):
    return {"items": homecare_retention.of_patient(db, ctx.registry, _id(params.get("patient")))}


READS = {"record-retention": homecare_registry.read(read_retention, subject="patient")}
WRITES = {}
ROW_REFS = {}
DIRECT = frozenset()
ERRORS = frozenset()
