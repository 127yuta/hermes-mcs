"""Every fixed code the homecare ledger raises is either shown to the browser or listed here as withheld."""
import ast
from pathlib import Path
import re

import homecare_api
import homecare_catalog

HOMECARE = Path(__file__).resolve().parents[2] / "mcs" / "homecare"
_CODE = re.compile(r"[a-z][a-z0-9]*(_[a-z0-9]+)+")
_RAISED = {"ValueError", "Conflict"}

# Codes ``homecare_api.error_body`` turns into ``bad_request`` on purpose. A code the person at the screen can act
# on belongs in ``homecare_api.ERRORS`` or in its module's ``Module.errors`` instead.
WITHHELD = frozenset({
    # Patient evidence is served by search-all (MCS_ERRORS), never by a ledger route.
    "bad_search_filter",
    # a malformed request
    "bad_arguments", "bad_notification_id", "bad_project", "bad_query", "bad_reason",
    # sign-in, devices and passkeys: their own routes and commands answer, not error_body
    "activity_invalid", "developer_login_invalid", "device_not_approved", "enrollment_expired", "enrollment_invalid",
    "enrollment_login_mismatch", "enrollment_login_unset", "enrollment_not_first", "enrollment_staff_invalid",
    "passkey_invalid", "passkey_limit", "passkey_recent_login", "passkey_required", "unknown_device",
    # configuration and local data
    # The office report marks cooperating pharmacy statistics as unavailable.
    "invalid_cooperation_history",
    # The onetime store returns this as the field onetime.invalid_packaging, not a standalone error code.
    "invalid_packaging",
    # Evidence recheck catches these as incomparable results; the server suppresses details on incomparable snapshots.
    "invalid_evidence", "ambiguous_source", "inquiry_conflict",
    # Order-review delivery/registration reads and zero-dispense collection catch these and mark the source
    # unavailable or incomplete; the code itself never reaches the browser.
    "ambiguous_registration", "unverified_line", "unverified_use", "missing_inquiry",
    # Onetime/next-regular history cannot identify the earlier rows; recovery holds the affected proposals.
    "unreadable_lines", "bad_previous", "bad_previous_position",
    # Old packet projection converts this to incomplete evidence, never a separate browser error.
    "invalid_packet_target",
    # Multiple transfer instructions for a stored row cannot be trusted. Normal input already rejects them as
    # invalid_fields; the historical inconsistency keeps the generic bad_request response.
    "duplicate_transfer",
    "bad_route_data", "no_applicable_rule", "unknown_importer", "unknown_module", "unknown_output_kind", "unknown_system_actor",
    # visit-audio local probe/registry/approval/staging/lock/bench/eval helpers: answered by their own CLIs/ops routes, not ledger error_body
    "approval_path_invalid", "approval_receipt_conflict", "bad_manifest", "bad_phase", "bad_plan", "bad_status",
    "baseline_must_be_synthetic", "baseline_not_approval_eligible", "candidate_artifact_mismatch", "confirm_human_required",
    "corpus_must_be_synthetic", "cross_recording_matching_must_remain_disabled",
    "diagnostic_corpus_must_not_be_approval_eligible", "duration_limit_exceeded",
    "empty_cases", "empty_participants", "invalid_baseline_root", "invalid_contrast_condition", "invalid_corpus_root",
    "invalid_evaluation_record", "invalid_mode", "invalid_modes", "invalid_num_speakers_modes", "invalid_recognition_row",
    "invalid_timeline_parameters", "invalid_viewport_width", "invalid_wav_frames",
    "meeting_recording_must_remain_disabled", "missing_baseline_version",
    "missing_critical_errors_dict", "multiperson_corpus_must_not_be_approval_eligible",
    "negative_milliseconds", "negative_offset_samples", "odd_pcm_byte_length",
    "production_telemetry_forbidden", "registry_corrupt", "run_busy", "size_limit_exceeded", "stale_plan",
    "symlink_rejected", "timeout_invalid", "too_large", "trial_must_be_dict", "unexpected_corpus_kind",
    "unexpected_wav_format", "unsupported_corpus_version", "unsupported_target",
    "voiceprint_matching_must_remain_disabled",
})


def _codes(value):
    """Only the two possible values are error codes, never a literal in the condition."""
    if isinstance(value, ast.IfExp):
        yield from _codes(value.body)
        yield from _codes(value.orelse)
    elif isinstance(value, ast.Constant) and isinstance(value.value, str) and _CODE.fullmatch(value.value):
        yield value.value


def raised_codes(tree):
    """The code literals raised as ValueError or Conflict, with their lines. A code held in a variable is not seen."""
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call) and node.exc.args):
            continue
        name = getattr(node.exc.func, "id", None) or getattr(node.exc.func, "attr", None)
        if name in _RAISED:
            for code in _codes(node.exc.args[0]):
                yield code, node.lineno


def _raised():
    found = {}
    for path in sorted(HOMECARE.rglob("*.py")):
        for code, line in raised_codes(ast.parse(path.read_text(encoding="utf-8"))):
            found.setdefault(code, f"{path.relative_to(HOMECARE)}:{line}")
    return found


def _shown():
    return homecare_api.ERRORS.union(*(module.errors for module in homecare_catalog.AVAILABLE.values()))


def test_every_raised_code_is_shown_or_withheld_on_purpose():
    """An unregistered code reaches the browser as ``bad_request``, so the text written for it never shows."""
    shown = _shown()
    forgotten = {code: where for code, where in _raised().items() if code not in shown | WITHHELD}
    assert not forgotten


def test_the_withheld_list_names_only_codes_still_raised_and_not_shown():
    assert not WITHHELD - _raised().keys()
    assert not WITHHELD & _shown()


def test_professional_data_unavailable_is_distinct_from_a_bad_request():
    assert homecare_api.error_body(ValueError("not_available")) == {"error": "not_available"}
    assert homecare_api.error_body(ValueError("not_available: synthetic")) == {"error": "bad_request"}


def test_browser_error_body_withholds_invalid_cooperation_history():
    assert homecare_api.error_body(ValueError("invalid_cooperation_history")) == {"error": "bad_request"}


def test_internal_pharmacy_evidence_refusals_remain_withheld_from_browser_errors():
    for code in ("invalid_evidence", "ambiguous_source", "inquiry_conflict", "unreadable_lines",
                 "bad_previous", "bad_previous_position", "invalid_packet_target", "duplicate_transfer"):
        assert homecare_api.error_body(ValueError(code)) == {"error": "bad_request"}
        assert homecare_api.error_body(ValueError(code + ": synthetic")) == {"error": "bad_request"}


def test_the_scan_sees_both_branches_and_qualified_names():
    source = ("def f(a):\n raise homecare_store.Conflict('one_code' if a else 'two_code')\n"
              "def g():\n raise ValueError('three_code')\ndef h():\n raise RuntimeError('not_a_code')\n"
              "def i():\n raise ValueError('a sentence')\n")
    assert [code for code, _ in raised_codes(ast.parse(source))] == ["one_code", "two_code", "three_code"]


def test_nested_choices_skip_condition_literals_and_dynamic_values():
    source = ("raise ValueError(('one_code' if flag else 'two_code') if mode == 'not_a_code' "
              "else ('three_code' if other else dynamic('not_a_code')))")
    assert list(raised_codes(ast.parse(source))) == [("one_code", 1), ("two_code", 1), ("three_code", 1)]
