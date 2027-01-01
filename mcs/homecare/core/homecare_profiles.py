"""患者基本情報と同じ版・トランザクションで更新する補足情報。"""

import json

import homecare_records as records
import homecare_store
import homecare_profile_fields


def _answer(spec, value):
    """None means unanswered. It is distinct from explicit 'unknown' or 'none' choices."""
    kind = spec["kind"]
    if kind == "multi":
        if not isinstance(value, list) or any(not isinstance(item, str) or item not in spec["options"] for item in value):
            raise ValueError
        selected = set(value)
        if len(selected) != len(value) or len(selected) > 1 and selected.intersection(spec.get("exclusive", ())):
            raise ValueError
        return [code for code in spec["options"] if code in selected] or None
    if not isinstance(value, str):
        raise ValueError
    value = value.strip()
    if not value:
        return None
    if kind == "select":
        if value not in spec["options"]:
            raise ValueError
        return value
    if len(value) > spec["limit"] or any(ord(c) < 32 and c not in "\n\r\t" for c in value):
        raise ValueError
    if kind != "textarea" and ("\n" in value or "\r" in value):
        raise ValueError
    if kind == "date" and not records.calendar_date(value) or kind == "time" and not records.clock_time(value):
        raise ValueError
    if kind == "tel":
        value = records.half_width_number(value)
        if not records.reachable_phone(value):
            raise ValueError
    if kind == "age" and not (value.isascii() and value.isdigit()):
        raise ValueError
    value.encode("utf-8")
    return value


def _checked(values, *, previous=None, schema):
    """Partial updates preserve unanswered-on-this-request fields. Explicit blanks clear an answer."""
    fields = schema["fields"]
    if not isinstance(values, dict) or not values or records.unknown_fields(values, fields):
        raise records.InvalidFields(["profile"])
    bad = []
    answers = dict(previous or {})
    for key, value in values.items():
        try:
            answer = _answer(fields[key], value)
        except ValueError:
            bad.append(key)
            continue
        if answer is None:
            answers.pop(key, None)
        else:
            answers[key] = answer
    bad.extend(homecare_profile_fields.check_answers(answers, schema["checks"]))
    if bad:
        raise records.InvalidFields(["profile_" + key for key in bad])
    return answers


def stored(db, patient_id):
    """Every saved answer, including answers whose owning module is currently disabled."""
    row = db.execute("SELECT values_json FROM patient_profiles WHERE patient_id=?", (patient_id,)).fetchone()
    return json.loads(row[0]) if row else {}


def for_patient(db, patient_id, *, registry):
    """Return the editable projection. Hidden owners' answers stay stored but leave the response."""
    values = stored(db, patient_id)
    fields = homecare_profile_fields.projection(registry)["fields"]
    return {key: value for key, value in values.items() if key in fields}


def save_tx(db, patient_id, values, *, actor, registry):
    """The patient command holds the write lock and checks the actor and patient version."""
    if not db.in_transaction:
        raise RuntimeError("profile write outside transaction")
    before = stored(db, patient_id)
    answers = _checked(values, previous=before, schema=homecare_profile_fields.projection(registry))
    if before == answers:
        return
    encoded = json.dumps(answers, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    if len(encoded.encode("utf-8")) > 65536:
        raise records.InvalidFields(["profile"])
    db.execute("INSERT INTO patient_profiles(patient_id,values_json) VALUES(?,?) "
               "ON CONFLICT(patient_id) DO UPDATE SET values_json=excluded.values_json", (patient_id, encoded))
    homecare_store.audit(db, actor, "patient.profile", patient_id, before, answers)


def on_sheet(db, patient_id, *, alerts_only=False, registry):
    """Send only populated rows of the same projection the editor writes. A report never sets a clinical fact."""
    values = for_patient(db, patient_id, registry=registry)
    if alerts_only:
        values = {key: values[key] for key in ("allergy", "allergy_details", "reaction", "reaction_details")
                  if key in values}
    if not values:
        return []
    sections = []
    for page in homecare_profile_fields.projection(registry)["pages"]:
        entries = []
        for group in page["groups"]:
            for row in group["rows"]:
                for field in row:
                    key = field["key"]
                    if key not in values:
                        continue
                    value = values[key]
                    if field["kind"] == "select":
                        value = field["options"][value]
                    elif field["kind"] == "multi":
                        value = "・".join(field["options"][code] for code in value)
                    entry = {"key": key, "label": field["label"], "text": value, "kind": field["kind"],
                             "owner": field["owner"]}
                    if field["kind"] == "select":
                        entry["code"] = values[key]
                    entries.append(entry)
        if entries:
            sections.append({"key": page["key"], "title": page["title"], "items": entries})
    return sections
