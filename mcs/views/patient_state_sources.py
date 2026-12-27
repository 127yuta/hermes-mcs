"""訪問前の確認用に、閲覧可能な部屋の状態と原資料の版、取得時点を分けて返す。"""
import json

import generation_store
from inference_dependency_loss import source_bindings
from local_chat_vocabulary import ITEM_STATES, STATE_ITEMS, STATE_SOURCES, STATE_SUBJECTS
from mcs_util import payload_hash
import patient_context_room_links
import patient_context_status
import patient_context_view
import patient_post_matching


def _room(view, project, cfg):
    db = view.db
    evidence = patient_context_view.evidence(db, project, cfg=cfg)
    fresh = patient_context_status.freshness(db, project, evidence, now=view.meta["generated_at"])
    if fresh["analysis"] == "out_of_scope":
        return None
    states = patient_context_view.state_items(db, evidence)
    rows = [row for row in states["rows"] if row["source"] == "chat"]
    messages = list(dict.fromkeys(row["message_id"] for row in rows))
    times = dict(db.execute("SELECT message_id,first_seen FROM messages WHERE project_id=? "
                            "AND message_id IN (SELECT value FROM json_each(?))", (project, json.dumps(messages))))
    bindings = {}
    for offset in range(0, len(messages), 64):
        batch = messages[offset:offset + 64]
        bindings.update(zip(batch, source_bindings(db, [(project, mid) for mid in batch])))
    result = []
    for row in rows:
        mid = row["message_id"]
        binding = bindings.get(mid)
        if not binding or not row.get("content_hash"):
            continue
        # Exclude extraction ids, publication times and derived state labels. Reprocessing an
        # unchanged occurrence neither confirms it nor cancels the pharmacist's confirmation.
        fact = payload_hash([row[k] for k in ("item", "subject", "text", "observed_day", "observed_from",
                                               "source_kind", "profession", "certainty")] +
                            [sorted((v["key"], str(v["value"]), v["unit"] or "") for v in row["values"])])
        source = dict(kind="post", source_id=mid, row_key=project, message_id=mid, project_id=project,
                      source_version=binding + ":" + row["content_hash"], revision=row["source_revision"], fact_id=fact)
        result.append(dict(item=row["item"], label=STATE_ITEMS[row["item"]], subject=row["subject"],
                           subject_label=STATE_SUBJECTS[row["subject"]], text=row["text"], values=row["values"],
                           state=row["state"], state_label=ITEM_STATES.get(row["state"]), source_kind=row["source_kind"],
                           source_label=STATE_SOURCES.get(row["source_kind"]), profession=row["profession"],
                           observed_day=row["observed_day"], observed_from=row["observed_from"],
                           observed_text=row["observed_text"], recorded_at=row["recorded_at"], acquired_at=times.get(mid),
                           source=source))
    if states["outdated"]:
        fresh.update(analysis="invalidated", publication="unavailable")
    fresh["analysis_label"] = ("原資料の変更を確認してください" if states["outdated"] else
                               patient_context_status.STATUS_JA.get(fresh["analysis"], patient_context_status.UNKNOWN_STATUS_JA))
    return {"items": result, "fresh": fresh, "partial": bool(rows) and not states["published"] or bool(states["outdated"])
            or len(result) != len(states["rows"]) or bool(evidence["unanalysed_posts"])}


def reports(view, projects, *, cfg):
    """Run only under the patient-scoped publication reader; clinical judgements are never cached."""
    items, rooms = [], {}
    partial = False
    for project in projects:
        with patient_context_room_links.reading():
            revision = patient_context_room_links.revision(project)
            room = generation_store.reuse_projection(view.db, "state_sources", (project, revision), cfg,
                                                     lambda: _room(view, project, cfg))
            if revision != patient_context_room_links.revision(project):
                raise ValueError("patient_context_read_changed")
        if room is None:
            continue
        rooms[project] = room["fresh"]
        items.extend(room["items"])
        partial |= room["partial"] or room["fresh"]["analysis"] not in ("complete", "empty", "excluded")
    status = "unavailable" if not rooms else "partial" if partial else "ok" if items else "empty"
    return {"items": items, "rooms": rooms, "status": status, "snapshot": view.meta}


def original(view, projects, *, cfg, source):
    """A citation opens only the visible version on which the observation was based."""
    return patient_post_matching.original(view, projects, item={
        "project_id": source["project_id"], "post_id": source["message_id"],
        "binding": source["source_version"].partition(":")[0]})
