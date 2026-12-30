"""Compare two verified room rosters without inferring membership event dates."""

from mcs_values import payload_hash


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
    paused = {(v["member"]["id"], v["field"]): v for v in previous.get("paused", ())}
    changes, pending = [], []
    # Phone evidence must not return to a previous state when a visible change resolves.
    # Keep one opaque revision per present member, independent of the displayed differences.
    contact_versions = {}

    def record(kind, before, after, old=None, previous_at=None):
        person = after or before
        uid = person["id"]
        stamp = current["attempted_at"]
        last_seen = stamp if after else previous["last_success_at"]
        if previous_at is None:
            previous_at = previous["last_success_at"]
        episode = old["episode"] if old else payload_hash([current["attempt_id"], uid, person["type"], kind])
        changes.append(dict(kind=kind, id=uid, type=person["type"], before=before, after=after,
                            episode=episode, continued=bool(old), last_seen_at=last_seen,
                            previous_at=old.get("previous_at", previous_at) if old else previous_at,
                            occurred_at=old["occurred_at"] if old else stamp))

    for uid in sorted(then.keys() | now.keys()):
        before, after = then.get(uid), now.get(uid)
        missing = prior.get((uid, "missing"))
        if after:
            prior_version = previous.get("contact_versions", {}).get(str(uid))
            contact_versions[str(uid)] = prior_version if before else current["attempt_id"]
        if not after:
            record("missing", before, None)
        elif not before:
            record("returned" if missing else "added", None, after)
        else:
            for kind in ("added", "returned"):
                if old := prior.get((uid, kind)):
                    record(kind, None, after, old)
            for field in ("facility", "professions"):
                # Preserve the original row and its date, never a synthetic
                # combination of a current station and an older profession.
                held = paused.get((uid, field))
                reference = held["member"] if held else before
                observed = held["observed_at"] if held else previous["last_success_at"]
                old = held["change"] if held else prior.get((uid, field))
                past = _value(reference, field)
                new = _value(after, field)
                if field == "facility" and new is not None and new != past:
                    contact_versions[str(uid)] = current["attempt_id"]
                if past is None:
                    continue
                if new is None:
                    pending.append(dict(field=field, member=reference, observed_at=observed, change=old))
                elif new == past:
                    if old:
                        record(field, old["before"], after, old, observed)
                elif not old or _value(old["before"], field) != new:
                    record(field, reference, after, previous_at=observed)
    return changes, pending, contact_versions
