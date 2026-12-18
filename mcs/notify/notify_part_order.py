"""通知パートの添付と投稿の並び順および再利用できる既存投稿を決める。"""
from __future__ import annotations

import json
from mcs_util import positive
from notify_scope import scope_matches, stored_scope


def face_posts(db, card, parts, content, present, *,
               post_action_slots=0) -> tuple:
    """([face post], message ids the card face carries whole) for a
    thread card whose transport shows bodies on the card: each shown
    post's stamp rows (the same row its thread post had) and its
    original, in page order, while the original fits one folded block
    and the face stays within one message. A post that does not fit, and
    every post after it, keeps its thread post (no text is dropped).
    A transport without ``BODY_ON_FACE`` (``FACE_STAMPS`` only) gets each
    post's non-empty stamp rows and no message ids, while the face stays
    within its text budget: its thread keeps every body and stamp row."""
    import notify_render
    whole = (getattr(present, "BODY_ON_FACE", False)
             or (parts.get("chat_format_version") == 1
                 and getattr(present, "CHAT_BODY_ON_FACE", False)))
    rules = [i for i, c in enumerate(parts["containers"])
             if c.get("rule") and c.get("type") == "text"]
    posts, mids = [], set()
    for at, mid in zip(rules, content["shown"]):
        m = db.execute("SELECT sender_id,body_text,body_state FROM messages "
                       "WHERE message_id=? AND project_id=?",
                       (mid, card["project_id"])).fetchone() if positive(mid) else None
        if m is None:
            break
        if m["body_state"] == "deleted":
            if whole:
                mids.add(mid)              # the face's deletion line is the whole post
            continue
        if not whole:
            rows = [ln for ln in notify_render.thread_stamp_row(
                db, mid, m["sender_id"]).split("\n") if ln]
            if rows:
                post = {"at": at, "stamps": rows}
                if present.face_text_cost(parts, [*posts, post]) > present.FACE_TEXT_MAX:
                    break
                posts.append(post)
            continue
        original = notify_render.original_post_text(db, mid, m)
        stamp = notify_render.thread_stamp_row(db, mid, m["sender_id"])
        post = {"at": at, "stamps": [ln for ln in stamp.split("\n") if ln],
                "original": original}
        cost = getattr(present, "face_text_cost", None)
        if len(original) > present.FACE_ORIGINAL_MAX \
                or present.face_block_count(parts, [*posts, post],
                                            slots=post_action_slots) > present.BLOCK_MAX \
                or (cost is not None and present.FACE_TEXT_MAX is not None
                    and cost(parts, [*posts, post]) > present.FACE_TEXT_MAX):
            break
        posts.append(post)
        mids.add(mid)
    return posts, frozenset(mids)


def _post_group_of(name, groups):
    """Body-part chunk name -> its post group key (``m:100#2`` and
    ``m:100:header#1`` belong to ``m:100``; ``m:1000`` never matches)."""
    for key, _mids in groups:
        if name == key or name.startswith(key + "#") or name.startswith(key + ":"):
            return key
    return None


def _chat_attachment_buckets(db, manifest, att_entries, groups, face_mids,
                             cleanup_keys, *, face_at=None):
    """Bucket each file once, keyed by the last live body index of its source post."""
    ids = [e["attachment_id"] for e in att_entries]
    ph = ",".join("?" * len(ids))
    mid_of = {r["attachment_id"]: r["message_id"] for r in db.execute(
        f"SELECT attachment_id,message_id FROM attachments "
        f"WHERE attachment_id IN ({ph})", ids)}
    mid_group = {mid: key for key, mids in groups for mid in mids}
    group_face = {key for key, mids in groups if mids and set(mids) <= face_mids}
    last_real = {}
    for i, entry in enumerate(manifest):
        if entry.get("kind") != "body_part" or entry.get("name") in cleanup_keys:
            continue
        group = _post_group_of(entry["name"], groups)
        if group is not None:
            last_real[group] = i

    leading, after, tail = {}, {}, []
    for entry in att_entries:
        mid = mid_of.get(entry["attachment_id"])
        group = mid_group.get(mid)
        if group in last_real:
            after.setdefault(last_real[group], []).append(entry)
        elif group in group_face:
            leading.setdefault(group, []).append(entry)
        else:
            tail.append(entry)
            continue
        if face_at is not None and mid in face_mids and not entry.get("unavailable"):
            entry["face_at"] = face_at.get(mid)
    lead = [e for key, _mids in groups for e in leading.get(key, ())]
    return lead, after, tail


def _insert_attachments(manifest, lead, after, tail):
    """Place card files after the thread anchor and post files after their body."""
    out = []
    for i, entry in enumerate(manifest):
        out.append(entry)
        if entry.get("kind") == "thread":
            out.extend(lead)
            lead = ()
        out.extend(after.get(i, ()))
    out.extend(lead)
    out.extend(tail)
    for i, entry in enumerate(out):
        entry["index"] = i
    return out


def _order_chat_attachment_parts(db, manifest, att_entries, groups, face_mids,
                                 cleanup_keys):
    """LINE WORKS sends files as individual messages, including unmapped files at the end."""
    buckets = _chat_attachment_buckets(db, manifest, att_entries, groups, face_mids, cleanup_keys)
    return _insert_attachments(manifest, *buckets)


def _discord_group(surface, entries):
    """Available files share a single atomic upload. Unavailable captions follow it."""
    members = [e for e in entries if e.get("unavailable") is not True]
    if not members:
        return entries
    anchor = {"part_id": f"file_group:{surface}", "kind": "file_group",
              "surface": surface, "members": [e["part_id"] for e in members]}
    captions = [e for e in entries if e.get("unavailable") is True]
    return [*members, anchor, *captions]


def _order_discord_file_groups(db, manifest, att_entries, groups, face_mids,
                               cleanup_keys, *, face_at=None):
    """Return ordered Discord groups and any files without a safe upload surface."""
    lead, after, tail = _chat_attachment_buckets(
        db, manifest, att_entries, groups, face_mids, cleanup_keys, face_at=face_at)
    unmapped = [e for e in tail if e.get("unavailable") is not True]
    tail = [e for e in tail if e.get("unavailable") is True]
    lead = _discord_group("card", lead)
    after = {i: _discord_group(manifest[i]["part_id"], entries) for i, entries in after.items()}
    return _insert_attachments(manifest, lead, after, tail), unmapped


def _discord_upload_targets(db, card, manifest):
    """Only a single delivered message/file pair can prove an existing Discord upload."""
    files = [part for part in manifest
             if part["kind"] == "attachment_part" and not part.get("unavailable")]
    if not files:
        return None
    targets = {(part["attachment_id"], part["sha256"], part["bytes"], part["name"]): set()
               for part in files}
    ids = [part["attachment_id"] for part in files]
    marks = ",".join("?" * len(ids))
    scope = stored_scope(card)
    for row in db.execute(
            f"""SELECT p.attachment_id, p.payload_sha256, p.bytes, p.name,
                       p.remote_id, p.remote_file_id, r.transport, r.profile,
                       r.application_id, r.guild_id, r.channel_id, r.team_id
                FROM notification_render_parts p
                JOIN notification_renders r ON r.delivery_id=p.delivery_id
                WHERE r.card_id=? AND r.state='delivered' AND p.state='delivered'
                  AND p.kind='attachment_part' AND p.attachment_id IN ({marks})
                  AND p.remote_file_id IS NOT NULL""", (card["card_id"], *ids)):
        identity = (row["attachment_id"], row["payload_sha256"], row["bytes"], row["name"])
        if identity in targets and None not in identity and scope_matches(row, scope):
            targets[identity].add((row["remote_id"], row["remote_file_id"]))
    hold = None
    for member in files:
        identity = (member["attachment_id"], member["sha256"], member["bytes"], member["name"])
        proven = targets[identity]
        if len(proven) == 1:
            member["prior_remote_id"], member["prior_remote_file_id"] = next(iter(proven))
        elif member.get("prior_remote_id"):
            hold = "attachment_upload_identity_unverified"
    return hold


def seal_discord_file_groups(db, card, spec, manifest):
    """Seal every group, including held plans, so the journal records the complete intent."""
    from adapters.common import spec as contract

    hold = _discord_upload_targets(db, card, manifest)
    by_id = {entry["part_id"]: entry for entry in manifest}
    over = len(manifest) > contract.MAX_PARTS
    for entry in manifest:
        if entry["kind"] != "file_group":
            continue
        members = [by_id[pid] for pid in entry["members"]]
        if (len(members) > contract.DISCORD_GROUP_MAX_MEMBERS
                or any(m.get("bytes", 0) > contract.DISCORD_GROUP_MAX_FILE_BYTES for m in members)
                or sum(m.get("bytes", 0) for m in members) > contract.DISCORD_GROUP_MAX_REQUEST_BYTES
                - contract.DISCORD_GROUP_REQUEST_OVERHEAD):
            over = True
        entry["sha256"] = contract.discord_file_group_sha256(spec, entry["surface"], members)
    return hold or ("discord_file_group_budget" if over else None)


def _provider_visibility(parts):
    import processing_route
    providers = processing_route.PROVIDERS
    if parts.get("provider_states_version") not in (3, 4):
        return providers
    headers = [item for item in parts.get("containers", [])
               if isinstance(item, dict) and item.get("provider_scope") == "header"]
    value = headers[0].get("visible_providers") if len(headers) == 1 else None
    return tuple(processing_route.validate_visible_providers(value))


def _reusable_lineworks_card(db, card, spec, parts, content, face_posts,
                             visible_providers):
    """The prior remote post that already shows this card's surface, else None.

    LINE WORKS updates reuse the delivered card when every visible field
    is unchanged, so unchanged containers/footers/actions stay one post.
    On a match the reused fields are copied into ``parts``."""
    if card["transport"] != "lineworks" or spec["op"] != "update":
        return None
    old = db.execute("SELECT spec_json FROM notification_renders WHERE card_id=? "
                     "AND state='delivered' ORDER BY render_rev DESC LIMIT 1",
                     (card["card_id"],)).fetchone()
    previous = json.loads(old[0]) if old and old[0] else None
    if not previous or "parts" not in previous:
        return None
    try:
        prior_visible = _provider_visibility(previous["parts"])
    except ValueError:
        prior_visible = None
    old_headers = [c for c in previous["parts"].get("containers", [])
                   if isinstance(c, dict) and c.get("provider_scope") == "header"]
    new_headers = [c for c in parts.get("containers", [])
                   if isinstance(c, dict) and c.get("provider_scope") == "header"]
    same_v4_header = (parts.get("provider_states_version") != 4
                      or (len(old_headers) == len(new_headers) == 1
                          and old_headers[0] == new_headers[0]))
    def strip_tokens(rows):
        return [[{k: v for k, v in b.items() if k != "token"}
                 for b in row] for row in rows]
    prior_view = db.execute("SELECT shown FROM notification_view_manifests WHERE manifest_id=?",
                            (previous["parts"]["manifest_id"],)).fetchone()
    # A versioned chat face carries originals the legacy card never
    # showed; reusing the old remote card would hide them.
    same_chat_face = (
        previous["parts"].get("chat_format_version")
        == parts.get("chat_format_version")
        and (previous["parts"].get(card["transport"]) or {}).get("face_posts")
        == (face_posts or None))
    if (prior_view and json.loads(prior_view[0]) == content["shown"]
            and previous["source_generation"] == spec["source_generation"]
            and previous["ui_revision"] == spec["ui_revision"]
            and scope_matches(previous["delivery"], stored_scope(card))
            and previous["parts"].get("provider_states_version") == parts.get("provider_states_version")
            and previous["parts"].get("processing_display_version") == parts.get("processing_display_version")
            and previous["parts"].get("processing_header_quiet") == parts.get("processing_header_quiet")
            # a changed preview_privacy must not restore the old push text
            and previous["parts"].get("preview_text") == parts.get("preview_text")
            and same_chat_face
            and same_v4_header
            and prior_visible == visible_providers
            and strip_tokens(previous["parts"]["action_rows"]) == strip_tokens(parts["action_rows"])):
        for field in ("containers", "footer", "action_rows", "preview_text"):
            if field in previous["parts"]:
                parts[field] = previous["parts"][field]
        return card["message_id"]
    return None
