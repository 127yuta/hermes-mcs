"""Compare two verified room rosters without inferring membership event dates."""

from mcs_util import payload_hash


def _value(person, field):
    value = person[field]
    if field == "facility":
        return value if value and value.strip() else None
    if value is None or any(not item or not item.strip() for item in value):
        return None
    return frozenset(value)


def _identity(rows):
    return {row["id"]: row["type"] for row in rows}


def hold_reason(current, previous, pending_zero):
    """Withhold the whole comparison if an identity or a sudden empty roster is uncertain."""
    identities = _identity(current["rows"])
    if any(not kind or not kind.strip() for kind in identities.values()):
        return "identity_unknown"
    if not identities and (not current["explicit_zero"] or (
            previous and previous["rows"] and not pending_zero)):
        return "empty_unconfirmed"
    if previous:
        known = _identity(previous["rows"] + previous["changes"])
        if any(uid in known and known[uid] != kind for uid, kind in identities.items()):
            return "identity_changed"
    return None


def compare(previous, current):
    """Keep outstanding differences anchored to their first observation until resolved."""
    then = {p["id"]: p for p in previous["rows"]}
    now = {p["id"]: p for p in current["rows"]}
    prior = {(c["id"], c["kind"]): c for c in previous["changes"]}
    changes = []

    def record(kind, before, after, old=None):
        person = after or before
        uid = person["id"]
        stamp = current["attempted_at"]
        last_seen = stamp if after else previous["last_success_at"]
        episode = old["episode"] if old else payload_hash([current["attempt_id"], uid, person["type"], kind])
        changes.append(dict(kind=kind, id=uid, type=person["type"], before=before, after=after,
                            episode=episode, continued=bool(old), last_seen_at=last_seen,
                            occurred_at=old["occurred_at"] if old else stamp))

    for uid in sorted(then.keys() | now.keys()):
        before, after = then.get(uid), now.get(uid)
        missing = prior.get((uid, "missing"))
        if not after:
            record("missing", before, None)
        elif not before:
            record("returned" if missing else "added", None, after)
        else:
            for kind in ("added", "returned"):
                if old := prior.get((uid, kind)):
                    record(kind, None, after, old)
            for field in ("facility", "professions"):
                old = prior.get((uid, field))
                new = _value(after, field)
                past = _value(before, field)
                if new is None or past is None:
                    continue
                if new == past:
                    if old:
                        record(field, old["before"], after, old)
                elif not old or _value(old["before"], field) != new:
                    record(field, before, after)
    return changes
