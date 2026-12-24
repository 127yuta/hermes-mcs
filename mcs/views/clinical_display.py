"""Format grounded clinical values without database or transport operations."""

import re

import clinical_values
import clinical_medication_text
from mcs_util import search_fold


def medication_display_fields(item, *, body=None):
    """Give grouped and legacy views the same dose label and the same structured fields."""
    issue = clinical_medication_text.medication_dose_issue(item, body)
    daily = item.get("daily_dose") if item.get("dose_scope") == "daily" else None
    if issue == "daily_total":
        daily = item["dose"]
    if daily and issue != "unrecorded":
        return {"name": item["name"], "display_name": f"{item['name']}（1日量 {daily}）",
                "dose_scope": "daily", "daily_dose": daily}
    return {**{key: item[key] for key in ("name", "dose") if item.get(key) not in (None, "")},
            "display_name": _medication_label(item, issue)}


def rollup_dose_text(row):
    """The amount of one patient-rollup row, naming a daily total so it is not read as a single dose."""
    if row.get("dose_scope") == "daily" and row.get("daily_dose"):
        return f"1日量 {row['daily_dose']}"
    return row.get("dose")


def medication_display_name(item, *, body=None):
    return medication_display_fields(item, body=body)["display_name"]


def _medication_label(item, issue):
    """Medication name and dose wording shared by legacy and grouped summaries."""
    name, dose = str(item["name"]), item.get("dose")
    if not isinstance(dose, str) or not dose.strip():
        return name + (f" {dose}" if dose else "")
    if issue == "unrecorded":
        return f"{name}（用量要確認: {dose}）"
    folded_name, folded_dose = search_fold(name), search_fold(dose)
    if not re.search(r"(?<![0-9.])" + re.escape(folded_dose) + r"(?![0-9.a-z])", folded_name):
        return f"{name} {dose}"
    return f"{name}（用量要確認: {dose}）"


def item_scope(item, context, surface=None):
    body, name, default = context
    if body is None:
        return default  # retained parsed-only callers have no original body
    return clinical_values.patient_item_scope(item, body, patient_name=name, surface=surface, default=default)


def room_subject(item, context, surface=None, subject="patient"):
    """A group room never proves the patient by default: an unattributed record reads as its source scope."""
    if subject == "patient" and context[2] != "patient" \
            and (scope := item_scope(item, context, surface)) in ("family", "other", "unknown"):
        return scope
    return subject


def scoped_vitals(values, context, *, source_spans=None):
    """The rollup's current-reading filter, so a changed value (98%から88%) shows its current side."""
    body, name, default = context
    if body is None:
        return values
    # a card shows only readings its own body supports
    values = clinical_values.patient_current_vitals(values, body, patient_name=name, unmentioned=False)
    if default != "patient":
        values = {key: value for key, value in values.items()
                  if item_scope({}, context, str(value)) == "patient"}
    if values:
        from clinical_measurements import unretracted_vitals
        values = unretracted_vitals(body, values, patient_name=name, source_spans=source_spans)
    return values


def lab_retracted(item, body, span):
    """A partial quote must not override an explicit correction in the original message."""
    if not span:
        return False
    from clinical_measurements import measurement_retracted

    return measurement_retracted(body, span, target=item["name"], unit=item.get("unit"))


def selected_vitals(llm, v1, context, *, locate=True):
    """Read one whole set of measurements for the fallback line and the linked rows."""
    # A missing LLM key may be an intentional subject/time exclusion.
    # Keep a reading intact; never construct a BP pair across sources.
    source = llm if llm is not None else v1
    vit = source.get("vitals") if isinstance(source.get("vitals"), dict) else {}
    spans = {}
    values = scoped_vitals(vit, context, source_spans=spans if locate else None)
    return values, spans


def vital_line(llm: dict | None, v1: dict, body=None, *, patient_name=None, default="patient"):
    vit, _ = selected_vitals(llm, v1, (body, patient_name, default), locate=False)
    return format_vital_line(vit)


def format_vital_line(vit):
    """Render the already scoped values using the existing plain-text format."""
    if not vit:
        return None
    parts = []
    if vit.get("sbp") is not None or vit.get("dbp") is not None:
        # a half-extracted pair renders its known side only — never
        # the literal "None" in a clinical line
        sbp, dbp = vit.get("sbp"), vit.get("dbp")
        parts.append(f"BP {'?' if sbp is None else sbp}"
                     f"/{'?' if dbp is None else dbp}")
    for k, lab in (("bt", "BT"), ("hr", "HR"), ("rr", "RR"),
                   ("spo2", "SpO2"), ("bs", "BS")):
        if vit.get(k) is not None:
            parts.append(f"{lab} {vit[k]}")
    return "バイタル: " + "  ".join(parts) if parts else None
