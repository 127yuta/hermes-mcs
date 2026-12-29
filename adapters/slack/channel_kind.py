"""Slack channel-kind classification shared by setup and delivery."""
from __future__ import annotations

import time

from .channel_kind_store import hold_versions, is_channel_id, known_holds, pending_channels, write_channel_kinds


def _payload(value):
    data = getattr(value, "data", value)
    return data if isinstance(data, dict) else {}


def channel_ext_shared(value) -> bool:
    """Slack Connect or Enterprise Grid cross-workspace shared channel."""
    return isinstance(value, dict) and (
        value.get("is_shared") is True or value.get("is_ext_shared") is True)


async def conversation_kind(client, channel_id) -> str:
    """Classify one channel through the caller-owned client.

    Lookup failures intentionally mean ``unverified``: they never block a
    send by themselves. The native client's own timeout bounds the call.
    """
    try:
        data = _payload(await client.conversations_info(channel=channel_id))
    except Exception:
        return "unverified"
    channel = data.get("channel") if data.get("ok") is True else None
    if not isinstance(channel, dict):
        return "unverified"
    if channel_ext_shared(channel):
        return "external_shared"
    if channel.get("is_im") is True or str(channel_id).startswith("D"):
        return "dm"
    if channel.get("is_private") is True:
        return "private"
    return "public"


async def classify_channels(client, root, channel_ids, *, log=None, configured=None,
                            current=None, on_hold=None, recovering=False) -> dict[str, str]:
    """Read-only conversations.info classification for opaque Slack channel IDs."""
    ids = sorted({cid for cid in (channel_ids or ()) if is_channel_id(cid)})
    if not ids:
        return {}
    kinds = {}
    if current is not None:
        current()
    try:
        before = hold_versions(root, ids)
    except OSError:
        before = {}  # no evidence for releasing a hold on this pass
    started = time.time()
    for channel_id in ids:
        kind = "unverified" if client is None else await conversation_kind(client, channel_id)
        # The next lookup can stall or be cancelled. Stop this worker first,
        # then publish the observation for other senders before any more I/O.
        if kind == "external_shared" and on_hold is not None:
            on_hold(channel_id)
        if current is not None:
            current()
        try:
            held = write_channel_kinds(root, {channel_id: kind}, configured=configured,
                                       started=started, only_missing=recovering, before=before)
        except OSError:
            held = known_holds(root, (channel_id,))
        if channel_id in held:
            kind = "external_shared"
            if on_hold is not None:
                on_hold(channel_id)
        kinds[channel_id] = kind
        if log is not None and kind in ("public", "unverified"):
            log("slack_route_channel_" + kind,
                channel_id=channel_id, channel_kind=kind)
    return kinds


async def recover_channels(client, settings, current, *, exclude=(), on_hold=None):
    """Recheck only missing or failed observations through the verified client."""
    root = settings.get("data_root")
    ids = settings.get("diagnostic_channel_ids")
    if not root or not ids:
        return {}
    try:
        with pending_channels(root, set(ids).difference(exclude)) as (pending, kinds):
            if on_hold is not None:
                for cid, kind in kinds.items():
                    if kind == "external_shared":
                        on_hold(cid)
            if exclude and pending:
                # Claim one text-only probe. An interrupted send will not cause
                # another probe until the same cooldown as a failed lookup.
                current()
                pending = pending[:1]
                write_channel_kinds(root, {pending[0]: "unverified"}, only_missing=True)
            kinds.update(await classify_channels(client, root, pending, configured=ids,
                                                 current=current, on_hold=on_hold, recovering=True))
            return kinds
    except OSError:
        return {}
