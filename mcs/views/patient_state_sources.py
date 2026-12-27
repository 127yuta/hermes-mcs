"""訪問前の確認用に、閲覧可能な部屋の状態と原資料の版、取得時点を分けて返す。"""
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
import heapq
from itertools import islice
import json
from types import MappingProxyType

import generation_store
from inference_dependency_loss import SOURCE_BINDING_COLUMNS, source_binding_from_columns
import original_source_keys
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
    rows = states["rows"]
    messages = sorted({r["message_id"] for r in rows if r["source"] == "chat"})
    posts = {r[0]: (r[1], source_binding_from_columns(r[2:])) for r in db.execute(
        f"SELECT m.message_id,m.first_seen,{SOURCE_BINDING_COLUMNS} FROM messages m "
        "WHERE m.project_id=? AND m.message_id IN (SELECT value FROM json_each(?))", (project, json.dumps(messages)))}
    # Only use the pages verified by evidence(), including the current OCR policy and parent room.
    pages = {i["source_key"]: i for i in evidence["items"]
             if i.get("source") == "attachment_ocr" and i.get("source_binding")}
    received = dict(db.execute(
        "SELECT attachment_id,downloaded_at FROM attachments WHERE attachment_id IN (SELECT value FROM json_each(?))",
        (json.dumps([p["attachment_id"] for p in pages.values()]),))) if pages else {}
    found = {r["id"]: r.get("found_at") for r in evidence["context_facts"] if r.get("id")}
    result = []
    for row in rows:
        if not row.get("content_hash"):
            continue
        if row["source"] == "chat":
            mid = row["message_id"]
            acquired, binding = posts.get(mid, (None, None))
            if not binding:
                continue
            source = dict(kind="post", source_id=mid, message_id=mid, revision=row["source_revision"])
        elif row["source"] == "attachment_ocr":
            page = pages.get(row["source_key"])
            if not page or page["content_hash"] != row["content_hash"]:
                continue
            attachment = page["attachment_id"]
            acquired, binding = received.get(attachment), page["source_binding"]
            source = dict(kind="attachment_ocr", source_id=f"{attachment}:{page['page']}",
                          source_key=row["source_key"], revision=page["source_artifact_id"],
                          message_id=page["parent_message_id"], attachment_id=attachment, page=page["page"])
        else:
            continue
        # Exclude extraction ids, publication times and derived state labels. Reprocessing an
        # unchanged occurrence neither confirms it nor cancels the pharmacist's confirmation.
        fact = payload_hash([row[k] for k in ("item", "subject", "text", "observed_day", "observed_from",
                                               "source_kind", "profession", "certainty")] +
                            [sorted((v["key"], str(v["value"]), v["unit"] or "") for v in row["values"])])
        source.update(row_key=project, project_id=project, source_version=binding + ":" + row["content_hash"], fact_id=fact)
        result.append(dict(item=row["item"], label=STATE_ITEMS[row["item"]], subject=row["subject"],
                           subject_label=STATE_SUBJECTS[row["subject"]], text=row["text"], values=row["values"],
                           state=row["state"], state_label=ITEM_STATES.get(row["state"]), source_kind=row["source_kind"],
                           source_label=STATE_SOURCES.get(row["source_kind"]), profession=row["profession"],
                           observed_day=row["observed_day"], observed_from=row["observed_from"],
                           observed_text=row["observed_text"], recorded_at=row["recorded_at"], acquired_at=acquired,
                           found_at=found.get(row.get("fact_id")), source=source))
    if states["outdated"]:
        fresh.update(analysis="invalidated", publication="unavailable")
    fresh["analysis_label"] = ("原資料の変更を確認してください" if states["outdated"] else
                               patient_context_status.STATUS_JA.get(fresh["analysis"], patient_context_status.UNKNOWN_STATUS_JA))
    return {"items": result, "fresh": fresh, "partial": bool(rows) and not states["published"] or bool(states["outdated"])
            or len(result) != len(states["rows"]) or bool(evidence["unanalysed_posts"])}


_COMPARISON = ("key", "item", "label", "subject", "state", "source_kind", "observed_day", "observed_from", "recorded_at")


def _project(row):
    # Only scalar comparison fields and source identifiers are shared. Quoted text and
    # structured values stay encoded until the screen has selected the actual citations.
    fields = {name: row[name] for name in _COMPARISON}
    display = {k: v for k, v in row.items() if k not in fields and k != "source"}
    return MappingProxyType(fields), MappingProxyType(row["source"].copy()), json.dumps(display, ensure_ascii=False)


def expand(items):
    """Restore display fields only for observations included in the authorized response."""
    for row in items:
        if (display := row.pop("_display", None)) is not None:
            row.update(json.loads(display))


@dataclass(frozen=True, slots=True)
class _Index:
    """Immutable publication facts only. No confirmation, visibility decision or decoded record is shared."""
    rows: MappingProxyType
    newest: tuple
    sources: MappingProxyType
    ordered: MappingProxyType
    unchecked: MappingProxyType
    edition: str

    def __deepcopy__(self, memo):
        # reuse_projection copies the room. Nested maps are read-only and contain only scalar values.
        return self


def _ordered(groups, *, reverse=False):
    return MappingProxyType({key: tuple(sorted(values, reverse=reverse)) for key, values in groups.items()})


def _indexed_room(view, project, cfg, patient, link):
    room = _room(view, project, cfg)
    if not room or patient is None:
        return room
    rows, newest = {}, []
    sources, ordered, unchecked = defaultdict(list), defaultdict(list), defaultdict(list)
    for row in room.pop("items"):
        source = row["source"]
        source["link"] = link
        key = row["key"] = payload_hash([patient, source])
        item, day = row["item"], row["observed_day"] or ""
        duplicate = key in rows
        rows[key] = _project(row)
        if duplicate:
            continue
        newest.append((day, row["recorded_at"] or 0, key))
        sources[source["kind"], source["source_id"], item].append(key)
        ordered[item].append((day, key))
        if row["source_kind"] != "quoted":
            unchecked[item, row["subject"]].append((not day, day, key))
    room["index"] = _Index(MappingProxyType(rows), tuple(sorted(newest, reverse=True)), _ordered(sources),
                           _ordered(ordered), _ordered(unchecked, reverse=True), payload_hash(sorted(rows)))
    return room


def _page(indexes, links, limit, references, confirmed):
    """Only checked or witnessed observations can conflict. Preserve source replacements and unknown dates."""
    newest = heapq.merge(*(index.newest for index in indexes.values()), reverse=True)
    selected = {key for _, _, key in islice(newest, limit)}
    for project, link, kind, ident, item in references:
        if project in indexes and links.get(project, 0) == link:
            selected.update(indexes[project].sources.get((kind, ident, item), ()))
    if not selected.isdisjoint(confirmed):
        # changes() checks for any undated or more recent unconfirmed report per subject and item.
        for index in indexes.values():
            for group in index.unchecked.values():
                for _, _, key in group:
                    if key not in confirmed:
                        selected.add(key)
                        break

    def adjacent(item, start, end):
        # Selected rows may move when a pharmacist supplies a more precise time. Their new
        # order is handled by the comparator. Only an omitted report can break this adjacency.
        for index in indexes.values():
            order = index.ordered.get(item, ())
            pos = bisect_right(order, start)
            while pos < len(order) and order[pos] < end:
                if order[pos][1] not in selected:
                    return False
                pos += 1
        return True

    return selected, adjacent


def reports(view, projects, *, cfg, ledger_patient=None, link_heads=None, limit=None, detail=None,
            references=(), confirmed=()):
    """Run only under the patient-scoped publication reader; clinical judgements are never cached."""
    patient = ledger_patient
    items, rooms, indexes = [], {}, {}
    partial = False
    links = link_heads(projects) if link_heads else {}
    for project in projects:
        link = links.get(project, 0)
        with patient_context_room_links.reading():
            revision = patient_context_room_links.revision(project)
            room = generation_store.reuse_projection(view.db, "state_sources", (project, revision, patient, link), cfg,
                                                     lambda: _indexed_room(view, project, cfg, patient, link))
            if revision != patient_context_room_links.revision(project):
                raise ValueError("patient_context_read_changed")
        if room is None:
            continue
        rooms[project] = room["fresh"]
        if patient is None:
            items.extend(room["items"])
        else:
            indexes[project] = room["index"]
        partial |= room["partial"] or room["fresh"]["analysis"] not in ("complete", "empty", "excluded")
    total = sum(len(index.rows) for index in indexes.values())
    status = "unavailable" if not rooms else "partial" if partial else "ok" if items or total else "empty"
    out = {"items": items, "rooms": rooms, "status": status, "snapshot": view.meta}
    if patient is not None:
        out.update(editions={p: index.edition for p, index in indexes.items()}, total=total,
                   links={p: links[p] for p in rooms if p in links})
        selected = None
        if detail is not None:
            selected = (detail,)
        elif limit and total > limit:
            selected, out["adjacent"] = _page(indexes, links, limit, references, confirmed)
        for index in indexes.values():
            rows = index.rows.values() if selected is None else (index.rows[k] for k in selected if k in index.rows)
            for fields, source, display in rows:
                row = fields.copy()
                row.update(source=source.copy(), _display=display)
                items.append(row)
        if detail is not None:
            expand(items)
    return out


def original(view, projects, *, cfg, source):
    """A citation opens only the visible version on which the observation was based."""
    if source["kind"] == "attachment_ocr":
        project = source["project_id"]
        settings = (cfg or {}).get("attachment_ocr")
        if project not in projects or not isinstance(settings, dict) or settings.get("enabled") is not True:
            return None
        page = original_source_keys.source(view.db, project, source["source_key"])
        if (not page or page["source"] != "attachment_ocr" or page["parent_message_id"] != source["message_id"]
                or page["attachment_id"] != source["attachment_id"] or page["page"] != source["page"]
                or page["source_artifact_id"] != source["revision"]
                or page["_source_binding"] + ":" + page["content_hash"] != source["source_version"]):
            return None
        return {"body_text": page["body_text"], "attachment_id": page["attachment_id"], "page": page["page"]}
    return patient_post_matching.original(view, projects, item={
        "project_id": source["project_id"], "post_id": source["message_id"],
        "binding": source["source_version"].partition(":")[0]})
