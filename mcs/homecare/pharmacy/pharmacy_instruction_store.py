"""版ごとに封じた追加指示を、元の薬の行を置き換えた後も当時の位置で参照する。"""
from __future__ import annotations

import json
import time


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))


def append_tx(db, owner, key, version, patient_id, actor, items):
    """Write validated instructions inside the same transaction as their owner.

    An empty edition records an explicit removal. Never create an empty edition
    for a prescription that has never had instructions.
    """
    if not db.in_transaction:
        raise RuntimeError("instruction write outside transaction")
    fields, targets = [], []
    for index, item in enumerate(items, 1):
        origin = item["origin"]
        prefix = owner, key, version, index
        fields.append((*prefix, item["kind"], item["status"], origin["kind"], origin.get("id"),
                       origin.get("version"), item.get("starts_on"), item.get("ends_on"),
                       _encoded(item.get("timings", [])), _encoded(item.get("value", {}))))
        for position, reference in enumerate(item["targets"], 1):
            targets.append((*prefix, position, reference["scope"], reference.get("number", 0)))
    db.executemany("""
        INSERT INTO pharmacy_instructions(owner_kind,owner_id,version,ordinal,kind,status,origin,source_id,
            source_version,starts_on,ends_on,timings,details) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""", fields)
    db.executemany("""
        INSERT INTO pharmacy_instruction_targets(owner_kind,owner_id,version,ordinal,target_no,scope,number)
        VALUES(?,?,?,?,?,?,?)""", targets)
    db.execute("""
        INSERT INTO pharmacy_instruction_versions(owner_kind,owner_id,version,patient_id,
            instruction_count,actor_staff_id,created_at) VALUES(?,?,?,?,?,?,?)""",
               (owner, key, version, patient_id, len(items), actor, time.time()))


def _decode(row):
    origin = {"kind": row["origin"]}
    if row["source_id"] is not None:
        origin.update(id=row["source_id"], version=row["source_version"])
    item = {"kind": row["kind"], "status": row["status"], "origin": origin, "targets": []}
    for field in ("starts_on", "ends_on"):
        if row[field] is not None:
            item[field] = row[field]
    for column, key in (("timings", "timings"), ("details", "value")):
        value = json.loads(row[column])
        if value:
            item[key] = value
    return item


def attach(db, owner, records, *, include_empty=False):
    """Attach editions in two bounded queries per batch, never one per prescription or drug.

    Prescription records carry an exact pointer. A document's original edition
    stays immutable as its link is changed, so request the latest set up to the
    requested document version. Do not expose the internal pointer to old clients.
    """
    identifier = "prescription_id" if owner == "prescription" else "read_source_id"
    by_id = {row[identifier]: row for row in records}
    if owner == "prescription":
        # A null pointer means this course has never had instructions. An omitted
        # pointer does not mean the reader checked and found none.
        if include_empty:
            for row in records:
                if "instruction_version" in row and row["instruction_version"] is None:
                    row["instructions"] = []
        versions = {key: row.pop("instruction_version", None) for key, row in by_id.items()}
        wanted = [[key, value] for key, value in versions.items() if value is not None]
    else:
        wanted = [[key, row["version"]] for key, row in by_id.items()]
    if not wanted:
        return
    # json_each keeps the number of host parameters constant for 500-record batches.
    current = "v.version=requested.edition" if owner == "prescription" else """
        v.version=(SELECT max(h.version) FROM pharmacy_instruction_versions h
                   WHERE h.owner_kind=v.owner_kind AND h.owner_id=v.owner_id AND h.version<=requested.edition)"""
    rows = db.execute(f"""
        WITH requested AS (SELECT json_extract(value,'$[0]') AS id, json_extract(value,'$[1]') AS edition
                           FROM json_each(?))
        SELECT v.owner_id, v.version, v.patient_id, v.instruction_count, i.ordinal, i.kind, i.status,
               i.origin, i.source_id, i.source_version, i.starts_on, i.ends_on, i.timings, i.details
        FROM requested JOIN pharmacy_instruction_versions v ON v.owner_kind=? AND v.owner_id=requested.id AND {current}
        LEFT JOIN pharmacy_instructions i ON i.owner_kind=v.owner_kind AND i.owner_id=v.owner_id AND i.version=v.version
        ORDER BY v.owner_id,i.ordinal""", (_encoded(wanted), owner))
    result, counts = {}, {}
    for row in rows:
        key = row["owner_id"]
        if row["patient_id"] != by_id[key]["patient_id"] or row["version"] > by_id[key]["version"]:
            raise RuntimeError("invalid_instruction_owner")
        items = result.setdefault((key, row["version"]), [])
        counts[key] = row["instruction_count"]
        if row["ordinal"] is not None:
            if row["ordinal"] != len(items) + 1:
                raise RuntimeError("invalid_instruction_order")
            items.append(_decode(row))
    if owner == "prescription" and len(result) != len(wanted):
        raise RuntimeError("missing_instruction_version")
    if not result:
        return
    targets = db.execute("""
        SELECT owner_id,version,ordinal,target_no,scope,number FROM json_each(?) requests
        JOIN pharmacy_instruction_targets t ON t.owner_kind=?
            AND t.owner_id=json_extract(requests.value,'$[0]') AND t.version=json_extract(requests.value,'$[1]')
        ORDER BY owner_id,ordinal,target_no""", (_encoded(list(result)), owner))
    for row in targets:
        items = result[row["owner_id"], row["version"]]
        if not 1 <= row["ordinal"] <= len(items):
            raise RuntimeError("invalid_instruction_reference")
        refs = items[row["ordinal"] - 1]["targets"]
        if row["target_no"] != len(refs) + 1:
            raise RuntimeError("invalid_instruction_target_order")
        ref = {"scope": row["scope"]}
        if row["number"]:
            ref["number"] = row["number"]
        refs.append(ref)
    for (key, _), items in result.items():
        if counts[key] != len(items) or not all(item["targets"] for item in items):
            raise RuntimeError("missing_instruction_targets")
        if items or include_empty:
            by_id[key]["instructions"] = items
