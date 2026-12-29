"""音声認識・時刻補正・話者分離の v2 構成台帳と実体照合を管理する。"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import hashlib
import math
import os
from pathlib import Path
import platform as _platform
import re
import stat
from typing import Any

import homecare_audio_isolation as isolation
import homecare_audio_merge as audio_merge
import homecare_audio_probe as probe
from mcs_util import payload_hash, strict_json
import safe_io

V1_MANIFEST_REL = Path("data/homecare_transcription/manifest.json")
V2_DIR_REL = Path("data/homecare_transcription/v2")
V2_REGISTRY_REL = V2_DIR_REL / "registry.json"
V2_GENERATIONS_REL = V2_DIR_REL / "generations"

REGISTRY_VERSION = 2
REGISTRY_MAX_BYTES = 512 * 1024
V1_MANIFEST_MAX_BYTES = 16 * 1024
MAX_CANDIDATES = 32
MAX_ARTIFACTS = 64

STATUS_AVAILABLE = "available"
STATUS_UNAVAILABLE = "unavailable"

SUPPORTED_ASR_METHODS = frozenset({
    "mlx_whisper", "whisper_cpp", "fluidaudio_asr",
    "qwen3_asr_mlx", "qwen3_asr_1_7b_mlx_fp16", "qwen3_asr_1_7b_mlx_8bit", "qwen3_asr_0_6b_mlx",
})
SUPPORTED_ALIGNER_METHODS = frozenset({
    "none", "mlx_aligner", "ctc_aligner", "fluidaudio_aligner", "qwen3_forced_aligner_0_6b_mlx",
})
SUPPORTED_DIARIZER_METHODS = frozenset({"none", "pyannote_local", "fluidaudio_diarizer"})
SUPPORTED_MERGE_RULES = frozenset(audio_merge.RULE_PARAMS)
SUPPORTED_MERGE_RULE_VERSIONS = frozenset({"1.0"})
SUPPORTED_DEVICE_POLICIES = frozenset({"cpu", "mps", "metal", "ane", "auto_local"})

# 方式から対応するプローブ実行系への写像（互換性判定用）。
_ASR_RUNTIME = {
    "mlx_whisper": "mlx_whisper_align",
    "whisper_cpp": "mlx_whisper_align",
    "fluidaudio_asr": "fluidaudio_coreml",
    "qwen3_asr_mlx": "mlx_whisper_align",
    "qwen3_asr_1_7b_mlx_fp16": "mlx_whisper_align",
    "qwen3_asr_1_7b_mlx_8bit": "mlx_whisper_align",
    "qwen3_asr_0_6b_mlx": "mlx_whisper_align",
}
_DIARIZER_RUNTIME = {
    "pyannote_local": "pyannote_local",
    "fluidaudio_diarizer": "fluidaudio_coreml",
}

# 比較画面の計画と評価ランナーで、同じ設定を同じ測定名に対応させる。
DIARIZER_PROFILE_SPECS: dict[str, tuple[str, dict[str, float]]] = {
    "none": ("none", {}),
    "pyannote_community_1": ("pyannote_local", {}),
    "fluidaudio_standard": ("fluidaudio_diarizer", {"step_ratio": 0.2, "min_duration_s": 1.0}),
    "fluidaudio_short_turn": ("fluidaudio_diarizer", {"step_ratio": 0.1, "min_duration_s": 0.0}),
}


def asr_quantization_matches(asr: dict[str, Any]) -> bool:
    """方式名で認識候補が決まる場合に、アダプターが使う量子化と照合する。"""
    # アダプターも台帳を参照するため、初期化後に候補定義を読む。
    from homecare_audio_asr import ASR_CANDIDATE_SPECS

    spec = ASR_CANDIDATE_SPECS.get(asr.get("method"))
    return spec is None or asr.get("quantization") == spec.quantization


def _supports_diarizer_settings(diarizer: dict[str, Any]) -> bool:
    """FluidAudio は録音終了後に処理し、発話の重なりを保持する構成だけを扱う。"""
    if diarizer.get("method") != "fluidaudio_diarizer":
        return True
    # 方式の直下に指定された場合も、正規化で矛盾する設定を消さない。
    return all(
        settings.get("mode", "offline") == "offline" and settings.get("preserve_overlap", True) is True
        for settings in (diarizer, diarizer.get("thresholds") or {})
    )


def diarizer_profile(diarizer: dict[str, Any], *, allow_custom: bool = False) -> str | None:
    """設定に合う測定名を返す。構成指紋を指定した比較では個別設定の方式名も使える。"""
    if not _supports_diarizer_settings(diarizer):
        return None
    thresholds = diarizer.get("thresholds") or {}
    for name, (method, expected) in DIARIZER_PROFILE_SPECS.items():
        if diarizer.get("method") == method and all(
            type(thresholds.get(key)) in (int, float) and thresholds[key] == value for key, value in expected.items()
        ):
            return name
    return diarizer.get("method") if allow_custom else None


FORBIDDEN_KEYS = frozenset({
    "command", "cmd", "argv", "shell", "exec", "url", "download_url",
    "endpoint", "repo_url", "hf_url", "token", "secret", "api_key",
})
_URL_SCHEME = re.compile(r"(?:https?|ftp|ssh|file)://", re.IGNORECASE)
_SHA256 = re.compile(r"[0-9a-f]{64}")
_OPAQUE_ID = re.compile(r"a-[0-9a-f]{20}")
_TOKEN_NAME = re.compile(r"[a-z0-9._-]{1,64}")
_ROLE_NAME = re.compile(r"[a-z][a-z0-9_]{0,39}")
_GEN_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}")

_ALLOWED_ENTRY_KEYS = frozenset({
    "entry_id", "display_name", "acquired_at", "generation_id",
    "asr", "aligner", "diarizer", "merge_rule", "device_policy",
    "artifacts", "required_bytes", "license_terms",
})
_ALLOWED_ARTIFACT_KEYS = frozenset({"role", "relpath", "size", "sha256", "executable"})


@dataclass(frozen=True)
class ArtifactSpec:
    """構成が依存する 1 ファイルの相対名・サイズ・SHA-256。"""
    role: str
    relpath: str
    size: int
    sha256: str
    executable: bool = False

    def fingerprint_dict(self) -> dict[str, Any]:
        return {
            "role": self.role,
            "relpath": self.relpath,
            "size": self.size,
            "sha256": self.sha256,
            "executable": self.executable,
        }


@dataclass(frozen=True)
class AudioCandidate:
    """v2 音声候補 1 件の検査結果。構成・表示名・実行中実体を明確に分離する。"""
    candidate_id: str
    config_digest: str
    display_name: str
    generation_id: str
    asr: dict[str, Any]
    aligner: dict[str, Any]
    diarizer: dict[str, Any]
    merge_rule: dict[str, Any]
    device_policy: str
    artifacts: tuple[ArtifactSpec, ...]
    status: str
    reasons: tuple[str, ...]
    compatibility: dict[str, str]
    license_terms: dict[str, Any]
    required_bytes: int
    matches_running: bool = False

    def public(self) -> dict[str, Any]:
        """画面・診断向けの公開表現。ファイルパスやコマンドは一切含めない。"""
        return {
            "candidate_id": self.candidate_id,
            "config_digest": self.config_digest,
            "display_name": self.display_name,
            "generation_id": self.generation_id,
            "asr": dict(self.asr),
            "aligner": dict(self.aligner),
            "diarizer": dict(self.diarizer),
            "merge_rule": dict(self.merge_rule),
            "device_policy": self.device_policy,
            "artifact_count": len(self.artifacts),
            "status": self.status,
            "reasons": list(self.reasons),
            "compatibility": dict(self.compatibility),
            "license_terms": dict(self.license_terms),
            "required_bytes": self.required_bytes,
            "matches_running": self.matches_running,
        }


@dataclass(frozen=True)
class RegistryInspection:
    """v2 構成台帳全体の検査結果。未配置や一部不備でも呼び出し元を止めない。"""
    candidates: tuple[AudioCandidate, ...]
    v1_present: bool
    v1_valid: bool
    registry_present: bool
    registry_broken: bool = False
    reason: str = ""

    def by_id(self, candidate_id: str) -> AudioCandidate | None:
        return next((c for c in self.candidates if c.candidate_id == candidate_id), None)

    def by_digest(self, config_digest: str) -> AudioCandidate | None:
        return next((c for c in self.candidates if c.config_digest == config_digest), None)

    def public(self) -> dict[str, Any]:
        return {
            "version": REGISTRY_VERSION,
            "v1_present": self.v1_present,
            "v1_valid": self.v1_valid,
            "registry_present": self.registry_present,
            "registry_broken": self.registry_broken,
            "reason": self.reason,
            "candidates": [c.public() for c in self.candidates],
        }


def _read_private_json(path: Path, limit: int) -> Any:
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
            or info.st_size > limit
        ):
            raise ValueError("permissions")
        raw = safe_io.read_bounded(stream, info.st_size, limit)
    if len(raw) > limit:
        raise ValueError("too_large")
    return strict_json(raw.decode("utf-8"))


def load_v1_manifest(root: str | Path) -> dict[str, str] | None:
    """既存の v1 manifest.json（engine / model の 2 キー）を読み取り専用で返す。"""
    path = Path(root) / V1_MANIFEST_REL
    try:
        manifest = _read_private_json(path, V1_MANIFEST_MAX_BYTES)
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError, ValueError, TypeError, RecursionError) as exc:
        raise ValueError("bad_manifest") from exc
    if (
        type(manifest) is not dict
        or manifest.keys() != {"engine", "model"}
        or any(type(v) is not str or not _SHA256.fullmatch(v) for v in manifest.values())
    ):
        raise ValueError("bad_manifest")
    return dict(manifest)


def _contains_forbidden(obj: Any) -> str | None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(k, str) and k.lower() in FORBIDDEN_KEYS:
                return "forbidden_field"
            found = _contains_forbidden(v)
            if found:
                return found
    elif isinstance(obj, list):
        for item in obj:
            found = _contains_forbidden(item)
            if found:
                return found
    elif isinstance(obj, str):
        if "\x00" in obj:
            return "invalid_character"
        if _URL_SCHEME.search(obj):
            return "url_forbidden"
    return None


def _normalize_scalar_map(raw: Any, *, field_name: str) -> tuple[dict[str, Any] | None, str | None]:
    if raw is None:
        return {}, None
    if type(raw) is not dict or len(raw) > 32:
        return None, f"invalid_{field_name}"
    out: dict[str, Any] = {}
    for k, v in sorted(raw.items()):
        if type(k) is not str or not _ROLE_NAME.fullmatch(k):
            return None, f"invalid_{field_name}"
        if type(v) not in (int, float, bool, str):
            return None, f"invalid_{field_name}"
        if isinstance(v, str) and (len(v) > 64 or _URL_SCHEME.search(v)):
            return None, f"invalid_{field_name}"
        out[k] = v
    return out, None


def _valid_relpath(relpath: Any) -> bool:
    if type(relpath) is not str or not relpath or len(relpath) > 200:
        return False
    if "\x00" in relpath or "\\" in relpath or relpath.startswith("/"):
        return False
    parts = relpath.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return False
    return True


def _normalize_asr(raw: Any) -> tuple[dict[str, Any] | None, str | None]:
    if type(raw) is not dict:
        return None, "invalid_asr"
    method = raw.get("method")
    if type(method) is not str or method not in SUPPORTED_ASR_METHODS:
        return None, "unknown_asr_method"
    runtime_version = raw.get("runtime_version")
    quantization = raw.get("quantization")
    if type(runtime_version) is not str or not _TOKEN_NAME.fullmatch(runtime_version):
        return None, "invalid_runtime_version"
    if type(quantization) is not str or not _TOKEN_NAME.fullmatch(quantization) or not asr_quantization_matches(raw):
        return None, "invalid_quantization"
    seg, err = _normalize_scalar_map(raw.get("segmentation"), field_name="segmentation")
    if err:
        return None, err
    # window_sec は親が音声を分ける長さとして使う。範囲外の値は測定の前に断る。
    window = seg.get("window_sec")
    if window is not None and (
        type(window) not in (int, float)
        or not math.isfinite(window)
        or not 2 <= window <= isolation.ALIGN_WINDOW_MAX_SAMPLES // isolation.SAMPLE_RATE
    ):
        return None, "invalid_segmentation"
    thr, err = _normalize_scalar_map(raw.get("thresholds"), field_name="thresholds")
    if err:
        return None, err
    return {
        "method": method,
        "runtime_version": runtime_version,
        "quantization": quantization,
        "segmentation": seg,
        "thresholds": thr,
    }, None


def _normalize_aligner(raw: Any) -> tuple[dict[str, Any] | None, str | None]:
    if raw is None:
        return {"method": "none", "runtime_version": "none", "dictionary": "none", "thresholds": {}}, None
    if type(raw) is not dict:
        return None, "invalid_aligner"
    method = raw.get("method")
    if type(method) is not str or method not in SUPPORTED_ALIGNER_METHODS:
        return None, "unknown_aligner_method"
    if method == "none":
        return {"method": "none", "runtime_version": "none", "dictionary": "none", "thresholds": {}}, None
    runtime_version = raw.get("runtime_version")
    dictionary = raw.get("dictionary", "none")
    if type(runtime_version) is not str or not _TOKEN_NAME.fullmatch(runtime_version):
        return None, "invalid_aligner_version"
    if type(dictionary) is not str or not _TOKEN_NAME.fullmatch(dictionary):
        return None, "invalid_dictionary"
    thr, err = _normalize_scalar_map(raw.get("thresholds"), field_name="aligner_thresholds")
    if err:
        return None, err
    return {
        "method": method,
        "runtime_version": runtime_version,
        "dictionary": dictionary,
        "thresholds": thr,
    }, None


def _normalize_diarizer(raw: Any) -> tuple[dict[str, Any] | None, str | None]:
    if raw is None:
        return {"method": "none", "runtime_version": "none", "thresholds": {}}, None
    if type(raw) is not dict:
        return None, "invalid_diarizer"
    method = raw.get("method")
    if type(method) is not str or method not in SUPPORTED_DIARIZER_METHODS:
        return None, "unknown_diarizer_method"
    if method == "none":
        return {"method": "none", "runtime_version": "none", "thresholds": {}}, None
    runtime_version = raw.get("runtime_version")
    if type(runtime_version) is not str or not _TOKEN_NAME.fullmatch(runtime_version):
        return None, "invalid_diarizer_version"
    thr, err = _normalize_scalar_map(raw.get("thresholds"), field_name="diarizer_thresholds")
    if err:
        return None, err
    if not _supports_diarizer_settings(raw):
        return None, "invalid_diarizer_thresholds"
    return {
        "method": method,
        "runtime_version": runtime_version,
        "thresholds": thr,
    }, None


def _normalize_merge_rule(raw: Any) -> tuple[dict[str, Any] | None, str | None]:
    if type(raw) is not dict:
        return None, "invalid_merge_rule"
    rule = raw.get("rule")
    version = raw.get("version")
    if type(rule) is not str or rule not in SUPPORTED_MERGE_RULES:
        return None, "unknown_merge_rule"
    if type(version) is not str or version not in SUPPORTED_MERGE_RULE_VERSIONS:
        return None, "invalid_merge_rule_version"
    params, err = _normalize_scalar_map(raw.get("params"), field_name="merge_params")
    if err:
        return None, err
    normalized = {"rule": rule, "version": version, "params": params}
    try:
        audio_merge.config_from_rule(normalized)
    except ValueError:
        return None, "invalid_merge_params"
    return normalized, None


_STAGE_ENGINES = {
    "asr": "asr_engine",
    "align": "aligner_engine",
    "diarize": "diarizer_engine",
}


def stage_engine(artifacts: tuple[ArtifactSpec, ...], stage: str) -> ArtifactSpec | None:
    """Use the declared stage engine or the common engine, never an unrelated executable."""
    roles = (("probe_engine", "asr_engine", "engine") if stage == "probe"
             else (_STAGE_ENGINES[stage], "engine"))
    for role in roles:
        matches = [a for a in artifacts if a.role == role]
        if matches:
            return matches[0] if len(matches) == 1 and matches[0].executable else None
    return None


def _configuration_problem(
    asr: dict[str, Any],
    aligner: dict[str, Any],
    diarizer: dict[str, Any],
    merge_rule: dict[str, Any],
    artifacts: tuple[ArtifactSpec, ...],
) -> str:
    """項目を組み合わせたときの不備を返す。登録前の検査と台帳の検査が共用する。"""
    # 話者を付けない規則のまま話者分離を動かすと、承認した規則と違う統合になる。
    if merge_rule["rule"] == "asr_only" and diarizer["method"] != "none":
        return "merge_rule_mismatch"
    data_roles = {
        "asr_weights": True,
        "aligner_weights": aligner["method"] != "none",
        "aligner_dictionary": aligner["method"] != "none",
        "diarizer_weights": diarizer["method"] != "none",
    }
    required = {role for role, enabled in data_roles.items() if enabled}
    if not required <= {a.role for a in artifacts if not a.executable}:
        return "missing_required_artifact"
    # 同じ役割のデータが別にある場合も、使わない工程のデータも、実行物にはできない。
    if any(a.executable and a.role in data_roles for a in artifacts):
        return "invalid_artifacts"
    stages = ["probe", "asr"]
    if aligner["method"] != "none":
        stages.append("align")
    if diarizer["method"] != "none":
        stages.append("diarize")
    if any(stage_engine(artifacts, stage) is None for stage in stages):
        return "missing_required_artifact"
    return ""


def _normalize_artifacts(raw: Any) -> tuple[tuple[ArtifactSpec, ...] | None, str | None]:
    if type(raw) is not list or not raw or len(raw) > MAX_ARTIFACTS:
        return None, "invalid_artifacts"
    specs: list[ArtifactSpec] = []
    seen_paths: set[str] = set()
    for item in raw:
        if type(item) is not dict or not set(item.keys()) <= _ALLOWED_ARTIFACT_KEYS:
            return None, "invalid_artifacts"
        role = item.get("role")
        relpath = item.get("relpath")
        size = item.get("size")
        digest = item.get("sha256")
        executable = item.get("executable", False)
        if (
            type(role) is not str
            or not _ROLE_NAME.fullmatch(role)
            or not _valid_relpath(relpath)
            or relpath in seen_paths
            or type(size) is not int
            or size <= 0
            or type(digest) is not str
            or not _SHA256.fullmatch(digest)
            or type(executable) is not bool
        ):
            return None, "invalid_artifacts"
        seen_paths.add(relpath)
        specs.append(ArtifactSpec(role=role, relpath=relpath, size=size, sha256=digest, executable=executable))
    specs.sort(key=lambda a: (a.relpath, a.role))
    return tuple(specs), None


def compute_config_digest(
    *,
    asr: dict[str, Any],
    aligner: dict[str, Any],
    diarizer: dict[str, Any],
    merge_rule: dict[str, Any],
    device_policy: str,
    artifacts: tuple[ArtifactSpec, ...] | list[ArtifactSpec],
) -> str:
    """構成の一意な指紋（SHA-256）を算出する。表示名と取得時刻は含めない。"""
    sorted_arts = sorted(
        (a.fingerprint_dict() if isinstance(a, ArtifactSpec) else a for a in artifacts),
        key=lambda x: (x["relpath"], x["role"]),
    )
    payload = {
        "version": REGISTRY_VERSION,
        "asr": asr,
        "aligner": aligner,
        "diarizer": diarizer,
        "merge_rule": merge_rule,
        "device_policy": device_policy,
        "artifacts": sorted_arts,
    }
    return payload_hash(payload)


def opaque_candidate_id(config_digest: str) -> str:
    """構成指紋から不透明な候補 ID（a-<20hex>）を生成する。"""
    if not isinstance(config_digest, str) or not _SHA256.fullmatch(config_digest):
        raise ValueError("invalid_fields")
    return "a-" + config_digest[:20]


def _fallback_opaque_id(index: int, raw: Any) -> str:
    seed = payload_hash({"invalid_entry": index, "entry_id": raw.get("entry_id") if isinstance(raw, dict) else ""})
    return "a-" + seed[:20]


def _stream_sha256_nofollow(path: Path) -> tuple[int, str, int]:
    """symlink を辿らずに通常ファイルの (size, sha256, mode) を返す。"""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with safe_io.fdopen_owned(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("invalid_fields")
        if info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise ValueError("permissions")
        h = hashlib.sha256()
        total = 0
        while True:
            chunk = stream.read(65536)
            if not chunk:
                break
            h.update(chunk)
            total += len(chunk)
        if total != info.st_size:
            raise ValueError("candidate_artifact_mismatch")
        return total, h.hexdigest(), info.st_mode


def _verify_artifacts_on_disk(
    base_dir: Path,
    artifacts: tuple[ArtifactSpec, ...],
    *,
    verify_hashes: bool = True,
) -> list[str]:
    reasons: list[str] = []
    if not base_dir.exists() or base_dir.is_symlink():
        return ["generation_dir_missing"]
    base_info = os.lstat(base_dir)
    if not stat.S_ISDIR(base_info.st_mode) or base_info.st_uid != os.getuid() or base_info.st_mode & 0o077:
        return ["generation_dir_permissions"]
    base_resolved = base_dir.resolve()
    for art in artifacts:
        target = base_dir / art.relpath
        # 各中間ディレクトリに symlink が混入していないことを検査する。
        cur = base_dir
        symlink_found = False
        for part in Path(art.relpath).parts:
            cur = cur / part
            if cur.is_symlink():
                symlink_found = True
                break
        if symlink_found:
            reasons.append("artifact_symlink_rejected")
            continue
        try:
            resolved = target.resolve()
        except OSError:
            reasons.append("artifact_missing")
            continue
        if base_resolved not in resolved.parents:
            reasons.append("artifact_path_escape")
            continue
        if not target.exists():
            reasons.append("artifact_missing")
            continue
        try:
            if verify_hashes:
                actual_size, actual_hash, mode = _stream_sha256_nofollow(target)
            else:
                info = os.lstat(target)
                if not stat.S_ISREG(info.st_mode):
                    reasons.append("artifact_not_regular")
                    continue
                if info.st_uid != os.getuid() or info.st_mode & 0o022:
                    reasons.append("artifact_permissions")
                    continue
                actual_size, actual_hash, mode = info.st_size, art.sha256, info.st_mode
        except FileNotFoundError:
            reasons.append("artifact_missing")
            continue
        except ValueError as exc:
            code = str(exc)
            reasons.append("artifact_permissions" if code == "permissions" else "artifact_hash_mismatch")
            continue
        except OSError:
            reasons.append("artifact_unreadable")
            continue
        if actual_size != art.size:
            reasons.append("artifact_size_mismatch")
        if verify_hashes and actual_hash != art.sha256:
            reasons.append("artifact_hash_mismatch")
        if art.executable and not (mode & stat.S_IXUSR):
            reasons.append("artifact_not_executable")
    return sorted(set(reasons))


def _compatibility_for(
    asr: dict[str, Any],
    diarizer: dict[str, Any],
    macos_version: str,
    arch: str,
) -> dict[str, str]:
    out: dict[str, str] = {}
    asr_rt = _ASR_RUNTIME.get(asr["method"])
    if asr_rt:
        out["asr"] = probe.compatibility_status(asr_rt, macos_version, arch=arch)
    else:
        out["asr"] = probe.STATUS_UNSUPPORTED
    if diarizer["method"] == "none":
        out["diarizer"] = "not_used"
    else:
        diar_rt = _DIARIZER_RUNTIME.get(diarizer["method"])
        out["diarizer"] = probe.compatibility_status(diar_rt, macos_version, arch=arch) if diar_rt else probe.STATUS_UNSUPPORTED
    return out


def _normalize_license_terms(raw: Any, diarizer: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    requires = diarizer["method"] == "pyannote_local"
    if raw is None:
        info = {"required": requires, "acknowledged": not requires, "terms_id": ""}
        return info, (["license_terms_unacknowledged"] if requires else [])
    if type(raw) is not dict:
        return {"required": requires, "acknowledged": False, "terms_id": ""}, ["invalid_license_terms"]
    req = bool(raw.get("required", requires)) or requires
    ack = raw.get("acknowledged") is True
    terms_id = raw.get("terms_id", "")
    if type(terms_id) is not str or len(terms_id) > 64 or _URL_SCHEME.search(terms_id):
        return {"required": req, "acknowledged": False, "terms_id": ""}, ["invalid_license_terms"]
    info = {"required": req, "acknowledged": ack, "terms_id": terms_id}
    return info, (["license_terms_unacknowledged"] if req and not ack else [])


def _sanitize_display_name(raw: Any) -> str:
    if type(raw) is not str:
        return ""
    cleaned = " ".join(raw.strip().split())
    return cleaned[:80]


def _inspect_entry(
    root: Path,
    raw: Any,
    index: int,
    *,
    verify_hashes: bool,
    only_digest: str | None,
    running_digest: str | None,
    macos_version: str,
    arch: str,
) -> tuple[AudioCandidate, str | None]:
    """1 エントリを検査する。不備があっても例外を投げず該当候補のみ unavailable にする。"""
    def _bad(reason: str, *, display_name: str = "", gen_id: str = "") -> tuple[AudioCandidate, str | None]:
        return (
            AudioCandidate(
                candidate_id=_fallback_opaque_id(index, raw),
                config_digest="",
                display_name=display_name,
                generation_id=gen_id,
                asr={},
                aligner={},
                diarizer={},
                merge_rule={},
                device_policy="",
                artifacts=(),
                status=STATUS_UNAVAILABLE,
                reasons=(reason,),
                compatibility={},
                license_terms={},
                required_bytes=0,
                matches_running=False,
            ),
            raw.get("entry_id") if isinstance(raw, dict) and isinstance(raw.get("entry_id"), str) else None,
        )

    if type(raw) is not dict:
        return _bad("candidate_malformed")
    display_name = _sanitize_display_name(raw.get("display_name", ""))
    gen_id = raw.get("generation_id", "") if isinstance(raw.get("generation_id"), str) else ""
    forbidden = _contains_forbidden(raw)
    if forbidden:
        return _bad(forbidden, display_name=display_name, gen_id=gen_id)
    if not set(raw.keys()) <= _ALLOWED_ENTRY_KEYS:
        return _bad("unknown_field", display_name=display_name, gen_id=gen_id)
    if not gen_id or gen_id in (".", "..") or ".." in gen_id or not _GEN_ID.fullmatch(gen_id):
        return _bad("invalid_generation_id", display_name=display_name)
    device_policy = raw.get("device_policy")
    if type(device_policy) is not str or device_policy not in SUPPORTED_DEVICE_POLICIES:
        return _bad("unknown_device_policy", display_name=display_name, gen_id=gen_id)

    asr, err = _normalize_asr(raw.get("asr"))
    if err or asr is None:
        return _bad(err or "invalid_asr", display_name=display_name, gen_id=gen_id)
    aligner, err = _normalize_aligner(raw.get("aligner"))
    if err or aligner is None:
        return _bad(err or "invalid_aligner", display_name=display_name, gen_id=gen_id)
    diarizer, err = _normalize_diarizer(raw.get("diarizer"))
    if err or diarizer is None:
        return _bad(err or "invalid_diarizer", display_name=display_name, gen_id=gen_id)
    merge_rule, err = _normalize_merge_rule(raw.get("merge_rule"))
    if err or merge_rule is None:
        return _bad(err or "invalid_merge_rule", display_name=display_name, gen_id=gen_id)
    artifacts, err = _normalize_artifacts(raw.get("artifacts"))
    if err or artifacts is None:
        return _bad(err or "invalid_artifacts", display_name=display_name, gen_id=gen_id)

    required_bytes = raw.get("required_bytes")
    if required_bytes is None:
        required_bytes = sum(a.size for a in artifacts)
    elif type(required_bytes) is not int or required_bytes < 0:
        return _bad("invalid_required_bytes", display_name=display_name, gen_id=gen_id)

    digest = compute_config_digest(
        asr=asr,
        aligner=aligner,
        diarizer=diarizer,
        merge_rule=merge_rule,
        device_policy=device_policy,
        artifacts=artifacts,
    )
    cid = opaque_candidate_id(digest)

    reasons: list[str] = []
    problem = _configuration_problem(asr, aligner, diarizer, merge_rule, artifacts)
    if problem:
        reasons.append(problem)

    terms_info, terms_reasons = _normalize_license_terms(raw.get("license_terms"), diarizer)
    reasons.extend(terms_reasons)

    compat = _compatibility_for(asr, diarizer, macos_version, arch)
    if probe.STATUS_UNSUPPORTED in compat.values():
        reasons.append("platform_unsupported")

    # 対象を絞っても、台帳内の重複を検出するため全候補の識別子は求める。
    if only_digest is None or digest == only_digest:
        base_dir = root / V2_GENERATIONS_REL / gen_id
        reasons.extend(_verify_artifacts_on_disk(base_dir, artifacts, verify_hashes=verify_hashes))

    unique_reasons = tuple(sorted(set(reasons)))
    status = STATUS_AVAILABLE if not unique_reasons else STATUS_UNAVAILABLE
    entry_id = raw.get("entry_id") if isinstance(raw.get("entry_id"), str) else None
    return (
        AudioCandidate(
            candidate_id=cid,
            config_digest=digest,
            display_name=display_name,
            generation_id=gen_id,
            asr=asr,
            aligner=aligner,
            diarizer=diarizer,
            merge_rule=merge_rule,
            device_policy=device_policy,
            artifacts=artifacts,
            status=status,
            reasons=unique_reasons,
            compatibility=compat,
            license_terms=terms_info,
            required_bytes=required_bytes,
            matches_running=bool(running_digest and running_digest == digest),
        ),
        entry_id,
    )


def inspect(
    root: str | Path,
    *,
    verify_hashes: bool = True,
    only_digest: str | None = None,
    running_digest: str | None = None,
    macos_version: str | None = None,
    arch: str | None = None,
) -> RegistryInspection:
    """v2 構成台帳を検査する。構成指定時はその実体だけを調べ、該当する候補だけを返す。"""
    root_path = Path(root)
    mac_ver = (_platform.mac_ver()[0] or "15.0") if macos_version is None else macos_version
    cpu_arch = (_platform.machine() or "arm64") if arch is None else arch

    v1_path = root_path / V1_MANIFEST_REL
    v1_present = v1_path.exists() or v1_path.is_symlink()
    v1_valid = False
    if v1_present:
        try:
            v1_valid = load_v1_manifest(root_path) is not None
        except ValueError:
            v1_valid = False

    reg_path = root_path / V2_REGISTRY_REL
    if not reg_path.exists() and not reg_path.is_symlink():
        return RegistryInspection(
            candidates=(),
            v1_present=v1_present,
            v1_valid=v1_valid,
            registry_present=False,
        )

    try:
        doc = _read_private_json(reg_path, REGISTRY_MAX_BYTES)
    except (OSError, UnicodeDecodeError, ValueError, TypeError, RecursionError):
        return RegistryInspection(
            candidates=(),
            v1_present=v1_present,
            v1_valid=v1_valid,
            registry_present=True,
            registry_broken=True,
            reason="registry_corrupt",
        )

    if (
        type(doc) is not dict
        or doc.get("version") != REGISTRY_VERSION
        or type(doc.get("candidates")) is not list
        or len(doc["candidates"]) > MAX_CANDIDATES
    ):
        return RegistryInspection(
            candidates=(),
            v1_present=v1_present,
            v1_valid=v1_valid,
            registry_present=True,
            registry_broken=True,
            reason="registry_corrupt",
        )

    inspected: list[tuple[AudioCandidate, str | None]] = [
        _inspect_entry(
            root_path,
            entry,
            idx,
            verify_hashes=verify_hashes,
            only_digest=only_digest,
            running_digest=running_digest,
            macos_version=mac_ver,
            arch=cpu_arch,
        )
        for idx, entry in enumerate(doc["candidates"])
    ]

    # 重複 ID（entry_id または candidate_id / config_digest）を検出し、該当候補のみ利用不可にする。
    cid_counts: dict[str, int] = {}
    eid_counts: dict[str, int] = {}
    for cand, eid in inspected:
        if cand.config_digest:
            cid_counts[cand.candidate_id] = cid_counts.get(cand.candidate_id, 0) + 1
        if eid:
            eid_counts[eid] = eid_counts.get(eid, 0) + 1

    final_candidates: list[AudioCandidate] = []
    for cand, eid in inspected:
        if only_digest is not None and cand.config_digest != only_digest:
            continue
        dup_reasons = list(cand.reasons)
        if cand.config_digest and cid_counts.get(cand.candidate_id, 0) > 1:
            dup_reasons.append("duplicate_candidate_id")
        if eid and eid_counts.get(eid, 0) > 1:
            dup_reasons.append("duplicate_entry_id")
        if len(dup_reasons) != len(cand.reasons):
            final_candidates.append(
                AudioCandidate(
                    candidate_id=cand.candidate_id,
                    config_digest=cand.config_digest,
                    display_name=cand.display_name,
                    generation_id=cand.generation_id,
                    asr=cand.asr,
                    aligner=cand.aligner,
                    diarizer=cand.diarizer,
                    merge_rule=cand.merge_rule,
                    device_policy=cand.device_policy,
                    artifacts=cand.artifacts,
                    status=STATUS_UNAVAILABLE,
                    reasons=tuple(sorted(set(dup_reasons))),
                    compatibility=cand.compatibility,
                    license_terms=cand.license_terms,
                    required_bytes=cand.required_bytes,
                    matches_running=cand.matches_running,
                )
            )
        else:
            final_candidates.append(cand)

    return RegistryInspection(
        candidates=tuple(final_candidates),
        v1_present=v1_present,
        v1_valid=v1_valid,
        registry_present=True,
    )


def discover(
    root: str | Path,
    *,
    running_digest: str | None = None,
    macos_version: str | None = None,
    arch: str | None = None,
) -> RegistryInspection:
    """軽量な一覧取得。モデル起動・再取得・全ファイル再計算をせずに構成を発見する。"""
    return inspect(
        root,
        verify_hashes=False,
        running_digest=running_digest,
        macos_version=macos_version,
        arch=arch,
    )


def _file_revision(path: Path) -> tuple[int, ...]:
    """検査から切替確定までの差し替え・書き換えを、本文を再読込せず検出する。"""
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode):
        raise ValueError("candidate_artifact_mismatch")
    return (info.st_dev, info.st_ino, info.st_size, info.st_mode, info.st_uid, info.st_mtime_ns, info.st_ctime_ns)


def verify_for_activation(
    root: Path, config_digest: str, diarizer_mode: str, *,
    macos_version: str | None = None, arch: str | None = None,
) -> Callable[[], None]:
    """対象の世代の内容を照合し、確定直前に台帳・各ファイル・経路の変更を検出する処理を返す。"""
    registry = root / V2_REGISTRY_REL
    # 台帳読込みと同じ範囲で親も確認する。同じ実体へ向けたリンクへの置き換えも認めない。
    revisions = {path: _file_revision(path) for path in (registry.parent.parent, registry.parent, registry)}
    inspection = inspect(root, only_digest=config_digest, verify_hashes=False, macos_version=macos_version, arch=arch)
    candidate = inspection.by_digest(config_digest)
    if (inspection.registry_broken or candidate is None or candidate.status != STATUS_AVAILABLE
            or candidate.diarizer.get("method") != diarizer_mode):
        raise ValueError("candidate_artifact_mismatch")
    folder = root / V2_GENERATIONS_REL / candidate.generation_id
    paths = {folder.parent, folder}
    for artifact in candidate.artifacts:
        path = folder
        for part in Path(artifact.relpath).parts:
            path /= part
            paths.add(path)
    revisions.update((path, _file_revision(path)) for path in paths)
    if _verify_artifacts_on_disk(folder, candidate.artifacts):
        raise ValueError("candidate_artifact_mismatch")

    def check_unchanged() -> None:
        if any(_file_revision(path) != revision for path, revision in revisions.items()):
            raise ValueError("candidate_artifact_mismatch")

    check_unchanged()
    return check_unchanged


def verify_runtime_entity(
    root: str | Path,
    config_digest: str,
    *,
    macos_version: str | None = None,
    arch: str | None = None,
) -> tuple[bool, str]:
    """照合後の実体変更を検出するため、指定構成のディスク実体を再照合する。"""
    if not isinstance(config_digest, str) or not _SHA256.fullmatch(config_digest):
        return False, "invalid_config_digest"
    result = inspect(root, only_digest=config_digest, macos_version=macos_version, arch=arch)
    if result.registry_broken:
        return False, "registry_corrupt"
    cand = result.by_digest(config_digest)
    if cand is None:
        return False, "candidate_not_found"
    if cand.status != STATUS_AVAILABLE:
        return False, cand.reasons[0] if cand.reasons else "candidate_unavailable"
    return True, ""
