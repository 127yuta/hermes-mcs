"""選択した処方と自局の調剤資料の比較。候補を保存済みの対応にせず、元の値も書き換えない。"""
from __future__ import annotations

from collections import defaultdict
from contextlib import nullcontext
from fractions import Fraction
import re
import unicodedata

from homecare_records import InvalidFields, get, require_same_version
from homecare_store import Conflict, read_snapshot
from mcs_util import payload_hash
import pharmacy_dispensing as dispensing
import pharmacy_dispensing_sources as sources
import pharmacy_dosage as dosage
import pharmacy_instruction_diff as instruction_diff
import pharmacy_paper_lifecycle as paper
import pharmacy_read_draft as drafts
import pharmacy_read_matches as matching
import pharmacy_rx_products as products
import pharmacy_usage_master as master

# Only these structured fields can cross into a comparison, never a comment, patient note or read key.
_RX_FIELDS = ("drug_name", "code_system", "drug_code", "usage", "route", "per_day", "days", "times")
_DOSE_FIELDS = ("amount", "unit", "potency", "single", "portions", "standard_unit", "conversion")
_UNITS = {"g": ("mass", 1000000), "mg": ("mass", 1000), "μg": ("mass", 1), "mcg": ("mass", 1),
          "L": ("volume", 1000), "l": ("volume", 1000), "mL": ("volume", 1), "ml": ("volume", 1)}


def _document(db, registry, patient_id, actor, allowed, patient_version, read_id, source_id, version, store,
              *, patient_confirmed):
    if (read_id is None) == (source_id is None) or read_id is not None and version is not None:
        raise InvalidFields(["read_id", "read_source_id"])
    if read_id is not None:
        read, rows = sources.verified_section(db, registry, patient_id, read_id, actor=actor, allowed=allowed,
                                              expected_patient_version=patient_version, store=store,
                                              patient_confirmed=patient_confirmed)
        return {**{key: getattr(read, key) for key in sources._HEADER}, "read_source_kind": read.source_kind,
                "read_source_version": read.source_version, "read_source_id": None, "version": None,
                "state": "preview", "lines": rows}, None

    if patient_confirmed is not False:
        raise InvalidFields(["patient_confirmed"])
    # Saved history remains readable even if new scans are disabled.
    document = sources.history(db, patient_id, source_id, actor=actor, allowed=allowed)
    require_same_version(get(db, "patient", patient_id), patient_version)
    require_same_version(document, version)
    current = document["versions"][-1]
    if document["state"] == "voided" or (current["version"], current["state"]) != (version, document["state"]):
        raise Conflict("version_conflict")
    return document, current if current["state"] == "linked" else None


def _pairs(selected, positions, target):
    rows = sources.checked_edges(selected, positions, target)
    return [{"source_position": left, "prescription_position": right, "unmatched_reason": reason}
            for left, right, _, reason in sorted(rows, key=lambda row: (row[0] or 0, row[1] or 0))]


def _relation(db, link, selected, rx, positions, target):
    """Never follow a recycled line position. Even a metadata-only change keeps the actual reference version."""
    if link is None:
        return {"status": "unlinked", "prescription_version": None}, (
            [] if selected is None else _pairs(selected, positions, target))
    if link["prescription_id"] != rx["prescription_id"]:
        raise Conflict("version_conflict")
    version = link["prescription_version"]
    stored = link["pairs"]
    _, changed = dispensing.compare_work(db, {rx["prescription_id"]: rx}, [sources.work_reference(link)])
    if not sources.matches_link(link, changed, target):
        if selected is not None:
            raise Conflict("version_conflict")
        return {"status": "stale", "prescription_version": version}, []
    saved = _pairs([{k: row[k] for k in sources._EDGE} for row in stored], positions, target)
    if selected is not None and _pairs(selected, positions, target) != saved:
        raise Conflict("version_conflict")
    return {"status": "current" if version == rx["version"] else "same_content",
            "prescription_version": version}, saved


def _original(line):
    values = {key: line[key] for key in sources._LINE}
    if sources.line_digest(values) != line["line_digest"]:
        raise Conflict("version_conflict")
    values["unknown_reasons"] = list(values["unknown_reasons"])
    return values


def _prescribed(line, position, rp_no):
    direction = line.get("direction") or {}
    return {**{key: line.get(key) for key in _RX_FIELDS}, "position": position, "rp_no": rp_no,
            "form": direction.get("form"), "usage_code": direction.get("code"),
            **({"portion_codes": list(line["portion_codes"])} if line.get("portion_codes") else {}),
            "dosage": {key: (line.get("dosage") or {}).get(key) for key in _DOSE_FIELDS}}


def _unit(text):
    value = unicodedata.normalize("NFKC", text or "")
    if value in drafts._COUNTED_UNITS:
        return value, 1
    return _UNITS.get(value)


def _strength(line):
    if line.get("strength"):
        return line["strength"]
    # Require a letter before the entire strength, with no earlier number in the name.
    # Searching just the end can turn .5mg into 5mg or take the last quantity of a compound.
    name = unicodedata.normalize("NFKC", line.get("drug_name") or "").strip().casefold()
    found = re.fullmatch(r"\D*[^\W\d_]\s*([0-9]+(?:\.[0-9]+)?)\s*(mg|μg|mcg|g|ml|%)"
                         r"(?:\s*[「『][^「」『』\d]*[」』])?", name)
    return found[1] + found[2] if found else None


def _measure(text):
    """A single explicit strength, keeping dimensions separate (including concentrations)."""
    found = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*([^\d\s]+)", unicodedata.normalize("NFKC", text or ""))
    if found and dosage._number(found[1]):
        unit = ("percent", 1) if found[2] == "%" else _UNITS.get(found[2])
        if unit:
            return unit[0], Fraction(found[1]) * unit[1]
    return None


def _drug(line, identity, known):
    if not identity:
        return None, None
    system, code = identity
    item = known.get(code) if system == "mhlw_medicine" else None
    if not item:
        return identity, None
    if (not drafts._same_drug(line["drug_name"], item["name"])
            or line.get("generic_name") and item.get("generic_name")
            and drafts.exact_name_key(line["generic_name"]) != drafts.exact_name_key(item["generic_name"])):
        return None, None
    return identity, item.get("generic_name") or None


def _facts(line, drug, usage, days, known):
    """Keep quantities in their own dimension. Legacy display floats and free-text doses are not evidence."""
    identity, ingredient = _drug(line, drug, known)
    usage_hint = None
    if "code_type" in line:
        unknown = line["unknown_reasons"]
        form = drafts.FORMS.get(line["form"]) if "form" not in unknown else None
        entry = master.official_name(line["usage"]) if usage else None
        if entry and drafts.usage_conflict(entry, form, None, line["usage_code"]):
            entry = None
        count = entry["per_day"] if entry else None
        # A unique official title can break a tie, but it is not a code printed in the notebook.
        if entry and line["usage_code_type"] == "1" and line["usage_code"] is None:
            usage_hint = (entry["name"], (), entry["code"])
        times = line["quantity"] if line["quantity_unit"] == "回分" and "quantity" not in unknown else None
        basis = line["amount_basis"]
        unit, amount = line["unit"], line["amount"]
        potency = line["potency"]
        if potency is None and unicodedata.normalize("NFKC", unit) in drafts._COUNTED_UNITS:
            potency = False
        single = amount if basis == "single" else None
    else:
        form = line["form"]
        count, times = line["per_day"], line["times"]
        values = line["dosage"]
        basis = {"1": "daily", "2": "single", "3": "total", "4": "total", "5": "total",
                 "6": "total", "9": "total"}.get(form)
        unit, amount = values["unit"], values["amount"]
        potency = {"1": False, "2": True}.get(values["potency"])
        single = amount if basis == "single" else values["portions"] or values["single"] or None
    strength = _strength(line)
    return {"identity": identity, "ingredient": ingredient, "brand": line["drug_name"],
            "strength": strength, "measure": _measure(strength), "form": form if form != "9" else None,
            "route": line.get("route") or None,
            "usage_key": usage, "usage_hint": usage_hint, "usage": line["usage"],
            "per_day": count, "days": days, "times": times,
            "unit": unit, "potency": potency, "amount_basis": basis, "single": single,
            "daily": amount if basis == "daily" else None, "total": amount if basis == "total" else None}


def _field(left, right, *, reason=None, equal=None, basis=None):
    if not reason and (left in (None, "") or right in (None, "")):
        reason = "not_recorded"
    if equal is None:
        equal = left == right
    return {"prescription": left, "source": right, "reason": reason or basis,
            "status": "unknown" if reason else "same" if equal else "different"}


def document_fields(rx, source):
    """Only a recorded fill number is comparable. dispensing_no numbers notebook sections."""
    split = (rx.get("paper_origin") or {}).get("split") or {}
    return {"dispensed_on": _field(rx.get("dispensed_on"), source["dispensed_on"]),
            "split_number": _field(split.get("current"), source.get("split_number"))}


def _amount(left, right, key, units):
    a, b = left[key], right[key]
    if not a or not b:
        return _field(a, b, reason="not_recorded")
    if None in units:
        return _field(a, b, reason="unknown_unit")
    if units[0][0] != units[1][0]:
        return _field(a, b, reason="different_dimension")
    if left["potency"] is None or right["potency"] is None:
        return _field(a, b, reason="unknown_potency")
    if left["potency"] != right["potency"]:
        return _field(a, b, reason="different_potency")
    # Neither an unequal split nor a missing dose may be replaced by an average.
    x, y = (dosage._number(value, single=key == "single") for value in (a, b))
    if not x or not y:
        return _field(a, b, reason="incomparable_amount")
    return _field(a, b, equal=Fraction(x) * units[0][1] == Fraction(y) * units[1][1],
                  basis="unit_conversion" if units[0] != units[1] else None)


def _differences(left, right):
    fields = {key: _field(left[key], right[key]) for key in
              ("ingredient", "form", "route", "per_day", "days", "times", "potency", "amount_basis")}
    x, y = left["measure"], right["measure"]
    fields["strength"] = _field(left["strength"], right["strength"], equal=x == y,
                                reason=None if x and y and x[0] == y[0] else "incomparable_strength")
    a, b = left["identity"], right["identity"]
    reason = None
    if not a or not b or a[0] != b[0]:
        reason = "unverified_product"
    elif a == b and not drafts._same_drug(left["brand"], right["brand"]):
        reason = "inconsistent_product"
    fields["brand"] = _field(left["brand"], right["brand"], reason=reason, equal=a == b, basis="product_code")
    status = matching._usage_status([None], [left["usage_key"]], [None], [right["usage_key"]])
    fields["usage"] = _field(left["usage"], right["usage"], equal=status == "same", basis="usage_and_code",
                             reason="unverified_usage" if status == "unknown" else None)
    units = _unit(left["unit"]), _unit(right["unit"])
    fields["unit"] = _field(left["unit"], right["unit"], reason="unknown_unit" if None in units else None,
                            equal=units[0] == units[1])
    if "unknown" in (left["amount_basis"], right["amount_basis"]):
        fields["amount_basis"] = _field(left["amount_basis"], right["amount_basis"], reason="unknown_basis")
    for key in ("single", "daily", "total"):
        fields[key] = _amount(left, right, key, units)
    return fields


def _evidence(left, right):
    """A code or a confirmed ingredient with strength and form. Never match by row order or total quantity."""
    if left["identity"] and left["identity"] == right["identity"]:
        return "product" if drafts._same_drug(left["brand"], right["brand"]) else None
    if all(left[k] and left[k] == right[k] for k in ("ingredient", "measure", "form")):
        return "ingredient_strength_form"
    return None


def _usage_evidence(left, right):
    key = left["usage_key"]
    if right["usage_hint"]:
        return left["form"] is not None and left["form"] == right["form"] and key == right["usage_hint"]
    return bool(key and key == right["usage_key"])


def _proposals(prescribed, dispensed):
    # Keep ties on both sides. A unique row on just one side cannot disambiguate a 1:N dispensing.
    by_rx, by_source = defaultdict(list), defaultdict(list)
    candidates = []
    for i, left in prescribed.items():
        for j, right in dispensed.items():
            reason = _evidence(left, right)
            if reason:
                score = (reason == "product", _usage_evidence(left, right))
                candidates.append((i, j, score, reason))
                by_rx[i].append(score)
                by_source[j].append(score)
    proposals, unmatched = [], []
    chosen = set()
    for i, j, score, reason in candidates:
        if all(score == max(options) and options.count(score) == 1 for options in (by_rx[i], by_source[j])):
            proposals.append({"prescription_position": i, "source_position": j, "reason": reason})
            chosen.update((("prescription", i), ("source", j)))
    for side, lines, possible in (("prescription", prescribed, by_rx), ("source", dispensed, by_source)):
        for number, row in lines.items():
            if (side, number) not in chosen:
                reason = "ambiguous" if possible[number] else "unmatched" if row["identity"] else "incomparable"
                unmatched.append({side + "_position": number, "unmatched_reason": reason})
    return proposals, unmatched


def comparison_lines(rx, positions, originals):
    """Compare a draft and a saved prescription through the same line and timing projection."""
    entered = []
    for row, position, rp, codes in zip(rx["lines"], positions, rx["rp_numbers"], paper.registered_codes(rx), strict=True):
        entered.append(_prescribed({**row, "portion_codes": codes} if any(codes) else row, position, rp))
    # Compare administration counts separately. A notebook has no standalone timing slots.
    rx_facts = matching._facts(rx["lines"], include_schedule=False)
    source_facts = matching._facts(originals, include_schedule=False)
    known = products._lookup({drug[1] for drug in rx_facts[0] + source_facts[0]
                              if drug and drug[0] == "mhlw_medicine"})
    prescribed = {row["position"]: _facts(row, *facts, known)
                  for row, *facts in zip(entered, *rx_facts, strict=True)}
    dispensed = {row["position"]: _facts(row, *facts, known)
                 for row, *facts in zip(originals, *source_facts, strict=True)}
    return entered, prescribed, dispensed


def recorded_dose_fields(prescribed, dispensed, original):
    """Compare only the written dose. The count-unit default used for entry is not recorded potency."""
    right = {**dispensed, "potency": original["potency"]}
    unknown = set(original["unknown_reasons"])
    if unknown.intersection(("amount_basis", "form")):
        right["amount_basis"] = "unknown"
    fields = _differences(prescribed, right)
    result = {key: fields[key] for key in ("days", "times", "unit", "potency", "amount_basis")}
    basis = fields["amount_basis"]["status"]
    if basis == "same" and "amount" not in unknown:
        result["amount"] = fields[right["amount_basis"]]
    else:
        reason = "unverified_amount" if "amount" in unknown else (
            "different_basis" if basis == "different" else "unknown_basis")
        result["amount"] = _field(prescribed.get(prescribed["amount_basis"]), original["amount"], reason=reason)
    return result


def compare_instructions(db, rx, document, pairs):
    """Compare the loaded editions in line order. A missing target must never look like an empty edition."""
    if rx.get("unreadable_targets"):
        raise InvalidFields(rx["unreadable_targets"])
    paper_book = instruction_diff.compare_paper_and_book_instructions(
        {"instructions": rx.get("instructions") or [], "lines": rx.get("lines", ())},
        {"instructions": document.get("instructions") or [], "lines": document.get("lines", ()),
         "supplements": list(document.get("supplements") or ())},
        line_pairs=pairs,
    )
    # Reconciliation returns the full comparison. History and combined registration use its summary.
    for item in paper_book["diff"]["items"]:
        item.update(instruction_diff.prn_interval_review(item))
    return {**paper_book["diff"], **{k: paper_book[k] for k in
                                    ("paper_preserved", "book_supplements", "has_unresolved_paper")}}


def instruction_summary(result):
    """Expose target positions and comparison reasons without copying evidence, notes or internal IDs."""
    items = []
    for item in result["items"]:
        shown = {k: item[k] for k in ("kind", "status", "reason", "changed_axes", "uncomparable_axes")}
        if "prn_intervals" in item:
            shown["prn_intervals"] = item["prn_intervals"]
        shown["axes"] = {name: {"status": axis["status"], "reason": axis.get("reason")}
                         for name, axis in item["axes"].items()}
        for side in ("prescribed", "dispensed"):
            shown[side] = None if item[side] is None else {
                "targets": [{k: t[k] for k in ("scope", "number") if k in t} for t in item[side]["targets"]]}
        items.append(shown)
    return {**{k: result[k] for k in ("status", "summary", "paper_preserved", "has_unresolved_paper")}, "items": items}


def compare(db, registry, patient_id, *, actor, allowed, expected_patient_version, prescription_id,
            prescription_version, read_id=None, read_source_id=None, expected_version=None, pairs=None, store=None,
            patient_confirmed=False, comparison_page=None, for_link=False):
    """Compare one chosen prescription with a verified read or one saved edition, without any writes.

    Rerun under the caller's write lock before saving. Only pairs are explicit edges. Proposals are display hints;
    a caller must also bind the operation, selected IDs and versions, and the complete set of registration conflicts.
    A paged caller receives the evidence digest of every line, including those beyond the requested window.
    """
    with nullcontext() if db.in_transaction else read_snapshot(db):
        document, link = _document(db, registry, patient_id, actor, allowed, expected_patient_version,
                                   read_id, read_source_id, expected_version, store, patient_confirmed=patient_confirmed)
        # Only an explicit new review may replace a stale association. Ordinary comparison still
        # reports the original reference and rejects attempts to reuse its old edges.
        if for_link and link and sources.outdated_sources(db, patient_id, [document]):
            document["state"], link = "stale", None
        rx, target = sources.comparison_target(db, patient_id, document["dispensed_on"],
                                               prescription_id, prescription_version)
        originals = [_original(line) for line in document["lines"]]
        positions = {row["position"] for row in originals}
        relation, reviewed = _relation(db, link, pairs, rx, positions, target)
        entered, prescribed, dispensed = comparison_lines(rx, target, originals)
        if reviewed:
            proposals = []
            unmatched = [row for row in reviewed if row["unmatched_reason"]]
        else:
            proposals, unmatched = _proposals(prescribed, dispensed)
        matched = [(row["prescription_position"], row["source_position"]) for row in reviewed or proposals
                   if row["prescription_position"] is not None and row["source_position"] is not None]
        # Prescription instructions already use one-based line order. Translate all matched edges
        # before paging, leaving the stored positions intact for review, confirmation and history.
        ordered = {position: number for number, position in enumerate(target, 1)}
        instruction_pairs = ({"prescription_position": ordered[stored], "source_position": source}
                             for stored, source in matched)
        instruction_comparison = compare_instructions(db, rx, document, instruction_pairs)
        page = {}
        if comparison_page is not None:
            offset, limit = comparison_page
            # Bind the compared product and usage facts on every page. The Fraction in measure is
            # derived only from strength, which is already included in these per-position facts.
            facts = [{pos: {k: v for k, v in row.items() if k != "measure"} for pos, row in side.items()}
                     for side in (prescribed, dispensed)]
            page = {"comparison_count": len(matched), "comparison_revision": payload_hash(facts)}
            matched = matched[offset:offset + limit]
        comparisons = [{"prescription_position": i, "source_position": j,
                        "fields": _differences(prescribed[i], dispensed[j])} for i, j in matched]
        source = {k: document[k] for k in (*sources._HEADER, "read_source_id", "read_source_kind",
                                            "read_source_version", "state", "version")}
        prescription = {k: rx[k] for k in ("prescription_id", "version", "issued_on", "dispensed_on")}
        fields = document_fields(rx, document)
        return {"prescription": {**prescription, "lines": entered}, "source": {**source, "lines": originals},
                "relation": relation, "fields": fields, "proposals": proposals, "pairs": reviewed,
                "unmatched": unmatched, "comparisons": comparisons,
                "instruction_comparison": instruction_comparison, **page}
