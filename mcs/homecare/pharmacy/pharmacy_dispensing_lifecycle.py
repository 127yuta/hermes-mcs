"""自局調剤資料の関連付け、取消・復元と、処方の訂正・取消に伴う再照合。"""
from __future__ import annotations

from contextlib import nullcontext
from itertools import groupby
from operator import itemgetter
import time

from homecare_records import InvalidFields, require_write_target
from homecare_store import Conflict, read_snapshot
import pharmacy_dispensing as dispensing
import pharmacy_dispensing_sources as documents
import pharmacy_read_sources as origins

# A document may point to another prescription only after explicitly removing or losing its old link.
_ACTIONS = {
    "link": ("linked", ("pending", "stale"), (None,)),
    "unlink": ("pending", ("linked",), ("wrong_link",)),
    "void": ("voided", ("pending", "linked", "stale"), documents.VOID_REASONS),
    "restore": ("pending", ("voided",), ("voided_in_error",)),
}


def _change(db, registry, patient_id, read_source_id, *, actor, allowed, expected_patient_version, expected_version,
            action, reason=None, prescription_id=None, prescription_version=None, pairs=(), write):
    if not isinstance(action, str) or action not in _ACTIONS:
        raise InvalidFields(["action"])
    state, prior, reasons = _ACTIONS[action]
    if reason not in reasons:
        raise InvalidFields(["reason"])
    header, rx, edges = documents.review_version(
        db, registry, patient_id, read_source_id, actor=actor, allowed=allowed,
        expected_patient_version=expected_patient_version, expected_version=expected_version, state=state,
        prescription_id=prescription_id, prescription_version=prescription_version, pairs=pairs)
    if header["state"] not in prior:
        raise Conflict("version_conflict")
    source = origins.document_key(db, patient_id, read_source_id, restoring=action == "restore",
                                  prescription_id=prescription_id)
    if not write:
        result = {"read_source_id": read_source_id, "patient_id": patient_id, "version": expected_version + 1,
                  "state": state}
        if rx:
            result.update(prescription_id=rx["prescription_id"], prescription_version=rx["version"])
        return result
    # 0077 requires a held origin as long as a document is live, in both directions.
    if action == "restore":
        origins.set_document_active_tx(db, source, active=True, now=time.time())
    if action == "link":
        reason = "relinked" if header["state"] == "stale" else "linked"
    result = documents._append_tx(db, header, state, actor, rx=rx, edges=edges, reason=reason)
    if action == "void":
        origins.set_document_active_tx(db, source, active=False, now=time.time())
    return result


def review(db, registry, patient_id, read_source_id, **request):
    """Project the next saved edition without reserving the source or changing a record."""
    with nullcontext() if db.in_transaction else read_snapshot(db):
        return _change(db, registry, patient_id, read_source_id, write=False, **request)


def change_tx(db, registry, patient_id, read_source_id, *, actor, **request):
    """Recheck the reviewed operation under the caller's write lock."""
    require_write_target(db, actor, "patient", patient_id)
    return _change(db, registry, patient_id, read_source_id, actor=actor, write=True, **request)


def prescription_changed_tx(db, rx, *, actor):
    """Expire current links only, in the transaction that obtained the new prescription from storage.

    A correction may be made by staff without pharmacist privileges. It can only force a recheck,
    never approve a new association. Receipt and period confirmation leave the reviewed edition alone.
    """
    if not db.in_transaction:
        raise RuntimeError("prescription write outside transaction")
    rows = db.execute("""
        SELECT d.patient_id,d.read_source_id,d.state,d.version,v.prescription_version,v.content_digest,
               e.prescription_position,e.prescription_line_digest
        FROM pharmacy_dispensing_source_versions v
        JOIN pharmacy_dispensing_sources d USING(read_source_id,version)
        JOIN pharmacy_dispensing_source_pairs e USING(read_source_id,version)
        WHERE v.prescription_id=? AND d.patient_id=? AND d.state='linked'
        ORDER BY d.read_source_id""", (rx["prescription_id"], rx["patient_id"])).fetchall()
    if not rows:
        return
    require_write_target(db, actor, "patient", rx["patient_id"])
    voided = rx["voided_at"] is not None
    if not voided:
        key = rx["prescription_id"]
        # Compare all linked documents together, including those sealed against different paper editions.
        refs = {row["read_source_id"]: (key, row["prescription_version"], row["content_digest"]) for row in rows}
        _, changed = dispensing.compare_work(db, {key: rx}, refs.values())
        target = documents.prescription_lines(db, rx)
    for source_id, links in groupby(rows, itemgetter("read_source_id")):
        edges = list(links)
        header = edges[0]
        if (not voided and header["content_digest"] and refs[source_id] not in changed
                and all(edge["prescription_line_digest"] == target.get(edge["prescription_position"]) for edge in edges)):
            continue
        documents._append_tx(db, header, "stale", actor,
                             reason="prescription_voided" if voided else "prescription_changed")
