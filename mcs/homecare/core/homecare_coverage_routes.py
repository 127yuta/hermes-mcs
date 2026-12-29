"""患者の保険の別（api/hc/coverages・coverage-on・coverage.*）の handler と登録（#1186）。"""
import homecare_coverages as coverages
import homecare_registry
from homecare_records import calendar_date, record_id as _id


def read_coverages(db, params, ctx):
    """1人の患者の保険の期間と、登録に使う選択肢。pending は、以前の表の行をまだ写していないことを表す。"""
    return {"items": coverages.for_patient(db, _id(params.get("patient"))), "pending": coverages.migration_pending(db),
            "kinds": coverages.KINDS, "methods": coverages.METHODS, "care_levels": list(coverages.CARE_LEVELS)}


def read_coverage_on(db, params, ctx):
    """その日の保険の別。登録がなければ None。"""
    patient, day = _id(params.get("patient")), params.get("date")
    if not calendar_date(day):
        raise ValueError("bad_request")
    return {"coverage": coverages.on_day(db, patient, day), "pending": coverages.migration_pending(db)}


def write_create(db, body, op, ctx):
    """保険の期間を1件登録する。"""
    return {"record": coverages.create(db, body.get("values"), actor=body.get("actor"))}


def write_update(db, body, op, ctx):
    """保険の期間を1件直す。終わりの日を入れると、その期間が終わる。"""
    return {"record": coverages.update(db, _id(body.get("id")), body.get("values"),
                                       expected_version=body.get("expected_version"), actor=body.get("actor"))}


READS = {"coverages": homecare_registry.read(read_coverages, subject="patient"),
         "coverage-on": homecare_registry.read(read_coverage_on, subject="patient")}
WRITES = {"coverage.create": homecare_registry.write(write_create, level="nonclinical_write"),
          "coverage.update": homecare_registry.write(write_update, level="nonclinical_write",
              row_refs=(("id", "patient_coverages", "coverage_id", False),))}
ROW_REFS = homecare_registry.row_references(WRITES)
DIRECT = frozenset({"coverage.create"})
ERRORS = frozenset({"coverage_overlap", "coverage_migration_pending"})
