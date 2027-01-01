"""訪問診療モジュールの経路と寄与（#2008）。段階1の登録に続き、月の実績の投影と連絡先の候補、
予定チェックへのずれの確認を載せる。取込み（importer）は段階1では持たない。"""
import homecare_links
import homecare_records as records
import homecare_registry
import homecare_scope
import clinic_monthly
import clinic_oncall


def _read_monthly(db, params, ctx):
    month = params.get("month", "")
    if not records.calendar_month(month):
        raise records.InvalidFields(["month"])
    start, end = records.month_bounds(month)
    ids = clinic_monthly.patient_ids_with_activity(db, start, end)
    if params.get("patient"):
        try:
            one = int(params["patient"])
        except (TypeError, ValueError):
            raise records.InvalidFields(["patient"]) from None
        ids = [one] if one in ids or db.execute("SELECT 1 FROM patients WHERE patient_id=?", (one,)).fetchone() else []
    scoped = homecare_links.in_scope_patient_ids(db, ctx.allowed)
    if scoped is not None:
        ids = [patient_id for patient_id in ids if patient_id in scoped]
    return clinic_monthly.projection(db, ids, month)


def _read_oncall(db, params, ctx):
    try:
        patient_id = int(params.get("patient", ""))
    except (TypeError, ValueError):
        raise records.InvalidFields(["patient"]) from None
    homecare_links.require_patient_scope(db, patient_id, ctx.allowed)
    at = params.get("at") or clinic_oncall.now_stamp()
    return clinic_oncall.resolve(db, patient_id, at, ctx.registry)


READS = {
    "monthly": homecare_registry.read(_read_monthly, subject="office"),
    "oncall": homecare_registry.read(_read_oncall, subject="patient"),
}
WRITES = {}
ROUTES = homecare_registry.ModuleRoutes(READS, WRITES)


def read(db, route, params, *, registry=None, mcs_patients=None, allowed=None, actor_context=None,
         care_events=None):
    """GET api/hc/clinic/<route>; one registry entry per route."""
    return homecare_scope.read_module(ROUTES, db, route, params, registry=registry, mcs_patients=mcs_patients,
                                      allowed=allowed, actor_context=actor_context, care_events=care_events)


def write(db, op, body, *, actor, registry=None, staff_id=None, allowed=None, actor_context=None, care_events=None):
    """POST api/hc/clinic/<op>; no write operations yet — the stage-2 surface is read-only."""
    return homecare_scope.write_module(ROUTES, db, op, body, actor=actor, registry=registry, staff_id=staff_id,
                                       allowed=allowed, actor_context=actor_context, care_events=care_events)


def schedule_checks(db, registry, start, end):
    """合意した計画（有効な定期の系列）からのずれだけを出す。固定の回数や算定の可否は判定しない。"""
    import clinic_module
    return clinic_monthly.deviations(db, clinic_module.MODULE.week_first_day, start, end)
