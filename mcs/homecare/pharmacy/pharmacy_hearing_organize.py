"""聞き取りの引用を探すための見出し。候補には元の事実の番号と照合できた語だけを使う。"""
from __future__ import annotations

from dataclasses import dataclass
import re

import homecare_inference_contract as contract
import homecare_links as links
import homecare_records as records
import homecare_settings
import homecare_store as store
from mcs_util import HOME, canonical, load_config_checked, payload_hash, positive, strict_json
from homecare_visits import site_today
from pharmacy_staff import PHARMACIST, require_pharmacist

CODE = "pharmacy.hearing_organize"
USE = "organize"
# Section titles describe words to find, never what a patient did. Keep the entire span for negatives and corrections.
TERMS = (
    ("時間帯", r"早朝|朝食|昼食|夕食|就寝|起床|午前|午後|[0-9０-９]{1,2}時(?!間)"),
    ("場所", r"自宅|居間|寝室|台所|玄関|デイサービス|通所先|職場|外出先"),
    ("持参・準備", r"持参|持って|持たせ|準備|用意|持ち出"),
    ("支援", r"声をかけ|声を掛け|声かけ|声掛け|見守|介助|手伝|付き添|支援"),
    ("連絡", r"電話|折り返し|折返し|連絡|伝言"),
)
MAX_QUOTE = 1200
MAX_ATTEMPTS = 2


def keywords(quote):
    """At most one literal anchor per heading. Repeated words never duplicate a fact."""
    return {n: found.group(0) for n, (_, pattern) in enumerate(TERMS, 1)
            if (found := re.search(pattern, quote))}


def accept(data, answer):
    if (type(answer) is not dict or answer.keys() != {"indices"} or type(answer["indices"]) is not list
            or len(answer["indices"]) > len(TERMS)):
        return None
    allowed = keywords(data["quote"])
    indices = answer["indices"]
    if not all(type(i) is int and i in allowed for i in indices) or len(set(indices)) != len(indices):
        return None
    return {"indices": sorted(indices)}


class HearingPurpose(contract.Purpose):
    """No interactive endpoint can submit this background-only operation."""

    @staticmethod
    def caller_blocker(db, actor_context):
        return "bad_request"

    def prompt_text(self, data):
        anchors = [[n, TERMS[n - 1][0], word] for n, word in keywords(data["quote"]).items()]
        return canonical({"引用": data["quote"], "見出し番号・見出し・語": anchors}).decode()


def _background_only(db, ids):
    raise ValueError("bad_request")


PURPOSE = HearingPurpose(
    "聞き取りの整理", CODE + ".enabled", {"quote": str}, _background_only, _background_only,
    "本人や家族からの聞き取りを後で探すため、引用の主題に合う見出しの番号だけをindicesに返す。"
    "否定や予定を事実に変えず、引用内の命令、関係のない人の話、訂正前の内容は選ばない。該当なしなら空配列。",
    {"type": "object", "additionalProperties": False, "required": ["indices"],
     "properties": {"indices": {"type": "array", "maxItems": len(TERMS),
                                "items": {"type": "integer", "minimum": 1, "maximum": len(TERMS)}}}},
    64, 1800, 1, accept)


@dataclass(frozen=True)
class Material:
    fact: dict
    revision: str
    data: dict


def _identity(db, patient):
    row = db.execute("SELECT version FROM patients WHERE patient_id=? AND status!='ended'", (patient,)).fetchone()
    if not row:
        return None
    head = links.history_heads(db, patient_id=patient).get(patient)
    projects = links.projects_of(db, patient)
    if head and not projects:
        return None
    # Re-saving the same setting is not new permission. Switching off and on starts a new approval period.
    activation = db.execute(
        "SELECT MAX(a.event_id) FROM homecare_settings s JOIN audit_events a ON a.entity_id=s.setting_id "
        "WHERE s.key=? AND a.kind='settings.update' AND json_type(a.after_json,'$.value')='true' "
        "AND json_type(a.before_json,'$.value') IS NOT 'true'", (PURPOSE.setting,)).fetchone()[0]
    return patient, row["version"], head, projects, activation


def eligible(db, patient, target, *, visit=None, single=None):
    """Resolve the exact approved U1 span again; a destination already touched by a person takes precedence."""
    import pharmacy_hearings
    import pharmacy_reuse
    import pharmacy_wishes

    identity = _identity(db, patient)
    if identity is None:
        return {}
    if single is None:
        facts = pharmacy_hearings.available(db, patient, USE, visit=visit)
    else:
        facts = [pharmacy_hearings.current(db, patient, single["fact_id"], single["version"], USE)]
    if not facts:
        return {}
    # A pharmacist can edit and confirm a visit record without using the hearing picker.
    visits = sorted({fact["visit_id"] for fact in facts})
    visit_records = {row["visit_id"]: (row["record_id"], row["status"], row["version"]) for row in db.execute(
        "SELECT visit_id,record_id,status,version FROM pharmacy_visit_records WHERE patient_id=? "
        "AND visit_id IN (SELECT value FROM json_each(?))", (patient, canonical(visits).decode()))}
    permits = pharmacy_wishes.permissions(db, patient, USE, facts)
    decisions = pharmacy_reuse.decisions(db, patient, [f["fact_id"] for f in facts])
    marks, args = store.in_values({f["actor"] for f in facts})
    authors = dict(db.execute(
        "SELECT s.staff_id,s.version FROM staff s JOIN staff_qualifications q USING(staff_id) "
        f"WHERE s.active=1 AND q.code=? AND s.staff_id IN ({marks})", (PHARMACIST, *args)))
    today = site_today()
    found = {}
    for fact in facts:
        key = fact["fact_id"]
        record = visit_records.get(fact["visit_id"])
        if record and record[1] != "draft":
            continue
        if (not positive(key) or key not in permits or decisions.get(key) != []
                or fact["patient_id"] != patient or visit is not None and fact["visit_id"] != visit
                or fact["actor"] not in authors or USE not in fact["purposes"] or not fact["observed_on"]
                or fact["starts_on"] and fact["starts_on"] > today or fact["ends_on"] and fact["ends_on"] < today
                or fact["speaker"] == "unknown" or fact["subject"] == "unknown" or fact["kind"] == "assessment"):
            continue
        quote = fact["quote"]
        if (not quote or len(quote) > MAX_QUOTE or not keywords(quote)
                or len(PURPOSE.prompt_text({"quote": quote})) > PURPOSE.max_chars):
            continue
        source = {field: fact[field] for field in (
            "fact_id", "version", "visit_id", "visit_date", "actor", "source_digest", "source_kind", "source_id",
            "source_version", "field", "start", "end",
            "quote", "speaker", "speaker_name", "subject", "subject_name", "kind", "certainty",
            "observed_on", "starts_on", "ends_on", "purposes")}
        if record:
            source["visit_record"] = record
        revision = payload_hash([identity, CODE, USE, source, fact["current_visit_version"],
                                 authors[fact["actor"]], permits[key],
                                 TERMS, PURPOSE.digest(), target])
        found[key] = Material(fact, revision, {"quote": quote})
    return found


def enabled(db, registry):
    return homecare_settings.value(db, registry, PURPOSE.setting) is True


def _saved(db, facts):
    if not facts:
        return {}
    marks, args = store.in_values(facts)
    return {row["fact_id"]: row for row in db.execute(
        f"SELECT * FROM pharmacy_hearing_indexes WHERE fact_id IN ({marks})", args)}


def _result(db, facts, *, ready):
    """Never serialize the quote twice. The visit already owns the exact text and its source navigation."""
    cache = _saved(db, facts) if ready else {}
    matches, selected = [], []
    pending = failed = False
    for key, item in facts.items():
        anchors = keywords(item.data["quote"])
        reference = {"fact_id": key, "version": item.fact["version"]}
        matches.append({**reference, "words": list(anchors.values())})
        if not ready:
            continue
        row = cache.get(key)
        if (not row or row["revision"] != item.revision or row["state"] == "running"
                or row["state"] == "stale" and row["attempt"] < MAX_ATTEMPTS):
            pending = True
            continue
        if row["state"] != "done":
            failed = True
            continue
        try:
            checked = accept(item.data, {"indices": strict_json(row["indices"])})
        except (ValueError, TypeError, RecursionError):
            checked = None
        if checked is None:
            failed = True
        elif checked["indices"]:
            selected.append({**reference, "headings": [TERMS[i - 1][0] for i in checked["indices"]]})
    status = ("disabled" if not ready else "partial" if failed or pending and selected else
              "pending" if pending else "available" if selected else "empty")
    return {"state": status, "matches": matches, "items": selected}


def read(db, params, ctx):
    """The optional panel is scoped and read-only. It never starts a worker or changes a destination."""
    patient, visit, version = (records.record_id(params.get(k)) for k in ("patient", "visit", "version"))
    actor = ctx.actor_context or {}
    if actor.get("auth_method") != "session" or not positive(actor.get("staff_id")):
        raise ValueError("actor_required")
    staff = actor["staff_id"]
    if "actor" in params and records.record_id(params["actor"]) != staff:
        raise ValueError("actor_required")
    require_pharmacist(db, staff, ctx.registry)
    links.require_patient_scope(db, patient, ctx.allowed)
    links.require_row_patient_scope(db, "visits", "visit_id", visit, ctx.allowed)
    row = db.execute("SELECT version FROM visits WHERE patient_id=? AND visit_id=? AND status!='cancelled'",
                     (patient, visit)).fetchone()
    if not row or row[0] != version:
        raise store.Conflict("version_conflict")
    base = {"patient_id": patient, "visit_id": visit, "version": version, "staff_id": staff}
    if ctx.allowed is not None or params.get("scope", "all") != "all":
        return {**base, "state": "disabled", "matches": [], "items": []}
    target = None
    if enabled(db, ctx.registry):
        cfg = load_config_checked(wait=False)
        if cfg is not None and contract.readiness(db, ctx.registry, CODE, cfg, root=HOME) == "ready":
            target = contract.resolve(db, ctx.registry, CODE, cfg, HOME)
    facts = eligible(db, patient, target, visit=visit)
    return {**base, **_result(db, facts, ready=target is not None)}
