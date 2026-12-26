"""事業所の暦（api/hc/office-calendar…）の handler と登録（#1178）。

読取りは患者の情報を含まない。書込みは管理者だけで、画面が見た版と違えば拒み、監査に残す（homecare_calendar）。
"""
import re

import homecare_calendar as calendar
import homecare_registry

_YEAR = re.compile(r"[0-9]{4}", re.ASCII)


def read_calendar(db, params, ctx):
    """One year's registered days and whether the year was confirmed."""
    year = params.get("year")
    if not isinstance(year, str) or not _YEAR.fullmatch(year) or year == "0000":
        raise ValueError("bad_request")
    return calendar.year_page(db, int(year))


def write_save(db, body, op, ctx):
    """Register or change one day."""
    return {"record": calendar.save(db, body.get("values"), actor=body.get("actor"),
                                    expected_version=body.get("expected_version"))}


def write_remove(db, body, op, ctx):
    """Take one day off the calendar."""
    return {"record": calendar.remove(db, body.get("day"), actor=body.get("actor"),
                                      expected_version=body.get("expected_version"))}


def write_confirm_year(db, body, op, ctx):
    """Record or take back the confirmation of one year's registration."""
    return {"record": calendar.confirm_year(db, body.get("year"), body.get("confirmed"), actor=body.get("actor"),
                                            expected_version=body.get("expected_version"),
                                            expected_revision=body.get("expected_revision"))}


READS = {"office-calendar": homecare_registry.read(read_calendar, subject="reference")}
WRITES = {
    "office-calendar.save": homecare_registry.write(write_save, level="nonclinical_write"),
    "office-calendar.remove": homecare_registry.write(write_remove, level="nonclinical_write"),
    "office-calendar.confirm-year": homecare_registry.write(write_confirm_year, level="nonclinical_write"),
}
ROW_REFS = {}
DIRECT = frozenset(WRITES)
ERRORS = frozenset()
