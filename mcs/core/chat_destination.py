"""チャットの送り先を送信方式とチャンネルの組にそろえ、書き方の違う同じ宛先を同じものとして比べる。

A destination is written in several places: ``notify_target`` /
``notify_system_target`` / ``periodic_summary.target`` as ``transport:channel``
text (a Slack or Discord text target may carry a thread suffix), and
``notify.<transport>`` / ``notify.routes`` entries as a ``channel_id`` field.
Duplicate and separation checks compare the identity, never the raw text:
whitespace is dropped, a thread suffix names the same channel, and a Discord
numeric id is compared as an integer (``02`` is ``2``).
"""
from __future__ import annotations

import re

TRANSPORTS = ("slack", "discord", "lineworks")
_DIGITS = re.compile(r"[0-9]+")
_SLACK_CHANNEL_ID = re.compile(r"^[CGD][A-Z0-9_]+$")


def patient_delivery_off(cfg) -> bool:
    """Only an explicit opt-out disables arrivals. Missing or broken settings are not consent to discard."""
    if not isinstance(cfg, dict):
        return False
    notify = cfg.get("notify", {})
    target = cfg.get("notify_target")
    return isinstance(notify, dict) and notify.get("interactive", "off") == "off" and target == "off"


def is_slack_channel_id(channel) -> bool:
    """Whether ``channel`` is an opaque Slack channel ID (not a channel name like ``#ch``)."""
    return isinstance(channel, str) and _SLACK_CHANNEL_ID.fullmatch(channel) is not None


def identity(transport, channel) -> tuple[str, str] | None:
    """``(transport, canonical channel)``, or None when either part is unusable."""
    if transport not in TRANSPORTS or not isinstance(channel, str):
        return None
    channel = channel.strip()
    if transport in ("slack", "discord"):
        channel = channel.partition(":")[0].strip()     # a thread inside the channel is the channel
    if transport == "discord" and _DIGITS.fullmatch(channel):
        channel = str(int(channel))
    return (transport, channel) if channel else None


def target_identity(text) -> tuple[str, str] | None:
    """The identity of a ``transport:channel[:thread]`` text target, or None (``off``, ``local``, malformed)."""
    if not isinstance(text, str):
        return None
    transport, sep, channel = text.strip().partition(":")
    return identity(transport, channel) if sep else None


def default_identity(notify) -> tuple[str, str] | None:
    """The identity of the implicit ``default`` card route: the active transport's channel."""
    if not isinstance(notify, dict):
        return None
    active = notify.get("interactive")
    scope = notify.get(active) if active in TRANSPORTS else None
    return identity(active, scope.get("channel_id")) if isinstance(scope, dict) else None


def route_identities(notify) -> dict[tuple[str, str], str]:
    """``{identity: route id}`` of the card destinations: ``default`` and every
    ``notify.routes`` entry; the first spelling of a destination wins."""
    default = default_identity(notify)
    found = {default: "default"} if default is not None else {}
    entries = notify.get("routes") if isinstance(notify, dict) else None
    for index, entry in enumerate(entries if isinstance(entries, list) else ()):
        if isinstance(entry, dict) \
                and (key := identity(entry.get("transport"), entry.get("channel_id"))) is not None:
            route_id = entry.get("route_id")
            found.setdefault(key, route_id.strip() if isinstance(route_id, str) else str(index))
    return found


def configured_channels(cfg, transport: str) -> tuple[frozenset[str], frozenset[str]]:
    """``(all_channels, patient_bearing_channels)`` configured for ``transport``.

    Covers text targets (``notify_target``, ``notify_system_target``,
    ``periodic_summary.target``) and card routes (``notify``) with one shared
    definition so diagnostics and gateway classification inspect the same set.
    """
    if not isinstance(cfg, dict) or transport not in TRANSPORTS:
        return frozenset(), frozenset()
    import summary_schedule

    expected, patient_bearing = set(), set()
    for value, bearing in ((cfg.get("notify_target"), True),
                           (cfg.get("notify_system_target"), False),
                           (summary_schedule.configured_target(cfg), True)):
        key = target_identity(value)
        if key is not None and key[0] == transport:
            expected.add(key[1])
            if bearing:
                patient_bearing.add(key[1])
    for key in route_identities(cfg.get("notify")):
        if key is not None and key[0] == transport:
            expected.add(key[1])
            patient_bearing.add(key[1])
    return frozenset(expected), frozenset(patient_bearing)
