"""提案・照会に職員が結んだ投稿と、返事の記載を公開済みの写しから照合する。"""
from datetime import datetime, timedelta
import json

import drug_map
import drug_timeline
from inference_dependency_loss import source_bindings
from mcs_queries import incomplete_reply_roots
from mcs_util import loads_dict, locate_quote_span, payload_hash, positive
from self_identity import self_sets
from signal_detectors import inquiry_reply_filter
from signal_evidence_queries import _self_author_pred, _self_post_pred
from site_time import JST

_LIMIT = 25
_ACK = frozenset({"承知しました", "確認しました", "拝見しました", "対応します", "確認します", "了解しました"})


def _minute(stamp):
    return datetime.fromtimestamp(stamp, JST).isoformat(timespec="minutes")[:16]


def _row(row, binding):
    return {"project_id": row["project_id"], "post_id": row["message_id"], "binding": binding,
            "at": _minute(row["posted_at_ts"]), "by": row["sender_name"] or "投稿者不明", "text": row["body_text"]}


def _typed_reply(view, row, cfg):
    """Only the current published extraction with a quote from this very post can populate an answer."""
    result = drug_timeline.mentions(view.reader, row["message_id"], cfg=cfg)
    if not result:
        return "unknown", None
    source, _ = result
    reply = (loads_dict(source[2]) or {}).get("reply")
    quote = reply.get("evidence") if isinstance(reply, dict) else None
    if not isinstance(quote, str) or not quote.strip() or locate_quote_span(row["body_text"], quote) is None:
        return "unknown", source[0]
    kind = reply.get("kind")
    if kind in ("ack", "intent") or quote.strip(" 。！!\n\t") in _ACK:
        return "receipt", source[0]
    return ("answer" if kind in ("answer", "done") else "unknown"), source[0]


def _addresses(inquiry, sender, folded):
    drug = drug_map.fold(inquiry["target_drug"])
    return bool(sender and sender == inquiry["to_whom"] and drug and drug in folded)


def _replies(view, root, inquiry, orgs, cfg, others):
    project, mid, stamp = root["project_id"], root["message_id"], root["posted_at_ts"]
    minimum = datetime.fromisoformat(inquiry["sent_at"]).replace(tzinfo=JST).timestamp()
    where, params = inquiry_reply_filter(project, mid, stamp, orgs, same_second_direct=True)
    other, extra = _self_author_pred(orgs, "reply")
    # Reserve the bounded window for direct replies first, then restore chronological display.
    rows = view.db.execute(
        "SELECT reply.* FROM messages reply, messages m WHERE " + where + other +
        " AND reply.posted_at_ts>=? AND reply.sender_id IS NOT m.sender_id AND TRIM(COALESCE(reply.organization,''))<>'' "
        "AND (reply.parent_id=m.message_id OR reply.parent_id IS NULL) "
        "ORDER BY reply.parent_id IS NULL,reply.posted_at_ts DESC,reply.message_id DESC LIMIT ?",
        (*params, *extra, minimum, _LIMIT + 1)).fetchall()
    covered = view.db.execute(
        "SELECT 1 FROM patients WHERE project_id=? AND fetch_state='complete' "
        "AND (history_floor=-1 OR history_floor BETWEEN 1 AND ?)", (project, stamp)).fetchone()
    partial = not covered or len(rows) > _LIMIT or bool(incomplete_reply_roots(view.db, project))
    items = []
    ambiguous = False
    own_id, colleagues = view._identity()
    rows = sorted(rows[:_LIMIT], key=lambda r: (r["posted_at_ts"], r["message_id"]))
    bindings = source_bindings(view.db, [(project, r["message_id"]) for r in rows])
    for row, binding in zip(rows, bindings):
        if not binding or row["body_state"] != "full" or not row["body_text"]:
            partial = True
            continue
        if not positive(row["sender_id"]) or row["sender_id"] == own_id or row["sender_id"] in colleagues:
            continue
        # A standalone post needs a unique addressed subject. A telephone answer cannot redirect
        # a late response to another inquiry, and a shared thread alone cannot identify one of them.
        standalone = row["parent_id"] is None
        body = drug_map.fold(row["body_text"]) if standalone else ""
        sender, at = row["sender_name"], _minute(row["posted_at_ts"])
        if standalone and not _addresses(inquiry, sender, body):
            continue
        kind, artifact = _typed_reply(view, row, cfg)
        if standalone and kind == "unknown":
            continue
        if any(other["sent_at"] <= at and (other["post_id"] == mid or
               (standalone and _addresses(other, sender, body))) for other in others):
            ambiguous = True
            continue
        if not artifact:
            partial = True
        item = _row(row, binding)
        item.update(kind=kind, artifact=artifact)
        if kind == "answer":
            item.update(answered_at=item["at"], answer_source=f"MCS 投稿 {row['message_id']}（{item['by'][:100]}）")
        items.append(item)
    return {"state": "partial" if partial else "ok", "items": items, "ambiguous": ambiguous}


def inquiry_posts(view, projects, *, inquiry, link, cfg, others=()):
    """An explicit root selection precedes any reading of reply candidates."""
    orgs, _, _ = self_sets(cfg.get("signals"), view.db)
    if not orgs:
        return None
    first = datetime.fromisoformat(inquiry["sent_at"]).replace(tzinfo=JST, hour=0, minute=0)
    predicate, params = _self_post_pred((), orgs, "m")
    rows = view.db.execute(
        "SELECT m.* FROM messages m WHERE m.project_id IN (SELECT value FROM json_each(?)) AND "
        "m.body_state='full' AND m.parent_id IS NULL AND m.posted_at_ts>=? AND m.posted_at_ts<? AND ("
        + predicate + ") ORDER BY m.posted_at_ts DESC,m.message_id DESC LIMIT ?",
        (json.dumps(projects), int(first.timestamp()), int((first + timedelta(days=1)).timestamp()),
         *params, _LIMIT + 1)).fetchall()
    bindings = source_bindings(view.db, [(r["project_id"], r["message_id"]) for r in rows[:_LIMIT]])
    choices, selected = [], None
    for row, binding in zip(rows, bindings):
        if not binding or not row["body_text"] or not positive(row["sender_id"]):
            continue
        item = _row(row, binding)
        item["key"] = payload_hash([inquiry["inquiry_id"], inquiry["version"], inquiry["link_version"], item])
        choices.append(item)
        if link == item["key"]:
            selected = (row, item)
    result = {"state": "partial" if len(rows) > _LIMIT else "ok", "choices": choices, "items": []}
    if selected:
        row, result["origin"] = selected
        result.update(_replies(view, row, inquiry, orgs, cfg, others))
        if len(rows) > _LIMIT:
            result["state"] = "partial"
    elif link:
        result["state"] = "changed"
    return result
