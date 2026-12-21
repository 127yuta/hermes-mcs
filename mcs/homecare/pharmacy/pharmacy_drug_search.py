"""処方の薬の候補: 採用薬と最近使った薬のコードを台帳から読み、医薬品の検索に先に並べる集合として渡す。"""
from __future__ import annotations

from functools import lru_cache

import pharmacy_recent
import pharmacy_rx_products as products

LIMIT = 20
MAX_QUERY = 100
FIELDS = ("code", "code_system", "name", "generic_name", "unit", "form_code", "adopted", "recent", "generic", "ambiguous")


def config():
    """The running configuration, read when a search needs the dictionary (as ``local_chat_view.drugs`` does)."""
    from mcs_util import load_config
    return load_config()


def _drug_counts(db, where, args):
    import drug_catalog
    return {row[0]: row[1] for row in db.execute(
        "SELECT l.drug_code, count(DISTINCT p.prescription_id) FROM pharmacy_prescription_lines l "
        "JOIN pharmacy_prescriptions p ON p.prescription_id=l.prescription_id "
        f"WHERE {where} AND l.code_system=? AND l.drug_code IS NOT NULL "
        "GROUP BY l.drug_code", (*args, drug_catalog.CODE_SYSTEM))}


def preferred(db, *, today=None, patients=None):
    """The adopted codes (read every time, so a change shows at once) and the recent use counts (kept a while)."""
    import drug_catalog  # deferred: the medicine catalog is loaded only when a search runs
    system = drug_catalog.CODE_SYSTEM
    adopted = frozenset(row[0] for row in db.execute(
        "SELECT drug_code FROM pharmacy_adopted_drugs WHERE removed_at IS NULL AND code_system=?", (system,)))
    recent = pharmacy_recent.counts(db, _drug_counts, today=today, patients=patients)
    return {"adopted": adopted, "recent": dict(recent)}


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


def search(db, cfg, query, *, today=None, prescription=False, patients=None):
    """Up to 20 candidates ranked exact name, adopted, recent, then the rest, with the count beyond them and the dictionary state."""
    import drug_catalog
    if not isinstance(query, str) or not query.strip() or len(query) > MAX_QUERY:
        raise ValueError("bad_request")
    try:
        page = drug_catalog.search_page(cfg, query, limit=LIMIT, include_status=True,
                                        preferred=preferred(db, today=today, patients=patients),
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
