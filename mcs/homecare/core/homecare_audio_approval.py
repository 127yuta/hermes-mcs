"""訪問録音 v2 の構成別比較報告と本番承認を分離して検証・保存する。"""
from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
import os
from pathlib import Path
import re
import stat
import tempfile
import time
from typing import Any

import homecare_audio_isolation as isolation
import homecare_audio_registry as audio_registry
import homecare_inference_contract as contract
from mcs_util import canonical, payload_hash, positive, strict_json
import safe_io

CODE_V2 = "core.visit_transcription_v2"
AUDIO_V2_DIR_REL = Path("data/homecare_inference/audio_v2")
REPORTS_DIR_REL = AUDIO_V2_DIR_REL / "reports"
RECEIPTS_DIR_REL = AUDIO_V2_DIR_REL / "receipts"
ACTIVE_POINTER_REL = AUDIO_V2_DIR_REL / "active.json"

MAX_REPORT_BYTES = 16384
_SHA256 = re.compile(r"[0-9a-f]{64}")
_SCORING_VERSION = re.compile(r"[a-zA-Z0-9._-]{1,32}")

# v1 の予約キー（engine_sha256 / model_sha256 / pcm_sha256 / result_sha256 等）と衝突しない v2 拡張項目。
V2_EXTRA_FIELDS: frozenset[str] = frozenset({
    "config_digest",
    "diarizer_mode",
    "audio_pcm_sha256",
    "reference_sha256",
    "scoring_version",
    "run_conditions_sha256",
    "output_sha256",
    "diagnostic_only",
})

_V1_ONLY_KEYS: frozenset[str] = frozenset({
    "engine_sha256",
    "model_sha256",
    "pcm_sha256",
    "result_sha256",
})

_BASE_REPORT_KEYS: frozenset[str] = frozenset({
    "purpose",
    "destination",
    "approval",
    "contract",
    "model",
    "corpus",
    "criteria",
    "cases",
    "metrics",
    "seconds",
})

_V2_REQUIRED_KEYS: frozenset[str] = _BASE_REPORT_KEYS | V2_EXTRA_FIELDS
_NON_APPROVABLE_ORIGINS: frozenset[str] = frozenset({
    "mock", "stub", "ui_success", "score_only", "diagnostic", "auto",
})


class ProtocolV3:
    """訪問録音 v2 の承認が前提とする契約の指紋。旧 v1 Protocol とは完全に分離する。

    実行物との取り決め（isolation.ProtocolV3）を含むので、それが変わると、以前の測定と承認は
    ``contract_changed`` になり、測定と承認をやり直すまで使えない。
    """

    @staticmethod
    def digest() -> str:
        return payload_hash({
            "version": 3,
            "contract": CODE_V2,
            "stage_protocol": isolation.ProtocolV3.digest(),
            "scoring_schema": "v2",
        })


@dataclass(frozen=True)
class ApprovalCheck:
    """v2 承認状態の照合結果。"""
    state: str
    reason: str
    config_digest: str = ""
    diarizer_mode: str = ""
    report_digest: str = ""
    diagnostic_only: bool = False
    expires_at: int | None = None
    receipt_digest: str = ""

    @property
    def ready(self) -> bool:
        return self.state == "ready"

    def public(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "reason": self.reason,
            "config_digest": self.config_digest,
            "diarizer_mode": self.diarizer_mode,
            "report_digest": self.report_digest,
            "diagnostic_only": self.diagnostic_only,
        }


@dataclass(frozen=True)
class ApprovalRecord:
    """保存された不変報告と受領記録の識別子。"""
    report_digest: str
    receipt_digest: str
    config_digest: str
    diarizer_mode: str
    activated: bool


def assert_no_reserved_key_collision(extra_fields: frozenset[str] | set[str]) -> None:
    """InferenceContract の予約キーと衝突する拡張キーを拒否する。"""
    if not isinstance(extra_fields, (set, frozenset)):
        raise ValueError("invalid_fields")
    if set(extra_fields) & set(contract._RESERVED_REPORT_KEYS):
        raise ValueError("invalid_fields")


def model_identity(config_digest: str, diarizer_mode: str) -> dict[str, str]:
    """構成指紋と分離方式（none を含む）を結合した v2 モデル識別子を返す。"""
    if (
        type(config_digest) is not str
        or not _SHA256.fullmatch(config_digest)
        or type(diarizer_mode) is not str
        or diarizer_mode not in audio_registry.SUPPORTED_DIARIZER_METHODS
    ):
        raise ValueError("invalid_fields")
    return {"config_digest": config_digest, "diarizer_mode": diarizer_mode}


def _valid_metrics(values: Any) -> bool:
    return (
        type(values) is dict
        and values.keys() == contract.METRICS
        and all(type(n) in (int, float) and 0 <= n <= 1 for n in values.values())
    )


def _valid_v2_structure(report: Any, *, allow_diagnostic: bool = False) -> tuple[bool, str]:
    if type(report) is not dict:
        return False, "report_malformed"
    if set(report.keys()) & _V1_ONLY_KEYS:
        return False, "v1_reuse_rejected"
    if report.keys() != _V2_REQUIRED_KEYS:
        return False, "report_keys_invalid"
    if report["purpose"] != CODE_V2:
        return False, "purpose_mismatch"
    if report["destination"] != "local":
        return False, "destination_invalid"
    if not positive(report["cases"]):
        return False, "cases_invalid"
    if type(report["seconds"]) not in (int, float) or report["seconds"] < 0:
        return False, "seconds_invalid"
    if not _valid_metrics(report["metrics"]):
        return False, "metrics_invalid"
    for key in (
        "contract",
        "model",
        "corpus",
        "criteria",
        "config_digest",
        "audio_pcm_sha256",
        "reference_sha256",
        "run_conditions_sha256",
        "output_sha256",
    ):
        if type(report[key]) is not str or not _SHA256.fullmatch(report[key]):
            return False, f"invalid_{key}"
    if type(report["diarizer_mode"]) is not str or report["diarizer_mode"] not in audio_registry.SUPPORTED_DIARIZER_METHODS:
        return False, "invalid_diarizer_mode"
    if type(report["scoring_version"]) is not str or not _SCORING_VERSION.fullmatch(report["scoring_version"]):
        return False, "invalid_scoring_version"
    if type(report["diagnostic_only"]) is not bool:
        return False, "invalid_diagnostic_flag"
    expected_model = payload_hash(model_identity(report["config_digest"], report["diarizer_mode"]))
    if report["model"] != expected_model:
        return False, "model_binding_mismatch"
    if allow_diagnostic:
        if report["diagnostic_only"] is True:
            if report["approval"] != "diagnostic":
                return False, "diagnostic_approval_invalid"
            return True, ""
    if report["diagnostic_only"] is True:
        return False, "diagnostic_not_approvable"
    if report["approval"] != "owner_manual":
        return False, "approval_origin_rejected"
    return True, ""


def validate_v2_report(report: dict[str, Any]) -> bool:
    """homecare_inference_contract.InferenceContract.validate_report 用の検証フック。"""
    ok, _ = _valid_v2_structure(report, allow_diagnostic=False)
    return ok


def check_v2_level(report: dict[str, Any], level: dict[str, Any]) -> bool:
    """homecare_inference_contract.InferenceContract.check_level 用の水準照合フック。"""
    if type(level) is not dict or not level:
        return False
    if "scoring_version" in level and report.get("scoring_version") != level["scoring_version"]:
        return False
    if "allowed_diarizers" in level:
        allowed = level["allowed_diarizers"]
        if type(allowed) is not list or report.get("diarizer_mode") not in allowed:
            return False
    if "reference_sha256" in level and report.get("reference_sha256") != level["reference_sha256"]:
        return False
    if "run_conditions_sha256" in level and report.get("run_conditions_sha256") != level["run_conditions_sha256"]:
        return False
    maximum = level.get("maximum")
    if not _valid_metrics(maximum):
        return False
    if any(report["metrics"][k] > maximum[k] for k in contract.METRICS - {"correct_empty"}):
        return False
    if "minimum_correct_empty" in level:
        min_ce = level["minimum_correct_empty"]
        if type(min_ce) not in (int, float) or not (0 <= min_ce <= 1):
            return False
        if report["metrics"]["correct_empty"] < min_ce:
            return False
    return True


def make_v2_contract(*, visit_script: bool = True) -> contract.InferenceContract:
    """v2 用の InferenceContract 定義を返す（予約キー衝突検査付き）。"""
    assert_no_reserved_key_collision(V2_EXTRA_FIELDS)
    return contract.InferenceContract(
        visit_script=visit_script,
        extra_fields=V2_EXTRA_FIELDS,
        validate_report=validate_v2_report,
        check_level=check_v2_level,
    )


def register_v2_contract(*, visit_script: bool = True) -> None:
    """homecare_inference_contract へ v2 契約を登録する互換フック。"""
    contract.register_contracts({CODE_V2: make_v2_contract(visit_script=visit_script)})


def _read_private_report(path: Path) -> dict[str, Any]:
    if path.is_symlink():
        raise ValueError("symlink_rejected")
    for ancestor in (path.parent, path.parent.parent):
        if ancestor.is_symlink():
            raise ValueError("symlink_rejected")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with safe_io.fdopen_owned(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_uid != os.getuid()
            or info.st_size > MAX_REPORT_BYTES
        ):
            raise ValueError("permissions")
        raw = safe_io.read_bounded(stream, info.st_size, MAX_REPORT_BYTES)
    if len(raw) > MAX_REPORT_BYTES:
        raise ValueError("too_large")
    parsed = strict_json(raw.decode("utf-8"))
    if type(parsed) is not dict:
        raise ValueError("invalid_fields")
    return parsed


def _verify_registry_entity_if_present(
    root: Path,
    config_digest: str,
    diarizer_mode: str,
    *,
    macos_version: str | None = None,
    arch: str | None = None,
) -> Callable[[], None] | None:
    """v2 構成台帳が存在する場合は、承認・有効化対象が利用可能な実体と一致することを照合する。"""
    reg_path = root / audio_registry.V2_REGISTRY_REL
    if not reg_path.exists() and not reg_path.is_symlink():
        return None
    return audio_registry.verify_for_activation(
        root, config_digest, diarizer_mode, macos_version=macos_version, arch=arch,
    )


def _write_immutable_json(path: Path, payload: dict[str, Any], *, allow_identical_resume: bool = False) -> None:
    """0600 固定・symlink 拒否・O_EXCL 相当の排他作成で既存報告を上書きしない。"""
    raw = canonical(payload)
    if len(raw) > MAX_REPORT_BYTES:
        raise ValueError("too_large")
    safe_io.make_private_dirs(path.parent)
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError("symlink_rejected")
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".v2-immut-", suffix=".tmp")
    try:
        with safe_io.fdopen_owned(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(tmp_name, 0o600)
        try:
            os.link(tmp_name, path)
        except FileExistsError as exc:
            if allow_identical_resume:
                existing = safe_io.read_private_bytes(path, MAX_REPORT_BYTES)
                if existing == raw:
                    return
            raise ValueError("approval_receipt_conflict") from exc
        safe_io.fsync_dir(path.parent)
    finally:
        with suppress(OSError):
            os.unlink(tmp_name)


def _write_active_pointer(path: Path, payload: dict[str, Any]) -> None:
    """現行参照 active.json を tmp + fsync + replace で原子的に更新する。"""
    raw = canonical(payload)
    if len(raw) > MAX_REPORT_BYTES:
        raise ValueError("too_large")
    safe_io.make_private_dirs(path.parent)
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError("symlink_rejected")
    safe_io.atomic_write(str(path), lambda f: f.write(raw), mode=0o600, binary=True, makedirs=False)


def _load_v2_level(criteria_path: Path | None = None) -> tuple[dict[str, Any] | None, str]:
    target = contract.CRITERIA if criteria_path is None else Path(criteria_path)
    try:
        levels = strict_json(target.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError, TypeError, RecursionError):
        return None, "criteria_unreadable"
    if type(levels) is not dict:
        return None, "criteria_unreadable"
    level = levels.get(CODE_V2)
    if not level or type(level) is not dict:
        return None, "criteria_empty"
    return level, ""


def build_v2_report(
    *,
    config_digest: str,
    diarizer_mode: str,
    corpus: str,
    criteria_level: dict[str, Any] | None,
    cases: int,
    metrics: dict[str, float],
    seconds: float,
    audio_pcm_sha256: str,
    reference_sha256: str,
    scoring_version: str,
    run_conditions_sha256: str,
    output_sha256: str,
    diagnostic_only: bool = False,
    approval: str | None = None,
) -> dict[str, Any]:
    """v2 評価・比較報告の正規辞書を生成する。"""
    if approval is None:
        approval_value = "diagnostic" if diagnostic_only else "manual"
    else:
        approval_value = approval
    return {
        "purpose": CODE_V2,
        "destination": "local",
        "approval": approval_value,
        "contract": ProtocolV3.digest(),
        "model": payload_hash(model_identity(config_digest, diarizer_mode)),
        "corpus": corpus,
        "criteria": payload_hash(criteria_level),
        "cases": cases,
        "metrics": dict(metrics),
        "seconds": seconds,
        "config_digest": config_digest,
        "diarizer_mode": diarizer_mode,
        "audio_pcm_sha256": audio_pcm_sha256,
        "reference_sha256": reference_sha256,
        "scoring_version": scoring_version,
        "run_conditions_sha256": run_conditions_sha256,
        "output_sha256": output_sha256,
        "diagnostic_only": diagnostic_only,
    }


def save_diagnostic_comparison(
    root: str | Path,
    report: dict[str, Any],
    *,
    target_digest: str | None = None,
) -> str:
    """基準が空でも診断用の比較報告のみを不変保存する。本番承認・現行参照には一切触れない。"""
    if type(report) is not dict or report.get("diagnostic_only") is not True:
        raise ValueError("invalid_fields")
    candidate = {**report, "approval": "diagnostic", "diagnostic_only": True}
    ok, _ = _valid_v2_structure(candidate, allow_diagnostic=True)
    if not ok:
        raise ValueError("invalid_fields")
    digest = payload_hash(candidate)
    if target_digest is not None and target_digest != digest:
        raise ValueError("approval_receipt_conflict")
    report_path = Path(root) / REPORTS_DIR_REL / f"{digest}.json"
    _write_immutable_json(report_path, candidate)
    return digest


def _check_report_against_level(
    report: dict[str, Any],
    level: dict[str, Any] | None,
    level_err: str,
    *,
    expected_config_digest: str | None = None,
    expected_diarizer_mode: str | None = None,
) -> tuple[str, str]:
    ok, reason = _valid_v2_structure(report, allow_diagnostic=False)
    if not ok:
        return "report_invalid", reason
    if report["contract"] != ProtocolV3.digest():
        return "contract_changed", "contract_changed"
    if expected_config_digest is not None and report["config_digest"] != expected_config_digest:
        return "model_changed", "config_digest_mismatch"
    if expected_diarizer_mode is not None and report["diarizer_mode"] != expected_diarizer_mode:
        return "model_changed", "diarizer_mode_mismatch"
    if level is None:
        return "below_level", level_err or "criteria_empty"
    if report["corpus"] != level.get("corpus") or report["corpus"] != contract.VISIT_SCRIPT:
        return "corpus_changed", "corpus_changed"
    if report["criteria"] != payload_hash(level):
        return "below_level", "criteria_changed"
    if not positive(level.get("cases")) or report["cases"] != level["cases"]:
        return "below_level", "cases_mismatch"
    if "scoring_version" in level and report["scoring_version"] != level["scoring_version"]:
        return "below_level", "scoring_version_changed"
    if "reference_sha256" in level and report["reference_sha256"] != level["reference_sha256"]:
        return "below_level", "reference_changed"
    if "run_conditions_sha256" in level and report["run_conditions_sha256"] != level["run_conditions_sha256"]:
        return "below_level", "run_conditions_changed"
    if not check_v2_level(report, level):
        return "below_level", "threshold_exceeded"
    return "ready", ""


def accept_v2_approval(
    root: str | Path,
    report: dict[str, Any],
    *,
    confirm_human: bool,
    reason: str,
    criteria_path: Path | None = None,
    expected_config_digest: str | None = None,
    expected_diarizer_mode: str | None = None,
    activate: bool = False,
    now: float | None = None,
    report_filename_digest: str | None = None,
    macos_version: str | None = None,
    arch: str | None = None,
) -> ApprovalRecord:
    """所有者手動経路のみで本番承認の不変報告と受領記録を作成する。"""
    if confirm_human is not True:
        raise ValueError("confirm_human_required")
    if type(reason) is not str or not (0 < len(reason.strip()) <= 500):
        raise ValueError("reason_required")
    if type(report) is not dict:
        raise ValueError("invalid_fields")
    if report.get("diagnostic_only") is True:
        raise ValueError("approval_path_invalid")
    raw_origin = report.get("approval")
    if raw_origin in _NON_APPROVABLE_ORIGINS or raw_origin not in ("manual", "owner_manual"):
        raise ValueError("approval_path_invalid")

    approved_report = {**report, "approval": "owner_manual", "diagnostic_only": False}
    level, level_err = _load_v2_level(criteria_path)
    state, _detail = _check_report_against_level(
        approved_report,
        level,
        level_err,
        expected_config_digest=expected_config_digest,
        expected_diarizer_mode=expected_diarizer_mode,
    )
    if state != "ready":
        raise ValueError("invalid_fields")

    report_digest = payload_hash(approved_report)
    if report_filename_digest is not None and report_filename_digest != report_digest:
        raise ValueError("approval_receipt_conflict")

    ts = int(time.time() if now is None else now)
    if not positive(ts):
        raise ValueError("invalid_fields")

    receipt = {
        "report": report_digest,
        "config_digest": approved_report["config_digest"],
        "diarizer_mode": approved_report["diarizer_mode"],
        "reason": payload_hash(reason.strip()),
        "at": ts,
    }
    receipt_digest = payload_hash(receipt)

    root_path = Path(root)
    check_unchanged = _verify_registry_entity_if_present(
        root_path,
        approved_report["config_digest"],
        approved_report["diarizer_mode"],
        macos_version=macos_version,
        arch=arch,
    )
    report_path = root_path / REPORTS_DIR_REL / f"{report_digest}.json"
    receipt_path = root_path / RECEIPTS_DIR_REL / f"{report_digest}.json"

    # 報告保存後の途中停止から同一報告の受領記録作成のみ再開できるよう、受領記録未作成時に限り同一内容の報告を許容する。
    _write_immutable_json(report_path, approved_report, allow_identical_resume=not receipt_path.exists())
    _write_immutable_json(receipt_path, receipt)

    activated = False
    if activate:
        _publish_activation(
            root_path, report_digest, approved_report["config_digest"], approved_report["diarizer_mode"],
            receipt_digest, check_unchanged, criteria_path=criteria_path, now=now,
        )
        activated = True

    return ApprovalRecord(
        report_digest=report_digest,
        receipt_digest=receipt_digest,
        config_digest=approved_report["config_digest"],
        diarizer_mode=approved_report["diarizer_mode"],
        activated=activated,
    )


def _verify_stored_pair(
    root: Path,
    report_digest: str,
    *,
    expected_config_digest: str | None = None,
    expected_diarizer_mode: str | None = None,
    criteria_path: Path | None = None,
    now: float | None = None,
) -> ApprovalCheck:
    if type(report_digest) is not str or not _SHA256.fullmatch(report_digest):
        return ApprovalCheck("report_invalid", "invalid_report_digest")
    report_path = root / REPORTS_DIR_REL / f"{report_digest}.json"
    receipt_path = root / RECEIPTS_DIR_REL / f"{report_digest}.json"
    try:
        report = _read_private_report(report_path)
    except FileNotFoundError:
        return ApprovalCheck("no_report", "report_missing", report_digest=report_digest)
    except (OSError, UnicodeDecodeError, ValueError, TypeError, RecursionError):
        return ApprovalCheck("report_invalid", "report_unreadable", report_digest=report_digest)

    if report.get("diagnostic_only") is True:
        return ApprovalCheck(
            "report_invalid",
            "diagnostic_only",
            config_digest=report.get("config_digest", "") if isinstance(report.get("config_digest"), str) else "",
            diarizer_mode=report.get("diarizer_mode", "") if isinstance(report.get("diarizer_mode"), str) else "",
            report_digest=report_digest,
            diagnostic_only=True,
        )
    if payload_hash(report) != report_digest:
        return ApprovalCheck("report_invalid", "report_digest_mismatch", report_digest=report_digest)

    try:
        receipt = _read_private_report(receipt_path)
    except FileNotFoundError:
        return ApprovalCheck(
            "report_invalid",
            "receipt_missing",
            config_digest=report.get("config_digest", "") if isinstance(report.get("config_digest"), str) else "",
            diarizer_mode=report.get("diarizer_mode", "") if isinstance(report.get("diarizer_mode"), str) else "",
            report_digest=report_digest,
        )
    except (OSError, UnicodeDecodeError, ValueError, TypeError, RecursionError):
        return ApprovalCheck("report_invalid", "receipt_unreadable", report_digest=report_digest)

    if (
        receipt.keys() != {"report", "config_digest", "diarizer_mode", "reason", "at"}
        or receipt["report"] != report_digest
        or receipt["config_digest"] != report.get("config_digest")
        or receipt["diarizer_mode"] != report.get("diarizer_mode")
        or not positive(receipt["at"])
        or type(receipt["reason"]) is not str
        or not _SHA256.fullmatch(receipt["reason"])
    ):
        return ApprovalCheck("report_invalid", "receipt_invalid", report_digest=report_digest)

    level, level_err = _load_v2_level(criteria_path)
    current_ts = time.time() if now is None else now
    expires_at = None
    if level and "max_age_days" in level:
        days = level["max_age_days"]
        if not positive(days) or receipt["at"] > current_ts:
            return ApprovalCheck(
                "report_invalid",
                "receipt_timestamp_invalid",
                config_digest=report["config_digest"],
                diarizer_mode=report["diarizer_mode"],
                report_digest=report_digest,
            )
        expires_at = receipt["at"] + days * 86400
        if current_ts >= expires_at:
            return ApprovalCheck(
                "expired",
                "expired",
                config_digest=report["config_digest"],
                diarizer_mode=report["diarizer_mode"],
                report_digest=report_digest,
            )

    state, detail = _check_report_against_level(
        report,
        level,
        level_err,
        expected_config_digest=expected_config_digest,
        expected_diarizer_mode=expected_diarizer_mode,
    )
    return ApprovalCheck(
        state=state,
        reason=detail,
        config_digest=report.get("config_digest", "") if isinstance(report.get("config_digest"), str) else "",
        diarizer_mode=report.get("diarizer_mode", "") if isinstance(report.get("diarizer_mode"), str) else "",
        report_digest=report_digest,
        expires_at=expires_at,
        receipt_digest=payload_hash(receipt),
    )


class ActivationExpired(ValueError):
    """実体照合が終わるまでに切替予約または承認の期限を過ぎた。"""


def _activation_approval(
    root: str | Path,
    report_digest: str,
    *,
    expected_config_digest: str | None = None,
    expected_diarizer_mode: str | None = None,
    criteria_path: Path | None = None,
    now: float | None = None,
) -> ApprovalCheck:
    checked = _verify_stored_pair(
        Path(root),
        report_digest,
        expected_config_digest=expected_config_digest,
        expected_diarizer_mode=expected_diarizer_mode,
        criteria_path=criteria_path,
        now=now,
    )
    if checked.state == "expired":
        raise ActivationExpired("approval_expired")
    if not checked.ready:
        raise ValueError("invalid_fields")
    return checked


def _publish_activation(
    root_path: Path, report_digest: str, config_digest: str, diarizer_mode: str,
    receipt_digest: str, check_unchanged: Callable[[], None] | None, *,
    criteria_path: Path | None, now: float | None, reservation_expires_at: float | None = None,
) -> dict[str, Any]:
    checked = _activation_approval(
        root_path, report_digest, expected_config_digest=config_digest, expected_diarizer_mode=diarizer_mode,
        criteria_path=criteria_path, now=now,
    )
    if checked.receipt_digest != receipt_digest:
        raise ValueError("approval_receipt_conflict")
    if check_unchanged is not None:
        check_unchanged()
    # 大きな実行物の照合に時間がかかっても、期限切れの参照を書き込まない。
    activated_at = time.time() if now is None else now
    if reservation_expires_at is not None and activated_at >= reservation_expires_at:
        raise ActivationExpired("switch_reservation_expired")
    if checked.expires_at is not None and activated_at >= checked.expires_at:
        raise ActivationExpired("approval_expired")
    pointer = {
        "contract": CODE_V2,
        "config_digest": checked.config_digest,
        "diarizer_mode": checked.diarizer_mode,
        "report_digest": report_digest,
        "receipt_digest": receipt_digest,
        "activated_at": int(activated_at),
    }
    _write_active_pointer(root_path / ACTIVE_POINTER_REL, pointer)
    return pointer


def prepare_v2_activation(
    root: Path,
    target: ApprovalCheck,
    *,
    criteria_path: Path | None = None,
    now: float | None = None,
    reservation_expires_at: float | None = None,
) -> Callable[[], dict[str, Any]]:
    """管理画面の切替・切戻し用。モデルを排他の外で読み、確定時に承認と同じ実体であることを再確認する。"""
    check_unchanged = _verify_registry_entity_if_present(root, target.config_digest, target.diarizer_mode)
    if check_unchanged is None:
        raise ValueError("candidate_artifact_mismatch")

    def commit() -> dict[str, Any]:
        return _publish_activation(
            root, target.report_digest, target.config_digest, target.diarizer_mode, target.receipt_digest,
            check_unchanged, criteria_path=criteria_path, now=now, reservation_expires_at=reservation_expires_at,
        )

    return commit


def activate_v2(
    root: str | Path,
    report_digest: str,
    *,
    expected_config_digest: str | None = None,
    expected_diarizer_mode: str | None = None,
    criteria_path: Path | None = None,
    now: float | None = None,
    reservation_expires_at: float | None = None,
    macos_version: str | None = None,
    arch: str | None = None,
) -> dict[str, Any]:
    """検証済みの不変報告・受領記録だけを現行参照 active.json へ原子的に反映する。"""
    root_path = Path(root)
    checked = _activation_approval(
        root_path, report_digest, expected_config_digest=expected_config_digest,
        expected_diarizer_mode=expected_diarizer_mode, criteria_path=criteria_path, now=now,
    )
    check_unchanged = _verify_registry_entity_if_present(
        root_path, checked.config_digest, checked.diarizer_mode, macos_version=macos_version, arch=arch,
    )
    return _publish_activation(
        root_path, report_digest, checked.config_digest, checked.diarizer_mode, checked.receipt_digest,
        check_unchanged, criteria_path=criteria_path, now=now, reservation_expires_at=reservation_expires_at,
    )


def check_v2_readiness(
    root: str | Path,
    *,
    config_digest: str | None = None,
    diarizer_mode: str | None = None,
    report_digest: str | None = None,
    criteria_path: Path | None = None,
    now: float | None = None,
) -> ApprovalCheck:
    """v2 の現行参照または指定報告の承認状態を照合する。評価は起動しない。"""
    root_path = Path(root)
    target_digest = report_digest
    if target_digest is None:
        pointer_path = root_path / ACTIVE_POINTER_REL
        try:
            pointer = _read_private_report(pointer_path)
        except FileNotFoundError:
            return ApprovalCheck("no_report", "no_active_approval")
        except (OSError, UnicodeDecodeError, ValueError, TypeError, RecursionError):
            return ApprovalCheck("report_invalid", "active_pointer_invalid")
        if (
            pointer.keys() != {"contract", "config_digest", "diarizer_mode", "report_digest", "receipt_digest", "activated_at"}
            or pointer["contract"] != CODE_V2
            or not positive(pointer["activated_at"])
            or any(type(pointer[k]) is not str or not _SHA256.fullmatch(pointer[k])
                   for k in ("config_digest", "report_digest", "receipt_digest"))
            or type(pointer["diarizer_mode"]) is not str
            or pointer["diarizer_mode"] not in audio_registry.SUPPORTED_DIARIZER_METHODS
        ):
            return ApprovalCheck("report_invalid", "active_pointer_invalid")
        if config_digest is not None and pointer["config_digest"] != config_digest:
            return ApprovalCheck(
                "model_changed",
                "active_config_mismatch",
                config_digest=pointer["config_digest"],
                diarizer_mode=pointer["diarizer_mode"],
                report_digest=pointer["report_digest"],
            )
        if diarizer_mode is not None and pointer["diarizer_mode"] != diarizer_mode:
            return ApprovalCheck(
                "model_changed",
                "active_diarizer_mismatch",
                config_digest=pointer["config_digest"],
                diarizer_mode=pointer["diarizer_mode"],
                report_digest=pointer["report_digest"],
            )
        checked = _verify_stored_pair(
            root_path,
            pointer["report_digest"],
            expected_config_digest=pointer["config_digest"],
            expected_diarizer_mode=pointer["diarizer_mode"],
            criteria_path=criteria_path,
            now=now,
        )
        if checked.ready and checked.receipt_digest != pointer["receipt_digest"]:
            return ApprovalCheck("report_invalid", "receipt_digest_mismatch", report_digest=pointer["report_digest"])
        return checked

    return _verify_stored_pair(
        root_path,
        target_digest,
        expected_config_digest=config_digest,
        expected_diarizer_mode=diarizer_mode,
        criteria_path=criteria_path,
        now=now,
    )


def referenced_config_digests(root: str | Path) -> set[str]:
    """active.json と受領記録が参照している config_digest の集合を返す（GC 保護用）。"""
    root_path = Path(root)
    digests: set[str] = set()
    pointer_path = root_path / ACTIVE_POINTER_REL
    if pointer_path.exists() and not pointer_path.is_symlink():
        with suppress(OSError, ValueError, TypeError, RecursionError):
            pointer = _read_private_report(pointer_path)
            cd = pointer.get("config_digest")
            if isinstance(cd, str) and _SHA256.fullmatch(cd):
                digests.add(cd)
    receipts_dir = root_path / RECEIPTS_DIR_REL
    if receipts_dir.is_dir() and not receipts_dir.is_symlink():
        for entry in sorted(receipts_dir.iterdir()):
            if entry.suffix != ".json" or entry.is_symlink():
                continue
            with suppress(OSError, ValueError, TypeError, RecursionError):
                rec = _read_private_report(entry)
                cd = rec.get("config_digest")
                if isinstance(cd, str) and _SHA256.fullmatch(cd):
                    digests.add(cd)
    return digests
