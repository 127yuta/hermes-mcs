"""Every fixed code that runtime code raises as a ValueError message is in error_codes (AST scan)."""
import ast
import hashlib
import re
from pathlib import Path

from error_codes import KNOWN_ERROR_CODES

ROOT = Path(__file__).resolve().parents[2]
# Runtime packages; the evaluation tools under */eval are not read by scheduled processing.
COVERED = ("mcs", "adapters", "hermes_plugin", "mcs_standalone", "lineworks_adapter")
EXCLUDED = ("mcs/extract/eval", "mcs/semantic/eval")
CODE = re.compile(r"[A-Za-z][A-Za-z0-9_]*")


def _raised_codes(tree):
    """Code-shaped literals that are the sole message of ``raise ValueError(...)``, ``_err(...)``
    or ``return ValueError(...)`` (a helper whose result its callers raise)."""
    for node in ast.walk(tree):
        value = node.exc if isinstance(node, ast.Raise) else node.value if isinstance(node, ast.Return) else None
        if isinstance(value, ast.Call) and isinstance(value.func, ast.Name) and value.func.id == "ValueError":
            call = value
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_err":
            call = node
        else:
            continue
        if len(call.args) == 1 and not call.keywords and isinstance(call.args[0], ast.Constant) \
                and isinstance(call.args[0].value, str) and CODE.fullmatch(call.args[0].value):
            yield call.args[0].value, node.lineno


def test_every_raised_code_literal_is_registered():
    missing = []
    for root in COVERED:
        for path in sorted((ROOT / root).rglob("*.py")):
            relative = path.relative_to(ROOT).as_posix()
            if relative.startswith(EXCLUDED):
                continue
            for code, line in _raised_codes(ast.parse(path.read_text(encoding="utf-8"), relative)):
                if code not in KNOWN_ERROR_CODES:
                    missing.append(f"{relative}:{line} {code}")
    assert not missing, "register in mcs/core/error_codes.py:\n" + "\n".join(missing)


def test_scan_reads_the_shapes_the_registry_describes():
    tree = ast.parse("raise ValueError('synthetic_code')\nraise ValueError('a ' + x)\n"
                     "raise ValueError(f'{x}')\n_err('other_code')\nraise ValueError('日本語の文')\n"
                     "def _invalid():\n    return ValueError('returned_code')\n"
                     "def _other():\n    return RuntimeError('not_a_value_error')\n")
    assert [code for code, _ in _raised_codes(tree)] == ["synthetic_code", "other_code", "returned_code"]


def test_homecare_refusals_are_safe_to_log_but_not_patient_summary_diagnostics():
    import mcs_util
    import patient_context_refresh_state as refresh
    from error_codes import HOMECARE_ERROR_CODES, SHARED_ERROR_CODES

    assert {"bad_route_data", "billing_on_hold", "block_size_must_be_positive",
            "invalid_cooperation_history", "route_plan_expired", "route_timeout", "urgent_already_booked",
            "visit_settled", "visit_warnings_changed"} <= HOMECARE_ERROR_CODES
    assert SHARED_ERROR_CODES.isdisjoint(HOMECARE_ERROR_CODES)
    for code in HOMECARE_ERROR_CODES:
        assert code in KNOWN_ERROR_CODES
        assert mcs_util.safe_error_code(ValueError(code)) == code
        assert mcs_util.safe_error_code(ValueError(code + ": synthetic")) == "ValueError"
        assert refresh.bounded_quality_detail(code) == "unclassified"
    assert refresh.bounded_quality_detail("bad_request") == "bad_request"


def test_patient_view_and_settings_refusals_are_loggable_only_as_exact_codes():
    import mcs_util
    import patient_context_refresh_state as refresh
    from error_codes import PATIENT_VIEW_ERROR_CODES, SETTINGS_ERROR_CODES, SHARED_ERROR_CODES

    refusals = PATIENT_VIEW_ERROR_CODES | SETTINGS_ERROR_CODES
    assert SHARED_ERROR_CODES.isdisjoint(refusals)
    for code in refusals:
        assert mcs_util.safe_error_code(ValueError(code)) == code
        assert mcs_util.safe_error_code(ValueError(code + ": synthetic")) == "ValueError"
        assert refresh.bounded_quality_detail(code) == "unclassified"


def test_new_update_and_visit_errors_do_not_change_the_analysis_vocabulary():
    import mcs_util
    import patient_context_refresh_state as refresh
    from error_codes import CLOUD_ACCOUNTING_ERROR_CODES, HOMECARE_ERROR_CODES, INGEST_ERROR_CODES, UPDATE_ERROR_CODES

    assert {"bad_transition", "episode_closed", "not_available"} <= HOMECARE_ERROR_CODES
    assert {"agreed_on_required", "agreed_with_required", "developer_login_invalid",
            "legacy_archive_changed", "legacy_archive_exists", "legacy_archive_missing", "legacy_archive_scan_limit",
            "legacy_archive_unverified", "model_lock_missing", "release_unconfirmed", "update_completion_unverified",
            "update_lock_changed", "update_offer_too_large"} <= UPDATE_ERROR_CODES
    assert {"chat_revision_origin_invalid", "chat_revision_review_invalid", "chat_revision_transaction_required",
            "drain_schedule_invalid"} <= INGEST_ERROR_CODES
    assert {"cloud_key_unverified", "cloud_local_restart_refused"} <= CLOUD_ACCOUNTING_ERROR_CODES
    for code in UPDATE_ERROR_CODES | INGEST_ERROR_CODES | CLOUD_ACCOUNTING_ERROR_CODES:
        assert mcs_util.safe_error_code(ValueError(code)) == code
        assert mcs_util.safe_error_code(ValueError(code + ": synthetic")) == "ValueError"
        assert refresh.bounded_quality_detail(code) == "unclassified"


def test_ledger_and_care_board_codes_do_not_restale_the_analysis_approval():
    """The shared set is read into ``candidate_fingerprint``: a code added there voids every stored candidate."""
    from error_codes import SHARED_ERROR_CODES

    # Keep the vocabulary adopted by v1.5.1, including its five existing stamp codes.
    digest = hashlib.sha256("\n".join(sorted(SHARED_ERROR_CODES)).encode()).hexdigest()
    assert digest == "a2459b9e2124329431485b0ac9905b63436eb2e4f64ca1f62ba7b35a11f9d0bf", (
        "SHARED_ERROR_CODES changed, so stored analysis candidates and their approval become stale. "
        "Register codes of the ledger or the care board in HOMECARE_ERROR_CODES. If the analysis itself "
        "raises the code, update this digest and state the re-approval in changes/.")
