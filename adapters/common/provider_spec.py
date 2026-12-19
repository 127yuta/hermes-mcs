"""Validate versioned processing evidence and the matching text sealed in a card."""
from __future__ import annotations

# The adapter can validate cards without processing metadata before the
# runner modules are loaded. Import processing_route only on versioned paths.
_HEADER_FIELDS = ("provider_scope", "visible_providers", "processing_status", "provider_sequence",
                  "context_progress", "extraction_progress")
_POST_STATES = frozenset(("done", "partial", "skipped", "unused", "pending", "failed", "unknown"))
_FOLLOWUP_STATES = _POST_STATES | {"incomplete", "attention", "unverified"}


def _fields(parts):
    """Index each occurrence. Duplicates and metadata on other containers must be rejected."""
    found = {key: [] for key in (*_HEADER_FIELDS, "provider_states")}
    for item in parts["containers"]:
        if isinstance(item, dict):
            for key in found.keys() & item.keys():
                found[key].append(item)
    display = parts.get("processing_display_version")
    if found["context_progress"] and display not in (3, 4, 5):
        raise ValueError("bad_context_progress")
    if found["extraction_progress"] and display != 5:
        raise ValueError("bad_extraction_progress")
    footer = parts.get("footer")
    if isinstance(footer, list) and any(
            isinstance(item, dict) and any(key in item for key in _HEADER_FIELDS)
            for item in footer):
        raise ValueError("bad_provider_states")
    return found


def _states(container, allowed):
    from processing_route import PROVIDERS

    values = container.get("provider_states")
    if (not isinstance(values, dict) or values.keys() != set(PROVIDERS)
            or any(not isinstance(value, str) or value not in allowed for value in values.values())):
        raise ValueError("bad_provider_states")
    return values


def _validate_legacy_posts(posts):
    """Version 1 sealed the readable fallback on each post instead of in a header."""
    from processing_route import provider_text

    for post in posts:
        values = _states(post, _POST_STATES)
        if (post.get("type") != "text" or post.get("rule") is not True
                or not isinstance(post.get("text"), str)
                or not post["text"].endswith("\n" + provider_text(values))):
            raise ValueError("bad_provider_states")


def _header(fields, version):
    from processing_route import PROVIDERS, validate_visible_providers

    scoped = fields["provider_scope"]
    if len(scoped) != 1:
        raise ValueError("bad_provider_states")
    header = scoped[0]
    if (header["provider_scope"] != "header" or header.get("type") != "text"
            or "rule" in header or "provider_states" not in header):
        raise ValueError("bad_provider_states")
    visible = fields["visible_providers"]
    if version in (3, 4):
        if len(visible) != 1 or visible[0] is not header:
            raise ValueError("bad_provider_states")
        selected = validate_visible_providers(header["visible_providers"])
    elif visible:
        raise ValueError("bad_provider_states")
    else:
        selected = list(PROVIDERS)
    return header, selected


def _validate_progress(header, selected, fields, display):
    from processing_route import (PROCESSING_STATUS_LABELS, valid_context_progress,
                                  valid_extraction_progress, validate_provider_sequence)

    for key in ("processing_status", "provider_sequence"):
        if len(fields[key]) != 1 or fields[key][0] is not header:
            raise ValueError("bad_provider_states")
    status = header["processing_status"]
    if (not isinstance(status, str) or status not in PROCESSING_STATUS_LABELS
            or status == "pending" and display != 5):
        raise ValueError("bad_provider_states")
    sequence = validate_provider_sequence(selected, header["provider_sequence"])
    # Context is mandatory on v3/v5 displays, optional on v4.
    contexts = fields["context_progress"]
    if display in (3, 5) or (display == 4 and contexts):
        if (contexts != [header] or selected != ["jev", "local"] or sequence is not None
                or not valid_context_progress(header.get("context_progress"))):
            raise ValueError("bad_context_progress")
    if display == 5 and (fields["extraction_progress"] != [header]
                         or not valid_extraction_progress(header.get("extraction_progress"))):
        raise ValueError("bad_extraction_progress")


def _validate_aggregate(containers, header, display):
    from processing_route import PROVIDERS, aggregate_provider_states

    if (len(containers) < 2 or containers[1] is not header
            or not isinstance(containers[0], dict) or containers[0].get("type") != "heading"):
        raise ValueError("bad_provider_states")
    followup = display in (2, 3, 4, 5)
    allowed = _FOLLOWUP_STATES if followup else _POST_STATES
    posts = []
    for item in containers:
        if not isinstance(item, dict) or item is header:
            continue
        if item.get("type") == "text" and item.get("rule") is True:
            posts.append(_states(item, allowed) if "provider_states" in item
                         else dict.fromkeys(PROVIDERS, "unknown"))
        elif "provider_states" in item:
            raise ValueError("bad_provider_states")
    values = _states(header, allowed | {"used"})
    if values != aggregate_provider_states(posts, followup=followup):
        raise ValueError("bad_provider_states")


def _fallbacks(header, selected, version, display):
    """Return only the text forms that the declared writer version could have sealed."""
    import processing_route as route

    sequence = header.get("provider_sequence")
    providers = route.provider_text(header["provider_states"], selected, sequence)
    if version != 4:
        return [providers]
    status = route.PROCESSING_STATUS_LABELS[header["processing_status"]]
    if "context_progress" not in header:
        order = " → ".join(route.PROVIDER_NAMES[key] for key in sequence) if sequence else "不明"
        return [f"{status} · 採用結果の処理順: {order} · {providers}"]
    first = route.extraction_progress_text(header["extraction_progress"]) if display == 5 else status
    return [" · ".join(value for value in (first, progress, providers) if value)
            for progress in route.context_progress_texts(header["context_progress"], display)]


def validate_provider_states(spec, parts):
    """Reject ambiguous or inconsistent metadata before checking card capacity."""
    fields = _fields(parts)
    if "provider_states_version" not in parts and not any(fields.values()):
        return
    version = parts.get("provider_states_version")
    if (spec.get("kind") != "thread" or type(version) is not int
            or version not in (1, 2, 3, 4) or not fields["provider_states"]):
        raise ValueError("bad_provider_states")
    if version == 1:
        if any(fields[key] for key in _HEADER_FIELDS):
            raise ValueError("bad_provider_states")
        _validate_legacy_posts(fields["provider_states"])
        return

    header, selected = _header(fields, version)
    display = parts.get("processing_display_version")
    if version == 4:
        _validate_progress(header, selected, fields, display)
    elif fields["processing_status"] or fields["provider_sequence"]:
        raise ValueError("bad_provider_states")
    _validate_aggregate(parts["containers"], header, display)
    text = header.get("text")
    if (not isinstance(text, str) or len(text.splitlines()) != 1
            or not any(text == candidate or (text.endswith(" · " + candidate)
                                              and len(text) > len(candidate) + 3)
                       for candidate in _fallbacks(header, selected, version, display))):
        raise ValueError("bad_provider_states")
