"""「同じ薬の続き」の結び（#1425 の pharmacy_drug_links）。

銘柄や規格の違う薬は、薬剤師が結んだときだけ年表の1行にまとめる。推定では結ばない。
薬はコード体系とコードで、コードの無い古い行は名前で見分ける（drug_key）。行は消さず、外すと取消しが残る。
誰がいつ結んだか・外したかは監査に残る。"""
from __future__ import annotations

import time

from homecare_records import InvalidFields, get as records_get, require_same_version
from homecare_store import Conflict, audit
from pharmacy_staff import require_pharmacist
import pharmacy_prescriptions as prescriptions

_SIDES = ("a", "b")


def drug_key(line):
    """One row per product: the code when there is one; an uncoded legacy line stays apart under its name."""
    if line.get("drug_code"):
        return f"code:{line.get('code_system') or ''}:{line['drug_code']}"
    return f"name:{(line.get('drug_name') or '').strip()}"


def side_key(row, side):
    """The drug key of one stored side of a join."""
    return drug_key({"drug_name": row[f"{side}_name"], "code_system": row[f"{side}_code_system"],
                     "drug_code": row[f"{side}_code"]})


def _effective_drugs(db, patient_id):
    """Every drug on the patient's effective prescriptions, by key, spelled as its newest line spells it."""
    found = {}
    for row in db.execute(
            "SELECT l.drug_name,l.code_system,l.drug_code FROM pharmacy_prescription_lines l "
            f"JOIN pharmacy_prescriptions p USING(prescription_id) WHERE p.patient_id=? AND p.{prescriptions.EFFECTIVE} "
            "ORDER BY p.issued_on,p.prescription_id,l.position", (patient_id,)):
        line = dict(row)
        found[drug_key(line)] = {"name": (line["drug_name"] or "").strip(), "code_system": line["code_system"] or "",
                                 "code": line["drug_code"] or ""}
    return found


def live(db, patient_id):
    """The patient's joins that are not removed, oldest first."""
    return [dict(row) for row in db.execute(
        "SELECT * FROM pharmacy_drug_links WHERE patient_id=? AND cancelled_at IS NULL ORDER BY link_id",
        (patient_id,))]


def groups(links):
    """Each joined key -> the key that names its group (the smallest of the group), following chains of joins."""
    parent = {}

    def root(key):
        parent.setdefault(key, key)
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key

    for link in links:
        first, second = root(side_key(link, "a")), root(side_key(link, "b"))
        if first != second:
            parent[max(first, second)] = min(first, second)
    return {key: root(key) for key in list(parent)}


def _chosen(values, side, drugs):
    key = values.get(side)
    if not isinstance(key, str) or key not in drugs:
        raise InvalidFields([side])
    return key


def create_tx(db, values, *, actor, registry):
    """Join two drugs of one patient inside a caller's transaction.

    ``values``: patient_id, a and b — each the drug key the timeline returned — and a_members and b_members, the
    keys of the two rows the pharmacist confirmed (the timeline's ``members``). Both drugs must be on the patient's
    effective prescriptions and must not already share a row; a row that changed since it was confirmed (another
    join or removal) is refused with ``version_conflict``, so a join never gathers more than was reviewed.
    The pair is stored in key order."""
    if not db.in_transaction:
        raise RuntimeError("drug link outside transaction")
    require_pharmacist(db, actor, registry)
    if not isinstance(values, dict):
        raise InvalidFields(["values"])
    patient = records_get(db, "patient", values.get("patient_id"))
    drugs = _effective_drugs(db, patient["patient_id"])
    first, second = sorted((_chosen(values, "a", drugs), _chosen(values, "b", drugs)))
    if first == second:
        raise InvalidFields(["b"])
    joined = groups(live(db, patient["patient_id"]))
    if joined.get(first, first) == joined.get(second, second):
        raise Conflict("drug_already_linked")
    for side in _SIDES:
        root = joined.get(values[side], values[side])
        members = sorted(key for key in drugs if joined.get(key, key) == root)
        shown = values.get(f"{side}_members")
        if not isinstance(shown, list) or any(not isinstance(key, str) for key in shown) or sorted(shown) != members:
            raise Conflict("version_conflict")
    now = time.time()
    a, b = drugs[first], drugs[second]
    link_id = db.execute(
        "INSERT INTO pharmacy_drug_links(patient_id,a_name,a_code_system,a_code,b_name,b_code_system,b_code,"
        "created_by,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (patient["patient_id"], a["name"], a["code_system"], a["code"], b["name"], b["code_system"], b["code"],
         actor, now, now)).lastrowid
    created = get_link(db, link_id)
    audit(db, actor, "pharmacy.drug-link.create", link_id, None, created)
    return created


def create(db, values, *, actor, registry):
    from homecare_store import transaction
    with transaction(db):
        return create_tx(db, values, actor=actor, registry=registry)


def remove_tx(db, link_id, expected_version, *, actor, registry):
    """Remove one join: the row stays with who and when, and the two drugs are separate rows again."""
    if not db.in_transaction:
        raise RuntimeError("drug link remove outside transaction")
    require_pharmacist(db, actor, registry)
    before = get_link(db, link_id)
    if before["cancelled_at"] is not None:
        raise Conflict("already_cancelled")
    require_same_version(before, expected_version)
    now = time.time()
    db.execute("UPDATE pharmacy_drug_links SET cancelled_at=?, cancelled_by=?, version=version+1, updated_at=? "
               "WHERE link_id=?", (now, actor, now, link_id))
    after = get_link(db, link_id)
    audit(db, actor, "pharmacy.drug-link.remove", link_id, before, after)
    return after


def remove(db, link_id, expected_version, *, actor, registry):
    from homecare_store import transaction
    with transaction(db):
        return remove_tx(db, link_id, expected_version, actor=actor, registry=registry)


def get_link(db, link_id):
    row = db.execute("SELECT * FROM pharmacy_drug_links WHERE link_id=?", (link_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return dict(row)
