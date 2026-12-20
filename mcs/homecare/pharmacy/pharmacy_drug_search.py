"""処方の薬の候補: 採用薬と最近使った薬のコードを台帳から読み、医薬品の検索に先に並べる集合として渡す。"""
from __future__ import annotations

from datetime import date, timedelta
from functools import lru_cache
import time

import pharmacy_prescriptions as prescriptions
import pharmacy_rx_products as products

RECENT_DAYS = 90
# The recent counts read the prescription lines of 90 days; they are kept this long per ledger and day.
RECENT_SECONDS = 300
LIMIT = 20
MAX_QUERY = 100
FIELDS = ("code", "code_system", "name", "generic_name", "unit", "form_code", "adopted", "recent", "generic", "ambiguous")
_clock = time.monotonic
_RECENT: dict = {}  # (ledger file, first day) -> (read at, {official code: prescriptions using it})


def config():
    """The running configuration, read when a search needs the dictionary (as ``local_chat_view.drugs`` does)."""
    from mcs_util import load_config
    return load_config()


def _ledger_file(db):
    return next((row[2] for row in db.execute("PRAGMA database_list") if row[1] == "main"), "")


def _recent(db, system, first_day, last_day):
    ledger = _ledger_file(db)
    key = (ledger, first_day)
    kept = _RECENT.get(key)
    if kept is not None and _clock() - kept[0] < RECENT_SECONDS:
        return kept[1]
    counts = {row[0]: row[1] for row in db.execute(
        "SELECT l.drug_code, count(DISTINCT p.prescription_id) FROM pharmacy_prescription_lines l "
        "JOIN pharmacy_prescriptions p ON p.prescription_id=l.prescription_id "
        f"WHERE p.{prescriptions.EFFECTIVE} AND p.issued_on BETWEEN ? AND ? AND l.code_system=? AND l.drug_code IS NOT NULL "
        "GROUP BY l.drug_code", (first_day, last_day, system))}
    # SQLite reports the same empty filename for unrelated in-memory and temporary databases.
    if not ledger:
        return counts
    # This ledger's older days and any expired set are dropped when the set is read again.
    now = _clock()
    for entry, (read_at, _) in list(_RECENT.items()):
        if entry[0] == key[0] or now - read_at >= RECENT_SECONDS:
            _RECENT.pop(entry, None)
    _RECENT[key] = (now, counts)
    return counts


def preferred(db, *, today=None):
    """The adopted codes (read every time, so a change shows at once) and the recent use counts (kept a while)."""
    import drug_catalog  # deferred: the medicine catalog is loaded only when a search runs
    system = drug_catalog.CODE_SYSTEM
    adopted = frozenset(row[0] for row in db.execute(
        "SELECT drug_code FROM pharmacy_adopted_drugs WHERE removed_at IS NULL AND code_system=?", (system,)))
    if today is None:
        import homecare_visits  # deferred: the site's calendar day only matters for the recent window
        today = date.fromisoformat(homecare_visits.site_today())
    first_day = (today - timedelta(days=RECENT_DAYS - 1)).isoformat()  # today is the 90th day
    # A prescription dated after today is still to come, so the window ends today (as in pharmacy_usage_presets).
    return {"adopted": adopted, "recent": dict(_recent(db, system, first_day, today.isoformat()))}


_KANA = {n: n + 0x60 for n in range(ord("ぁ"), ord("ゖ") + 1)}
_FORM_NAMES = {"1": "内用", "4": "注射", "6": "外用"}


@lru_cache(maxsize=32768)
def _normalize_display(value):
    """Cache only dictionary display strings, never queries, ledger data or eligibility."""
    import drug_catalog
    return "".join(drug_catalog.preserve_number_gaps(value).lower().split()).translate(_KANA)


def _display_key(row, prescription=False):
    """Mirror rxDrugDisplayKey for medicine codes, which are hidden in the picker."""
    product = row.product
    unit = product.unit
    if prescription:
        unit = products.prescription_unit(product.medicine, unit)
    detail = "・".join(filter(None, (unit, row.generic_name, _FORM_NAMES.get(product.form_code))))
    return _normalize_display(product.name), _normalize_display(detail), row.generic is True


def search(db, cfg, query, *, today=None, prescription=False):
    """Up to 20 candidates ranked exact name, adopted, recent, then the rest, with the count beyond them and the dictionary state."""
    import drug_catalog
    if not isinstance(query, str) or not query.strip() or len(query) > MAX_QUERY:
        raise ValueError("bad_request")
    try:
        page = drug_catalog.search_page(cfg, query, limit=LIMIT, include_status=True,
                                        preferred=preferred(db, today=today),
                                        display_unit=products.prescription_unit if prescription else None,
                                        display_key=lambda row: _display_key(row, prescription),
                                        exclude=products.excluded_medicines() if prescription else frozenset())
    except ValueError as exc:
        if str(exc) == "drug_catalog_query":
            raise ValueError("bad_request") from None
        raise
    result = {"status": page["status"], "items": [{key: item[key] for key in FIELDS} for item in page["items"]],
              "more": page["more"]}
    if prescription:
        for item in result["items"]:
            item["unit"] = products.prescription_unit(item["code"], item["unit"])
            item["selection_digest"] = products.selection_digest(item["code_system"], item["code"], item)
    if page["items"]:
        # Bind adoption to the dictionary that actually yielded the displayed candidates.
        result["catalog_sha256"] = page["items"][0]["source_edition"]["sha256"]
    return result
