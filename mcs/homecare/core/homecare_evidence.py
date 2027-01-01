"""The shared patient-evidence search window, independent of any occupation module."""
from datetime import date, datetime

from homecare_records import calendar_date
from site_time import JST

MAX_DAYS = 731


def window(params):
    """The explicit inclusive calendar-day bounds of one evidence search."""
    if not all(calendar_date(params.get(key)) for key in ("from", "to")):
        raise ValueError("bad_search_filter")
    start, end = params["from"], params["to"]
    days = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
    if days < 1 or days > MAX_DAYS:
        raise ValueError("bad_search_filter")
    return start, end


def timestamps(start, end):
    """Half-open JST bounds, including the last calendar day."""
    return tuple(datetime.fromisoformat(day).replace(tzinfo=JST).timestamp() + offset
                 for day, offset in ((start, 0), (end, 86400)))
