"""隔離環境で音声認識・話者分離候補の成立性を段階別に検査する最小プローブ。"""
from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import platform as _platform
import re
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from typing import Any, Callable

from mcs_values import canonical, strict_json

SANDBOX = "/usr/bin/sandbox-exec"
# macOS 26 の dyld（libignition）は openat の起点として "/" を開く。開けないと子は main の前に停止する
# （Apple の dyld-support.sb も同じ許可を持つ）。subpath ではなく literal なので、許すのは "/" そのものの
# 読取りだけで、配下のファイルの中身は読めない。録音の子を起動する文面はすべてこの定数を使う。
ROOT_DIRECTORY_READ_RULE = '(allow file-read* (literal "/"))'
STAGES = ("launch", "deps", "device", "compile", "workdir", "cleanup")

STATUS_UNVERIFIED = "unverified"
STATUS_UNSUPPORTED = "unsupported"
STATUS_VERIFIED = "verified"

PROBE_OVERALL_STATES = frozenset({"verified", "failed", "rejected", "unverified"})
STAGE_STATES = frozenset({"ok", "failed", "skipped"})

OUTPUT_LIMIT = 256 * 1024
DEFAULT_TIMEOUT_SECONDS = 30.0
KILL_WAIT_SECONDS = 3.0

# テスト専用の固定入力（16kHz / s16le / mono の無害な合成矩形波 0.25 秒分）。実音声は含まない。
FIXED_PROBE_INPUT: bytes = (b"\x00\x04" * 16 + b"\x00\xfc" * 16) * 125
FIXED_PROBE_INPUT_SHA256: str = hashlib.sha256(FIXED_PROBE_INPUT).hexdigest()

_REASON_CODE = re.compile(r"[a-z0-9_]{1,48}")
_MACOS_MAJOR = re.compile(r"^(\d+)(?:\.(\d+))?(?:\.(\d+))?$")
_CANDIDATE_ID = re.compile(r"[a-zA-Z0-9._-]{1,64}")

# 候補方式ごとの事前配置・実行要件マトリクス（実機検証前の昇格は禁止）。
RUNTIME_REQUIREMENTS: dict[str, dict[str, Any]] = {
    "mlx_whisper_align": {
        "runtime_family": "mlx_python",
        "min_macos_major": 14,
        "required_arch": ("arm64",),
        "required_artifacts": (
            "python_runtime",
            "mlx_libraries",
            "asr_weights",
            "aligner_dictionary",
            "aligner_weights",
        ),
        "license_precondition": False,
        "network_required": False,
        "writable_workdir_required": True,
        "notes": (
            "MLX/Python 依存とアライナ辞書を事前配置し、初回コンパイル用キャッシュは隔離作業領域のみへ書く。",
        ),
        "verification_steps": (
            "ネット遮断下で初回実行し launch/deps/device/compile/workdir/cleanup を確認する。",
            "同じ固定入力でネット遮断下の再実行がキャッシュ再利用で成立することを確認する。",
            "強制中止後に子プロセス群と一時作業領域が残存しないことを確認する。",
        ),
        "unverified_items": (
            "実機 Apple Silicon 上での MLX Metal コンパイルと辞書読込の実測",
            "OS 更新後の初回キャッシュ再生成時間とメモリ上限",
        ),
        "rollback_steps": (
            "候補を unverified/unavailable のまま維持し、本番候補へ昇格しない。",
            "隔離作業領域を削除し、旧 v1 承認・現行設定を変更しない。",
        ),
    },
    "pyannote_local": {
        "runtime_family": "pytorch_mps",
        "min_macos_major": 14,
        "required_arch": ("arm64",),
        "required_artifacts": (
            "python_runtime",
            "torch_libraries",
            "diarizer_segmentation_weights",
            "diarizer_embedding_weights",
            "diarizer_config",
        ),
        "license_precondition": True,
        "network_required": False,
        "writable_workdir_required": True,
        "notes": (
            "pyannote の配布元利用条件は導入担当が事前同意し、ローカル重み一式のみを事前配置する。"
            "認証トークンをサンドボックス子へ渡さない。",
        ),
        "verification_steps": (
            "ネット遮断下でローカル重みのみから読込・MPS/CPU 判定・推論・解放を確認する。",
            "認証トークン未設定のまま初回と再実行が成功することを確認する。",
            "強制中止後にプロセス群と作業領域が残存しないことを確認する。",
        ),
        "unverified_items": (
            "実機での PyTorch/MPS 計算デバイス初期化と隔離内キャッシュ書込の実測",
            "macOS 版差による MPS 演算フォールバック有無",
        ),
        "rollback_steps": (
            "話者分離候補を昇格せず、分離なし（diarizer=none）または旧構成を維持する。",
            "作業領域を破棄し、モデル配置領域を読み取り専用のまま保つ。",
        ),
    },
    "fluidaudio_coreml": {
        "runtime_family": "swift_coreml",
        "min_macos_major": 14,
        "required_arch": ("arm64",),
        "required_artifacts": (
            "fluidaudio_binary",
            "coreml_preconverted_bundle",
            "tokenizer_assets",
        ),
        "license_precondition": False,
        "network_required": False,
        "writable_workdir_required": True,
        "notes": (
            "FluidAudio 用の事前変換済み Core ML モデル一式をローカル配置し、"
            "実行時にモデル変換や外部取得を行わない。",
        ),
        "verification_steps": (
            "ネット遮断下で事前変換済み Core ML 一式の読込・ANE/GPU/CPU 実行を確認する。",
            "初回と再実行でモデル配置領域へ書き込みが発生しないことを確認する。",
            "強制中止後にプロセス群と一時作業領域が残存しないことを確認する。",
        ),
        "unverified_items": (
            "実機 macOS 各版での Core ML コンパイルキャッシュ配置と ANE 挙動の実測",
            "機種別メモリ帯域での初回起動遅延",
        ),
        "rollback_steps": (
            "FluidAudio 候補を昇格せず、現行設定と旧承認を維持する。",
            "プローブ用の一時作業領域のみを削除する。",
        ),
    },
}

# macOS メジャー版ごとの既定状態（実測前は verified にしない）。
MACOS_COMPATIBILITY: dict[str, dict[str, str]] = {
    "13": {
        "mlx_whisper_align": STATUS_UNSUPPORTED,
        "pyannote_local": STATUS_UNSUPPORTED,
        "fluidaudio_coreml": STATUS_UNSUPPORTED,
    },
    "14": {
        "mlx_whisper_align": STATUS_UNVERIFIED,
        "pyannote_local": STATUS_UNVERIFIED,
        "fluidaudio_coreml": STATUS_UNVERIFIED,
    },
    "15": {
        "mlx_whisper_align": STATUS_UNVERIFIED,
        "pyannote_local": STATUS_UNVERIFIED,
        "fluidaudio_coreml": STATUS_UNVERIFIED,
    },
    "26": {
        "mlx_whisper_align": STATUS_UNVERIFIED,
        "pyannote_local": STATUS_UNVERIFIED,
        "fluidaudio_coreml": STATUS_UNVERIFIED,
    },
}


@dataclass(frozen=True)
class ProbeCandidate:
    """プローブ対象の固定実行物と読み取り専用配置物の宣言。"""
    candidate_id: str
    runtime: str
    executable: str
    readonly_paths: tuple[str, ...] = ()
    args: tuple[str, ...] = ()


@dataclass(frozen=True)
class StageResult:
    """プローブ 1 段階の記録。"""
    stage: str
    status: str
    reason: str = ""
    elapsed_ms: int = 0

    def public(self) -> dict[str, Any]:
        return {
            "stage": self.stage,
            "status": self.status,
            "reason": self.reason,
            "elapsed_ms": self.elapsed_ms,
        }


@dataclass(frozen=True)
class ProbeResult:
    """プローブ全体の結果。ローカルパスや音声内容は含めない。"""
    candidate_id: str
    runtime: str
    macos_version: str
    arch: str
    overall_status: str
    reason: str
    stages: tuple[StageResult, ...]
    cleanup_verified: bool
    measured: bool
    input_sha256: str = FIXED_PROBE_INPUT_SHA256

    @property
    def promotable(self) -> bool:
        """実測で全段階成立し、後始末まで確認できた場合のみ True。"""
        return (
            self.measured is True
            and self.overall_status == STATUS_VERIFIED
            and self.cleanup_verified is True
            and len(self.stages) == len(STAGES)
            and all(s.status == "ok" for s in self.stages)
        )

    def stage_map(self) -> dict[str, StageResult]:
        return {s.stage: s for s in self.stages}

    def public(self) -> dict[str, Any]:
        return {
            "candidate_id": self.candidate_id,
            "runtime": self.runtime,
            "macos_version": self.macos_version,
            "arch": self.arch,
            "overall_status": self.overall_status,
            "reason": self.reason,
            "cleanup_verified": self.cleanup_verified,
            "measured": self.measured,
            "promotable": self.promotable,
            "input_sha256": self.input_sha256,
            "stages": [s.public() for s in self.stages],
        }


def _parse_macos_major(version: str) -> int | None:
    if not isinstance(version, str):
        return None
    m = _MACOS_MAJOR.fullmatch(version.strip())
    if not m:
        return None
    return int(m.group(1))


def compatibility_status(
    runtime: str,
    macos_version: str,
    *,
    arch: str = "arm64",
    probe_result: ProbeResult | None = None,
) -> str:
    """方式と macOS 版ごとの状態区分（unverified / unsupported / verified）を返す。"""
    req = RUNTIME_REQUIREMENTS.get(runtime)
    if req is None:
        return STATUS_UNSUPPORTED
    if arch not in req["required_arch"]:
        return STATUS_UNSUPPORTED
    major = _parse_macos_major(macos_version)
    if major is None or major < req["min_macos_major"]:
        return STATUS_UNSUPPORTED
    if probe_result is not None:
        if probe_result.runtime != runtime or _parse_macos_major(probe_result.macos_version) != major:
            return STATUS_UNVERIFIED
        if probe_result.arch != arch:
            return STATUS_UNVERIFIED
        if probe_result.reason in ("device_unsupported", "unsupported_platform"):
            return STATUS_UNSUPPORTED
        if probe_result.promotable:
            return STATUS_VERIFIED
        return STATUS_UNVERIFIED
    return MACOS_COMPATIBILITY.get(str(major), {}).get(runtime, STATUS_UNVERIFIED)


def can_promote(result: ProbeResult | None) -> bool:
    """実測のない候補や不成立候補の本番昇格を拒否する。"""
    return isinstance(result, ProbeResult) and result.promotable


def runtime_matrix_public() -> dict[str, Any]:
    """機種・OS・方式別の要件と確認手順・戻し方を公開用の固定構造で返す。"""
    return {
        "runtimes": {
            name: {
                "runtime_family": spec["runtime_family"],
                "min_macos_major": spec["min_macos_major"],
                "required_arch": list(spec["required_arch"]),
                "required_artifacts": list(spec["required_artifacts"]),
                "license_precondition": spec["license_precondition"],
                "network_required": spec["network_required"],
                "writable_workdir_required": spec["writable_workdir_required"],
                "notes": list(spec["notes"]),
                "verification_steps": list(spec["verification_steps"]),
                "unverified_items": list(spec["unverified_items"]),
                "rollback_steps": list(spec["rollback_steps"]),
            }
            for name, spec in RUNTIME_REQUIREMENTS.items()
        },
        "macos_compatibility": {ver: dict(row) for ver, row in MACOS_COMPATIBILITY.items()},
    }


def _check_readonly_target(raw_path: str, *, require_exec: bool = False) -> Path:
    if not isinstance(raw_path, str) or not raw_path or "\x00" in raw_path:
        raise ValueError("invalid_fields")
    path = Path(raw_path)
    if not path.is_absolute():
        raise ValueError("invalid_fields")
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError("symlink_rejected")
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise ValueError("file_missing") from exc
    if stat.S_ISLNK(info.st_mode):
        raise ValueError("symlink_rejected")
    if info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise ValueError("permissions")
    if require_exec:
        if not stat.S_ISREG(info.st_mode) or not os.access(path, os.X_OK):
            raise ValueError("permissions")
    elif not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
        raise ValueError("invalid_fields")
    return path


def _check_workdir(workdir: Path, readonly_paths: tuple[Path, ...]) -> Path:
    if workdir.is_symlink():
        raise ValueError("symlink_rejected")
    info = os.lstat(workdir)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError("permissions")
    wd_resolved = workdir.resolve()
    for ro in readonly_paths:
        ro_resolved = ro.resolve()
        if wd_resolved == ro_resolved or wd_resolved in ro_resolved.parents or ro_resolved in wd_resolved.parents:
            raise ValueError("invalid_fields")
    return workdir


def _sandbox_path_rule(path: Path, *, allow_directory: bool) -> str:
    quoted = json.dumps(str(path), ensure_ascii=False)
    if path.is_dir():
        if not allow_directory:
            raise ValueError("invalid_fields")
        return f"(subpath {quoted})"
    return f"(literal {quoted})"


def build_sandbox_profile(executable: str, readonly_paths: tuple[str, ...], workdir: str | Path, *,
                          allow_readonly_dirs: bool = True) -> str:
    """ネット禁止・モデル読取専用・作業領域限定の sandbox-exec プロファイルを組み立てる。"""
    exe_path = _check_readonly_target(executable, require_exec=True)
    ro_paths = tuple(_check_readonly_target(p, require_exec=False) for p in readonly_paths)
    wd_path = _check_workdir(Path(workdir), (exe_path, *ro_paths))
    exe_q = json.dumps(str(exe_path), ensure_ascii=False)
    wd_q = json.dumps(str(wd_path), ensure_ascii=False)
    ro_rules = " ".join(_sandbox_path_rule(p, allow_directory=allow_readonly_dirs) for p in ro_paths)
    ro_clause = f" {ro_rules}" if ro_rules else ""
    return (
        "(version 1)"
        "(deny default)"
        "(deny network*)"
        f"{ROOT_DIRECTORY_READ_RULE}"
        "(allow file-read*"
        ' (subpath "/System/Library")'
        ' (subpath "/usr/lib")'
        f" (literal {exe_q}){ro_clause}"
        f" (subpath {wd_q}))"
        f"(allow file-write* (subpath {wd_q}))"
        f"(allow process-exec (literal {exe_q}))"
        "(allow sysctl-read)"
    )


def build_probe_command(
    candidate: ProbeCandidate,
    workdir: str | Path,
    *,
    platform: str | None = None,
    sandbox_path: str | None = None,
) -> list[str]:
    """Mac かつ sandbox-exec が利用可能な場合のみ隔離コマンドを返す。"""
    plat = sys.platform if platform is None else platform
    sbx = SANDBOX if sandbox_path is None else sandbox_path
    if plat != "darwin":
        raise ValueError("unsupported_target")
    if not sbx or not os.access(sbx, os.X_OK):
        raise ValueError("not_available")
    profile = build_sandbox_profile(candidate.executable, candidate.readonly_paths, workdir)
    return [sbx, "-p", profile, candidate.executable, *candidate.args]


def sandbox_env(workdir: Path) -> dict[str, str]:
    """自動ダウンロード・外部通信を抑止し、書込先を作業領域内に限定する最小環境。"""
    wd = str(workdir)
    return {
        "TMPDIR": wd,
        "HOME": wd,
        "XDG_CACHE_HOME": wd,
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "NO_PROXY": "*",
    }


def _skipped_stages(from_index: int = 0) -> list[StageResult]:
    return [StageResult(stage=name, status="skipped", reason="", elapsed_ms=0) for name in STAGES[from_index:]]


def _clean_reason(raw: Any, default: str = "stage_failed") -> str:
    if isinstance(raw, str) and _REASON_CODE.fullmatch(raw):
        return raw
    return default


def _parse_stage_payload(raw_bytes: bytes) -> dict[str, StageResult] | None:
    if len(raw_bytes) > OUTPUT_LIMIT:
        return None
    try:
        doc = strict_json(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, TypeError, RecursionError):
        return None
    if type(doc) is not dict or type(doc.get("stages")) is not dict:
        return None
    parsed: dict[str, StageResult] = {}
    for stage in STAGES[:-1]:
        entry = doc["stages"].get(stage)
        if type(entry) is not dict:
            return None
        st = entry.get("status")
        if type(st) is not str or st not in STAGE_STATES:
            return None
        elapsed = entry.get("elapsed_ms", 0)
        if type(elapsed) is not int or elapsed < 0:
            return None
        reason = "" if st == "ok" else _clean_reason(entry.get("reason"), default=f"{stage}_failed")
        parsed[stage] = StageResult(stage=stage, status=st, reason=reason, elapsed_ms=elapsed)
    return parsed


def _group_released(pgid: int, killpg_fn: Callable[[int, int], None]) -> bool:
    """プロセスグループに誰も残っていないことを、期限まで繰り返し確かめる。"""
    deadline = time.monotonic() + KILL_WAIT_SECONDS
    while True:
        try:
            killpg_fn(pgid, 0)
        except ProcessLookupError:
            return True
        except OSError:
            pass  # 回収待ちのプロセスだけのグループは、macOS では権限エラーになる。
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)


def _cleanup_process_group(
    child: Any,
    *,
    killpg_fn: Callable[[int, int], None] = os.killpg,
) -> tuple[bool, str]:
    """子プロセス群を確実に終了・回収する。先頭の子が先に終わっても、同じグループに残った子まで確かめる。"""
    if child is None:
        return True, ""
    for stream in (getattr(child, "stdin", None), getattr(child, "stdout", None), getattr(child, "stderr", None)):
        if stream is not None:
            with suppress(OSError, ValueError):
                stream.close()
    running = getattr(child, "returncode", None) is None
    try:
        killpg_fn(child.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except OSError:
        if running:
            return False, "cleanup_kill_failed"
    if running:
        try:
            child.wait(timeout=KILL_WAIT_SECONDS)
        except (subprocess.TimeoutExpired, OSError):
            return False, "cleanup_wait_timeout"
        if getattr(child, "returncode", None) is None:
            return False, "cleanup_still_running"
    if not _group_released(child.pid, killpg_fn):
        return False, "cleanup_group_remained"
    return True, ""


def _remove_workdir(workdir: Path) -> tuple[bool, str]:
    try:
        if workdir.exists():
            shutil.rmtree(workdir)
        if workdir.exists():
            return False, "cleanup_workdir_remained"
        return True, ""
    except OSError:
        return False, "cleanup_workdir_failed"


def _rejected(
    candidate: ProbeCandidate,
    macos_version: str,
    arch: str,
    reason: str,
) -> ProbeResult:
    stages = (
        StageResult(stage="launch", status="failed", reason=reason, elapsed_ms=0),
        *_skipped_stages(1),
    )
    return ProbeResult(
        candidate_id=candidate.candidate_id,
        runtime=candidate.runtime,
        macos_version=macos_version,
        arch=arch,
        overall_status="rejected",
        reason=reason,
        stages=stages,
        cleanup_verified=True,
        measured=False,
    )


def run_probe(
    candidate: ProbeCandidate,
    *,
    platform: str | None = None,
    sandbox_path: str | None = None,
    macos_version: str | None = None,
    arch: str | None = None,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    workdir_parent: str | Path | None = None,
    popen_factory: Callable[..., Any] | None = None,
    killpg_fn: Callable[[int, int], None] = os.killpg,
    runner: Callable[..., dict[str, Any]] | None = None,
    measured: bool = False,
) -> ProbeResult:
    """固定入力・固定実行物で隔離プローブを実行し、段階別結果を返す。

    Mac 外または sandbox-exec なしでは実行を拒否し、隔離なし再実行や自動取得を一切行わない。
    """
    if not isinstance(candidate, ProbeCandidate) or not _CANDIDATE_ID.fullmatch(candidate.candidate_id):
        raise ValueError("invalid_fields")
    if type(timeout_seconds) not in (int, float) or timeout_seconds <= 0 or timeout_seconds > 600:
        raise ValueError("timeout_invalid")

    plat = sys.platform if platform is None else platform
    sbx = SANDBOX if sandbox_path is None else sandbox_path
    mac_ver = (_platform.mac_ver()[0] or "0.0") if macos_version is None else macos_version
    cpu_arch = _platform.machine() if arch is None else arch

    if plat != "darwin":
        return _rejected(candidate, mac_ver, cpu_arch, "unsupported_platform")
    if not sbx or not os.access(sbx, os.X_OK):
        return _rejected(candidate, mac_ver, cpu_arch, "missing_sandbox")
    if candidate.runtime not in RUNTIME_REQUIREMENTS:
        return _rejected(candidate, mac_ver, cpu_arch, "unknown_runtime")

    parent_dir = (
        Path(workdir_parent).resolve()
        if workdir_parent is not None
        else Path(tempfile.gettempdir()).resolve()
    )
    workdir = Path(tempfile.mkdtemp(prefix="homecare-audio-probe-", dir=str(parent_dir)))
    os.chmod(workdir, 0o700)

    child = None
    cleanup_ok = True
    cleanup_reason = ""
    stage_results: list[StageResult] = []
    overall_reason = ""
    t_start = time.monotonic()

    try:
        try:
            argv = build_probe_command(candidate, workdir, platform=plat, sandbox_path=sbx)
        except ValueError as exc:
            reason = str(exc) if _REASON_CODE.fullmatch(str(exc)) else "invalid_fields"
            wd_ok, wd_reason = _remove_workdir(workdir)
            stages = (
                StageResult(stage="launch", status="failed", reason=reason, elapsed_ms=0),
                *(_skipped_stages(1)[:-1]),
                StageResult(stage="cleanup", status="ok" if wd_ok else "failed", reason=wd_reason, elapsed_ms=0),
            )
            return ProbeResult(
                candidate_id=candidate.candidate_id,
                runtime=candidate.runtime,
                macos_version=mac_ver,
                arch=cpu_arch,
                overall_status="rejected",
                reason=reason,
                stages=stages,
                cleanup_verified=wd_ok,
                measured=False,
            )

        env = sandbox_env(workdir)
        raw_out = b""
        timed_out = False
        launch_error = ""
        exit_code = 0

        if runner is not None:
            try:
                reply = runner(
                    argv,
                    probe_input=FIXED_PROBE_INPUT,
                    workdir=workdir,
                    timeout_seconds=timeout_seconds,
                    env=env,
                )
                if type(reply) is dict:
                    raw_out = canonical(reply)
                    exit_code = int(reply.get("returncode", 0))
                    if reply.get("cleanup_failed"):
                        cleanup_ok = False
                        cleanup_reason = _clean_reason(reply.get("cleanup_reason"), "cleanup_failed")
                else:
                    launch_error = "invalid_probe_output"
            except TimeoutError:
                timed_out = True
            except OSError:
                launch_error = "launch_failed"
        else:
            factory = subprocess.Popen if popen_factory is None else popen_factory
            try:
                child = factory(
                    argv,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    cwd="/",
                    env=env,
                    close_fds=True,
                    start_new_session=True,
                )
            except OSError:
                launch_error = "launch_failed"
            else:
                try:
                    if getattr(child, "stdin", None) is not None and getattr(child, "stdout", None) is not None:
                        deadline = time.monotonic() + float(timeout_seconds)
                        stdin_fd = child.stdin.fileno()
                        stdout_fd = child.stdout.fileno()
                        os.set_blocking(stdin_fd, False)
                        os.set_blocking(stdout_fd, False)
                        in_buf = memoryview(FIXED_PROBE_INPUT)
                        in_pos = 0
                        chunks = bytearray()
                        with selectors.DefaultSelector() as sel:
                            sel.register(stdin_fd, selectors.EVENT_WRITE, "in")
                            sel.register(stdout_fd, selectors.EVENT_READ, "out")
                            while sel.get_map():
                                remaining = deadline - time.monotonic()
                                if remaining <= 0:
                                    timed_out = True
                                    break
                                events = sel.select(timeout=min(0.1, remaining))
                                for key, _mask in events:
                                    if key.data == "in":
                                        try:
                                            written = os.write(stdin_fd, in_buf[in_pos:])
                                            in_pos += written
                                        except BlockingIOError:
                                            continue
                                        except BrokenPipeError:
                                            in_pos = len(in_buf)
                                        if in_pos >= len(in_buf):
                                            sel.unregister(stdin_fd)
                                            with suppress(OSError):
                                                child.stdin.close()
                                    else:
                                        try:
                                            piece = os.read(stdout_fd, min(8192, OUTPUT_LIMIT + 1 - len(chunks)))
                                        except BlockingIOError:
                                            continue
                                        if not piece:
                                            sel.unregister(stdout_fd)
                                            with suppress(OSError):
                                                child.stdout.close()
                                            continue
                                        chunks.extend(piece)
                                        if len(chunks) > OUTPUT_LIMIT:
                                            launch_error = "output_too_large"
                                            sel.unregister(stdout_fd)
                                            if stdin_fd in sel.get_map():
                                                sel.unregister(stdin_fd)
                                            break
                                if launch_error:
                                    break
                        raw_out = bytes(chunks)
                        if not timed_out and not launch_error:
                            wait_left = max(0.0, deadline - time.monotonic())
                            child.wait(timeout=wait_left)
                    else:
                        raw_out, _ = child.communicate(FIXED_PROBE_INPUT, timeout=timeout_seconds)
                        if len(raw_out) > OUTPUT_LIMIT:
                            launch_error = "output_too_large"
                    exit_code = child.returncode if child.returncode is not None else 1
                except subprocess.TimeoutExpired:
                    timed_out = True
                except OSError:
                    launch_error = "exchange_failed"
    finally:
        pg_ok, pg_reason = _cleanup_process_group(child, killpg_fn=killpg_fn)
        wd_ok, wd_reason = _remove_workdir(workdir)
        if not pg_ok:
            cleanup_ok = False
            cleanup_reason = pg_reason
        elif not wd_ok:
            cleanup_ok = False
            cleanup_reason = wd_reason

    elapsed_total = max(0, int((time.monotonic() - t_start) * 1000))

    if timed_out:
        stage_results = [
            StageResult(stage="launch", status="ok", reason="", elapsed_ms=0),
            StageResult(stage="deps", status="skipped", reason="", elapsed_ms=0),
            StageResult(stage="device", status="skipped", reason="", elapsed_ms=0),
            StageResult(stage="compile", status="failed", reason="timeout", elapsed_ms=elapsed_total),
            StageResult(stage="workdir", status="skipped", reason="", elapsed_ms=0),
            StageResult(stage="cleanup", status="ok" if cleanup_ok else "failed", reason=cleanup_reason, elapsed_ms=0),
        ]
        overall_reason = "timeout" if cleanup_ok else cleanup_reason
        return ProbeResult(
            candidate_id=candidate.candidate_id,
            runtime=candidate.runtime,
            macos_version=mac_ver,
            arch=cpu_arch,
            overall_status="failed",
            reason=overall_reason,
            stages=tuple(stage_results),
            cleanup_verified=cleanup_ok,
            measured=measured,
        )

    if launch_error:
        stage_results = [
            StageResult(stage="launch", status="failed", reason=launch_error, elapsed_ms=elapsed_total),
            *(_skipped_stages(1)[:-1]),
            StageResult(stage="cleanup", status="ok" if cleanup_ok else "failed", reason=cleanup_reason, elapsed_ms=0),
        ]
        return ProbeResult(
            candidate_id=candidate.candidate_id,
            runtime=candidate.runtime,
            macos_version=mac_ver,
            arch=cpu_arch,
            overall_status="failed",
            reason=launch_error,
            stages=tuple(stage_results),
            cleanup_verified=cleanup_ok,
            measured=measured,
        )

    parsed = _parse_stage_payload(raw_out)
    if parsed is None:
        stage_results = [
            StageResult(stage="launch", status="failed", reason="invalid_probe_output", elapsed_ms=elapsed_total),
            *(_skipped_stages(1)[:-1]),
            StageResult(stage="cleanup", status="ok" if cleanup_ok else "failed", reason=cleanup_reason, elapsed_ms=0),
        ]
        return ProbeResult(
            candidate_id=candidate.candidate_id,
            runtime=candidate.runtime,
            macos_version=mac_ver,
            arch=cpu_arch,
            overall_status="failed",
            reason="invalid_probe_output",
            stages=tuple(stage_results),
            cleanup_verified=cleanup_ok,
            measured=measured,
        )

    ordered = [parsed[s] for s in STAGES[:-1]]
    ordered.append(
        StageResult(stage="cleanup", status="ok" if cleanup_ok else "failed", reason=cleanup_reason, elapsed_ms=0)
    )
    failed_stage = next((s for s in ordered if s.status != "ok"), None)
    # 注入スタブ（runner / popen_factory / platform / sandbox_path のいずれか）は実測扱いにしない。
    effective_measured = (
        bool(measured)
        and runner is None
        and popen_factory is None
        and platform is None
        and sandbox_path is None
    )
    if failed_stage is not None:
        overall_status = "failed"
        overall_reason = failed_stage.reason or f"{failed_stage.stage}_failed"
    elif exit_code != 0:
        overall_status = "failed"
        overall_reason = "nonzero_exit"
    elif effective_measured:
        overall_status = STATUS_VERIFIED
        overall_reason = ""
    else:
        overall_status = STATUS_UNVERIFIED
        overall_reason = "unmeasured_stub"

    return ProbeResult(
        candidate_id=candidate.candidate_id,
        runtime=candidate.runtime,
        macos_version=mac_ver,
        arch=cpu_arch,
        overall_status=overall_status,
        reason=overall_reason,
        stages=tuple(ordered),
        cleanup_verified=cleanup_ok,
        measured=effective_measured,
    )
