"""Slack channel-kind classification shared by setup and delivery."""
from __future__ import annotations

import re

from .channel_kind_store import write_channel_kinds

_CHANNEL_ID = re.compile(r"^[CGD][A-Z0-9_]+$")


def is_channel_id(value) -> bool:
    """Whether ``value`` is an opaque Slack channel ID (never a channel name)."""
    return isinstance(value, str) and _CHANNEL_ID.fullmatch(value) is not None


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


async def classify_channels(client, root, channel_ids, *, log=None) -> dict[str, str]:
    """Read-only conversations.info classification for opaque Slack channel IDs."""
    ids = sorted({cid for cid in (channel_ids or ()) if is_channel_id(cid)})
    if not ids:
        return {}
    kinds = {}
    for channel_id in ids:
        kind = "unverified" if client is None else await conversation_kind(client, channel_id)
        kinds[channel_id] = kind
        if log is not None and kind in ("public", "unverified"):
            log("slack_route_channel_" + kind,
                channel_id=channel_id, channel_kind=kind)
    try:
        write_channel_kinds(root, kinds)
    except OSError:
        pass
    return kinds
