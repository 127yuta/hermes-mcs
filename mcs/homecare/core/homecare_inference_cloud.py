"""台帳の送信対象を再照合し、既存のクラウドの予約と精算に委ねる。"""
from contextlib import closing
from pathlib import Path
import time

import cloud_inference
import cloud_policy
import cloud_profile_contract
import homecare_inference_contract as contract
import homecare_links as links
import homecare_store
from ledger import SCHEMA_VERSION
import locked_command
from mcs_util import DB, HOME, load_config_checked, payload_hash, positive, strict_json
import writer_lock

ROUTE = "homecare"


def profile(cfg, root):
    settings, errors = cloud_policy.cloud_config(cfg)
    if errors or settings["mode"] != "on" or ROUTE not in settings["routes"]:
        raise ValueError("invalid_fields")
    selection, errors = cloud_profile_contract.resolve_profile(cfg, route=ROUTE, purpose="backlog", root=root)
    if errors or not selection:
        raise ValueError("invalid_fields")
    return cloud_profile_contract.selection_contract(selection)


def reference(db, patient, target, revision, allowed, *, mcs_db=None):
    room = eligible_room(db, patient, allowed, mcs_db=mcs_db)
    return dict(patient=patient, target=target, revision=revision, room=room) if room else None


def eligible_reference(db, patient, target, revision, allowed, cfg):
    source = reference(db, patient, target, revision, allowed)
    if source and cloud_policy.eligible(cfg, ROUTE, source["room"]):
        return source
    return None


def eligible_room(db, patient, allowed, *, mcs_db=None):
    rows = links.current_rows(db, patient_id=patient)
    rooms = {row["project_id"] for row in rows if row["kind"] == "patient_room"}
    if len(rooms) != 1:
        return None
    room, = rooms
    if not positive(room) or allowed is not None and room not in allowed:
        return None
    if mcs_db is not None and not mcs_db.execute(
            "SELECT 1 FROM patients WHERE project_id=? AND project_type!='group'", (room,)).fetchone():
        return None
    if links.patients_of(db, room, kind="patient_room", mcs_db=mcs_db) != [patient]:
        return None
    return room


def verified(db, purpose, source, *, mcs_db=None):
    if not purpose.cloud_read or type(source) is not dict or not all(
            positive(source.get(k)) for k in ("patient", "target", "room")):
        raise ValueError("invalid_fields")
    patient, target = source["patient"], source["target"]
    ids = {"id": target}
    if purpose.subject(db, ids) != patient:
        raise ValueError("invalid_fields")
    material, versions = purpose.collect(db, ids)
    data = purpose.cloud_read(db, patient, target)
    if material != data or contract.project(purpose, data) != data or source != reference(
            db, patient, target, payload_hash([versions, data]), None, mcs_db=mcs_db):
        raise ValueError("invalid_fields")
    return data


def _send(ledger, transport, cfg, code, purpose, source, target, prompt, deadline, current):
    unit = cloud_inference.CloudInferenceUnit(
        ledger, cfg, route=ROUTE, purpose="backlog", project_id=source["room"],
        unit_key=payload_hash([code, purpose.digest(), source]), deadline=deadline,
        current=current, dispatch=lambda fn, **kw: fn(), transport=transport, max_attempts=1)
    # A provider reassignment requires its own evaluation. Do not persist a recoverable answer.
    if cloud_profile_contract.selection_contract(unit.selection) != target[1] or not current():
        return {"state": "unavailable"}
    try:
        result = unit(prompt, deadline=deadline, max_tokens=purpose.max_tokens,
                      response_schema=purpose.schema, schema_name="homecare")
    except cloud_inference.CloudBusy:
        return {"state": "busy"}
    if result.get("finish_reason") != "stop" or len(result["text"]) > purpose.max_tokens * 4:
        return {"state": "invalid"}
    answer = strict_json(result["text"])
    return {"state": "answered", "answer": answer} if type(answer) is dict else {"state": "invalid"}


def invoke(db, registry, cfg, root, code, source, target, deadline):
    """Run in the dedicated child only. Never create or upgrade a site's original database."""
    purpose = registry.inferences[code]
    data = verified(db, purpose, source)
    text = purpose.prompt_text(data)
    if len(text) > purpose.max_chars:
        return {"state": "too_long"}

    def work(ledger, *, transport):
        def current():
            live = load_config_checked(wait=False)
            if not (live is not None and time.monotonic() < deadline
                    and contract.uses_cloud(db, registry, code)
                    and contract.readiness(db, registry, code, live, root=root, target=target) == "ready"):
                return False
            try:
                return verified(db, purpose, source, mcs_db=ledger.db) == data
            except ValueError:
                return False

        if not current():
            return {"state": "unavailable"}
        return _send(ledger, transport, cfg, code, purpose, source, target, purpose.system + "\n" + text,
                     deadline, current)

    return with_accounting(cfg, root, source["room"], deadline, work)


def with_accounting(cfg, root, room, deadline, work):
    """Runtime and approved synthetic trials share the same writer and spending limits."""
    if (Path(root).resolve() != Path(HOME).resolve() or not Path(DB).is_file()
            or not cloud_policy.eligible(cfg, ROUTE, room) or writer_lock.writer_blocked()):
        return {"state": "unavailable"}

    def check_version():
        with closing(homecare_store.connect_readonly(DB)) as reader:
            if reader.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
                raise ValueError("invalid_fields")
        return {}

    try:
        return locked_command.run_locked(work, under_lock=check_version, wait_s=1,
                                         transport_deadline=deadline) or {"state": "busy"}
    except writer_lock.RunLockLost:
        return {"state": "unavailable"}
