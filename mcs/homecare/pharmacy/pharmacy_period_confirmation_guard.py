"""処方登録の確認時と実行時を照合し、開始日の由来と薬剤師の期間確定を分ける。"""
from dataclasses import dataclass
import re

from homecare_auth import LEVELS
from homecare_records import InvalidFields, calendar_date
from mcs_util import payload_hash, positive
import pharmacy_instructions as instructions
import pharmacy_medication_changes as medication
from pharmacy_prescriptions import FIELDS, LINE_FIELDS, _clean_line, _prn_minutes_supported
import pharmacy_rp as rp


@dataclass(frozen=True)
class Period:
    rp_no: int
    started_on: str | None
    ended_on: str | None
    origin: str
    previous_end: str | None
    basis: str | None

    @property
    def protected(self):
        """同日の打ち直しや明示的な消去も、次の自動案で上書きしない。"""
        return self.origin != "auto"


@dataclass(frozen=True)
class Review:
    digest: str
    bindings: tuple | None
    periods: tuple[Period, ...]
    previous_rps: int
    individual_rps: int
    can_register: bool
    can_confirm: bool
    initial_checked: bool

    def verb(self, checked):
        """確認に表示する操作。権限のない確定を通常登録に読み替えない。"""
        if not self.can_register or type(checked) is not bool or checked and not self.can_confirm:
            return None
        return "register_and_confirm" if checked else "register"


@dataclass(frozen=True)
class Decision:
    verb: str | None
    invalidated: bool
    recheck_instructions: bool
    pending: str | None

    @property
    def confirm_periods(self):
        return self.verb == "register_and_confirm"


def _course(values, periods, read):
    """プレビューと同じ処理で明細と指示を整える。再送用の原文は変更しない。"""
    lines, items, bad = values["lines"], values.get("instructions", []), []
    if items or "regular_copy" in values:
        lines = [line | _clean_line(line, bad, f"lines.{i}") for i, line in enumerate(lines, 1)]
    refs = [{k: line.get(k) for k in ("rp_no", "mix_no", "pack_exclusion")} for line in lines]
    groups, mixes = rp.clean_prep(values.get("prep_groups", []), values.get("mixes", []), refs, bad)
    if bad or not isinstance(items, list):
        return values, None
    allow_minutes = _prn_minutes_supported(values)
    try:
        items = [instructions._one(item, lines, groups, mixes, None, values.get("copied_from"), read,
                                   allow_prn_interval_minutes=allow_minutes)[0] for item in items]
    except ValueError:
        return values, None
    course = dict(values, lines=lines, prep_groups=groups, mixes=mixes, instructions=items)
    if allow_minutes:
        # Only the negotiated request marker is outside the course. Keep the original request in the review digest.
        course.pop("prn_interval_minutes")
    keys = [payload_hash([key, p.origin, p.previous_end, p.basis])
            for key, p in zip(instructions.course_line_keys(lines), periods, strict=True)] if items else ()
    return course, tuple(payload_hash(instructions._signature(item, lines, groups, mixes, keys)) for item in items)


def _period(number, line, source):
    origin = source.get("origin")
    if origin not in ("auto", "manual_retype_auto", "batch_reference", "manual", "cleared"):
        origin = "unknown_draft"
    return Period(number, line.get("started_on"), line.get("ended_on"), origin,
                  source.get("previous_end"), source.get("basis"))


def _valid(period):
    start, end = period.started_on, period.ended_on
    return ((start in (None, "") or calendar_date(start)) and (end in (None, "") or calendar_date(end))
            and not (start and end and end < start) and not (start and period.origin == "cleared"))


def _rights(context):
    actor, staff = context.get("actor"), context.get("staff_id")
    level, resident = context.get("write_level"), context.get("resident")
    signed_in = resident is True and positive(staff) and staff == actor
    writable = (positive(actor) and context.get("active") is True and context.get("read_only") is False
                and level in LEVELS[1:] and (signed_in or resident is False and staff is None))
    return writable, signed_in and level == "clinical_confirm" and context.get("pharmacist") is True


def _fresh(request, values, source, context, pharmacist):
    """過去の確定・調製結果を登録欄に受け取らず、今回の指示だけを既存の複製規則で調べる。"""
    allowed = {*FIELDS, *medication.INPUTS, "copied_from", "copy_row_ids", "instructions", "paper_origin"}
    fields = {*LINE_FIELDS, "selection_digest", "portion_codes"}
    if values.keys() - allowed or any(line.keys() - fields for line in values["lines"]):
        return False
    if "actor" in request and (not positive(request["actor"]) or request["actor"] != context["actor"]):
        return False
    items = values["instructions"]
    if not pharmacist and (request.get("dispensing_link") is not None or medication._clinical(values)
                           or any(item.get("value", {}).get("confirmation", {}).get("confirmed_by") for item in items)):
        return False
    copied, version = values.get("copied_from"), request.get("expected_source_version")
    if source is None and (copied is not None or version is not None or request.get("expected_previous_key") is not None
                           or any(item["origin"]["kind"] == "prescription" for item in items)):
        return False
    if source is not None and (not isinstance(source, dict) or not positive(copied)
                               or not all(positive(source.get(key)) for key in ("patient_id", "prescription_id", "version"))
                               or source.get("prescription_id") != copied
                               or source.get("patient_id") != values["patient_id"] or source.get("void_kind") == "wrong_patient"
                               or version is not None and (not positive(version) or source.get("version") != version)):
        return False
    try:
        if source is not None:
            instructions.check_copied_instructions(source, values["lines"], values)
        instructions.check_confirmations(values["lines"], values, before=source, actor=context["actor"], copying=True)
    except InvalidFields:
        return False
    return True


def _digest(request, origins, context, source):
    return payload_hash([request, origins, context, source])


def review(request, origins, context, *, source=None):
    """通常確認の一時スナップショット。受付キーと確定選択は承認時だけに受け取る。"""
    lines = request["values"]["lines"]
    periods = tuple(_period(*row) for row in zip(rp.rp_numbers(lines), lines, origins, strict=True))
    previous = {p.rp_no for p in periods if p.started_on and p.origin in ("auto", "batch_reference")}
    individual = {p.rp_no for p in periods if p.started_on and p.origin in ("manual", "manual_retype_auto")}
    values, bindings = _course(request["values"], periods, request.get("read"))
    writable, pharmacist = _rights(context)
    register = (context.get("operation") == "create" and context.get("state") == "ready"
                and positive(context.get("generation")) and positive(values.get("patient_id"))
                and positive(request.get("expected_patient_version")) and writable
                and not request.keys() & {"confirm_periods", "request_key", "id", "expected_version"}
                and bindings is not None and bool(lines) and all(map(_valid, periods))
                and _fresh(request, values, source, context, pharmacist))
    confirm = register and pharmacist and all(p.started_on for p in periods)
    initial = confirm and context.get("auto_used") is False and all(p.origin == "manual" for p in periods)
    return Review(_digest(request, origins, context, source), bindings, periods, len(previous),
                  len(individual - previous), register, confirm, initial)


def _pending(digest, request_key, checked):
    if isinstance(request_key, str) and re.fullmatch(r"[0-9]{13}-[a-zA-Z0-9_-]{16,106}", request_key):
        return payload_hash([digest, request_key, checked])


def decide(reviewed, current, *, checked, request_key=None):
    """通常の登録確認を受けた時点でだけ選択を採用する。失効時は登録自体をやり直す。"""
    recheck = (current.bindings is None or reviewed.bindings is None or reviewed.bindings != current.bindings)
    stale = not current.can_register or reviewed.digest != current.digest or recheck
    verb = None if stale else current.verb(checked)
    pending = _pending(current.digest, request_key, checked) if verb else None
    if request_key is not None and pending is None:
        verb = None
    return Decision(verb, verb is None, recheck, pending)


def can_resend(approved, request, origins, context, *, elapsed_ms, source=None):
    """結果不明時に承認済みの原文をそのまま再送できるか。新たな確定選択は返さない。"""
    if (approved.pending is None or context.get("operation") != "resend"
            or context.get("state") not in ("ready", "outcome_unknown")
            or type(elapsed_ms) is not int or not 0 <= elapsed_ms <= 20 * 60 * 60 * 1000):
        return False
    # 未確定で登録した本文では confirm_periods 自体がない。False への書換えも許さない。
    body = dict(request)
    key = body.pop("request_key", None)
    if "confirm_periods" in body and body["confirm_periods"] is not True:
        return False
    checked = body.pop("confirm_periods", False)
    original = dict(context, operation="create", state="ready")
    if _pending(_digest(body, origins, original, source), key, checked) != approved.pending:
        return False
    return review(body, origins, original, source=source).verb(checked) is not None
