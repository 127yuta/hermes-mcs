"""訪問録音 v2 のモデル一式をローカル事前配置・照合し、世代管理と安全な復帰を行う。"""
from __future__ import annotations

import argparse
from contextlib import contextmanager, suppress
from dataclasses import dataclass
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform as _platform
import re
import shutil
import stat
import sys
import time
from typing import Any, Callable

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    import _mcs_path  # noqa: F401

import homecare_audio_approval as approval
import homecare_audio_probe as probe
import homecare_audio_registry as registry
from mcs_util import HOME, canonical, payload_hash, strict_json
import safe_io

# 既存 LLM 取得（#1395）とは完全に独立した名前空間。
V2_ROOT_REL = registry.V2_DIR_REL
STAGING_DIR_REL = V2_ROOT_REL / "staging"
GENERATIONS_DIR_REL = V2_ROOT_REL / "generations"
REGISTRY_FILE_REL = registry.V2_REGISTRY_REL
LOCK_FILE_REL = V2_ROOT_REL / ".staging.lock"

# 導入・事前配置しても録音・話者分離・比較・切替の設定は絶対に自動で ON にしない。
AUTO_ENABLE_SETTINGS = False

ALLOWED_SOURCES = frozenset({
    "local_prebuilt",
    "huggingface_offline_mirror",
    "apple_coreml_prebuilt",
})

STATUS_VERIFIED = "verified"
STATUS_STAGED = "staged"
STATUS_INCOMPLETE = "incomplete"
STATUS_UNAVAILABLE = "unavailable"
STATUS_NEEDS_CHECK = "needs_check"

DEFAULT_COMPILE_CACHE_BYTES = 256 * 1024 * 1024
DEFAULT_TEST_AUDIO_BYTES = 64 * 1024 * 1024
DEFAULT_SAFETY_MARGIN_BYTES = 512 * 1024 * 1024
SPEC_MAX_BYTES = 256 * 1024
STATE_MAX_BYTES = 64 * 1024

_SHA256 = re.compile(r"[0-9a-f]{64}")
_STAGE_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}")
_VERSION = re.compile(r"[a-zA-Z0-9._-]{1,48}")
_SECRET_PATTERNS = (
    re.compile(r"\bhf_[A-Za-z0-9]{10,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{10,}\b"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._-]{8,}\b", re.IGNORECASE),
    re.compile(r"\b(?:HF_TOKEN|HUGGINGFACE_HUB_TOKEN|API_KEY|AUTH_TOKEN)\s*=\s*\S+", re.IGNORECASE),
)
_ABS_PATH_PATTERN = re.compile(r"(?:/(?:Users|private|var|tmp|opt|Library|Volumes|home|etc|runner|mnt|srv)[^\s\"',}\]]*)")

# 機器別・方式別の必要物・目安容量・復旧手順の運用表。
PACKAGE_CATALOG: dict[str, dict[str, Any]] = {
    "mlx_whisper_align": {
        "allowed_sources": ("local_prebuilt", "huggingface_offline_mirror"),
        "min_macos_major": 14,
        "supported_cpu": ("arm64",),
        "compile_cache_bytes": 512 * 1024 * 1024,
        "test_audio_bytes": 64 * 1024 * 1024,
        "safety_margin_bytes": 512 * 1024 * 1024,
        "requires_license_acknowledgement": False,
        "required_roles": ("asr_weights", "aligner_weights", "aligner_dictionary"),
        "recovery_steps": (
            "未完ステージは staging/ 配下に隔離されたままなので現行世代・旧承認へ影響しない。",
            "容量確保後に stage --resume で検証可能段階から再開するか、needs_check なら staging 対象を再配置する。",
        ),
    },
    "pyannote_local": {
        "allowed_sources": ("local_prebuilt", "huggingface_offline_mirror"),
        "min_macos_major": 14,
        "supported_cpu": ("arm64",),
        "compile_cache_bytes": 512 * 1024 * 1024,
        "test_audio_bytes": 64 * 1024 * 1024,
        "safety_margin_bytes": 512 * 1024 * 1024,
        "requires_license_acknowledgement": True,
        "required_roles": ("asr_weights", "diarizer_weights"),
        "recovery_steps": (
            "利用条件同意は導入担当の既存経路で行い、認証トークンを本コマンドや子プロセスへ渡さない。",
            "配置失敗時は diarizer=none または旧承認構成を維持したまま原因を解消する。",
        ),
    },
    "fluidaudio_coreml": {
        "allowed_sources": ("local_prebuilt", "apple_coreml_prebuilt"),
        "min_macos_major": 14,
        "supported_cpu": ("arm64",),
        "compile_cache_bytes": 256 * 1024 * 1024,
        "test_audio_bytes": 64 * 1024 * 1024,
        "safety_margin_bytes": 512 * 1024 * 1024,
        "requires_license_acknowledgement": False,
        "required_roles": ("asr_weights",),
        "recovery_steps": (
            "事前変換済み Core ML 一式の照合失敗時は本番登録せず未導入扱いに戻す。",
            "旧世代と active.json は不変のまま保持される。",
        ),
    },
}


@dataclass(frozen=True)
class StagingReport:
    """事前配置・照合の公開結果。秘密情報・ローカル絶対パスを一切含めない。"""
    status: str
    reason: str
    stage_id: str = ""
    generation_id: str = ""
    candidate_id: str = ""
    config_digest: str = ""
    resumed_from: str = ""
    required_bytes: int = 0
    available_bytes: int = 0
    auto_enable_settings: bool = AUTO_ENABLE_SETTINGS
    details: tuple[str, ...] = ()

    def public(self) -> dict[str, Any]:
        return sanitize_public({
            "status": self.status,
            "reason": self.reason,
            "stage_id": self.stage_id,
            "generation_id": self.generation_id,
            "candidate_id": self.candidate_id,
            "config_digest": self.config_digest,
            "resumed_from": self.resumed_from,
            "required_bytes": self.required_bytes,
            "available_bytes": self.available_bytes,
            "auto_enable_settings": self.auto_enable_settings,
            "details": list(self.details),
        })


def sanitize_text(text: str) -> str:
    """トークンやローカル絶対パスを出力・ログから除去する。"""
    cleaned = text
    for pat in _SECRET_PATTERNS:
        cleaned = pat.sub("[redacted]", cleaned)
    cleaned = _ABS_PATH_PATTERN.sub("[local_path]", cleaned)
    return cleaned


def sanitize_public(value: Any) -> Any:
    """ネストした辞書・配列からトークンやローカル絶対パスを再帰的に除去する。"""
    if isinstance(value, str):
        return sanitize_text(value)
    if isinstance(value, dict):
        return {str(k): sanitize_public(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [sanitize_public(item) for item in value]
    return value


@contextmanager
def _staging_lock(root: Path):
    lock_path = root / LOCK_FILE_REL
    safe_io.make_private_dirs(lock_path.parent)
    fd = safe_io.open_lock_file(lock_path)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _dir_bytes(folder: Path) -> int:
    total = 0
    if not folder.is_dir() or folder.is_symlink():
        return 0
    for dirpath, _dirnames, filenames in os.walk(folder, followlinks=False):
        for name in filenames:
            p = Path(dirpath) / name
            if p.is_symlink():
                continue
            with suppress(OSError):
                st = os.lstat(p)
                if stat.S_ISREG(st.st_mode):
                    total += st.st_size
    return total


def estimate_required_bytes(
    extracted_bytes: int,
    *,
    compile_cache_bytes: int = DEFAULT_COMPILE_CACHE_BYTES,
    test_audio_bytes: int = DEFAULT_TEST_AUDIO_BYTES,
    retained_generations_bytes: int = 0,
    safety_margin_bytes: int = DEFAULT_SAFETY_MARGIN_BYTES,
) -> dict[str, int]:
    """これから使う容量（展開後・初回コンパイル・試験音声・安全余裕）を積算する。

    保存済みの世代は、空き容量からすでに引かれているので合計に含めず、内訳としてだけ返す。
    """
    values = (extracted_bytes, compile_cache_bytes, test_audio_bytes, retained_generations_bytes, safety_margin_bytes)
    if any(type(v) is not int or v < 0 for v in values):
        raise ValueError("invalid_fields")
    total = sum(values) - retained_generations_bytes
    return {
        "extracted_bytes": extracted_bytes,
        "compile_cache_bytes": compile_cache_bytes,
        "test_audio_bytes": test_audio_bytes,
        "retained_generations_bytes": retained_generations_bytes,
        "safety_margin_bytes": safety_margin_bytes,
        "total_required_bytes": total,
    }


def _validate_spec(
    spec: Any,
    *,
    macos_version: str,
    arch: str,
) -> tuple[dict[str, Any] | None, str, str]:
    """配布元・版・利用条件・OS/CPU・構成・照合値仕様を固定検証する。"""
    if type(spec) is not dict:
        return None, STATUS_UNAVAILABLE, "invalid_spec"
    forbidden = registry._contains_forbidden(spec)
    if forbidden:
        return None, STATUS_UNAVAILABLE, forbidden

    source_origin = spec.get("source_origin")
    if type(source_origin) is not str or source_origin not in ALLOWED_SOURCES:
        return None, STATUS_UNAVAILABLE, "unapproved_source_origin"

    version = spec.get("version")
    if type(version) is not str or not _VERSION.fullmatch(version):
        return None, STATUS_UNAVAILABLE, "invalid_version"

    min_macos = spec.get("min_macos_major", 14)
    supported_cpu = spec.get("supported_cpu", ["arm64"])
    if type(min_macos) is not int or min_macos < 14:
        return None, STATUS_UNAVAILABLE, "invalid_os_requirement"
    if type(supported_cpu) is not list or not supported_cpu or any(type(c) is not str for c in supported_cpu):
        return None, STATUS_UNAVAILABLE, "invalid_cpu_requirement"

    major = probe._parse_macos_major(macos_version)
    if major is None or major < min_macos or arch not in supported_cpu:
        return None, STATUS_UNAVAILABLE, "unsupported_os_or_cpu"

    device_policy = spec.get("device_policy")
    if type(device_policy) is not str or device_policy not in registry.SUPPORTED_DEVICE_POLICIES:
        return None, STATUS_UNAVAILABLE, "unknown_device_policy"

    asr, err = registry._normalize_asr(spec.get("asr"))
    if err or asr is None:
        return None, STATUS_UNAVAILABLE, err or "invalid_asr"
    aligner, err = registry._normalize_aligner(spec.get("aligner"))
    if err or aligner is None:
        return None, STATUS_UNAVAILABLE, err or "invalid_aligner"
    diarizer, err = registry._normalize_diarizer(spec.get("diarizer"))
    if err or diarizer is None:
        return None, STATUS_UNAVAILABLE, err or "invalid_diarizer"
    merge_rule, err = registry._normalize_merge_rule(spec.get("merge_rule"))
    if err or merge_rule is None:
        return None, STATUS_UNAVAILABLE, err or "invalid_merge_rule"
    artifacts, err = registry._normalize_artifacts(spec.get("artifacts"))
    if err or artifacts is None:
        return None, STATUS_UNAVAILABLE, err or "invalid_artifacts"

    problem = registry._configuration_problem(asr, aligner, diarizer, merge_rule, artifacts)
    if problem:
        return None, STATUS_INCOMPLETE if problem == "missing_required_artifact" else STATUS_UNAVAILABLE, problem

    terms_info, terms_reasons = registry._normalize_license_terms(spec.get("license_terms"), diarizer)
    if terms_reasons:
        return None, STATUS_UNAVAILABLE, terms_reasons[0]

    display_name = registry._sanitize_display_name(spec.get("display_name", ""))
    if not display_name:
        display_name = f"{asr['method']}-{asr['quantization']}"

    compile_cache = spec.get("compile_cache_bytes", DEFAULT_COMPILE_CACHE_BYTES)
    test_audio = spec.get("test_audio_bytes", DEFAULT_TEST_AUDIO_BYTES)
    safety_margin = spec.get("safety_margin_bytes", DEFAULT_SAFETY_MARGIN_BYTES)
    if any(type(v) is not int or v < 0 for v in (compile_cache, test_audio, safety_margin)):
        return None, STATUS_UNAVAILABLE, "invalid_space_budget"

    config_digest = registry.compute_config_digest(
        asr=asr,
        aligner=aligner,
        diarizer=diarizer,
        merge_rule=merge_rule,
        device_policy=device_policy,
        artifacts=artifacts,
    )
    return {
        "source_origin": source_origin,
        "version": version,
        "min_macos_major": min_macos,
        "supported_cpu": list(supported_cpu),
        "display_name": display_name,
        "asr": asr,
        "aligner": aligner,
        "diarizer": diarizer,
        "merge_rule": merge_rule,
        "device_policy": device_policy,
        "artifacts": artifacts,
        "license_terms": terms_info,
        "config_digest": config_digest,
        "candidate_id": registry.opaque_candidate_id(config_digest),
        "compile_cache_bytes": compile_cache,
        "test_audio_bytes": test_audio,
        "safety_margin_bytes": safety_margin,
        "extracted_bytes": sum(a.size for a in artifacts),
    }, STATUS_VERIFIED, ""


def _check_source_bundle_files(
    source_dir: Path,
    normalized: dict[str, Any],
) -> tuple[str, str, tuple[str, ...]]:
    """取得済みローカル一式に未知ファイル・版不一致・欠損・改ざんがないか照合する。"""
    if not source_dir.exists() or source_dir.is_symlink() or not source_dir.is_dir():
        return STATUS_INCOMPLETE, "source_dir_unavailable", ()

    # 版宣言ファイル（bundle_meta.json）があれば固定版を照合する。
    meta_path = source_dir / "bundle_meta.json"
    allowed_extra = set()
    if meta_path.exists() or meta_path.is_symlink():
        if meta_path.is_symlink():
            return STATUS_UNAVAILABLE, "symlink_rejected", ()
        try:
            raw = safe_io.read_regular_nofollow(meta_path, 16384, ValueError)
            meta = strict_json(raw.decode("utf-8"))
        except (OSError, UnicodeDecodeError, ValueError, TypeError, RecursionError):
            return STATUS_UNAVAILABLE, "bundle_meta_invalid", ()
        if type(meta) is not dict:
            return STATUS_UNAVAILABLE, "bundle_meta_invalid", ()
        if meta.get("version") != normalized["version"]:
            return STATUS_UNAVAILABLE, "version_mismatch", ()
        if "source_origin" in meta and meta.get("source_origin") != normalized["source_origin"]:
            return STATUS_UNAVAILABLE, "source_origin_mismatch", ()
        allowed_extra.add("bundle_meta.json")

    expected_map = {art.relpath: art for art in normalized["artifacts"]}
    observed: set[str] = set()
    for dirpath, dirnames, filenames in os.walk(source_dir, followlinks=False):
        dp = Path(dirpath)
        for d in dirnames:
            if (dp / d).is_symlink():
                return STATUS_UNAVAILABLE, "symlink_rejected", ()
        for fname in filenames:
            fp = dp / fname
            if fp.is_symlink():
                return STATUS_UNAVAILABLE, "symlink_rejected", ()
            rel = fp.relative_to(source_dir).as_posix()
            if rel in allowed_extra:
                continue
            if rel not in expected_map:
                return STATUS_UNAVAILABLE, "unknown_artifact", (rel,)
            observed.add(rel)

    missing = sorted(set(expected_map) - observed)
    if missing:
        return STATUS_INCOMPLETE, "incomplete_bundle", tuple(missing)

    for rel, art in sorted(expected_map.items()):
        fp = source_dir / rel
        try:
            fd = os.open(fp, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with safe_io.fdopen_owned(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode):
                    return STATUS_UNAVAILABLE, "artifact_not_regular", (rel,)
                h = hashlib.sha256()
                total = 0
                while True:
                    chunk = stream.read(65536)
                    if not chunk:
                        break
                    h.update(chunk)
                    total += len(chunk)
        except OSError:
            return STATUS_INCOMPLETE, "artifact_unreadable", (rel,)
        if total != art.size:
            return STATUS_INCOMPLETE, "artifact_size_mismatch", (rel,)
        if h.hexdigest() != art.sha256:
            return STATUS_UNAVAILABLE, "artifact_hash_mismatch", (rel,)

    return STATUS_VERIFIED, "", ()


def verify_bundle(
    source_dir: str | Path,
    spec: dict[str, Any],
    *,
    macos_version: str | None = None,
    arch: str | None = None,
) -> StagingReport:
    """外部取得済みの一式をネットワークなしで事前照合する（登録・設定変更なし）。"""
    mac_ver = (_platform.mac_ver()[0] or "15.0") if macos_version is None else macos_version
    cpu_arch = (_platform.machine() or "arm64") if arch is None else arch
    normalized, status, reason = _validate_spec(spec, macos_version=mac_ver, arch=cpu_arch)
    if normalized is None:
        return StagingReport(status=status, reason=reason)
    f_status, f_reason, details = _check_source_bundle_files(Path(source_dir), normalized)
    budget = estimate_required_bytes(
        normalized["extracted_bytes"],
        compile_cache_bytes=normalized["compile_cache_bytes"],
        test_audio_bytes=normalized["test_audio_bytes"],
        safety_margin_bytes=normalized["safety_margin_bytes"],
    )
    return StagingReport(
        status=f_status,
        reason=f_reason,
        candidate_id=normalized["candidate_id"],
        config_digest=normalized["config_digest"],
        required_bytes=budget["total_required_bytes"],
        details=details,
    )


def _state_proof(state_body: dict[str, Any]) -> str:
    stripped = {k: v for k, v in state_body.items() if k != "proof"}
    return payload_hash(stripped)


def _write_stage_state(stage_dir: Path, state_body: dict[str, Any]) -> None:
    record = {**state_body, "proof": _state_proof(state_body)}
    raw = canonical(record)
    safe_io.make_private_dirs(stage_dir)
    safe_io.atomic_write(str(stage_dir / "state.json"), lambda f: f.write(raw), mode=0o600, binary=True, makedirs=False)


def _read_stage_state(stage_dir: Path) -> tuple[dict[str, Any] | None, str]:
    state_path = stage_dir / "state.json"
    if not state_path.exists() and not state_path.is_symlink():
        return None, "state_missing"
    if state_path.is_symlink():
        return None, "state_symlink"
    try:
        raw = safe_io.read_private_bytes(state_path, STATE_MAX_BYTES)
        parsed = strict_json(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError, TypeError, RecursionError):
        return None, "state_corrupt"
    if type(parsed) is not dict or "proof" not in parsed:
        return None, "state_corrupt"
    if parsed.get("proof") != _state_proof(parsed):
        return None, "state_tampered"
    return parsed, ""


def _reject_symlink_ancestors(root_path: Path, target_path: Path) -> None:
    """root_path 配下から target_path までの既存ディレクトリ階層に symlink が無いことを検証する。"""
    rel = target_path.relative_to(root_path)
    cur = root_path
    if cur.is_symlink():
        raise ValueError("symlink_rejected")
    for part in rel.parts:
        if part in ("", ".", ".."):
            raise ValueError("invalid_fields")
        cur = cur / part
        if cur.is_symlink():
            raise ValueError("symlink_rejected")


def _copy_to_staging(source_dir: Path, stage_files_dir: Path, artifacts: tuple[registry.ArtifactSpec, ...]) -> None:
    if stage_files_dir.is_symlink():
        raise ValueError("symlink_rejected")
    if stage_files_dir.exists():
        shutil.rmtree(stage_files_dir)
    safe_io.make_private_dirs(stage_files_dir)
    for art in artifacts:
        src = source_dir / art.relpath
        dst = stage_files_dir / art.relpath
        safe_io.make_private_dirs(dst.parent)
        fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with safe_io.fdopen_owned(fd, "rb") as src_stream:
            out_fd = safe_io.create_exclusive(dst, 0o600)
            with safe_io.fdopen_owned(out_fd, "wb") as dst_stream:
                while True:
                    chunk = src_stream.read(65536)
                    if not chunk:
                        break
                    dst_stream.write(chunk)
                dst_stream.flush()
                os.fsync(dst_stream.fileno())
        os.chmod(dst, 0o500 if art.executable else 0o400)


def _verify_staged_files(stage_files_dir: Path, artifacts: tuple[registry.ArtifactSpec, ...]) -> tuple[bool, str]:
    if not stage_files_dir.is_dir() or stage_files_dir.is_symlink():
        return False, "staged_files_missing"
    for art in artifacts:
        fp = stage_files_dir / art.relpath
        if fp.is_symlink() or not fp.exists():
            return False, "staged_file_missing"
        try:
            size, digest, _mode = registry._stream_sha256_nofollow(fp)
        except (OSError, ValueError):
            return False, "staged_file_unreadable"
        if size != art.size or digest != art.sha256:
            return False, "staged_hash_mismatch"
    return True, ""


def _allocate_generation_id(generations_dir: Path, config_digest: str) -> str:
    """既存世代（特に承認済み実体）を上書きしない新しい世代 ID を採番する。"""
    base = f"g-{config_digest[:12]}"
    for seq in range(1, 1000):
        candidate = f"{base}-{seq:03d}"
        if not (generations_dir / candidate).exists():
            return candidate
    raise ValueError("approval_receipt_conflict")


def _publish_generation(stage_files_dir: Path, generations_dir: Path, generation_id: str) -> Path:
    """検証済み一時領域を新世代ディレクトリへ原子的に移動する。既存世代は上書きしない。"""
    safe_io.make_private_dirs(generations_dir)
    dest = generations_dir / generation_id
    if dest.exists() or dest.is_symlink():
        raise ValueError("approval_receipt_conflict")
    os.chmod(stage_files_dir, 0o700)
    os.rename(stage_files_dir, dest)
    safe_io.fsync_dir(generations_dir)
    return dest


def _atomic_register_candidate(
    root: Path,
    normalized: dict[str, Any],
    generation_id: str,
    acquired_at: int,
) -> None:
    """v2 registry.json へ新世代候補のみを原子的に追加する（既存承認・他候補を壊さない）。"""
    reg_path = root / REGISTRY_FILE_REL
    safe_io.make_private_dirs(reg_path.parent)
    existing_candidates: list[dict[str, Any]] = []
    if reg_path.exists():
        doc = registry._read_private_json(reg_path, registry.REGISTRY_MAX_BYTES)
        if type(doc) is not dict or doc.get("version") != registry.REGISTRY_VERSION or type(doc.get("candidates")) is not list:
            raise ValueError("registry_corrupt")
        existing_candidates = list(doc["candidates"])

    # 同一 config_digest の再配置時は旧世代ディレクトリを上書きせず、台帳の参照先のみ新世代へ更新する。
    filtered_candidates: list[dict[str, Any]] = []
    for item in existing_candidates:
        if isinstance(item, dict) and item.get("generation_id") == generation_id:
            raise ValueError("approval_receipt_conflict")
        if isinstance(item, dict):
            try:
                old_asr, e1 = registry._normalize_asr(item.get("asr"))
                old_align, e2 = registry._normalize_aligner(item.get("aligner"))
                old_diar, e3 = registry._normalize_diarizer(item.get("diarizer"))
                old_merge, e4 = registry._normalize_merge_rule(item.get("merge_rule"))
                old_arts, e5 = registry._normalize_artifacts(item.get("artifacts"))
                old_dev = item.get("device_policy")
                if not any((e1, e2, e3, e4, e5)) and isinstance(old_dev, str):
                    old_digest = registry.compute_config_digest(
                        asr=old_asr,
                        aligner=old_align,
                        diarizer=old_diar,
                        merge_rule=old_merge,
                        device_policy=old_dev,
                        artifacts=old_arts,
                    )
                    if old_digest == normalized["config_digest"]:
                        continue
            except (ValueError, TypeError):
                pass
        filtered_candidates.append(item)

    new_entry = {
        "entry_id": f"{normalized['candidate_id']}-{generation_id}",
        "display_name": normalized["display_name"],
        "acquired_at": acquired_at,
        "generation_id": generation_id,
        "asr": normalized["asr"],
        "aligner": normalized["aligner"],
        "diarizer": normalized["diarizer"],
        "merge_rule": normalized["merge_rule"],
        "device_policy": normalized["device_policy"],
        "artifacts": [a.fingerprint_dict() for a in normalized["artifacts"]],
        "required_bytes": normalized["extracted_bytes"],
        "license_terms": normalized["license_terms"],
    }
    updated = {
        "version": registry.REGISTRY_VERSION,
        "candidates": [*filtered_candidates, new_entry],
    }
    if len(updated["candidates"]) > registry.MAX_CANDIDATES:
        raise ValueError("too_large")
    raw = canonical(updated)
    if len(raw) > registry.REGISTRY_MAX_BYTES:
        raise ValueError("too_large")
    safe_io.atomic_write(str(reg_path), lambda f: f.write(raw), mode=0o600, binary=True, makedirs=False)


def _registry_may_refer_to(root: Path, generation_id: str) -> bool:
    """台帳が世代を指しているか。読取りに失敗して確かめられないときは、指しているとみなす。"""
    try:
        doc = registry._read_private_json(root / REGISTRY_FILE_REL, registry.REGISTRY_MAX_BYTES)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    except (ValueError, TypeError, RecursionError):
        # 登録で書いた台帳は必ず読める形なので、壊れた台帳は置き換え前のもの。
        return False
    candidates = doc.get("candidates") if type(doc) is dict else None
    return type(candidates) is list and any(
        isinstance(item, dict) and item.get("generation_id") == generation_id for item in candidates)


def stage_bundle(
    root: str | Path,
    source_dir: str | Path,
    spec: dict[str, Any],
    *,
    stage_id: str | None = None,
    resume: bool = False,
    macos_version: str | None = None,
    arch: str | None = None,
    disk_usage_fn: Callable[[str | Path], Any] = shutil.disk_usage,
    now: float | None = None,
    before_register_hook: Callable[[str], None] | None = None,
) -> StagingReport:
    """外部取得済みモデル一式を専用一時領域で照合し、空き容量確認後に新世代だけを原子登録する。"""
    root_path = Path(root)
    src_path = Path(source_dir)
    mac_ver = (_platform.mac_ver()[0] or "15.0") if macos_version is None else macos_version
    cpu_arch = (_platform.machine() or "arm64") if arch is None else arch

    normalized, status, reason = _validate_spec(spec, macos_version=mac_ver, arch=cpu_arch)
    if normalized is None:
        return StagingReport(status=status, reason=reason)

    sid = stage_id if stage_id is not None else f"stg-{normalized['config_digest'][:16]}"
    if not isinstance(sid, str) or sid in (".", "..") or ".." in sid or not _STAGE_ID.fullmatch(sid):
        raise ValueError("invalid_fields")

    stage_dir = root_path / STAGING_DIR_REL / sid
    stage_files_dir = stage_dir / "files"
    generations_dir = root_path / GENERATIONS_DIR_REL
    _reject_symlink_ancestors(root_path, stage_files_dir)
    _reject_symlink_ancestors(root_path, generations_dir)
    resumed_from = ""

    with _staging_lock(root_path):
        safe_io.make_private_dirs(root_path / STAGING_DIR_REL)
        safe_io.make_private_dirs(generations_dir)

        retained_bytes = _dir_bytes(generations_dir)
        budget = estimate_required_bytes(
            normalized["extracted_bytes"],
            compile_cache_bytes=normalized["compile_cache_bytes"],
            test_audio_bytes=normalized["test_audio_bytes"],
            retained_generations_bytes=retained_bytes,
            safety_margin_bytes=normalized["safety_margin_bytes"],
        )
        required_total = budget["total_required_bytes"]
        usage = disk_usage_fn(root_path / V2_ROOT_REL)
        available = int(getattr(usage, "free", 0))
        if available < required_total:
            return StagingReport(
                status=STATUS_UNAVAILABLE,
                reason="insufficient_disk_space",
                stage_id=sid,
                candidate_id=normalized["candidate_id"],
                config_digest=normalized["config_digest"],
                required_bytes=required_total,
                available_bytes=available,
            )

        skip_copy = False
        if resume:
            prev, prev_err = _read_stage_state(stage_dir)
            if prev is None:
                return StagingReport(
                    status=STATUS_NEEDS_CHECK,
                    reason=prev_err,
                    stage_id=sid,
                    candidate_id=normalized["candidate_id"],
                    config_digest=normalized["config_digest"],
                    required_bytes=required_total,
                    available_bytes=available,
                )
            if prev.get("config_digest") != normalized["config_digest"] or prev.get("version") != normalized["version"]:
                return StagingReport(
                    status=STATUS_NEEDS_CHECK,
                    reason="resume_spec_mismatch",
                    stage_id=sid,
                    candidate_id=normalized["candidate_id"],
                    config_digest=normalized["config_digest"],
                    required_bytes=required_total,
                    available_bytes=available,
                )
            prev_phase = prev.get("phase")
            if prev_phase == "published":
                return StagingReport(
                    status=STATUS_STAGED,
                    reason="",
                    stage_id=sid,
                    generation_id=str(prev.get("generation_id", "")),
                    candidate_id=normalized["candidate_id"],
                    config_digest=normalized["config_digest"],
                    resumed_from="published",
                    required_bytes=required_total,
                    available_bytes=available,
                )
            if prev_phase in ("copied", "verified"):
                ok_staged, _ = _verify_staged_files(stage_files_dir, normalized["artifacts"])
                if ok_staged:
                    skip_copy = True
                    resumed_from = str(prev_phase)
                else:
                    return StagingReport(
                        status=STATUS_NEEDS_CHECK,
                        reason="staged_files_unverifiable",
                        stage_id=sid,
                        candidate_id=normalized["candidate_id"],
                        config_digest=normalized["config_digest"],
                        required_bytes=required_total,
                        available_bytes=available,
                    )
            else:
                return StagingReport(
                    status=STATUS_NEEDS_CHECK,
                    reason="resume_phase_unknown",
                    stage_id=sid,
                    candidate_id=normalized["candidate_id"],
                    config_digest=normalized["config_digest"],
                    required_bytes=required_total,
                    available_bytes=available,
                )

        if not skip_copy:
            f_status, f_reason, details = _check_source_bundle_files(src_path, normalized)
            if f_status != STATUS_VERIFIED:
                return StagingReport(
                    status=f_status,
                    reason=f_reason,
                    stage_id=sid,
                    candidate_id=normalized["candidate_id"],
                    config_digest=normalized["config_digest"],
                    required_bytes=required_total,
                    available_bytes=available,
                    details=details,
                )
            _write_stage_state(stage_dir, {
                "stage_id": sid,
                "phase": "preflight",
                "version": normalized["version"],
                "config_digest": normalized["config_digest"],
                "candidate_id": normalized["candidate_id"],
            })
            _copy_to_staging(src_path, stage_files_dir, normalized["artifacts"])
            _write_stage_state(stage_dir, {
                "stage_id": sid,
                "phase": "copied",
                "version": normalized["version"],
                "config_digest": normalized["config_digest"],
                "candidate_id": normalized["candidate_id"],
            })

        ok_staged, verify_err = _verify_staged_files(stage_files_dir, normalized["artifacts"])
        if not ok_staged:
            return StagingReport(
                status=STATUS_INCOMPLETE,
                reason=verify_err,
                stage_id=sid,
                candidate_id=normalized["candidate_id"],
                config_digest=normalized["config_digest"],
                resumed_from=resumed_from,
                required_bytes=required_total,
                available_bytes=available,
            )

        _write_stage_state(stage_dir, {
            "stage_id": sid,
            "phase": "verified",
            "version": normalized["version"],
            "config_digest": normalized["config_digest"],
            "candidate_id": normalized["candidate_id"],
        })

        if before_register_hook is not None:
            before_register_hook(sid)

        gen_id = _allocate_generation_id(generations_dir, normalized["config_digest"])
        _publish_generation(stage_files_dir, generations_dir, gen_id)
        ts = int(time.time() if now is None else now)
        try:
            _atomic_register_candidate(root_path, normalized, gen_id, ts)
        except BaseException:
            # 台帳登録が失敗した場合は公開前の新世代を元の一時領域へ戻し、既存台帳を守る。
            # 台帳を置き換えた後の失敗では、台帳が指す世代をそのまま残す。
            if not _registry_may_refer_to(root_path, gen_id):
                with suppress(OSError):
                    os.rename(generations_dir / gen_id, stage_files_dir)
                    safe_io.fsync_dir(generations_dir)
            raise

        _write_stage_state(stage_dir, {
            "stage_id": sid,
            "phase": "published",
            "version": normalized["version"],
            "config_digest": normalized["config_digest"],
            "candidate_id": normalized["candidate_id"],
            "generation_id": gen_id,
        })

        return StagingReport(
            status=STATUS_STAGED,
            reason="",
            stage_id=sid,
            generation_id=gen_id,
            candidate_id=normalized["candidate_id"],
            config_digest=normalized["config_digest"],
            resumed_from=resumed_from,
            required_bytes=required_total,
            available_bytes=available,
        )


def staging_status(root: str | Path) -> dict[str, Any]:
    """事前配置・世代・台帳の現在状態を読み取り専用で返す（パス・秘密情報なし）。"""
    root_path = Path(root)
    inspected = registry.discover(root_path)
    generations_dir = root_path / GENERATIONS_DIR_REL
    generations: list[dict[str, Any]] = []
    if generations_dir.is_dir() and not generations_dir.is_symlink():
        for entry in sorted(generations_dir.iterdir()):
            if entry.is_dir() and not entry.is_symlink():
                generations.append({
                    "generation_id": entry.name,
                    "bytes": _dir_bytes(entry),
                })

    stages: list[dict[str, Any]] = []
    staging_dir = root_path / STAGING_DIR_REL
    if staging_dir.is_dir() and not staging_dir.is_symlink():
        for entry in sorted(staging_dir.iterdir()):
            if not entry.is_dir() or entry.is_symlink():
                continue
            st, err = _read_stage_state(entry)
            if st is None:
                stages.append({"stage_id": entry.name, "status": STATUS_NEEDS_CHECK, "reason": err})
            else:
                phase = st.get("phase", "")
                st_status = STATUS_STAGED if phase == "published" else STATUS_INCOMPLETE
                stages.append({
                    "stage_id": entry.name,
                    "phase": phase,
                    "status": st_status,
                    "candidate_id": st.get("candidate_id", ""),
                    "generation_id": st.get("generation_id", ""),
                })

    return sanitize_public({
        "auto_enable_settings": AUTO_ENABLE_SETTINGS,
        "registry": inspected.public(),
        "generations": generations,
        "stages": stages,
    })


def gc_dry_run(
    root: str | Path,
    *,
    referenced_generations: tuple[str, ...] | set[str] | list[str] = (),
    rollback_generations: tuple[str, ...] | set[str] | list[str] = (),
    reserved_generations: tuple[str, ...] | set[str] | list[str] = (),
) -> dict[str, Any]:
    """整理候補の旧世代を試算する（無断削除は一切行わない）。

    参照中・復帰先・予約中・承認受領記録に紐付く世代はすべて保護対象とする。
    """
    root_path = Path(root)
    generations_dir = root_path / GENERATIONS_DIR_REL
    protected: dict[str, set[str]] = {}

    def _protect(gen_id: str, why: str) -> None:
        if isinstance(gen_id, str) and gen_id:
            protected.setdefault(gen_id, set()).add(why)

    for g in referenced_generations:
        _protect(g, "referenced")
    for g in rollback_generations:
        _protect(g, "rollback_target")
    for g in reserved_generations:
        _protect(g, "reserved")

    approved_digests = approval.referenced_config_digests(root_path)
    inspected = registry.discover(root_path)
    for cand in inspected.candidates:
        if cand.generation_id:
            _protect(cand.generation_id, "registered_in_registry")
            if cand.config_digest and cand.config_digest in approved_digests:
                _protect(cand.generation_id, "approved_or_receipted")

    # ステージング中の参照も保護する。
    staging_dir = root_path / STAGING_DIR_REL
    if staging_dir.is_dir() and not staging_dir.is_symlink():
        for entry in sorted(staging_dir.iterdir()):
            if not entry.is_dir() or entry.is_symlink():
                continue
            st, _ = _read_stage_state(entry)
            if st and isinstance(st.get("generation_id"), str) and st["generation_id"]:
                _protect(st["generation_id"], "staging_reference")

    protected_rows: list[dict[str, Any]] = []
    reclaimable_rows: list[dict[str, Any]] = []
    reclaimable_bytes = 0
    if generations_dir.is_dir() and not generations_dir.is_symlink():
        for entry in sorted(generations_dir.iterdir()):
            if not entry.is_dir() or entry.is_symlink():
                continue
            gid = entry.name
            size = _dir_bytes(entry)
            if gid in protected:
                protected_rows.append({
                    "generation_id": gid,
                    "bytes": size,
                    "reasons": sorted(protected[gid]),
                })
            else:
                reclaimable_rows.append({
                    "generation_id": gid,
                    "bytes": size,
                })
                reclaimable_bytes += size

    return sanitize_public({
        "dry_run": True,
        "deleted": [],
        "protected": protected_rows,
        "reclaimable": reclaimable_rows,
        "reclaimable_bytes": reclaimable_bytes,
    })


def _load_spec_file(path: Path) -> dict[str, Any]:
    raw = safe_io.read_regular_nofollow(path, SPEC_MAX_BYTES, ValueError)
    if len(raw) > SPEC_MAX_BYTES:
        raise ValueError("too_large")
    parsed = strict_json(raw.decode("utf-8"))
    if type(parsed) is not dict:
        raise ValueError("invalid_fields")
    return parsed


def main(argv: list[str] | None = None) -> int:
    """ローカル事前配置の検査・登録・状態確認・整理試算 CLI。"""
    parser = argparse.ArgumentParser(description="訪問録音 v2 モデルのローカル事前配置と照合を行う。")
    parser.add_argument("--root", default=HOME, help="導入先ルート")
    sub = parser.add_subparsers(dest="command", required=True)

    p_verify = sub.add_parser("verify", help="外部取得済みモデル一式をローカル照合する")
    p_verify.add_argument("--source", required=True, help="取得済みローカルディレクトリ")
    p_verify.add_argument("--spec", required=True, help="固定仕様 JSON")

    p_stage = sub.add_parser("stage", help="モデル一式を専用領域で照合し新世代として原子登録する")
    p_stage.add_argument("--source", required=True, help="取得済みローカルディレクトリ")
    p_stage.add_argument("--spec", required=True, help="固定仕様 JSON")
    p_stage.add_argument("--stage-id", default=None, help="ステージ識別子")
    p_stage.add_argument("--resume", action="store_true", help="検証可能な段階から再開する")

    sub.add_parser("status", help="事前配置と世代の状態を表示する")

    p_gc = sub.add_parser("gc-dry-run", help="保護対象と整理可能世代を試算する（削除しない）")
    p_gc.add_argument("--referenced", nargs="*", default=[], help="参照中の世代 ID")
    p_gc.add_argument("--rollback", nargs="*", default=[], help="復帰先の世代 ID")
    p_gc.add_argument("--reserved", nargs="*", default=[], help="予約中の世代 ID")

    args = parser.parse_args(argv)
    try:
        if args.command == "verify":
            spec = _load_spec_file(Path(args.spec))
            report = verify_bundle(Path(args.source), spec)
            print(json.dumps(report.public(), ensure_ascii=False, sort_keys=True))
            return 0 if report.status == STATUS_VERIFIED else 1
        if args.command == "stage":
            spec = _load_spec_file(Path(args.spec))
            report = stage_bundle(Path(args.root), Path(args.source), spec, stage_id=args.stage_id, resume=args.resume)
            print(json.dumps(report.public(), ensure_ascii=False, sort_keys=True))
            return 0 if report.status == STATUS_STAGED else 1
        if args.command == "status":
            print(json.dumps(staging_status(Path(args.root)), ensure_ascii=False, sort_keys=True))
            return 0
        if args.command == "gc-dry-run":
            out = gc_dry_run(
                Path(args.root),
                referenced_generations=args.referenced,
                rollback_generations=args.rollback,
                reserved_generations=args.reserved,
            )
            print(json.dumps(out, ensure_ascii=False, sort_keys=True))
            return 0
    except (OSError, ValueError) as exc:
        err_payload = sanitize_public({"status": STATUS_UNAVAILABLE, "reason": type(exc).__name__})
        print(json.dumps(err_payload, ensure_ascii=False, sort_keys=True))
        return 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
