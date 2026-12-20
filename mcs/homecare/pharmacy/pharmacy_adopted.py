"""採用薬: 処方の入力で候補の先頭に出す薬の一覧。外しても行は消さず、追加・外す・再採用・取込みを監査に残す。"""
from __future__ import annotations

import hashlib
import json
import re
import time

from homecare_records import InvalidFields
from homecare_store import Conflict, audit, transaction
from mcs_util import positive, search_fold
from pharmacy_staff import require_master_editor

KIND_ADD = "pharmacy.adopted-drug.add"
KIND_REMOVE = "pharmacy.adopted-drug.remove"
# One CSV import: at most this many lines (one drug each), each at most this long (design 3.12).
MAX_LINES = 500
MAX_LINE = 100
# A line naming several strengths shows at most this many of them.
CANDIDATES_SHOWN = 5
# Partial matches are suggestions only, bounded by the catalog search limit.
SEARCHED = 200
# A line of letters and digits only may be an official code: looked up with the others at once.
_CODE_LINE = re.compile(r"[0-9A-Za-z]{1,64}")


def _catalog():
    import drug_catalog  # deferred: the medicine catalog is read only when a drug is looked up
    return drug_catalog


def get(db, adopted_id):
    row = db.execute("SELECT * FROM pharmacy_adopted_drugs WHERE adopted_id=?", (adopted_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return dict(row)


def _find(db, code_system, code):
    row = db.execute("SELECT * FROM pharmacy_adopted_drugs WHERE code_system=? AND drug_code=?",
                     (code_system, code)).fetchone()
    return dict(row) if row else None


def _adopt_tx(db, item, actor, *, readoption=None):
    """Adopt one catalog product inside the caller's transaction: "added", "readopted" or "unchanged"."""
    now = time.time()
    before = _find(db, item["code_system"], item["code"])
    if readoption is not None:
        adopted_id, version = readoption
        if not positive(adopted_id) or not positive(version):
            raise InvalidFields(["id" if not positive(adopted_id) else "expected_version"])
        if (not before or before["adopted_id"] != adopted_id or before["version"] != version
                or before["removed_at"] is None):
            raise Conflict("version_conflict")
    if before is None:
        adopted_id = db.execute(
            "INSERT INTO pharmacy_adopted_drugs(code_system,drug_code,name,adopted_at,adopted_by,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?)", (item["code_system"], item["code"], item["name"][:MAX_LINE], now, actor, now, now)).lastrowid
        audit(db, actor, KIND_ADD, adopted_id, None, get(db, adopted_id))
        return "added", adopted_id
    if before["removed_at"] is None:
        return "unchanged", before["adopted_id"]
    db.execute("UPDATE pharmacy_adopted_drugs SET name=?,adopted_at=?,adopted_by=?,removed_at=NULL,removed_by=NULL,"
               "version=version+1,updated_at=? WHERE adopted_id=?",
               (item["name"][:MAX_LINE], now, actor, now, before["adopted_id"]))
    audit(db, actor, KIND_ADD, before["adopted_id"], before, get(db, before["adopted_id"]))
    return "readopted", before["adopted_id"]


def add(db, cfg, code, *, actor, expected_product=None, readoption=None):
    """Adopt by official code. A readoption from the removed list also pins its (id, version)."""
    with transaction(db):
        require_master_editor(db, actor)
        if not isinstance(code, str) or not code.strip() or len(code) > 64:
            raise InvalidFields(["drug_code"])
        item = _catalog().lookup_many(cfg, [code.strip()]).get(code.strip())
        # Code-only callers predate product review. Check the same lookup that the transaction will adopt.
        if expected_product is not None and (item is None or expected_product != {
                "sha256": item["source_edition"]["sha256"], "name": item["name"], "unit": item["unit"]}):
            raise Conflict("version_conflict")
        if item is None:
            raise InvalidFields(["drug_code"])
        _, adopted_id = _adopt_tx(db, item, actor, readoption=readoption)
        return get(db, adopted_id)


def remove(db, adopted_id, *, expected_version, actor):
    """Stop putting one drug first; the row stays with who removed it and when."""
    with transaction(db):
        require_master_editor(db, actor)
        if not positive(adopted_id) or type(expected_version) is not int:
            raise InvalidFields(["expected_version" if positive(adopted_id) else "id"])
        before = get(db, adopted_id)
        if before["version"] != expected_version or before["removed_at"] is not None:
            raise Conflict("version_conflict")
        now = time.time()
        db.execute("UPDATE pharmacy_adopted_drugs SET removed_at=?,removed_by=?,version=version+1,updated_at=? "
                   "WHERE adopted_id=? AND version=?", (now, actor, now, adopted_id, expected_version))
        after = get(db, adopted_id)
        audit(db, actor, KIND_REMOVE, adopted_id, before, after)
        return after


def listing(db, cfg):
    """Every adopted drug, removed ones included, with what the dictionary says of it now.

    ``in_master`` is False for a drug the approved dictionary no longer has, None when there is no approved one."""
    catalog = _catalog()
    rows = [dict(row) for row in db.execute(
        "SELECT a.*, s.name AS adopted_by_name FROM pharmacy_adopted_drugs a "
        "LEFT JOIN staff s ON s.staff_id=a.adopted_by")]
    state = catalog.edition(cfg)
    known = catalog.lookup_many(cfg, {row["drug_code"] for row in rows if row["code_system"] == catalog.CODE_SYSTEM})
    for row in rows:
        item = known.get(row["drug_code"]) if row["code_system"] == catalog.CODE_SYSTEM else None
        row["in_master"] = None if state["status"] != "active" else item is not None
        # Keep the historical spelling in the ledger, but never pair it with a newer product's unit.
        if item:
            row["name"] = item["name"]
        row["generic_name"] = item["generic_name"] if item else None
        row["unit"] = item["unit"] if item else None
        row["form_code"] = item["form_code"] if item else None
        row["generic"] = item["generic"] if item else None
    rows.sort(key=lambda row: (row["removed_at"] is not None, row["name"], row["adopted_id"]))
    return {"items": rows, "catalog": {key: state[key] for key in ("status", "as_of", "search_file", "sha256")}}


def _strings(values, field, limit):
    if not isinstance(values, list) or len(values) > MAX_LINES or any(
            not isinstance(value, str) or len(value) > limit for value in values):
        raise InvalidFields([field])
    return values


def _digest(sha256, codes):
    """The summary a review and its import share: the resolved codes in order and the dictionary they came from."""
    raw = json.dumps({"dictionary": sha256, "codes": codes}, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def _suggestions(catalog, cfg, text):
    """Partial matches for a line with no exact product name."""
    try:
        return catalog.search(cfg, text, limit=SEARCHED)
    except ValueError:
        return []


def preview(cfg, lines):
    """What an import of these lines would adopt, without saving: resolved, to check, not found.

    Only an official code or a product name matching exactly (after folding) resolves a line; code
    lines are looked up together in one pass. A line its words hit only in part, even one product,
    is shown with its candidates and never adopted. Blank lines are skipped but keep their numbers."""
    catalog = _catalog()
    lines = _strings(lines, "lines", MAX_LINE)
    state = catalog.edition(cfg)
    texts = [(number, raw.strip()) for number, raw in enumerate(lines, start=1) if raw.strip()]
    active = state["status"] == "active"
    coded = [text for _, text in texts if _CODE_LINE.fullmatch(text)]
    by_code = catalog.lookup_many(cfg, coded) if active and coded else {}
    names = {text for _, text in texts if text not in by_code}
    by_name = catalog.lookup_names(cfg, names) if active and names else {}
    resolved, ambiguous, missing, codes = [], [], [], []
    for number, text in texts:
        exact = [by_code[text]] if text in by_code else by_name.get(search_fold(text), [])
        if len(exact) == 1:
            product = exact[0]
            resolved.append({"line": number, "text": text, "code": product["code"], "name": product["name"],
                             "unit": product["unit"]})
            if product["code"] not in codes:
                codes.append(product["code"])
            continue
        shown = exact or (_suggestions(catalog, cfg, text) if active else [])
        if shown:
            candidates = shown[:CANDIDATES_SHOWN]
            row = {"line": number, "text": text, "candidates": [item["name"] for item in candidates],
                   "count": len(shown)}
            if exact:
                row["matching_codes"] = [item["code"] for item in candidates]
            ambiguous.append(row)
        else:
            missing.append({"line": number, "text": text})
    return {"status": state["status"], "resolved": resolved, "ambiguous": ambiguous, "missing": missing,
            "codes": codes, "digest": _digest(state["sha256"], codes)}


def import_codes(db, cfg, codes, digest, *, actor):
    """Adopt the reviewed codes in one transaction, an audit row per drug; a changed list or dictionary is refused."""
    catalog = _catalog()
    with transaction(db):
        require_master_editor(db, actor)
        codes = _strings(codes, "codes", 64)
        if not isinstance(digest, str) or len(digest) != 64:
            raise InvalidFields(["digest"])
        state = catalog.edition(cfg)
        known = catalog.lookup_many(cfg, codes) if codes else {}
        if (state["status"] != "active" or len(set(codes)) != len(codes) or set(codes) - set(known)
                or _digest(state["sha256"], codes) != digest):
            raise Conflict("version_conflict")
        result = {"added": 0, "readopted": 0, "unchanged": 0}
        for code in codes:
            outcome, _ = _adopt_tx(db, known[code], actor)
            result[outcome] += 1
        return result
