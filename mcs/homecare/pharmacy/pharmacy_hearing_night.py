"""聞き取りの任意の整理。前回の結果と有効な原文だけを照合し、差分を既存の背景枠で処理する。"""
from contextlib import contextmanager
import sqlite3
import time

import homecare_inference as inference
import homecare_inference_contract as contract
import homecare_inference_runs as runs
import homecare_store as store
import pharmacy_inference_lease as lease
from pharmacy_inference_lease import LEASE
from mcs_util import canonical, load_config_checked, payload_hash
from pharmacy_brief_night import FINISH_SECONDS
import pharmacy_hearing_organize as organize
from pharmacy_hearing_organize import CODE, PURPOSE

_ERRORS = (OSError, sqlite3.Error, ValueError, KeyError, TypeError, RuntimeError)


def _due(row, revision, now):
    if not row:
        return True
    if row["state"] == "running" and row["updated_at"] > now - LEASE:
        return False
    if row["revision"] != revision:
        return True
    # A temporary failure to recheck the setting can leave a still-eligible revision stale.
    return (row["state"] in ("failed", "running", "stale") and row["attempt"] < lease.MAX_ATTEMPTS
            and row["updated_at"] <= now - LEASE)


def _claim(db, registry, item, target, previous):
    """Check both the request observed during selection and its lease under the writer lock."""
    key = item.fact["fact_id"]
    now = time.time()
    with store.transaction(db):
        row = db.execute("SELECT * FROM pharmacy_hearing_indexes WHERE fact_id=?", (key,)).fetchone()
        if ((row["request"] if row else None) != previous or not _due(row, item.revision, now)
                or runs.daily_limit_reached(db, CODE)):
            return None
        active = db.execute("SELECT count(*) FROM pharmacy_hearing_indexes WHERE state='running' AND updated_at>?",
                            (now - LEASE,)).fetchone()[0]
        if active >= runs.CONCURRENT:
            return None
        attempt = row["attempt"] + 1 if row and row["revision"] == item.revision else 1
        store.system_audit(db, registry, CODE, "inference.request", key, None,
                           {"purpose": CODE, "fields": sorted(PURPOSE.fields), "contract": PURPOSE.digest(),
                            "model": payload_hash(target[1]), "destination": "local", "attempt": attempt})
        request = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        db.execute("INSERT INTO pharmacy_hearing_indexes(fact_id,revision,request,attempt,state,indices,updated_at) "
                   "VALUES(?,?,?,?,'running','[]',?) ON CONFLICT(fact_id) DO UPDATE SET "
                   "revision=excluded.revision,request=excluded.request,attempt=excluded.attempt,"
                   "state='running',indices='[]',updated_at=excluded.updated_at",
                   (key, item.revision, request, attempt, now))
        return request


def _process(db, registry, cfg, root, target, item, previous):
    fact = item.fact
    key = fact["fact_id"]
    request = _claim(db, registry, item, target, previous)
    if request is None:
        return

    def current():
        fresh = load_config_checked(wait=False)
        if (fresh is None or contract.resolve(db, registry, CODE, fresh, root) != target
                or contract.readiness(db, registry, CODE, fresh, root=root, target=target) != "ready"
                or not lease.active(db, CODE, key, request)):
            return False
        live = organize.eligible(
            db, fact["patient_id"], target, visit=fact["visit_id"], single=fact, internal_check=True,
        ).get(key)
        return live is not None and live.revision == item.revision

    @contextmanager
    def guard(latest):
        # SQLite's serial writer covers only the final check and spawning. Never wait for a model inside it.
        with store.transaction(db):
            if not current() or time.monotonic() >= latest or not lease.active(db, CODE, key, request):
                raise inference.StaleRequest
            yield

    started = time.monotonic()
    try:
        state, value = inference.ask(db, registry, CODE, item.data, cfg, root=root, spawn_guard=guard)
    except _ERRORS:
        state, value = "unavailable", None
    with store.transaction(db):
        try:
            if not current():
                state = "stale"
        except _ERRORS:
            state = "stale"
        if state == "done" and organize.accept(item.data, value) is None:
            state = "invalid"
        saved = state if state in ("done", "stale") else "failed"
        indices = value["indices"] if saved == "done" else []
        now = time.time()
        changed = db.execute("UPDATE pharmacy_hearing_indexes SET state=?,indices=?,updated_at=? "
                             "WHERE request=? AND state='running' AND updated_at>?",
                             (saved, canonical(indices).decode(), now, request, now - LEASE)).rowcount
        lease.result(db, registry, CODE, key, request, state if changed else "stale",
                     seconds=round(time.monotonic() - started, 3))


def prepare(db, registry, cfg, root, deadline):
    """No UI dispatch. No queue for unapproved or unselected spans; each input version can retry once."""
    if not organize.enabled(db, registry):
        return
    minimum = inference.call_budget(PURPOSE, "") + FINISH_SECONDS
    if time.monotonic() + minimum >= deadline:
        return
    lease.recover(db, registry, CODE)
    target = contract.resolve(db, registry, CODE, cfg, root)
    patients = db.execute("SELECT DISTINCT f.patient_id FROM pharmacy_hearing_facts f "
                          "WHERE f.withdrawn=0 AND NOT EXISTS "
                          "(SELECT 1 FROM pharmacy_hearing_facts next WHERE next.supersedes=f.fact_id) "
                          "AND EXISTS (SELECT 1 FROM json_each(f.purposes) WHERE value=?) ORDER BY f.patient_id",
                          (organize.USE,)).fetchall()
    for row in patients:
        if time.monotonic() + minimum >= deadline:
            return
        try:
            with store.read_snapshot(db):
                items = organize.eligible(db, row[0], target, internal_check=True)
                saved = organize._saved(db, items)
            for key, item in items.items():
                prior = saved.get(key)
                if not _due(prior, item.revision, time.time()):
                    continue
                budget = inference.call_budget(PURPOSE, PURPOSE.prompt_text(item.data)) + FINISH_SECONDS
                if time.monotonic() + budget >= deadline:
                    return
                _process(db, registry, cfg, root, target, item, prior["request"] if prior else None)
        except _ERRORS:
            # Never log the material. A missing source must not hold another patient.
            continue
