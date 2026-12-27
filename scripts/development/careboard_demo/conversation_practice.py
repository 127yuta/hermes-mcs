"""One synthetic visit, with no audio, inference job, staff login or clinical write."""
from datetime import datetime
import secrets

import homecare_api
from mcs_util import canonical, positive, strict_json
from site_time import JST


SAMPLE = {"sample": "visit-conversation", "version": 1}
# The list supplies the transcript and a fixed answer for that transcript alone.
# The false start is still visible in the source, never offered for insertion.
_TURNS = (
    ("adherence", "朝の薬は毎日飲んでいます。", "朝の薬は毎日飲んでいます。"),
    ("storage", "見本錠Ａ ５ｍｇは食卓の横に置いています。", "見本錠Ａ ５ｍｇは食卓の横に置いている。"),
    (None, "朝の薬は4錠残っています。", None),
    ("leftover", "いえ、朝の薬は5錠残っています。", "いえ、朝の薬は5錠残っている。"),
    ("concurrent", "市販の薬は飲んでいません。", "市販の薬は飲んでいない。"),
    ("condition_change", "ええと、今週は食欲があります。", "今週は食欲があります。"),
    ("support", "お薬カレンダーに日付を書きました。", "お薬カレンダーに日付を書いた。"),
    ("guidance", "お薬手帳の使い方を説明しました。", "お薬手帳の使い方を説明した。"),
    ("consultation", "薬の受け取り時間を相談しました。", "薬の受け取り時間を相談した。"),
    ("points", "次回も残りの薬を確認します。", "次回も残薬を確認します。"),
    ("contact_physician", "主治医に残りの薬の数を伝えます。", "主治医に残薬の数を伝えます。"),
    ("contact_team", "訪問看護師に保管場所を伝えます。", "訪問看護師に保管場所を伝えます。"),
)
_FIELDS = tuple(field for field, _, _ in _TURNS if field)
_STEP = 4 * 16000  # The board locates source text in 16 kHz sample offsets even when audio is no longer kept.


def _columns(db, table):
    return {row[1] for row in db.execute("SELECT * FROM pragma_table_info(?)", (table,))}


def _scope(db, patient, visit, actor):
    """Bind the example to the original appointment, assignment and prescriptions in this worker."""
    row = db.execute(
        "SELECT v.version,p.version,s.version,t.assignment_id,v.visit_date,v.start_time FROM visits v "
        "JOIN patients p USING(patient_id) JOIN staff s USING(staff_id) "
        "JOIN care_team t ON t.staff_id=v.staff_id AND t.patient_id=v.patient_id "
        "JOIN staff_qualifications q ON q.staff_id=s.staff_id "
        "WHERE v.visit_id=? AND v.patient_id=? AND v.staff_id=? AND v.kind='pharmacy.home_visit' AND v.status!='cancelled' "
        "AND p.status='active' AND s.active=1 AND q.code='pharmacy.pharmacist' "
        "AND t.role='pharmacy.primary_pharmacist' AND t.ended_at IS NULL "
        "AND NOT EXISTS(SELECT 1 FROM audio_consents WHERE patient_id=v.patient_id) "
        "AND NOT EXISTS(SELECT 1 FROM visit_audio_refusals WHERE visit_id=v.visit_id) "
        "AND NOT EXISTS(SELECT 1 FROM pharmacy_visit_records WHERE patient_id=v.patient_id) "
        "AND NOT EXISTS(SELECT 1 FROM visit_audio WHERE visit_id=v.visit_id)",
        (visit, patient, actor)).fetchone()
    if not row:
        return None
    rx = db.execute("SELECT prescription_id,version FROM pharmacy_prescriptions WHERE patient_id=? "
                    "ORDER BY prescription_id", (patient,))
    return tuple(row), tuple(map(tuple, rx))


def _example(api, purpose, db, key, scope):
    conversation = api.pharmacy_conversation
    terms = conversation.terms
    day, start = scope[0][-2:]
    drugs, values, _ = terms.prescription(db, key["patient"], day)
    rows = [dict(n=n, text=text, start_sample=n * _STEP, end_sample=(n + 1) * _STEP)
            for n, (_, text, _) in enumerate(_TURNS)]
    samples = len(rows) * _STEP
    rows = conversation.transcription.engine.validate(rows, samples)
    clip = dict(audio_id=1, version=key["version"],
                created_at=int(datetime.fromisoformat(f"{day}T{start}").replace(tzinfo=JST).timestamp()))
    recording = dict(**clip, state="ready", segment_count=len(rows), samples=samples, has_gap=False,
                     playable=False, retryable=False, message="")
    source = dict(transcript=dict(visit_id=key["visit"], patient_id=key["patient"], recordings=[recording]),
                  segments=dict(items=rows, next=None),
                  marks={str(row["n"]): terms.marks(row["text"], drugs, (), values) for row in rows})
    turns = [dict(row, **clip, segment=row["n"]) for row in rows]
    material = dict(turns=canonical(turns).decode(), drugs=canonical(drugs).decode(), background="", issues="[]",
                    checks=canonical({"dictionary": [], "values": values}).decode())
    answer = {"fields": [dict(field=field, text=text, refs=[dict(turn=n, start=0, end=len(quote), quote=quote)])
                         for n, (field, quote, text) in enumerate(_TURNS) if field]}
    # Use the tagged application's rejection of bad evidence, corrections and ungrounded numbers.
    value = purpose.merge([purpose.accept(part, answer) for part in purpose.split(material)])
    if tuple(item["field"] for item in value["fields"]) != _FIELDS:
        raise ValueError("unsupported_summary")
    return source, value


def prepare(db, registry, actor, example):
    """Keep older releases usable without importing a feature absent from their package."""
    if (not {"transcript", "transcript-segments"} <= homecare_api.READS.keys()
            or "patient_id" not in _columns(db, "audio_consents")
            or "visit_id" not in _columns(db, "visit_audio_refusals")
            or "visit_id" not in _columns(db, "visit_audio")
            or not {"audio_id", "version", "state", "segment_count"} <= _columns(db, "visit_transcripts")
            or not {"audio_id", "n", "text", "start_sample", "end_sample"} <= _columns(db, "visit_transcript_segments")):
        return None, "transcription"
    api = registry.module("pharmacy").api
    purpose = getattr(registry, "inferences", {}).get("pharmacy.visit_conversation")
    if (not purpose or "conversation-marks" not in api.READS or getattr(purpose, "version", None) != 5
            or not set(_FIELDS) <= _columns(db, "pharmacy_visit_records")):
        return None, "summary"
    # Same patient, appointment and original question as the first task of the approved scenario.
    if (actor, example["patient"], example["visit"], example["project"], example["message"]) != (1, 1, 1, 101, 7):
        return None, "summary"
    try:
        if not callable(getattr(api.pharmacy_conversation.transcription.engine, "validate", None)):
            return None, "transcription"
        spec = purpose.schema["properties"]["fields"]["items"]["properties"]
        if (tuple(spec["field"]["enum"]) != _FIELDS
                or set(spec["refs"]["items"]["required"]) != {"turn", "start", "end", "quote"}
                or purpose.fields != dict.fromkeys(("turns", "drugs", "checks", "background", "issues"), str)):
            return None, "summary"
        limits = {field: api.records_reports.TEXT_LIMITS[field] for field in _FIELDS}
        key = dict(SAMPLE, actor=actor, patient=example["patient"], visit=example["visit"])
        scope = _scope(db, key["patient"], key["visit"], actor)
        if not scope:
            return None, "summary"
        source, value = _example(api, purpose, db, key, scope)
    except (AttributeError, KeyError, TypeError, ValueError):
        return None, "summary"
    return Review(key, scope, source, value, limits), None


class Review:
    """Only explicit choices survive closing the form. No candidate goes into the ledger."""

    def __init__(self, key, scope, source, value, limits):
        self.key, self.scope = key, scope
        self.source, self.value, self.limits = source, value, limits
        self.consent, self.request, self.saved = True, None, None

    def _decision(self, fields, values):
        if type(fields) is not dict or not fields or type(values) is not dict:
            raise ValueError("bad_request")
        choices = {item["field"]: item["text"] for item in self.value["fields"]}
        if not fields.keys() <= choices.keys() or values.keys() != {k for k, v in fields.items() if v != "rejected"}:
            raise ValueError("bad_request")
        for field, text in values.items():
            if (type(text) is not str or not text.strip() or "\x00" in text or len(text) > self.limits[field]
                    or fields[field] != ("accepted" if text == choices[field] else "edited")):
                raise ValueError("bad_request")
            text.encode("utf-8")  # Reject a lone surrogate in an escaped JSON string.
        return {"fields": fields, "values": values}

    def respond(self, db, body):
        data = strict_json(body)
        if type(data) is not dict or data.get("action") not in ("open", "discard", "save", "revoke"):
            raise ValueError("bad_request")
        action = data.pop("action")
        if action == "open":
            self.request = None  # Opening another patient or an obsolete version closes the previous review.
        if not positive(data.get("actor")) or data["actor"] != self.key["actor"]:
            return 403, {"error": "demo_unavailable"}
        if any(type(data.get(k)) is not type(v) or data[k] != v for k, v in self.key.items()):
            self.request = None
            return 409, {"error": "stale"}
        expected = set(self.key)
        if action != "open":
            expected.add("request")
        if action == "save":
            expected.update(("fields", "values"))
        if data.keys() != expected:
            raise ValueError("bad_request")
        if self.scope != _scope(db, data["patient"], data["visit"], data["actor"]):
            self.request = None
            return 409, {"error": "stale"}
        if action != "open" and (not positive(data["request"]) or data["request"] != self.request):
            return 409, {"error": "stale"}
        if action == "discard":
            self.request = None
            return 200, {"discarded": True}
        if action == "revoke":
            self.consent = False
        if action == "save":
            if not self.consent:
                return 403, {"error": "demo_unavailable"}
            if self.saved:
                return 409, {"error": "stale"}
            self.saved = self._decision(data["fields"], data["values"])
        self.request = secrets.randbits(52) + 1
        result = {"request": self.request, "value": self.value} if self.consent and not self.saved else None
        return 200, dict(self.source, request=self.request, consent=self.consent, result=result,
                         saved=self.saved, limits=self.limits)
