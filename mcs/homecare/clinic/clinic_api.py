"""訪問診療モジュールの経路と寄与（#2008）。段階1の登録に続き、月の実績の投影と連絡先の候補、
予定チェックへのずれの確認を載せる。取込み（importer）は段階1では持たない。"""
import homecare_links
import homecare_records as records
import homecare_registry
import homecare_scope
import homecare_write_requests
from homecare_store import transaction

import clinic_notices
import clinic_orders
import clinic_requests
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


def _read_orders(db, params, ctx):
    patient = params.get("patient")
    patient_id = None
    if patient:
        try:
            patient_id = int(patient)
        except (TypeError, ValueError):
            raise records.InvalidFields(["patient"]) from None
        homecare_links.require_patient_scope(db, patient_id, ctx.allowed)
    items = clinic_orders.list_orders(db, patient_id=patient_id)
    scoped = homecare_links.in_scope_patient_ids(db, ctx.allowed)
    if scoped is not None:
        items = [item for item in items if item["patient_id"] in scoped]
    return {"items": items}


def _read_order(db, params, ctx):
    try:
        series_id = int(params.get("series", ""))
    except (TypeError, ValueError):
        raise records.InvalidFields(["series"]) from None
    item = clinic_orders.detail(db, series_id)
    homecare_links.require_patient_scope(db, item["patient_id"], ctx.allowed)
    return {"item": item}


def _write_order_register(db, body, op, ctx):
    actor = body.get("actor")
    with transaction(db):
        return homecare_write_requests.once(
            db, "clinic/" + op, {**body, "actor": actor},
            lambda clean: {"record": clinic_orders.register_tx(db, ctx.registry, clean.get("values"), actor=actor)},
            staff_id=actor, allowed=ctx.allowed, registry=ctx.registry)


def _write_order_confirm(db, body, op, ctx):
    actor = body.get("actor")
    with transaction(db):
        return {"record": clinic_orders.confirm_tx(db, ctx.registry, _series_of(body), _version_of(body), actor=actor)}


def _write_order_cancel(db, body, op, ctx):
    actor = body.get("actor")
    with transaction(db):
        return {"record": clinic_orders.cancel_tx(db, ctx.registry, _series_of(body), _version_of(body),
                                                  body.get("cancel_reason"), actor=actor)}


def _series_of(body):
    try:
        return int(body.get("series"))
    except (TypeError, ValueError):
        raise records.InvalidFields(["series"]) from None


def _version_of(body):
    try:
        return int(body.get("version_no"))
    except (TypeError, ValueError):
        raise records.InvalidFields(["version_no"]) from None


def _read_notices(db, params, ctx):
    patient = params.get("patient")
    patient_id = None
    if patient:
        try:
            patient_id = int(patient)
        except (TypeError, ValueError):
            raise records.InvalidFields(["patient"]) from None
        homecare_links.require_patient_scope(db, patient_id, ctx.allowed)
    series = params.get("series")
    series_id = None
    if series:
        try:
            series_id = int(series)
        except (TypeError, ValueError):
            raise records.InvalidFields(["series"]) from None
    rows = clinic_notices.list_notices(db, patient_id=patient_id, series_id=series_id,
                                       open_only=params.get("open") == "1")
    scoped = homecare_links.in_scope_patient_ids(db, ctx.allowed)
    if scoped is not None:
        rows = [row for row in rows if row["patient_id"] in scoped]
    return {"items": rows}


def _read_notice(db, params, ctx):
    try:
        notice_id = int(params.get("id", ""))
    except (TypeError, ValueError):
        raise records.InvalidFields(["id"]) from None
    row = clinic_notices.detail(db, notice_id)
    homecare_links.require_patient_scope(db, row["patient_id"], ctx.allowed)
    return {"item": row}


def _write_notice_create(db, body, op, ctx):
    actor = body.get("actor")
    with transaction(db):
        return homecare_write_requests.once(
            db, "clinic/" + op, {**body, "actor": actor},
            lambda clean: {"record": clinic_notices.create_tx(db, ctx.registry, clean.get("values"), actor=actor)},
            staff_id=actor, allowed=ctx.allowed, registry=ctx.registry)


def _write_notice_record(db, body, op, ctx):
    actor = body.get("actor")
    with transaction(db):
        return {"record": clinic_notices.record_tx(db, ctx.registry, _id_of(body), body.get("values") or {},
                                                   expected_version=body.get("expected_version"), actor=actor)}


def _write_notice_carry(db, body, op, ctx):
    actor = body.get("actor")
    with transaction(db):
        return {"record": clinic_notices.carry_tx(db, ctx.registry, _id_of(body), body.get("values") or {},
                                                  expected_version=body.get("expected_version"), actor=actor)}


def _write_notice_withdraw(db, body, op, ctx):
    actor = body.get("actor")
    with transaction(db):
        return {"record": clinic_notices.withdraw_tx(db, ctx.registry, _id_of(body), body.get("withdrawn_reason"),
                                                     expected_version=body.get("expected_version"), actor=actor)}


def _write_notice_reassign(db, body, op, ctx):
    actor = body.get("actor")
    with transaction(db):
        return {"record": clinic_notices.reassign_tx(db, ctx.registry, _id_of(body), body.get("values") or {},
                                                     expected_version=body.get("expected_version"), actor=actor)}


def communication_subjects(db, kind, patient_ids):
    return clinic_orders.communication_subjects(db, kind, patient_ids)


def _read_requests(db, params, ctx):
    patient = params.get("patient")
    patient_id = None
    if patient:
        try:
            patient_id = int(patient)
        except (TypeError, ValueError):
            raise records.InvalidFields(["patient"]) from None
        homecare_links.require_patient_scope(db, patient_id, ctx.allowed)
    rows = clinic_requests.list_requests(db, patient_id=patient_id, open_only=params.get("open") == "1")
    scoped = homecare_links.in_scope_patient_ids(db, ctx.allowed)
    if scoped is not None:
        rows = [row for row in rows if row["patient_id"] in scoped or row["patient_id"] is None]
    return {"items": rows}


def _read_request(db, params, ctx):
    try:
        request_id = int(params.get("id", ""))
    except (TypeError, ValueError):
        raise records.InvalidFields(["id"]) from None
    row = clinic_requests.detail(db, request_id)
    if row["patient_id"] is not None:
        homecare_links.require_patient_scope(db, row["patient_id"], ctx.allowed)
    return {"item": row}


def _write_request_create(db, body, op, ctx):
    actor = body.get("actor")
    with transaction(db):
        return homecare_write_requests.once(
            db, "clinic/" + op, {**body, "actor": actor},
            lambda clean: {"record": clinic_requests.create_tx(db, ctx.registry, clean.get("values"), actor=actor)},
            staff_id=actor, allowed=ctx.allowed, registry=ctx.registry)


def _write_request_match(db, body, op, ctx):
    actor = body.get("actor")
    with transaction(db):
        return {"record": clinic_requests.match_tx(db, ctx.registry, _id_of(body), body.get("patient"),
                                                   expected_version=body.get("expected_version"), actor=actor)}


def _write_request_assign(db, body, op, ctx):
    actor = body.get("actor")
    with transaction(db):
        return {"record": clinic_requests.assign_tx(db, ctx.registry, _id_of(body), body.get("values") or {},
                                                    expected_version=body.get("expected_version"), actor=actor)}


def _write_request_decide(db, body, op, ctx):
    actor = body.get("actor")
    with transaction(db):
        return {"record": clinic_requests.decide_tx(db, ctx.registry, _id_of(body), body.get("decision"),
                                                    expected_version=body.get("expected_version"), actor=actor)}


def _write_request_dispatch(db, body, op, ctx):
    actor = body.get("actor")
    with transaction(db):
        def run(clean):
            record, visit = clinic_requests.dispatch_tx(db, ctx.registry, _id_of(clean), clean.get("values"),
                                                        expected_version=clean.get("expected_version"), actor=actor)
            return {"record": record, "visit": visit}
        return homecare_write_requests.once(
            db, "clinic/" + op, {**body, "actor": actor}, run,
            staff_id=actor, allowed=ctx.allowed, registry=ctx.registry)


def _id_of(body):
    try:
        return int(body.get("id"))
    except (TypeError, ValueError):
        raise records.InvalidFields(["id"]) from None


READS = {
    "monthly": homecare_registry.read(_read_monthly, subject="office"),
    "oncall": homecare_registry.read(_read_oncall, subject="patient"),
    "requests": homecare_registry.read(_read_requests, subject="office"),
    "request": homecare_registry.read(_read_request, subject="office",
        row_refs=(("id", "clinic_requests", "request_id", False),)),
    "orders": homecare_registry.read(_read_orders, subject="office"),
    "order": homecare_registry.read(_read_order, subject="office",
        row_refs=(("series", "clinic_instructions", "series_id", False),)),
    "notices": homecare_registry.read(_read_notices, subject="office"),
    "notice": homecare_registry.read(_read_notice, subject="office",
        row_refs=(("id", "clinic_order_notices", "notice_id", False),)),
}
_REQUEST_ROW = (("id", "clinic_requests", "request_id", False),)
WRITES = {
    "request.create": homecare_registry.write(_write_request_create, level="nonclinical_write",
                                              dated_request_key=True),
    "request.match": homecare_registry.write(_write_request_match, level="nonclinical_write",
                                             row_refs=_REQUEST_ROW),
    "request.assign": homecare_registry.write(_write_request_assign, level="nonclinical_write",
                                              row_refs=_REQUEST_ROW),
    "request.decide": homecare_registry.write(_write_request_decide, level="clinical_confirm",
                                              row_refs=_REQUEST_ROW),
    "request.dispatch": homecare_registry.write(_write_request_dispatch, level="clinical_confirm",
                                                dated_request_key=True, row_refs=_REQUEST_ROW),
    "order.register": homecare_registry.write(_write_order_register, level="clinical_draft",
                                              dated_request_key=True),
    "order.confirm": homecare_registry.write(_write_order_confirm, level="clinical_confirm"),
    "order.cancel": homecare_registry.write(_write_order_cancel, level="clinical_confirm"),
    "notice.create": homecare_registry.write(_write_notice_create, level="clinical_draft",
                                             dated_request_key=True),
    "notice.record": homecare_registry.write(_write_notice_record, level="clinical_draft",
                                             row_refs=(("id", "clinic_order_notices", "notice_id", False),)),
    "notice.carry": homecare_registry.write(_write_notice_carry, level="clinical_draft",
                                            row_refs=(("id", "clinic_order_notices", "notice_id", False),)),
    "notice.withdraw": homecare_registry.write(_write_notice_withdraw, level="clinical_draft",
                                               row_refs=(("id", "clinic_order_notices", "notice_id", False),)),
    "notice.reassign": homecare_registry.write(_write_notice_reassign, level="clinical_draft",
                                               row_refs=(("id", "clinic_order_notices", "notice_id", False),)),
}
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
    """合意した計画からのずれと指示書の期限。固定の回数や算定の可否は判定しない。"""
    import clinic_module
    return [*clinic_monthly.deviations(db, clinic_module.MODULE.week_first_day, start, end),
            *clinic_orders.deviations(db, start, end)]


def outlook(db, patient_ids, today):
    """患者ごとの指示書の期限。確認済みの現行版だけを返し、確認待ちや取消しは出さない。"""
    return clinic_orders.outlook(db, patient_ids, today)
