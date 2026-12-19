"""処方の内容を決まった書式の文字にする。同じ処方からは同じ文字が出る。推論は使わない。"""
from __future__ import annotations

import hashlib
import json

from homecare_records import InvalidFields, require_actor
from homecare_store import Conflict, transaction
import homecare_outputs
import pharmacy_prescriptions as prescriptions
import pharmacy_sources as sources
import drug_map

FORMATS = {"full": "処方の全体", "diff": "前回との違い", "line": "1行だけ"}


def _voided_head(rx):
    return f"取消し済み（{prescriptions.VOID_KINDS.get(rx['void_kind'], rx['void_kind'])}）"


def _line_text(line):
    parts = [line["drug_name"]]
    for value in (line["dose"], line["usage"]):
        if value:
            parts.append(value)
    if line["days"]:
        parts.append(f"{line['days']}日分")
    return " ".join(parts)


def full_text(rx):
    """The whole prescription as copyable text; a voided one says so first. The patient's name is added at the copy boundary."""
    lines = []
    if rx["voided_at"] is not None:
        lines.append(_voided_head(rx))
    lines.append(f"処方日 {rx['issued_on']}")
    source = "　".join(part for part in (rx["institution"], rx["department"], rx["prescriber"]) if part)
    if source:
        lines.append(source)
    for line in rx["lines"]:
        lines.append(_line_text(line))
    if rx["note"]:
        lines.append(f"メモ {rx['note']}")
    return "\n".join(lines)


def _selected_line(rx, position):
    if type(position) is not int or not 1 <= position <= len(rx["lines"]):
        raise ValueError("not_found")
    return rx["lines"][position - 1]


def line_text(rx, position):
    """One drug line of the prescription as copyable text; ``position`` counts the lines from 1."""
    text = _line_text(_selected_line(rx, position))
    return f"{_voided_head(rx)}\n{text}" if rx["voided_at"] is not None else text


def _shown(value):
    return value if value not in (None, "") else "（空）"


def generic_resolver():
    """generic-name lookup for the matching stages, or None when the approved dictionary cannot answer.

    The dictionary entry of the pharmacy module is drug_catalog (issue #630). Any config or dictionary
    failure degrades to None: the text stages still run, and a brand change then simply cannot be seen.
    """
    try:
        from mcs_util import load_config
        import drug_catalog
        cfg = load_config()
        if drug_catalog.status(cfg) != "active":
            return None
    except Exception:
        return None
    cache = {}

    def resolve(code):
        if not code:
            return None
        if code not in cache:
            try:
                item = drug_catalog.lookup(cfg, code)
            except ValueError:
                item = None
            cache[code] = (item or {}).get("generic_name") or None
        return cache[code]
    return resolve


def compare_lines(previous, current, generics=None):
    """Line-level difference: added / not written this time / changed (before → after).

    Lines identical in every compared field pair up regardless of order first, so rewriting the same
    lines in a different order is no difference. What remains pairs in stages of declining evidence:
    the same official code, the same generic name in the approved dictionary (``generics``, a brand
    change), the same folded name, and finally the same base of the surface (a strength or form change —
    a product's code differs per strength, so code-only matching would report those as stop+add).
    The folded name pairs before the base surface: it is strictly stronger evidence, and pairing a
    strength variant first would invent a false change. Ambiguous lines are never called unchanged:
    only an exact pair silences a line."""
    before, after = list(previous), list(current)
    used = [False] * len(before)
    partner = [None] * len(after)
    surfaces = {}

    def surface_of(line):
        key = id(line)
        if key not in surfaces:
            try:
                surfaces[key] = drug_map.split_surface((line.get("drug_name") or "").strip())
            except Exception:
                surfaces[key] = None
        return surfaces[key]

    def same_code(old, line):
        return bool(old.get("drug_code")) and old.get("code_system") == line.get("code_system") \
            and old.get("drug_code") == line.get("drug_code")

    def same_generic(old, line):
        if not generics or not old.get("drug_code") or not line.get("drug_code"):
            return False
        known = generics(old["drug_code"])
        return bool(known) and known == generics(line["drug_code"])

    def same_fold(old, line):
        folded = drug_map.fold(old.get("drug_name") or "")
        return bool(folded) and folded == drug_map.fold(line.get("drug_name") or "")

    def same_base(old, line):
        left, right = surface_of(old), surface_of(line)
        return bool(left and right and left["base"]) and left["base"] == right["base"]

    def exact(old, line):
        return all(_shown(old[field]) == _shown(line[field]) for field in ("drug_name", "dose", "usage", "days"))

    def name_change(old, line):
        """How the drug name itself changed inside a pair; None when it did not in any way that matters."""
        if old["drug_name"] == line["drug_name"] or same_fold(old, line):
            return None
        left, right = surface_of(old), surface_of(line)
        if left and right and left["base"] and left["base"] == right["base"]:
            try:
                compared = drug_map.compare_surfaces(old["drug_name"], line["drug_name"])
                reasons = set(compared["reasons"])
            except ValueError:
                reasons = set()
            if reasons == {"strength_difference"}:
                return "規格の変更"
            if reasons == {"form_difference"}:
                return "剤形の変更"
            # both differ, or the surface parse could not separate them: the names still differ
            return "規格・剤形の変更"
        if generics and old.get("drug_code") and line.get("drug_code"):
            known = generics(old["drug_code"])
            if known and known == generics(line["drug_code"]):
                return "銘柄の変更"
        return "変更"

    for stage in (exact, same_code, same_generic, same_fold, same_base):
        for j, line in enumerate(after):
            if partner[j] is not None:
                continue
            for i, old in enumerate(before):
                if used[i]:
                    continue
                if stage(old, line):
                    used[i] = True
                    partner[j] = i
                    break
    out = []
    for j, line in enumerate(after):
        if partner[j] is None:
            out.append(f"追加 {_line_text(line)}")
            continue
        old = before[partner[j]]
        changes = [f"{label} {_shown(old[field])} → {_shown(line[field])}"
                   for field, label in (("dose", "用量"), ("usage", "用法"))
                   if drug_map.fold(str(old.get(field) or "")) != drug_map.fold(str(line.get(field) or ""))]
        if _shown(old["days"]) != _shown(line["days"]):
            changes.append(f"日数 {_shown(old['days'])} → {_shown(line['days'])}")
        renamed = name_change(old, line)
        if renamed and renamed != "変更":
            changes.insert(0, renamed)
        if changes or renamed:
            head = f"変更 {line['drug_name']}" if not renamed else f"変更 {old['drug_name']} → {line['drug_name']}"
            out.append(f"{head}（{'、'.join(changes)}）" if changes else f"{head}")
    for i, old in enumerate(before):
        if not used[i]:
            out.append(f"今回の処方に記載なし {_line_text(old)}")
    return out


def _previous(db, rx, key):
    """The patient's effective non-temporary prescription issued just before this one.

    ``key`` limits the candidates to one surviving source id and the sources merged into it;
    None looks at every source. A temporary prescription never replaces the regular course,
    so it is never a comparison partner."""
    source = (" AND (source_id=? OR source_id IN (SELECT source_id FROM pharmacy_rx_sources WHERE merged_into=?))"
              if key is not None else "")
    return db.execute(
        f"SELECT prescription_id FROM pharmacy_prescriptions WHERE patient_id=? AND {prescriptions.EFFECTIVE} "
        "AND prescription_kind<>'temporary' "
        f"AND prescription_id<>? AND (issued_on<? OR (issued_on=? AND prescription_id<?)){source} "
        "ORDER BY issued_on DESC, prescription_id DESC LIMIT 1",
        (rx["patient_id"], rx["prescription_id"], rx["issued_on"], rx["issued_on"], rx["prescription_id"],
         *((key, key) if key is not None else ()))).fetchone()


# Why a comparison has no partner; `ok` always carries one. Drift-checked in tests.
COMPARISON_STATES = ("ok", "first", "no_same_source", "unlinked", "temporary")


def select_comparison(db, rx):
    """The comparison partner of one prescription by the rule every route （詳細・訪問前・写し） shares.

    The partner is the newest effective non-temporary prescription of the same source — merges followed —
    issued strictly before this one. Cross-source history is never used silently: when there is no partner
    the state says why, and ``unchosen`` references the nearest declined prescription of another source
    so the screen can show both grounds instead of comparing."""
    if rx["prescription_kind"] == "temporary":
        return {"previous": None, "state": "temporary", "unchosen": None}
    key = sources.key_of(db, rx) if rx["source_id"] else None
    found = _previous(db, rx, key) if key is not None else None
    if found is not None:
        return {"previous": prescriptions.prescription(db, found["prescription_id"]), "state": "ok", "unchosen": None}
    other = _previous(db, rx, None)
    if other is None:
        return {"previous": None, "state": "first", "unchosen": None}
    unchosen = reference(prescriptions.prescription(db, other["prescription_id"]))
    state = "unlinked" if key is None else "no_same_source"
    return {"previous": None, "state": state, "unchosen": unchosen}


def newest_comparable(db, patient_id):
    """The patient's newest effective non-temporary prescription: comparisons of the course start here."""
    row = db.execute(
        f"SELECT prescription_id FROM pharmacy_prescriptions WHERE patient_id=? AND {prescriptions.EFFECTIVE} "
        "AND prescription_kind<>'temporary' ORDER BY issued_on DESC, prescription_id DESC LIMIT 1",
        (patient_id,)).fetchone()
    return prescriptions.prescription(db, row["prescription_id"]) if row else None

def preview_partner(db, patient_id, institution, department="", before=None):
    """The partner a new prescription's comparison will use once saved: the newest effective
    non-temporary prescription of the same source the entered institution resolves to — the pairing
    ``select_comparison`` applies, answered before anything exists to save. The entered spelling is
    resolved through the source register first, so a merged institution's prescriptions pair under
    either spelling; legacy rows without a source link still match by the fold of their recorded
    spelling. ``before`` keeps the pairing strictly earlier than the date being entered. No entered
    institution and no same-source match means no partner — never a silent cross-source comparison."""
    key = sources.fold_of(institution, department)
    if not key:
        return None
    found = db.execute("SELECT source_id, merged_into FROM pharmacy_rx_sources WHERE fold_key=?", (key,)).fetchone()
    surviving = (found["merged_into"] or found["source_id"]) if found is not None else None
    rows = db.execute(
        f"SELECT prescription_id, issued_on, institution, department, source_id FROM pharmacy_prescriptions "
        f"WHERE patient_id=? AND {prescriptions.EFFECTIVE} AND prescription_kind<>'temporary' "
        "ORDER BY issued_on DESC, prescription_id DESC", (patient_id,)).fetchall()
    resolved = {}
    for row in rows:
        if before and row["issued_on"] and row["issued_on"] >= before:
            continue
        if row["source_id"] is not None:
            if surviving is None:
                continue
            if row["source_id"] not in resolved:
                source = db.execute("SELECT merged_into FROM pharmacy_rx_sources WHERE source_id=?",
                                    (row["source_id"],)).fetchone()
                resolved[row["source_id"]] = (source["merged_into"] or row["source_id"]) if source is not None else row["source_id"]
            if resolved[row["source_id"]] == surviving:
                return prescriptions.prescription(db, row["prescription_id"])
        elif sources.fold_of(row["institution"], row["department"] or "") == key:
            return prescriptions.prescription(db, row["prescription_id"])
    return None

def reference(rx):
    return {key: rx[key] for key in ("prescription_id", "issued_on", "institution", "department", "version")} if rx else None


def comparison(db, rx):
    """Use the same two prescription identities for the displayed dates and the actual comparison."""
    selection = select_comparison(db, rx)
    return {"prescription_diff": _diff_text(rx, selection), "prescription": reference(rx),
            "previous": reference(selection["previous"]), "comparison_state": selection["state"]}


def _diff_text(rx, selection):
    head = []
    if rx["voided_at"] is not None:
        head.append(_voided_head(rx))
    head.append(f"処方日 {rx['issued_on']} の前回との違い")
    state = selection["state"]
    if state == "temporary":
        return "\n".join(head + ["臨時の処方は定期の処方と内容が違うのが通常のため、前回の処方とは比べていません。"])
    if state == "unlinked":
        return "\n".join(head + ["処方元が記録されていないため、同じ処方元の前回の処方を確かめられません。",
                                 "処方元が違う可能性のある処方とは比べていません。"])
    if state == "no_same_source":
        return "\n".join(head + ["同じ処方元の前回の処方はありません。処方元の違う処方とは比べていません。"])
    previous = selection["previous"]
    if previous is None:
        return "\n".join(head + ["比べる前回の処方はありません。"])
    rows = compare_lines(previous["lines"], rx["lines"], generics=generic_resolver())
    caution = []
    if (not rx["prescription_kind"] or not previous["prescription_kind"]) and len(rx["lines"]) < len(previous["lines"]):
        caution = ["定期・臨時の区別が未入力の処方を含む比較です。行が減っているのは、比べる相手が違うためかもしれません。"]
    return "\n".join(head + caution + (rows or ["前回から変わりはありません。"]))


def _selection(db, prescription_id, fmt, position):
    """Resolve a choice including the comparison prescription. No formatted output leaves the review read."""
    if not isinstance(fmt, str) or fmt not in FORMATS:
        raise InvalidFields(["format"])
    rx = prescriptions.prescription(db, prescription_id)
    if fmt == "line":
        position = 1 if position is None else position
        _selected_line(rx, position)
    else:
        position = None
    patient = dict(db.execute("SELECT patient_id,name,version FROM patients WHERE patient_id=?",
                              (rx["patient_id"],)).fetchone())
    selection = select_comparison(db, rx) if fmt == "diff" else {"previous": None, "state": None, "unchosen": None}
    previous = selection["previous"]
    # Bind the review to the versions of all records it used. No names, drug text or notes in the digest.
    key = [prescription_id, rx["version"], fmt, position, patient["patient_id"], patient["version"],
           [previous["prescription_id"], previous["version"]] if previous else None]
    digest = hashlib.sha256(json.dumps(key, separators=(",", ":")).encode()).hexdigest()
    return rx, patient, selection, digest


def review(db, prescription_id, fmt, position=None):
    """Only identity and comparison metadata. Generating the actual text requires a recorded output."""
    rx, patient, selection, digest = _selection(db, prescription_id, fmt, position)
    prior = reference(selection["previous"])
    return {"prescription_id": prescription_id, "version": rx["version"], "patient": patient,
            "format": fmt, "position": position if fmt == "line" else None,
            "previous": prior, "digest": digest, "comparison_state": selection["state"], "unchosen": selection["unchosen"]}


def copy_text_tx(db, prescription_id, fmt, position=None, *, actor, expected_digest=None):
    """The copyable text inside a caller's transaction, written only with its output record."""
    if not db.in_transaction:
        raise RuntimeError("copy outside transaction")
    require_actor(db, actor)
    rx, patient, selection, digest = _selection(db, prescription_id, fmt, position)
    if expected_digest is not None and expected_digest != digest:
        raise Conflict("version_conflict")
    if fmt == "full":
        text = full_text(rx)
    elif fmt == "line":
        text = line_text(rx, position if position is not None else 1)
    else:
        text = _diff_text(rx, selection)
    text = f"患者名 {patient['name']}\n" + text
    # The record writes the patient, prescription, copy format (as the fieldset), actor and time; the text itself
    # is not kept. The output format column only knows print and csv: a copy is a print-like output.
    homecare_outputs.record_output(db, actor, "pharmacy.prescription.copy-text",
                                   {"patient_id": rx["patient_id"], "prescription_id": prescription_id, "copy_format": fmt},
                                   "print", fmt, len(rx["lines"]))
    return {"text": text, "format": fmt, "prescription_id": prescription_id}


def copy_text(db, prescription_id, fmt, position=None, *, actor, expected_digest=None):
    """Copyable text of one prescription; if the output record cannot be written, no text comes back."""
    with transaction(db):
        return copy_text_tx(db, prescription_id, fmt, position, actor=actor, expected_digest=expected_digest)
