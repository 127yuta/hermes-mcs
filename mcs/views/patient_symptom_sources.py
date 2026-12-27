"""患者の状態と同じ根拠を、指定期間の症状・薬の記載として読み直す（#930）。"""
from datetime import datetime

from inference_dependency_loss import source_bindings
from local_chat_vocabulary import ITEM_STATES, STATE_SOURCES
import mcs_queries
import patient_context_view
import patient_post_matching
from site_time import JST, observation_timestamp


def _day(stamp):
    if observation_timestamp(stamp) is not None:
        return datetime.fromtimestamp(stamp, JST).date().isoformat()
    return ""


def _reports(db, project, evidence, start, end):
    state = patient_context_view.state_items(db, evidence, symptoms=True)
    rows = []
    for item in state["rows"]:
        if (item["subject"] != "patient" or item["source"] != "chat" or
                item["item"] not in ("pain", "sleep", "excretion", "medication", "observation")):
            continue
        day = item["observed_day"] or _day(item["recorded_at"])
        if not start <= day <= end:
            continue
        medication = item["item"] == "medication"
        reason = None
        if medication:
            reason = {"quoted": "quote", "hearsay": "reported"}.get(item["source_kind"], "mention")
        rows.append(dict(kind="mention" if medication else "observation", day=day, observed_at=item["observed_day"],
                         precision="day" if item["observed_day"] else "unknown", recorded_at=item["recorded_at"],
                         source="post", project_id=project, message_id=item["message_id"],
                         version=item["source_revision"], informant=item["profession"], text=item["text"],
                         item=item["item"], values=item["values"], state_label=ITEM_STATES.get(item["state"]),
                         source_label=STATE_SOURCES.get(item["source_kind"]),
                         source_kind=item["source_kind"], observed_from=item["observed_from"],
                         certainty=item["certainty"], excluded=reason))
    return rows, state["outdated"] > 0 or not state["published"]


def reports(view, projects, *, cfg, start, end):
    """Called by the patient-scoped publication reader, after access logging and ownership checks."""
    pending = 0
    attachments = 0
    rows = []
    partial = False
    complete_at = []
    since = int(datetime.fromisoformat(start).replace(tzinfo=JST).timestamp())
    until = int(datetime.fromisoformat(end).replace(tzinfo=JST).timestamp()) + 86400
    for project in projects:
        ev = patient_context_view.evidence(view.db, project, cfg=cfg)
        found, incomplete = _reports(view.db, project, ev, start, end)
        rows.extend(found)
        pending += sum(start <= _day(stamp) <= end for stamp in ev["unanalysed_posts"])
        partial |= any(not _day(stamp) for stamp in ev["unanalysed_posts"])
        room = view.db.execute("SELECT fetch_state,history_floor,last_complete_fetch FROM patients WHERE project_id=?", (project,)).fetchone()
        complete_at.append(observation_timestamp(room[2]) if room else None)
        partial |= incomplete or not room or room[0] != "complete" or not (room[1] == -1 or 0 < (room[1] or 0) <= since)
        messages = list(view.db.execute(
            "SELECT message_id,body_state FROM messages WHERE project_id=? AND body_state IS NOT 'deleted' "
            "AND posted_at_ts>=? AND posted_at_ts<?", (project, since, until)))
        partial |= any(r[1] != "full" for r in messages)
        ocr = mcs_queries.attachment_ocr_coverage(view.db, project, cfg, message_ids=[r[0] for r in messages])
        if ocr["mode"] != "on":
            attachments = None
        elif attachments is not None:
            attachments += ocr["pending"] + ocr["clinical_pending"]
            partial |= not ocr["complete"]
    for offset in range(0, len(rows), 64):
        batch = rows[offset:offset + 64]
        bindings = source_bindings(view.db, [(r["project_id"], r["message_id"]) for r in batch])
        for row, binding in zip(batch, bindings):
            row["binding"] = binding
            partial |= not binding
    through = min(complete_at) if complete_at and all(complete_at) else None
    return {"state": "partial" if partial or not through else "ok", "as_of": through, "pending": pending,
            "attachments": attachments, "items": [row for row in rows if row["binding"]]}


def original(view, projects, *, cfg, row):
    """Refuse replaced or withdrawn post occurrences even if the same id is reused."""
    return patient_post_matching.original(view, projects, item={"project_id": row["project_id"],
                                          "post_id": row["message_id"], "binding": row["binding"]})
