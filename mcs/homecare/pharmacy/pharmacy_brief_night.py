"""訪問前の引用照合を背景枠で準備する。監査番号で後着した結果を区別する。"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import timedelta
import sqlite3
import time

import homecare_inference as inference
import homecare_inference_contract as contract
import homecare_inference_runs as runs
import homecare_links as links
import homecare_scope
import homecare_sheet
import homecare_store as store
import pharmacy_inference_lease as lease
from pharmacy_inference_lease import LEASE
from homecare_visits import site_now
from mcs_util import canonical, payload_hash
import pharmacy_brief_digest as digest
from pharmacy_brief_digest import CODE, PURPOSE

# Leave time for cancellation, the final evidence check and its audit write.
FINISH_SECONDS = 15
READ_ERRORS = (KeyError, ValueError, TypeError, OSError, RuntimeError, sqlite3.Error)


def _fence(db, root):
    import local_chat_homecare_sources as sources

    return (db.execute("PRAGMA data_version").fetchone()[0],
            sources.snapshot_signature(root / "data/snapshots/ledger-snapshot.db", None))


def _read(db, registry, root, visit, target):
    """Use the exact snapshot and visit comparison of the interactive sheet. No conversation or document inputs."""
    import local_chat_homecare_sources as sources

    patient = visit["patient_id"]
    projects = links.projects_of(db, patient)
    if not projects:
        return None
    snapshot = root / "data/snapshots/ledger-snapshot.db"
    signature = _fence(db, root)
    params = {"patient": patient, "project": projects[0], "compare": "guidance", "visit": visit["visit_id"]}
    answer = homecare_scope.read_core(homecare_sheet.BRIEF, db, params, registry=registry, allowed=None,
                                      sheet_reader=sources.sheet_reader(snapshot, None))
    result = digest.material(db, patient, visit, answer["mcs"], answer["data"],
                             sources.care_event_reader(db, snapshot, None), target)
    if signature != _fence(db, root):
        raise RuntimeError("snapshot_changed")
    return result


def _claim(db, registry, visit, revision, target, now, previous):
    patient = visit["patient_id"]
    with store.transaction(db):
        cached = db.execute("SELECT * FROM pharmacy_brief_digests WHERE patient_id=?", (patient,)).fetchone()
        if (cached["request"] if cached else None) != previous:
            return None
        attempt = 1
        if cached and cached["revision"] == revision:
            if cached["state"] == "done":
                # Rebind verified common evidence without changing its creation time or running the model.
                if cached["visit_id"] != visit["visit_id"]:
                    db.execute("UPDATE pharmacy_brief_digests SET visit_id=? WHERE patient_id=?",
                               (visit["visit_id"], patient))
                return None
            if cached["attempt"] >= lease.MAX_ATTEMPTS or (now - cached["updated_at"] < LEASE
                                          and (cached["state"] == "running" or cached["visit_id"] == visit["visit_id"])):
                return None
            attempt += cached["attempt"]
        if runs.daily_limit_reached(db, CODE):
            return None
        store.system_audit(db, registry, CODE, "inference.request", visit["visit_id"], None,
                           {"purpose": CODE, "fields": sorted(PURPOSE.fields), "contract": PURPOSE.digest(),
                            "model": payload_hash(target[1]), "destination": "local", "attempt": attempt})
        request = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        db.execute("INSERT INTO pharmacy_brief_digests(patient_id,visit_id,revision,request,attempt,state,groups_json,updated_at) "
                   "VALUES(?,?,?,?,?,'running','[]',?) ON CONFLICT(patient_id) DO UPDATE SET "
                   "visit_id=excluded.visit_id,revision=excluded.revision,request=excluded.request,attempt=excluded.attempt,"
                   "state='running',groups_json='[]',updated_at=excluded.updated_at",
                   (patient, visit["visit_id"], revision, request, attempt, now))
        return request


def _one(db, registry, cfg, root, visit, target, material, previous):
    patient = visit["patient_id"]
    revision, data, _ = material
    request = _claim(db, registry, visit, revision, target, time.time(), previous)
    if request is None:
        return False

    def current():
        day = visit["visit_date"]
        if (day < site_now().date().isoformat()
                or digest.targets(db, day, day, patient=patient).get(patient) != visit
                or contract.readiness(db, registry, CODE, cfg, root=root, target=target) != "ready"
                or not lease.active(db, CODE, visit["visit_id"], request)):
            return False
        try:
            refreshed = _read(db, registry, root, visit, target)
        except READ_ERRORS:
            return False
        return refreshed is not None and refreshed[0] == revision

    @contextmanager
    def guard(latest):
        # Render without blocking writers. Lock just long enough to check that neither DB moved and spawn.
        signature = _fence(db, root)
        if not current():
            raise inference.StaleRequest
        with store.transaction(db):
            if (signature != _fence(db, root) or time.monotonic() >= latest
                    or not lease.active(db, CODE, visit["visit_id"], request)):
                raise inference.StaleRequest
            yield

    started = time.monotonic()
    state, result = inference.ask(db, registry, CODE, data, cfg, root=root, spawn_guard=guard)
    # Reread the material outside the cache transaction. The display independently validates its own snapshot.
    if state == "done":
        try:
            signature = _fence(db, root)
            if not current():
                state = "stale"
        except READ_ERRORS:
            state = "stale"
    with store.transaction(db):
        if state == "done" and signature != _fence(db, root):
            state = "stale"
        groups = result["groups"] if state == "done" else []
        now = time.time()
        changed = db.execute("UPDATE pharmacy_brief_digests SET state=?,groups_json=?,updated_at=? "
                             "WHERE patient_id=? AND request=? AND state='running' AND updated_at>?",
                             ("done" if state == "done" else "failed", canonical(groups).decode(), now,
                              patient, request, now - LEASE)).rowcount
        lease.result(db, registry, CODE, visit["visit_id"], request, state if changed else "stale",
                     seconds=round(time.monotonic() - started, 3))
    return True


def prepare(db, registry, cfg, root, deadline):
    """Create tomorrow's and the following day's indexes at night. Revisit existing work after a daytime edit."""
    minimum = inference.call_budget(PURPOSE, "") + FINISH_SECONDS
    if time.monotonic() + minimum >= deadline:
        return
    lease.recover(db, registry, CODE)
    target = contract.resolve(db, registry, CODE, cfg, root)
    now = site_now()
    today = now.date()
    tomorrow, last = ((today + timedelta(days=n)).isoformat() for n in (1, 2))
    existing = {row["patient_id"]: row for row in db.execute(
        "SELECT patient_id,visit_id,request FROM pharmacy_brief_digests")}
    upcoming = digest.targets(db, tomorrow, last)
    for patient, visit in digest.targets(db, today.isoformat(), today.isoformat()).items():
        if patient in existing and existing[patient]["visit_id"] == visit["visit_id"]:
            upcoming[patient] = visit
    # A cancellation may leave another eligible visit for this patient. Keep its common material.
    expired = [existing[patient]["request"] for patient in existing.keys() - upcoming.keys()]
    if expired:
        db.execute("DELETE FROM pharmacy_brief_digests WHERE request IN (SELECT value FROM json_each(?))",
                   (canonical(expired).decode(),))
    for patient, visit in upcoming.items():
        if time.monotonic() + minimum >= deadline:
            return
        if 6 <= now.hour < 20 and patient not in existing:
            continue
        try:
            material = _read(db, registry, root, visit, target)
            previous = existing[patient]["request"] if patient in existing else None
            if not material:
                if previous is not None:
                    db.execute("DELETE FROM pharmacy_brief_digests WHERE patient_id=? AND request=?", (patient, previous))
                continue
            budget = inference.call_budget(PURPOSE, material[1]["rows"]) + FINISH_SECONDS
            if time.monotonic() + budget < deadline:
                _one(db, registry, cfg, root, visit, target, material, previous)
        except READ_ERRORS:
            # No logs with source text. A missing snapshot or an unavailable room cannot stall the other patients.
            continue
