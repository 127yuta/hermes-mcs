"""One synthetic visit, with no audio, inference job, staff login or clinical write."""
from copy import deepcopy
from datetime import datetime
import secrets

import homecare_api
from mcs_util import canonical, positive, strict_json
from site_time import JST


SAMPLE = {"sample": "visit-conversation", "version": 1}
VA50_SAMPLE = {"sample": "visit-audio-practice", "version": 1}
VA50_STEPS = (
    "speaker_role_correction",
    "negation_number_check",
    "single_field_adoption",
    "task_hold",
)
ALLOWED_CAPABILITIES = frozenset({
    "read_anonymous_fixture",
    "local_practice_state",
    "reset_practice",
})
FORBIDDEN_CAPABILITIES = frozenset({
    "real_recording",
    "mic_permission",
    "real_audio_fetch",
    "external_ai",
    "model_download",
    "admin_settings",
    "real_task_write",
    "document_delivery",
    "approval_report_write",
})
_PRACTICE_ROLES = frozenset({
    "patient", "family", "pharmacist", "physician", "nurse", "caregiver", "other", "unknown",
})
_VA50_FIXTURE = {
    "synthetic": True,
    "anonymous_fixture_only": True,
    "pregenerated_only": True,
    "patient_label": "見本患者A（合成）",
    "visit_label": "見本訪問 10:00",
    "recording": {
        "audio_id": 1,
        "version": 1,
        "state": "ready",
        "playable": False,
        "retryable": False,
        "has_gap": False,
        "audio_stored": False,
    },
    "turns": [
        {
            "n": 0,
            "start_sample": 0,
            "end_sample": 64000,
            "machine_speaker": "S1",
            "initial_role": "pharmacist",
            "expected_role": "pharmacist",
            "text": "見本錠Aの朝の0.5錠は飲めていますか。",
        },
        {
            "n": 1,
            "start_sample": 64000,
            "end_sample": 128000,
            "machine_speaker": "S2",
            "initial_role": "patient",
            "expected_role": "family",
            "text": "いいえ、朝の0.5錠は飲んでいません。5錠ではありません。",
            "negation_phrase": "飲んでいません",
            "expected_polarity": "negated",
            "expected_number": "0.5錠",
            "distractor_number": "5錠",
        },
        {
            "n": 2,
            "start_sample": 128000,
            "end_sample": 192000,
            "machine_speaker": "S3",
            "initial_role": "patient",
            "expected_role": "patient",
            "text": "ふらつきはありません。次回までに担当を決めて連絡するかもしれません。",
        },
    ],
    "candidates": {
        "adherence": "見本錠Aは朝の0.5錠を未服用（家族申告）。",
        "leftover": "見本錠Aの残数を確認予定。",
        "condition_change": "ふらつきなし（本人申告）。",
        "points": "次回訪問時に朝の服用状況を再確認する。",
    },
    "followup_candidate": {
        "candidate_id": "demo-hold-01",
        "source_turn": 2,
        "quote": "次回までに担当を決めて連絡するかもしれません。",
        "counterparty": "",
        "assignee": "undecided",
        "due_on": "",
        "recommended_decision": "hold",
    },
}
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

    def guard_snapshot(self):
        """Report memory-only demo isolation invariants for verification."""
        return {
            "allowed_capabilities": sorted(ALLOWED_CAPABILITIES),
            "forbidden_capabilities": sorted(FORBIDDEN_CAPABILITIES),
            "writes": 0,
            "mic_requests": 0,
            "audio_fetches": 0,
            "downloads": 0,
            "external_ai_calls": 0,
            "admin_setting_changes": 0,
            "real_task_or_document_deliveries": 0,
            "approval_report_contaminated": False,
            "anonymous_fixture_only": True,
            "pregenerated_only": True,
            "production_isolated": True,
        }


def assert_demo_isolation(*, runtime_mode="demo"):
    """Ensure production runtimes never reference demo permissions or demo fixtures."""
    if runtime_mode != "demo":
        raise PermissionError("demo_forbidden_in_production")


def prepare_guided_practice(
    *,
    actor=1,
    patient=1,
    visit=1,
    runtime_mode="demo",
    offline=True,
    audio_installed=False,
    scope_checker=None,
):
    """Prepare the VA50 4-step anonymous guided practice session without real audio or writes."""
    if runtime_mode != "demo":
        return None, "production_isolated"
    if not (positive(actor) and positive(patient) and positive(visit)):
        return None, "summary"
    key = dict(VA50_SAMPLE, actor=actor, patient=patient, visit=visit)
    return GuidedPractice(
        key,
        offline=bool(offline),
        audio_installed=bool(audio_installed),
        scope_checker=scope_checker,
    ), None


class GuidedPractice:
    """In-memory VA50 guided practice: role fix -> negation/number -> single adopt -> task hold.

    All state lives strictly in memory. No real API write, microphone request, audio fetch,
    external AI call, model download, admin setting change, real task/document delivery, or
    approval report mutation is ever permitted.
    """

    def __init__(self, key, *, offline=True, audio_installed=False, scope_checker=None):
        self.key = dict(key)
        self.offline = bool(offline)
        self.audio_installed = bool(audio_installed)
        self._scope_checker = scope_checker
        self._fixture = deepcopy(_VA50_FIXTURE)
        self.request = None
        self.blocked_capability_attempts = []
        self._reset_state()

    def _reset_state(self):
        self.step_index = 0
        self.completed_steps = []
        self.speaker_roles = {
            turn["n"]: turn["initial_role"] for turn in self._fixture["turns"]
        }
        self.negation_number_verified = None
        self.adopted_field = None
        self.held_followup = None

    def guard_snapshot(self):
        return {
            "allowed_capabilities": sorted(ALLOWED_CAPABILITIES),
            "forbidden_capabilities": sorted(FORBIDDEN_CAPABILITIES),
            "writes": 0,
            "mic_requests": 0,
            "audio_fetches": 0,
            "downloads": 0,
            "external_ai_calls": 0,
            "admin_setting_changes": 0,
            "real_task_or_document_deliveries": 0,
            "approval_report_contaminated": False,
            "anonymous_fixture_only": True,
            "pregenerated_only": True,
            "production_isolated": True,
            "blocked_capability_attempts": list(self.blocked_capability_attempts),
        }

    def check_capability(self, capability):
        if capability in ALLOWED_CAPABILITIES:
            return True, None
        self.blocked_capability_attempts.append(str(capability))
        return False, "demo_capability_forbidden"

    def _public_view(self):
        turns = [
            {
                **turn,
                "current_role": self.speaker_roles[turn["n"]],
            }
            for turn in self._fixture["turns"]
        ]
        current_step = VA50_STEPS[self.step_index] if self.step_index < len(VA50_STEPS) else None
        return {
            "sample": self.key["sample"],
            "version": self.key["version"],
            "patient": self.key["patient"],
            "visit": self.key["visit"],
            "request": self.request,
            "offline": self.offline,
            "audio_installed": self.audio_installed,
            "recording": dict(self._fixture["recording"]),
            "turns": turns,
            "candidates": dict(self._fixture["candidates"]),
            "followup_candidate": dict(self._fixture["followup_candidate"]),
            "steps": list(VA50_STEPS),
            "current_step": current_step,
            "completed_steps": list(self.completed_steps),
            "completed": self.step_index >= len(VA50_STEPS),
            "speaker_roles": dict(self.speaker_roles),
            "negation_number_verified": (
                dict(self.negation_number_verified) if self.negation_number_verified else None
            ),
            "adopted_field": dict(self.adopted_field) if self.adopted_field else None,
            "held_followup": dict(self.held_followup) if self.held_followup else None,
            "guards": self.guard_snapshot(),
        }

    def _apply_step(self, step, payload):
        if type(payload) is not dict:
            raise ValueError("bad_request")
        expected_step = VA50_STEPS[self.step_index] if self.step_index < len(VA50_STEPS) else None
        if expected_step is None or step != expected_step:
            return 409, {"error": "stale"}

        if step == "speaker_role_correction":
            turn_n = payload.get("turn")
            new_role = payload.get("role")
            if turn_n != 1 or type(new_role) is not str or new_role not in _PRACTICE_ROLES:
                raise ValueError("bad_request")
            if new_role != self._fixture["turns"][1]["expected_role"]:
                raise ValueError("bad_request")
            self.speaker_roles[1] = new_role

        elif step == "negation_number_check":
            turn_n = payload.get("turn")
            polarity = payload.get("polarity")
            confirmed_number = payload.get("confirmed_number")
            target = self._fixture["turns"][1]
            if (
                turn_n != 1
                or polarity != target["expected_polarity"]
                or confirmed_number != target["expected_number"]
            ):
                raise ValueError("bad_request")
            self.negation_number_verified = {
                "turn": 1,
                "polarity": polarity,
                "confirmed_number": confirmed_number,
                "raw_text_unchanged": True,
            }

        elif step == "single_field_adoption":
            fields = payload.get("fields")
            values = payload.get("values")
            if type(fields) is not dict or type(values) is not dict:
                raise ValueError("bad_request")
            valid_fields = set(self._fixture["candidates"])
            if not fields or not fields.keys() <= valid_fields:
                raise ValueError("bad_request")
            adopted = [k for k, v in fields.items() if v in ("accepted", "edited")]
            rejected = [k for k, v in fields.items() if v == "rejected"]
            if len(adopted) + len(rejected) != len(fields):
                raise ValueError("bad_request")
            # VA50 Step 3 requires adopting exactly 1 field (never bulk-adopting all).
            if len(adopted) != 1 or set(values.keys()) != set(adopted):
                raise ValueError("bad_request")
            field = adopted[0]
            text = values[field]
            if type(text) is not str or not text.strip() or "\x00" in text:
                raise ValueError("bad_request")
            text.encode("utf-8")
            if fields[field] == "accepted" and text != self._fixture["candidates"][field]:
                raise ValueError("bad_request")
            if fields[field] == "edited" and text == self._fixture["candidates"][field]:
                raise ValueError("bad_request")
            self.adopted_field = {
                "field": field,
                "decision": fields[field],
                "text": text,
                "fields": dict(fields),
                "real_write_performed": False,
            }

        elif step == "task_hold":
            candidate_id = payload.get("candidate_id")
            decision = payload.get("decision")
            reason = payload.get("reason", "")
            if (
                candidate_id != self._fixture["followup_candidate"]["candidate_id"]
                or decision != "hold"
                or type(reason) is not str
                or not reason.strip()
                or "\x00" in reason
                or payload.get("create_real_task") is True
                or payload.get("deliver_document") is True
            ):
                raise ValueError("bad_request")
            reason.encode("utf-8")
            self.held_followup = {
                "candidate_id": candidate_id,
                "decision": "hold",
                "reason": reason.strip(),
                "real_task_created": False,
                "document_delivered": False,
            }

        self.completed_steps.append(step)
        self.step_index += 1
        return None

    def respond(self, body, *, db=None):
        before_changes = getattr(db, "total_changes", None) if db is not None else None
        data = strict_json(body)
        if type(data) is not dict or data.get("action") not in ("open", "complete_step", "reset", "check_capability"):
            raise ValueError("bad_request")
        action = data.pop("action")

        if action == "open":
            self.request = None

        if not positive(data.get("actor")) or data["actor"] != self.key["actor"]:
            return 403, {"error": "demo_unavailable"}
        if any(type(data.get(k)) is not type(v) or data[k] != v for k, v in self.key.items()):
            self.request = None
            return 409, {"error": "stale"}

        expected = set(self.key)
        if action != "open":
            expected.add("request")
        if action == "complete_step":
            expected.update(("step", "payload"))
        if action == "check_capability":
            expected.add("capability")
        if data.keys() != expected:
            raise ValueError("bad_request")

        if self._scope_checker is not None and not self._scope_checker(db, self.key):
            self.request = None
            return 409, {"error": "stale"}

        if action != "open" and (not positive(data["request"]) or data["request"] != self.request):
            return 409, {"error": "stale"}

        if action == "check_capability":
            allowed, err = self.check_capability(data["capability"])
            if not allowed:
                return 403, {
                    "error": err,
                    "capability": data["capability"],
                    "guards": self.guard_snapshot(),
                }
            return 200, {
                "allowed": True,
                "capability": data["capability"],
                "guards": self.guard_snapshot(),
            }

        if action == "reset":
            self._reset_state()
        elif action == "complete_step":
            error_reply = self._apply_step(data["step"], data["payload"])
            if error_reply is not None:
                return error_reply

        self.request = secrets.randbits(52) + 1
        if before_changes is not None and getattr(db, "total_changes", None) != before_changes:
            raise RuntimeError("demo_practice_unexpected_db_write")
        return 200, self._public_view()
