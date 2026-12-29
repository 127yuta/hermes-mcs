"""採用時の控えは変更せず、引用と内部加筆の位置を保存操作の監査から復元する。"""
import hashlib
import json
from collections import defaultdict

from homecare_records import InvalidFields
from homecare_store import Conflict
from snapshot_access import table_exists


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def adopted(row, text):
    start = row["offset"]
    return ("rewrite" not in row.keys() and digest(text[start:start + row["length"]]) == row["inserted_digest"])


def width(use):
    return use["end"] - use["start"]


def current(db, rows, *, document=False):
    """Replay only the selected destinations. No text or mutable location goes into the original receipt."""
    uses = {r["use_id"]: dict(r) for r in rows}
    if not uses:
        return []
    by_target = defaultdict(list)
    for use in uses.values():
        by_target[use["target_id"]].append(use["use_id"])
    kinds = (["document.save", "document.correct", "document.correct_cancel"] if document
             else ["visit_record.update", "visit_record.correct"])
    snapshots = {}
    for key, kind, version, spans in db.execute(
            "SELECT entity_id,kind,json_extract(after_json,'$.version'),json_extract(after_json,'$.hearing_spans') "
            "FROM audit_events WHERE entity_id IN (SELECT value FROM json_each(?)) "
            "AND kind IN (SELECT value FROM json_each(?)) "
            "AND (kind IN ('document.correct','document.correct_cancel') OR json_type(after_json,'$.hearing_spans')='array') "
            "ORDER BY event_id", (json.dumps(sorted(by_target)), json.dumps(kinds))):
        if kind == "document.correct":
            snapshots[key] = (version, {i: uses[i].copy() for i in by_target[key]})
            continue
        if kind == "document.correct_cancel":
            # Restore the last confirmed offsets. A receipt created only in this draft
            # remains in history but cannot prevent a fresh adoption.
            if key not in snapshots:
                raise Conflict("version_conflict")
            start, previous = snapshots.pop(key)
            uses.update(previous)
            for use in previous.values():
                if start < use["target_version"] < version:
                    use["removed"] = True
            continue
        for ident, offset, length, signature, removed, *rewrite in json.loads(spans):
            if ident in uses and uses[ident]["target_id"] == key:
                uses[ident].update(offset=offset, length=length, inserted_digest=signature, removed=removed)
                if rewrite:
                    uses[ident]["rewrite"] = rewrite[0]
    return list(uses.values())


def record_uses(db, keys):
    """Read each adoption with its current offsets, including additions still private after removal."""
    if not keys or not table_exists(db, "pharmacy_hearing_uses"):
        return []
    rows = db.execute(
        "SELECT * FROM pharmacy_hearing_uses WHERE purpose='record' AND status='saved' "
        "AND target_id IN (SELECT value FROM json_each(?)) ORDER BY use_id", (json.dumps(sorted(keys)),))
    return sorted(current(db, rows), key=lambda u: -u["offset"])


def covered(text, ranges):
    """Keep offsets in the source. A separator without words is not another selectable statement."""
    merged = []
    for start, end in sorted(ranges):
        if merged and not text[merged[-1][1]:start].strip():
            merged[-1][1] = max(end, merged[-1][1])
        else:
            merged.append([start, end])
    if len(merged) == 1 and not (text[:merged[0][0]] + text[merged[0][1]:]).strip():
        return [[0, len(text)]]
    return merged


def reserved(records, uses):
    """A copy in the record cannot become a new, less restricted source of the same words."""
    held = defaultdict(list)
    for use in uses:
        if not use["length"]:
            continue
        key, field = use["target_id"], use["field"]
        text = records[key][field] or ""
        if text:
            held[key, field].append([use["offset"], use["offset"] + use["length"]]
                                    if adopted(use, text) else [0, len(text)])
    return held


def rewritten(use, text):
    """Release a rewritten pin only after review, and only if no verbatim copy remains anywhere."""
    signature = use.get("rewrite")
    if not signature or use.get("removed"):
        return False
    size = width(use)
    return all(digest(text[i:i + size]) != signature for i in range(len(text) - size + 1))


def cut(text, start, stop):
    if text[stop:stop + 1] == "\n":
        stop += 1
    elif start and text[start - 1] == "\n":
        start -= 1
    return start, stop


def _without(text, rows):
    for use in sorted(rows, key=lambda u: -u["offset"]):
        start = use["offset"]
        lo, hi = cut(text, start, start + width(use))
        text = text[:lo] + text[hi:]
    return text


def _removals(before, after, rows, selected):
    """An explicit selection identifies even equal quotes. Plain deletion needs one unique match."""
    active = [u for u in rows if not u.get("removed")]
    cuts = [u for u in active if u["use_id"] in selected]
    if cuts:
        if any(not adopted(u, before) for u in cuts) or _without(before, cuts) != after:
            raise Conflict("version_conflict")
        return cuts
    if not after:
        return active
    matches = [u for u in active if adopted(u, before) and _without(before, [u]) == after]
    if len(matches) > 1:
        raise Conflict("version_conflict")
    return matches


def _after_cut(before, after, use, cuts, selected):
    start, size = use["offset"], use["length"]
    pos = start - sum(end - lo for lo, end in cuts if end <= start)
    if selected:
        size = max(0, size - width(use) - 1)
        if not size:
            return 0, 0
    if size and after[pos:pos + size] != before[start + use["length"] - size:start + use["length"]]:
        raise Conflict("version_conflict")
    return pos, size


def _edited(before, after, use):
    """Only a stable boundary can move an adoption. Never search for matching words elsewhere."""
    start, size = use["offset"], use["length"]
    stop = start + size
    if not size:
        return 0, 0
    tail = before[stop:]
    if not use.get("removed"):
        anchor = before[start:start + width(use)]
        if before.count(anchor) > 1 and after.count(anchor) < before.count(anchor):
            raise Conflict("version_conflict")
    if after.startswith(before[:stop]) and (len(after) == stop or after[stop] == "\n"):
        return start, size
    moved = start + len(after) - len(before)
    if after.endswith(before[start:]) and (not moved or after[moved - 1] == "\n"):
        return moved, size
    # A private addition can grow or shrink. Only its surrounding boundaries and the quote
    # must remain unchanged. Do not mistake the extra characters for a public report field.
    quote_end = start if use.get("removed") else start + width(use)
    if after.startswith(before[:quote_end]) and after.endswith(tail) and len(after) - len(tail) >= quote_end:
        return start, len(after) - len(tail) - start
    if use["purpose"] == "record":
        raise Conflict("version_conflict")
    # A rewritten manual report retains the pin, without claiming to know the new position.
    return None


def _spans(before, after, rows, selected):
    cuts = _removals(before, after, rows, selected)
    removed = {u["use_id"] for u in cuts}
    shifts = [cut(before, u["offset"], u["offset"] + width(u)) for u in cuts]
    spans = []
    for use in rows:
        ident = use["use_id"]
        if not after:
            spans.append([ident, 0, 0, digest(""), True])
            continue
        if not adopted(use, before):
            continue
        if cuts:
            location = _after_cut(before, after, use, shifts, ident in removed)
        else:
            location = _edited(before, after, use)
        if location is None:
            start = use["offset"]
            spans.append([ident, start, use["length"], use["inserted_digest"], False,
                          digest(before[start:start + width(use)])])
            continue
        pos, size = location
        retired = ident in removed or bool(use.get("removed"))
        spans.append([ident, pos, size, digest(after[pos:pos + size]), retired])
    return spans, removed


def review(rows, before, after, selected, *, submitted=()):
    if (not isinstance(selected, (tuple, list)) or any(type(i) is not int or i <= 0 for i in selected)
            or len(set(selected)) != len(selected)):
        raise InvalidFields(["removed_hearing_uses"])
    groups = defaultdict(list)
    for use in rows:
        groups[use["field"]].append(use)
    spans, removed = [], set()
    for field, uses in groups.items():
        old, new = before.get(field) or "", after.get(field) or ""
        if old != new:
            changed, retired = _spans(old, new, uses, selected)
            spans.extend(changed)
            removed.update(retired)
        elif field in submitted:
            for use in uses:
                if use["use_id"] in selected and rewritten(use, new):
                    spans.append([use["use_id"], 0, 0, digest(""), True])
                    removed.add(use["use_id"])
    if not set(selected) <= removed:
        raise Conflict("version_conflict")
    result = {"hearing_spans": spans} if spans else {}
    if removed:
        result["removed_hearing_uses"] = sorted(removed)
    return result
