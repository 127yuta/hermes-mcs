"""施設の1枚（api/hc/facility-sheet）の handler と登録（#1184）。読取りだけで、保存・確定・出力の経路は持たない。"""
import homecare_facility_sheet
import homecare_links as links
import homecare_registry
from homecare_records import calendar_date, record_id
from homecare_visits import site_today


def read_facility_sheet(db, params, ctx):
    """One facility's residents on a day with every module's items, limited to the launch scope."""
    day, unit = params.get("day") or site_today(), params.get("unit")
    if not calendar_date(day):
        raise ValueError("bad_request")
    return homecare_facility_sheet.compose(
        db, ctx.registry, record_id(params.get("facility")), None if unit in (None, "") else record_id(unit), day,
        links.in_scope_patient_ids(db, ctx.allowed))


READS = {"facility-sheet": homecare_registry.read(read_facility_sheet, subject="office")}
WRITES = {}
ROW_REFS = {}
DIRECT = frozenset()
ERRORS = frozenset()
