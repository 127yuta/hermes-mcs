"""訪問録音の各工程を隔離し、終了と作業領域の解放を確認する。

既存 homecare_transcription_engine の v1 Protocol.digest / validate はそのまま保持し、
音声プロトコル v3 で v2 構成の認識（asr）・単語時刻（align）・話者分離（diarize）を 16kHz mono s16le の
半開区間 [start_sample, end_sample) で厳密に検証する。どの工程にも、承認済み構成の設定を
標準入力の先頭のヘッダーで渡す（encode_stage_header）。60 分 PCM を工程ごとに複製せず
チャンク読取りで供給し、stderr 遮断・出力上限・実体再照合・子孫プロセス群解放確認を強制する。
"""
from __future__ import annotations

import atexit
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time

import homecare_audio_probe as audio_probe
import homecare_transcription_engine as engine
from mcs_util import payload_hash, strict_json

SAMPLE_RATE = 16000
SAMPLE_BYTES = 2
PCM_FORMAT = "s16le/16000/1"
MAX_DURATION_SECONDS = 60 * 60
MAX_SAMPLES = MAX_DURATION_SECONDS * SAMPLE_RATE
MAX_INPUT_BYTES = MAX_SAMPLES * SAMPLE_BYTES
DEFAULT_PCM_CHUNK_BYTES = 64 * 1024

STAGES = ("asr", "align", "diarize")
MAX_SPEAKER_CANDIDATES = 8
ALIGN_STATUSES = frozenset({"aligned", "unaligned"})
ANONYMOUS_SPEAKER_RE = re.compile(r"^(?:SPEAKER_[0-9]{2,4}|spk_[0-9]{1,4}|S[0-9]{1,4})$")
_HEX64_RE = re.compile(r"^[a-f0-9]{64}$")
_DEVICE_RE = re.compile(r"^[A-Za-z0-9._:/-]{1,64}$")

# 全体上限は既存 v1 (2 MiB / 1,800 秒) を無条件に工程数倍 (6 MiB / 5,400 秒) にしない。
TOTAL_TIMEOUT = engine.TIMEOUT
TOTAL_OUTPUT_LIMIT = 4 * 1024 * 1024

# 時刻補正（align）へ 1 回に渡す音声の上限（前後の余白込み）と余白。評価と本番が同じ値で分割する。
ALIGN_WINDOW_MAX_SAMPLES = 300 * SAMPLE_RATE
ALIGN_PAD_SAMPLES = SAMPLE_RATE // 4
LANGUAGE = "ja"

# 登録済み構成のコマンドは、子ごとに作業領域を確保してから組み立てる。
StageCommand = list[str] | Callable[[Path], list[str]]


@dataclass(frozen=True)
class StageLimit:
    """1 工程あたりの実行時間・標準出力バイト数・件数の上限。"""

    timeout_s: int
    output_limit_bytes: int
    max_rows: int


STAGE_LIMITS: dict[str, StageLimit] = {
    "asr": StageLimit(timeout_s=1200, output_limit_bytes=2 * 1024 * 1024, max_rows=20000),
    "align": StageLimit(timeout_s=450, output_limit_bytes=2 * 1024 * 1024, max_rows=100000),
    "diarize": StageLimit(timeout_s=450, output_limit_bytes=1 * 1024 * 1024, max_rows=20000),
}

# 既存 v1 契約の参照（homecare_transcription_engine 自体は変更しない）。
v1_digest = engine.Protocol.digest
v1_validate = engine.validate

ISOLATION_ERROR_CODES = frozenset({
    "audio_release_pending",
    "audio_stage_busy",
    "audio_entity_changed",
    "audio_output_limit_exceeded",
    "audio_stage_failed",
    "audio_stage_eof",
    "audio_deadline_exceeded",
    "audio_cancelled",
})

_ISOLATION_MESSAGES = {
    "audio_release_pending": "前の音声処理の終了または一時データの解放を確認できないため保留しました",
    "audio_stage_busy": "別の音声処理が実行中のため起動できません",
    "audio_entity_changed": "承認済みの音声処理ファイルが変わったため中止しました",
    "audio_output_limit_exceeded": "音声処理の出力が上限を超えたため中止しました",
    "audio_stage_failed": "音声処理の工程が異常終了しました",
    "audio_stage_eof": "音声処理の入出力が途中で閉じられました",
    "audio_deadline_exceeded": "音声処理が制限時間を超えたため中止しました",
    "audio_cancelled": "取消条件により音声処理を中止しました",
}


class AudioIsolationError(RuntimeError):
    """内容・パス・個人情報を一切含まない固定コードの隔離実行エラー。"""

    def __init__(self, code: str, *, stage: str | None = None):
        if code not in _ISOLATION_MESSAGES:
            code = "audio_stage_failed"
        super().__init__(f"{code}: {_ISOLATION_MESSAGES[code]}")
        self.code = code
        self.stage = stage


class AudioReleasePending(AudioIsolationError):
    """子プロセス群・パイプ・一時領域の解放が確認できず次工程の起動を禁止する保留エラー。"""

    def __init__(self, pending_reasons: tuple[str, ...] = (), *, stage: str | None = None):
        super().__init__("audio_release_pending", stage=stage)
        self.pending_reasons = tuple(pending_reasons)
        self.resolution = "wait_audio_release"


class AudioStageTimeout(TimeoutError):
    """制限時間超過または取消による中止（TimeoutError 互換かつ固定コード付き）。"""

    def __init__(self, code: str, *, stage: str | None = None):
        if code not in ("audio_deadline_exceeded", "audio_cancelled"):
            code = "audio_deadline_exceeded"
        super().__init__(f"{code}: {_ISOLATION_MESSAGES[code]}")
        self.code = code
        self.stage = stage


# 全工程の標準入力の先頭に置く 1 行。続けて設定ヘッダー（JSON 1 行）、残りが PCM。
STAGE_INPUT_MAGIC = b"MCSAUDIO3\n"


class ProtocolV3:
    """工程別隔離プロトコル v3 の固定ダイジェスト。v3 で構成の設定と時刻補正の分割条件を子へ渡す。"""

    VERSION = 3

    @staticmethod
    def digest(stages: tuple[str, ...] = STAGES) -> str:
        if not stages or any(s not in STAGE_LIMITS for s in stages) or len(set(stages)) != len(stages):
            raise ValueError("invalid_fields")
        return payload_hash({
            "version": ProtocolV3.VERSION,
            "pcm": PCM_FORMAT,
            "stages": list(stages),
            "stage_limits": {
                stage: {
                    "seconds": STAGE_LIMITS[stage].timeout_s,
                    "output": STAGE_LIMITS[stage].output_limit_bytes,
                    "max_rows": STAGE_LIMITS[stage].max_rows,
                }
                for stage in stages
            },
            "total_seconds": TOTAL_TIMEOUT,
            "total_output": TOTAL_OUTPUT_LIMIT,
            "isolation": "deny-default-v2",
            "workdir": "private-per-child-v1",
            "input": STAGE_INPUT_MAGIC.decode("ascii").strip(),
            "language": LANGUAGE,
            "align_window": {"max_samples": ALIGN_WINDOW_MAX_SAMPLES, "pad_samples": ALIGN_PAD_SAMPLES},
        })


@dataclass
class StageBudget:
    """1 件の録音で全工程が分け合う期限と出力の残り。評価と本番が同じ上限で動く。"""

    deadline: float
    output_left: int = TOTAL_OUTPUT_LIMIT

    @classmethod
    def start(cls, *, timeout_s: float = TOTAL_TIMEOUT, output_limit: int = TOTAL_OUTPUT_LIMIT) -> StageBudget:
        if timeout_s <= 0 or output_limit <= 0:
            raise ValueError("invalid_fields")
        return cls(deadline=time.monotonic() + timeout_s, output_left=output_limit)

    def limits(self, stage: str) -> tuple[float, int]:
        """工程の期限と出力上限を、全体の残りで切り詰めて返す。使い切っていれば起動させない。"""
        if self.output_left <= 0:
            raise AudioIsolationError("audio_output_limit_exceeded", stage=stage)
        now = time.monotonic()
        if now >= self.deadline:
            raise AudioStageTimeout("audio_deadline_exceeded", stage=stage)
        limit = STAGE_LIMITS[stage]
        return min(self.deadline, now + limit.timeout_s), min(limit.output_limit_bytes, self.output_left)

    def spend(self, stage: str, output_bytes: int) -> None:
        """受け取った出力をその場で計上する。工程が失敗しても残りは戻さない。"""
        self.output_left -= output_bytes
        if self.output_left < 0:
            raise AudioIsolationError("audio_output_limit_exceeded", stage=stage)
        self.check_deadline(stage)

    def check_deadline(self, stage: str) -> None:
        """出力の受信中と工程終了後に全体の期限を確かめる。"""
        if time.monotonic() >= self.deadline:
            raise AudioStageTimeout("audio_deadline_exceeded", stage=stage)


@dataclass
class StageProcessHandle:
    """1 工程の隔離子プロセスと解放対象の追跡情報。"""

    stage: str
    child: object
    pgid: int
    started_at: float | None = None
    temp_dir: Path | None = None
    pipes: tuple[object, ...] = ()


@dataclass(frozen=True)
class ReleaseReport:
    """工程終了後の解放確認結果。"""

    released: bool
    pending_reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class PipelineResult:
    """全工程を検証し終えた完了結果。部分結果は返さない。"""

    silent: bool
    stages: dict[str, list[dict]]
    total_output_bytes: int
    protocol_digest: str


# 1 プロセス内で同時に起動できる重い子は最大 1 本。親終了時は残存子孫を必ず回収する。
_ACTIVE_LOCK = threading.Lock()
_ACTIVE_HANDLE: StageProcessHandle | None = None
_UNRELEASED_HANDLES: list[StageProcessHandle] = []


def _is_int(value) -> bool:
    return type(value) is int


def _valid_samples(samples) -> bool:
    return _is_int(samples) and 1 <= samples <= MAX_SAMPLES


def validate_asr(rows, samples: int, *, allow_empty: bool = False) -> list[dict]:
    """v2 認識結果（asr）を検証する。単調非重複、非ゼロ PCM での空出力は拒否。"""
    if not _valid_samples(samples) or type(rows) is not list:
        raise ValueError("invalid_fields")
    if not rows:
        if allow_empty:
            return []
        raise ValueError("invalid_fields")
    if len(rows) > STAGE_LIMITS["asr"].max_rows:
        raise ValueError("invalid_fields")
    required = {"n", "start_sample", "end_sample", "text"}
    optional = {"device", "chunk_index"}
    allowed = required | optional
    prev_end = 0
    for index, row in enumerate(rows):
        if type(row) is not dict:
            raise ValueError("invalid_fields")
        keys = set(row.keys())
        if not (required <= keys <= allowed):
            raise ValueError("invalid_fields")
        if (not _is_int(row["n"]) or row["n"] != index
                or not _is_int(row["start_sample"]) or not _is_int(row["end_sample"])
                or not (prev_end <= row["start_sample"] < row["end_sample"] <= samples)):
            raise ValueError("invalid_fields")
        text = row["text"]
        if type(text) is not str or not text.strip() or "\x00" in text:
            raise ValueError("invalid_fields")
        if "device" in row:
            device = row["device"]
            if type(device) is not str or not _DEVICE_RE.fullmatch(device):
                raise ValueError("invalid_fields")
        if "chunk_index" in row:
            chunk_index = row["chunk_index"]
            if not _is_int(chunk_index) or chunk_index < 0:
                raise ValueError("invalid_fields")
        prev_end = row["end_sample"]
    return rows


def validate_align(rows, samples: int, *, asr_rows: list[dict] | None = None,
                   requested_tokens: list[dict] | None = None,
                   allow_empty: bool = False) -> list[dict]:
    """v2 単語時刻（align）を検証する。aligned は単調非重複、unaligned の時刻偽装は拒否。"""
    if not _valid_samples(samples) or type(rows) is not list:
        raise ValueError("invalid_fields")
    if not rows:
        if allow_empty:
            return []
        raise ValueError("invalid_fields")
    if len(rows) > STAGE_LIMITS["align"].max_rows:
        raise ValueError("invalid_fields")
    expected_keys = {"word_index", "segment_n", "char_start", "char_end",
                     "start_sample", "end_sample", "status"}
    requested = None if requested_tokens is None else {
        (token["segment_n"], token["char_start"], token["char_end"]) for token in requested_tokens
    }
    prev_aligned_end = 0
    prev_segment_n = -1
    prev_char_end = 0
    for index, row in enumerate(rows):
        if type(row) is not dict or row.keys() != expected_keys:
            raise ValueError("invalid_fields")
        if (not _is_int(row["word_index"]) or row["word_index"] != index
                or not _is_int(row["segment_n"]) or row["segment_n"] < 0
                or not _is_int(row["char_start"]) or not _is_int(row["char_end"])
                or not (0 <= row["char_start"] < row["char_end"])):
            raise ValueError("invalid_fields")
        seg_n = row["segment_n"]
        if requested is not None and (seg_n, row["char_start"], row["char_end"]) not in requested:
            raise ValueError("invalid_fields")
        if seg_n < prev_segment_n:
            raise ValueError("invalid_fields")
        if seg_n == prev_segment_n and row["char_start"] < prev_char_end:
            raise ValueError("invalid_fields")
        if asr_rows is not None:
            if seg_n >= len(asr_rows) or row["char_end"] > len(asr_rows[seg_n]["text"]):
                raise ValueError("invalid_fields")
        status = row["status"]
        if type(status) is not str or status not in ALIGN_STATUSES:
            raise ValueError("invalid_fields")
        start_s, end_s = row["start_sample"], row["end_sample"]
        if status == "unaligned":
            # unaligned なのに時刻を偽装している行は必ず拒否する。
            if start_s is not None or end_s is not None:
                raise ValueError("invalid_fields")
        else:
            if (not _is_int(start_s) or not _is_int(end_s)
                    or not (prev_aligned_end <= start_s < end_s <= samples)):
                raise ValueError("invalid_fields")
            prev_aligned_end = end_s
        prev_segment_n = seg_n
        prev_char_end = row["char_end"]
    return rows


def validate_diarize(rows, samples: int, *, allow_empty: bool = False) -> list[dict]:
    """v2 話者区間（diarize）を検証する。匿名 ID のみ許可し、重複区間はこの工程のみ許可。"""
    if not _valid_samples(samples) or type(rows) is not list:
        raise ValueError("invalid_fields")
    if not rows:
        if allow_empty:
            return []
        raise ValueError("invalid_fields")
    if len(rows) > STAGE_LIMITS["diarize"].max_rows:
        raise ValueError("invalid_fields")
    required = {"speaker_label", "start_sample", "end_sample"}
    optional = {"confidence"}
    allowed = required | optional
    prev_start = 0
    for row in rows:
        if type(row) is not dict:
            raise ValueError("invalid_fields")
        keys = set(row.keys())
        if not (required <= keys <= allowed):
            raise ValueError("invalid_fields")
        label = row["speaker_label"]
        if type(label) is not str or not ANONYMOUS_SPEAKER_RE.fullmatch(label):
            raise ValueError("invalid_fields")
        start_s, end_s = row["start_sample"], row["end_sample"]
        if (not _is_int(start_s) or not _is_int(end_s)
                or not (0 <= start_s < end_s <= samples)
                or start_s < prev_start):
            raise ValueError("invalid_fields")
        if "confidence" in row:
            conf = row["confidence"]
            if (type(conf) not in (int, float)
                    or not math.isfinite(conf)
                    or not (0.0 <= conf <= 1.0)):
                raise ValueError("invalid_fields")
        prev_start = start_s
    return rows


def validate_stage(stage: str, rows, samples: int, *,
                   asr_rows: list[dict] | None = None,
                   requested_tokens: list[dict] | None = None,
                   allow_empty: bool = False) -> list[dict]:
    """工程名に応じて v2 スキーマを検証する。"""
    if stage == "asr":
        return validate_asr(rows, samples, allow_empty=allow_empty)
    if stage == "align":
        return validate_align(rows, samples, asr_rows=asr_rows, requested_tokens=requested_tokens,
                              allow_empty=allow_empty)
    if stage == "diarize":
        return validate_diarize(rows, samples, allow_empty=allow_empty)
    raise ValueError("invalid_fields")


def iter_pcm_chunks(source, *, total_samples: int | None = None,
                    chunk_bytes: int = DEFAULT_PCM_CHUNK_BYTES,
                    read_samples: Callable[[int, int], bytes] | None = None) -> Iterator[memoryview | bytes]:
    """60 分 PCM を複製せずにチャンク単位で読み出すイテレータ。

    source は Path/str（ファイル）、bytes/bytearray/memoryview、バイナリストリーム、
    または read_samples コールバックとの組み合わせを受け付ける。
    """
    if not _is_int(chunk_bytes) or chunk_bytes <= 0 or chunk_bytes % SAMPLE_BYTES != 0:
        raise ValueError("invalid_fields")
    if total_samples is not None and not _valid_samples(total_samples):
        raise ValueError("invalid_fields")
    expected_bytes = None if total_samples is None else total_samples * SAMPLE_BYTES
    max_bytes = MAX_INPUT_BYTES if expected_bytes is None else min(MAX_INPUT_BYTES, expected_bytes)

    if read_samples is not None:
        if total_samples is None:
            raise ValueError("invalid_fields")
        chunk_samples = chunk_bytes // SAMPLE_BYTES
        offset_samples = 0
        while offset_samples < total_samples:
            count = min(chunk_samples, total_samples - offset_samples)
            block = read_samples(offset_samples, count)
            if not isinstance(block, (bytes, bytearray, memoryview)) or len(block) != count * SAMPLE_BYTES:
                raise ValueError("invalid_fields")
            yield memoryview(block)
            offset_samples += count
        return

    if isinstance(source, (bytes, bytearray, memoryview)):
        view = memoryview(source)
        length = len(view)
        if length == 0 or length % SAMPLE_BYTES != 0 or length > max_bytes:
            raise ValueError("invalid_fields")
        if expected_bytes is not None and length != expected_bytes:
            raise ValueError("invalid_fields")
        for offset in range(0, length, chunk_bytes):
            yield view[offset:offset + chunk_bytes]
        return

    if isinstance(source, (Path, str)):
        path = Path(source)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb", buffering=0) as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode)
                    or info.st_size == 0
                    or info.st_size % SAMPLE_BYTES != 0
                    or info.st_size > max_bytes
                    or (expected_bytes is not None and info.st_size != expected_bytes)):
                raise ValueError("invalid_fields")
            delivered = 0
            while True:
                block = stream.read(chunk_bytes)
                if not block:
                    break
                if len(block) % SAMPLE_BYTES != 0:
                    raise ValueError("invalid_fields")
                delivered += len(block)
                if delivered > max_bytes:
                    raise ValueError("invalid_fields")
                yield block
            if delivered == 0 or (expected_bytes is not None and delivered != expected_bytes):
                raise ValueError("invalid_fields")
        return

    if hasattr(source, "read"):
        if hasattr(source, "seekable") and source.seekable():
            source.seek(0)
        delivered = 0
        while True:
            block = source.read(chunk_bytes)
            if not block:
                break
            if not isinstance(block, (bytes, bytearray, memoryview)) or len(block) % SAMPLE_BYTES != 0:
                raise ValueError("invalid_fields")
            delivered += len(block)
            if delivered > max_bytes:
                raise ValueError("invalid_fields")
            yield memoryview(block)
        if delivered == 0 or (expected_bytes is not None and delivered != expected_bytes):
            raise ValueError("invalid_fields")
        return

    raise ValueError("invalid_fields")


def scan_pcm(source, *, total_samples: int | None = None,
             chunk_bytes: int = DEFAULT_PCM_CHUNK_BYTES,
             read_samples: Callable[[int, int], bytes] | None = None) -> tuple[int, bool]:
    """PCM を一括複製せずにサンプル数と非無音かどうかを走査する。"""
    total_bytes = 0
    nonzero = False
    for chunk in iter_pcm_chunks(source, total_samples=total_samples,
                                 chunk_bytes=chunk_bytes, read_samples=read_samples):
        total_bytes += len(chunk)
        if not nonzero and any(chunk):
            nonzero = True
    return total_bytes // SAMPLE_BYTES, nonzero


def span_has_nonzero(source, start_sample: int, end_sample: int, *,
                     total_samples: int | None = None,
                     chunk_bytes: int = DEFAULT_PCM_CHUNK_BYTES,
                     read_samples: Callable[[int, int], bytes] | None = None) -> bool:
    """指定半開区間 [start_sample, end_sample) に非ゼロの音声データが含まれるか検査する。"""
    if not (_is_int(start_sample) and _is_int(end_sample) and 0 <= start_sample < end_sample):
        raise ValueError("invalid_fields")
    if read_samples is not None:
        chunk_samples = max(1, chunk_bytes // SAMPLE_BYTES)
        pos = start_sample
        while pos < end_sample:
            count = min(chunk_samples, end_sample - pos)
            block = read_samples(pos, count)
            if any(block):
                return True
            pos += count
        return False
    if isinstance(source, (bytes, bytearray, memoryview)):
        view = memoryview(source)
        return any(view[start_sample * SAMPLE_BYTES:end_sample * SAMPLE_BYTES])
    if isinstance(source, (Path, str)):
        fd = os.open(Path(source), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            pos = start_sample * SAMPLE_BYTES
            end = end_sample * SAMPLE_BYTES
            while pos < end:
                block = os.pread(fd, min(chunk_bytes, end - pos), pos)
                if not block:
                    break
                if any(block):
                    return True
                pos += len(block)
            return False
        finally:
            os.close(fd)
    # 汎用ストリームはチャンク走査で対象区間のみ確認する。
    target_start = start_sample * SAMPLE_BYTES
    target_end = end_sample * SAMPLE_BYTES
    cursor = 0
    for chunk in iter_pcm_chunks(source, total_samples=total_samples, chunk_bytes=chunk_bytes):
        chunk_end = cursor + len(chunk)
        if chunk_end > target_start and cursor < target_end:
            lo = max(0, target_start - cursor)
            hi = min(len(chunk), target_end - cursor)
            if any(chunk[lo:hi]):
                return True
        cursor = chunk_end
        if cursor >= target_end:
            break
    return False


def verify_stage_artifact(folder: Path, stage: str, manifest: dict[str, str]) -> tuple[Path, Path]:
    """工程起動直前に実行物とモデルの所有者・権限・SHA-256 を実体照合する。"""
    if (stage not in STAGE_LIMITS or type(manifest) is not dict
            or manifest.keys() != {"engine", "model"}
            or any(type(v) is not str or not _HEX64_RE.fullmatch(v) for v in manifest.values())):
        raise AudioIsolationError("audio_entity_changed", stage=stage)
    try:
        resolved = Path(folder).resolve()
        info = os.stat(folder, follow_symlinks=False)
        if (resolved != Path(folder)
                or not stat.S_ISDIR(info.st_mode)
                or info.st_mode & 0o077
                or info.st_uid != os.getuid()):
            raise AudioIsolationError("audio_entity_changed", stage=stage)
        paths: list[Path] = []
        for role in ("engine", "model"):
            candidate = resolved / f"{stage}_{role}"
            if not os.path.lexists(candidate):
                candidate = resolved / role
            fd = os.open(candidate, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                file_info = os.fstat(stream.fileno())
                if (not stat.S_ISREG(file_info.st_mode)
                        or file_info.st_uid != os.getuid()
                        or file_info.st_mode & 0o022
                        or hashlib.file_digest(stream, "sha256").hexdigest() != manifest[role]):
                    raise AudioIsolationError("audio_entity_changed", stage=stage)
            paths.append(candidate)
        return paths[0], paths[1]
    except AudioIsolationError:
        raise
    except OSError:
        raise AudioIsolationError("audio_entity_changed", stage=stage) from None


def stage_command(root: Path | str, stage: str, manifest: dict[str, str], *,
                  sandbox: str | None = None, platform: str | None = None) -> list[str]:
    """工程別の deny-default サンドボックス実行コマンドを構築する。"""
    target_platform = sys.platform if platform is None else platform
    sandbox_bin = engine.SANDBOX if sandbox is None else sandbox
    if stage not in STAGE_LIMITS or target_platform != "darwin" or not os.access(sandbox_bin, os.X_OK):
        raise ValueError("invalid_fields")
    folder = Path(root).resolve() / "data/homecare_transcription"
    engine_path, model_path = verify_stage_artifact(folder, stage, manifest)
    engine_str, model_str = str(engine_path), str(model_path)
    profile = (
        '(version 1)(deny default)(deny network*)'
        f'{audio_probe.ROOT_DIRECTORY_READ_RULE}'
        '(allow file-read* (subpath "/System/Library") (subpath "/usr/lib")'
        f' (literal {json.dumps(engine_str, ensure_ascii=False)})'
        f' (literal {json.dumps(model_str, ensure_ascii=False)}))'
        f'(allow process-exec (literal {json.dumps(engine_str, ensure_ascii=False)}))'
        '(allow sysctl-read)'
    )
    return [sandbox_bin, "-p", profile, engine_str, model_str, *stage_arguments(stage)]


def stage_arguments(stage: str) -> list[str]:
    """実行物へ渡す引数。版を引数でも示し、設定ヘッダーを知らない古い実行物に音声として読ませない。"""
    return ["--protocol", str(ProtocolV3.VERSION), "--stage", stage]


def _default_group_alive(pgid: int) -> bool:
    if not _is_int(pgid) or pgid <= 0:
        return False
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _default_started_at(pid: int) -> float | None:
    if not _is_int(pid) or pid <= 0:
        return None
    try:
        result = subprocess.run(
            ["/usr/bin/env", "LC_ALL=C", "TZ=UTC", "/bin/ps", "-o", "lstart=", "-p", str(pid)],
            capture_output=True, text=True, timeout=1.0, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    raw = result.stdout.strip()
    if not raw:
        return None
    try:
        import calendar
        return float(calendar.timegm(time.strptime(raw, "%a %b %d %H:%M:%S %Y")))
    except ValueError:
        return None


def terminate_stage_process(handle: StageProcessHandle, *, wait_timeout_s: float = 3.0) -> None:
    """子プロセス・子孫プロセス群・パイプ・一時ディレクトリを確実に終了・解放する。"""
    for pipe in handle.pipes:
        if pipe is not None:
            with suppress(OSError, ValueError):
                pipe.close()
    child = handle.child
    if child is not None:
        for attr in ("stdin", "stdout"):
            pipe = getattr(child, attr, None)
            if pipe is not None:
                with suppress(OSError, ValueError):
                    pipe.close()
        if handle.pgid > 0:
            with suppress(ProcessLookupError, PermissionError, OSError):
                os.killpg(handle.pgid, signal.SIGKILL)
        if getattr(child, "returncode", None) is None:
            with suppress(subprocess.TimeoutExpired, OSError):
                child.wait(timeout=wait_timeout_s)
            if getattr(child, "returncode", None) is None and handle.pgid > 0:
                with suppress(ProcessLookupError, PermissionError, OSError):
                    os.killpg(handle.pgid, signal.SIGKILL)
                with suppress(subprocess.TimeoutExpired, OSError):
                    child.wait(timeout=min(1.0, wait_timeout_s))
    if handle.temp_dir is not None:
        with suppress(OSError):
            if os.path.lexists(handle.temp_dir):
                shutil.rmtree(handle.temp_dir, ignore_errors=False)


def verify_released(handle: StageProcessHandle, *,
                    poll_timeout_s: float = 0.5,
                    poll_interval_s: float = 0.05,
                    group_alive: Callable[[int], bool] | None = None,
                    started_at_fn: Callable[[int], float | None] | None = None) -> ReleaseReport:
    """子プロセス群・パイプ・一時データが完全に解放されたことを検証する。"""
    check_alive = _default_group_alive if group_alive is None else group_alive
    check_started = _default_started_at if started_at_fn is None else started_at_fn
    deadline = time.monotonic() + max(0.0, poll_timeout_s)
    reasons: list[str] = []

    while True:
        reasons = []
        child = handle.child
        if child is not None and getattr(child, "returncode", None) is None:
            reasons.append("child_not_reaped")
        for pipe in handle.pipes:
            if pipe is not None and not getattr(pipe, "closed", True):
                reasons.append("pipe_open")
                break
        if child is not None and "pipe_open" not in reasons:
            for attr in ("stdin", "stdout"):
                pipe = getattr(child, attr, None)
                if pipe is not None and not getattr(pipe, "closed", True):
                    reasons.append("pipe_open")
                    break
        if handle.pgid > 0:
            alive = False
            try:
                alive = bool(check_alive(handle.pgid))
            except OSError:
                alive = True
            if alive and handle.started_at is not None:
                current_start = check_started(handle.pgid)
                if current_start is not None and current_start != handle.started_at:
                    alive = False
            if alive:
                reasons.append("process_group_alive")
        if handle.temp_dir is not None and os.path.lexists(handle.temp_dir):
            reasons.append("temp_dir_remaining")
        if not reasons or time.monotonic() >= deadline:
            break
        time.sleep(min(poll_interval_s, max(0.0, deadline - time.monotonic())))

    return ReleaseReport(released=not reasons, pending_reasons=tuple(reasons))


def _cleanup_active_children() -> None:
    """親プロセス終了時に残存する隔離子プロセス群をすべて終了する。"""
    with _ACTIVE_LOCK:
        handles = list(_UNRELEASED_HANDLES)
        if _ACTIVE_HANDLE is not None:
            handles.append(_ACTIVE_HANDLE)
        _UNRELEASED_HANDLES.clear()
    for handle in handles:
        with suppress(Exception):
            terminate_stage_process(handle, wait_timeout_s=1.0)


atexit.register(_cleanup_active_children)


def clear_unreleased_handles(*, force: bool = False,
                             group_alive: Callable[[int], bool] | None = None,
                             started_at_fn: Callable[[int], float | None] | None = None) -> ReleaseReport:
    """保留中の未解放ハンドルを再確認し、解放済みなら解除する。"""
    with _ACTIVE_LOCK:
        remaining: list[StageProcessHandle] = []
        pending_reasons: list[str] = []
        for handle in _UNRELEASED_HANDLES:
            if force:
                terminate_stage_process(handle, wait_timeout_s=1.0)
            report = verify_released(handle, poll_timeout_s=0.0,
                                     group_alive=group_alive, started_at_fn=started_at_fn)
            if not report.released:
                remaining.append(handle)
                pending_reasons.extend(report.pending_reasons)
        _UNRELEASED_HANDLES[:] = remaining
        return ReleaseReport(released=not remaining, pending_reasons=tuple(dict.fromkeys(pending_reasons)))


@contextmanager
def _single_heavy_child_slot(stage: str, *, process_lock_path: Path | str | None = None,
                             group_alive: Callable[[int], bool] | None = None,
                             started_at_fn: Callable[[int], float | None] | None = None):
    """同時に実行できる重い子プロセスを 1 本までに制限する。"""
    global _ACTIVE_HANDLE
    lock_fd = None
    if process_lock_path is not None:
        lock_path = Path(process_lock_path)
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(lock_fd)
            raise AudioIsolationError("audio_stage_busy", stage=stage) from None
        except BaseException:
            os.close(lock_fd)
            raise

    acquired = False
    try:
        with _ACTIVE_LOCK:
            if _ACTIVE_HANDLE is not None:
                raise AudioIsolationError("audio_stage_busy", stage=stage)
            if _UNRELEASED_HANDLES:
                # 直前に未解放だったハンドルが残っていれば再確認し、まだ未解放なら即保留する。
                remaining: list[StageProcessHandle] = []
                reasons: list[str] = []
                for prior in _UNRELEASED_HANDLES:
                    rep = verify_released(prior, poll_timeout_s=0.0,
                                          group_alive=group_alive, started_at_fn=started_at_fn)
                    if not rep.released:
                        remaining.append(prior)
                        reasons.extend(rep.pending_reasons)
                _UNRELEASED_HANDLES[:] = remaining
                if remaining:
                    raise AudioReleasePending(tuple(dict.fromkeys(reasons)), stage=stage)
            acquired = True
            _ACTIVE_HANDLE = StageProcessHandle(stage=stage, child=None, pgid=0)
        yield
    finally:
        if acquired:
            with _ACTIVE_LOCK:
                _ACTIVE_HANDLE = None
        if lock_fd is not None:
            with suppress(OSError):
                os.close(lock_fd)


def encode_stage_header(stage: str, total_samples: int, settings: dict, *,
                        asr_rows: list[dict] | None = None,
                        align_input: dict | None = None) -> bytes:
    """子プロセスへ渡す設定ヘッダーを符号化する。align では発言・分割位置・時刻を求める語も渡す。"""
    payload: dict = {
        "protocol": ProtocolV3.VERSION,
        "stage": stage,
        "pcm": PCM_FORMAT,
        "total_samples": int(total_samples),
        "settings": settings,
    }
    if stage == "align":
        payload["segments"] = [
            {key: row[key] for key in ("n", "start_sample", "end_sample", "text")}
            for row in asr_rows or ()
        ]
        payload.update(align_input or {})
    body = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return STAGE_INPUT_MAGIC + body.encode("utf-8") + b"\n"


def _iter_stage_stdin(stage: str, pcm_source, *, total_samples: int, chunk_bytes: int,
                      read_samples: Callable[[int, int], bytes] | None,
                      asr_rows: list[dict] | None,
                      settings: dict,
                      align_input: dict | None) -> Iterator[memoryview | bytes]:
    yield encode_stage_header(stage, total_samples, settings, asr_rows=asr_rows, align_input=align_input)
    yield from iter_pcm_chunks(
        pcm_source,
        total_samples=total_samples,
        chunk_bytes=chunk_bytes,
        read_samples=read_samples,
    )


def _exchange_stream(stage: str, child, chunks: Iterator[memoryview | bytes],
                     deadline: float, current: Callable[[], bool],
                     output_limit: int, *, budget: StageBudget | None = None,
                     check_interval_s: float = 0.25) -> tuple[object, int]:
    """非ブロッキング双方向パイプで PCM チャンクを送り、stdout を上限付きで受け取る。"""
    output = bytearray()
    next_check = 0.0
    current_view: memoryview | None = None
    stdin_exhausted = False
    stdin_closed_early = False

    def next_chunk() -> memoryview | None:
        nonlocal stdin_exhausted
        try:
            piece = next(chunks)
            return memoryview(piece)
        except StopIteration:
            stdin_exhausted = True
            return None

    current_view = next_chunk()

    with selectors.DefaultSelector() as selector:
        for pipe, event in ((child.stdin, selectors.EVENT_WRITE), (child.stdout, selectors.EVENT_READ)):
            os.set_blocking(pipe.fileno(), False)
            selector.register(pipe, event)
        if current_view is None:
            selector.unregister(child.stdin)
            child.stdin.close()

        while selector.get_map() or child.poll() is None:
            now = time.monotonic()
            if now >= deadline:
                raise AudioStageTimeout("audio_deadline_exceeded", stage=stage)
            if now >= next_check:
                if not current():
                    raise AudioStageTimeout("audio_cancelled", stage=stage)
                next_check = now + check_interval_s
            wait_s = min(check_interval_s, max(0.0, deadline - now))
            if not selector.get_map():
                time.sleep(min(0.01, wait_s))
                continue
            for key, _ in selector.select(wait_s):
                if key.fileobj is child.stdin:
                    try:
                        if current_view is not None and len(current_view) > 0:
                            written = os.write(key.fd, current_view[:65536])
                            if written > 0:
                                current_view = current_view[written:]
                        if current_view is None or len(current_view) == 0:
                            current_view = next_chunk()
                            if current_view is None:
                                selector.unregister(child.stdin)
                                child.stdin.close()
                    except BlockingIOError:
                        continue
                    except (BrokenPipeError, OSError):
                        stdin_closed_early = not stdin_exhausted or bool(current_view)
                        with suppress(KeyError, ValueError):
                            selector.unregister(child.stdin)
                        with suppress(OSError):
                            child.stdin.close()
                        if stdin_closed_early:
                            raise AudioIsolationError("audio_stage_eof", stage=stage) from None
                else:
                    try:
                        block = os.read(key.fd, min(65536, output_limit - len(output) + 1))
                    except BlockingIOError:
                        continue
                    except OSError:
                        block = b""
                    if not block:
                        with suppress(KeyError, ValueError):
                            selector.unregister(child.stdout)
                        continue
                    if budget is not None:
                        budget.spend(stage, len(block))
                    output.extend(block)
                    if len(output) > output_limit:
                        raise AudioIsolationError("audio_output_limit_exceeded", stage=stage)

    if time.monotonic() >= deadline:
        raise AudioStageTimeout("audio_deadline_exceeded", stage=stage)
    if not current():
        raise AudioStageTimeout("audio_cancelled", stage=stage)
    if stdin_closed_early:
        raise AudioIsolationError("audio_stage_eof", stage=stage)
    if child.returncode != 0:
        raise AudioIsolationError("audio_stage_failed", stage=stage)
    try:
        parsed = strict_json(output.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise AudioIsolationError("audio_stage_eof", stage=stage) from None
    return parsed, len(output)


def run_stage(stage: str, pcm_source, total_samples: int, argv: StageCommand, *,
              deadline: float,
              current: Callable[[], bool],
              launch_guard: Callable,
              verify_entity: Callable[[str], None] | None = None,
              output_limit: int | None = None,
              budget: StageBudget | None = None,
              chunk_bytes: int = DEFAULT_PCM_CHUNK_BYTES,
              read_samples: Callable[[int, int], bytes] | None = None,
              asr_rows: list[dict] | None = None,
              settings: dict | None = None,
              align_input: dict | None = None,
              allow_empty: bool = False,
              on_child: Callable[[int | None], None] | None = None,
              temp_root: Path | str | None = None,
              check_interval_s: float = 0.25,
              db=None,
              release_poll_timeout_s: float = 0.5,
              group_alive: Callable[[int], bool] | None = None,
              started_at_fn: Callable[[int], float | None] | None = None,
              process_lock_path: Path | str | None = None) -> tuple[list[dict], int]:
    """単一工程を隔離子プロセスで実行し、検証・解放確認まで完結させる。

    ``on_child`` には、起動した子のプロセスグループ番号と、解放を確かめた後の None を知らせる。
    親が強制終了されても、次の起動で残った子を見つけられるように記録するために使う。
    """
    global _ACTIVE_HANDLE
    if stage not in STAGE_LIMITS or not _valid_samples(total_samples):
        raise ValueError("invalid_fields")
    if stage == "align" and total_samples > ALIGN_WINDOW_MAX_SAMPLES:
        # 5 分を超える音声は、呼び出し元（homecare_audio_asr.run_forced_alignment）が分割して渡す。
        raise ValueError("invalid_fields")
    limit = STAGE_LIMITS[stage]
    effective_output_limit = limit.output_limit_bytes if output_limit is None else min(
        limit.output_limit_bytes, output_limit)
    if budget is not None:
        effective_output_limit = min(effective_output_limit, budget.output_left)
        deadline = min(deadline, budget.deadline)
    if effective_output_limit <= 0:
        raise AudioIsolationError("audio_output_limit_exceeded", stage=stage)
    stage_deadline = min(deadline, time.monotonic() + limit.timeout_s)
    if time.monotonic() >= stage_deadline:
        raise AudioStageTimeout("audio_deadline_exceeded", stage=stage)
    if not current():
        raise AudioStageTimeout("audio_cancelled", stage=stage)

    with _single_heavy_child_slot(stage, process_lock_path=process_lock_path,
                                  group_alive=group_alive, started_at_fn=started_at_fn):
        # 起動直前に実体ハッシュと取消条件を再照合する。
        if verify_entity is not None:
            verify_entity(stage)
        if not current():
            raise AudioStageTimeout("audio_cancelled", stage=stage)
        if time.monotonic() >= stage_deadline:
            raise AudioStageTimeout("audio_deadline_exceeded", stage=stage)

        handle = StageProcessHandle(stage=stage, child=None, pgid=0)
        primary_error: BaseException | None = None
        rows: list[dict] = []
        out_bytes = 0
        try:
            if temp_root is not None or callable(argv):
                # 切替前の合成音声検査にはジョブの親ディレクトリがない。
                parent = Path(temp_root) if temp_root is not None else Path(tempfile.gettempdir())
                parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                handle.temp_dir = Path(tempfile.mkdtemp(prefix=f"audio_{stage}_", dir=parent.resolve()))
                os.chmod(handle.temp_dir, 0o700)
            env = {}
            if callable(argv):
                assert handle.temp_dir is not None
                env = audio_probe.sandbox_env(handle.temp_dir)
                argv = argv(handle.temp_dir)
            with launch_guard():
                if not current():
                    raise AudioStageTimeout("audio_cancelled", stage=stage)
                if time.monotonic() >= stage_deadline:
                    raise AudioStageTimeout("audio_deadline_exceeded", stage=stage)
                child = subprocess.Popen(
                    argv,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    cwd="/",
                    env=env,
                    close_fds=True,
                    start_new_session=True,
                    bufsize=0,
                )
                pgid = getattr(child, "pid", 0) or 0
                handle = StageProcessHandle(
                    stage=stage,
                    child=child,
                    pgid=pgid,
                    started_at=None,
                    temp_dir=handle.temp_dir,
                    pipes=(child.stdin, child.stdout),
                )
                with _ACTIVE_LOCK:
                    _ACTIVE_HANDLE = handle
                handle.started_at = (started_at_fn or _default_started_at)(pgid) if pgid > 0 else None

            if on_child is not None and handle.pgid > 0:
                on_child(handle.pgid)

            # 子実行中に DB トランザクションを握り続けていないことを保証する。
            if db is not None and getattr(db, "in_transaction", False):
                raise RuntimeError("child_inside_db_transaction")

            chunks = _iter_stage_stdin(
                stage, pcm_source, total_samples=total_samples,
                chunk_bytes=chunk_bytes, read_samples=read_samples,
                asr_rows=asr_rows, settings=settings or {}, align_input=align_input,
            )
            parsed, out_bytes = _exchange_stream(
                stage, handle.child, chunks, stage_deadline, current,
                effective_output_limit, budget=budget, check_interval_s=check_interval_s,
            )
            rows = validate_stage(
                stage, parsed, total_samples, asr_rows=asr_rows, allow_empty=allow_empty,
                requested_tokens=align_input.get("tokens", []) if align_input is not None else None,
            )
            if stage == "asr":
                for row in rows:
                    if not span_has_nonzero(pcm_source, row["start_sample"], row["end_sample"],
                                            total_samples=total_samples, chunk_bytes=chunk_bytes,
                                            read_samples=read_samples):
                        raise ValueError("invalid_fields")
        except BaseException as exc:
            primary_error = exc
            raise
        finally:
            terminate_stage_process(handle)
            report = verify_released(
                handle,
                poll_timeout_s=release_poll_timeout_s,
                group_alive=group_alive,
                started_at_fn=started_at_fn,
            )
            if not report.released:
                with _ACTIVE_LOCK:
                    _UNRELEASED_HANDLES.append(handle)
                if primary_error is None:
                    raise AudioReleasePending(report.pending_reasons, stage=stage)
            elif on_child is not None and handle.pgid > 0:
                # 知らせに失敗しても番号が残るだけで、復帰確認は「まだ残っている」側に倒れる。
                with suppress(Exception):
                    on_child(None)
        return rows, out_bytes


def run_pipeline(stages: tuple[str, ...] | list[str],
                 pcm_source,
                 total_samples: int,
                 *,
                 command_for_stage: Callable[[str], StageCommand],
                 current: Callable[[], bool],
                 launch_guard: Callable,
                 verify_entity: Callable[[str], None] | None = None,
                 total_timeout: float = TOTAL_TIMEOUT,
                 total_output_limit: int = TOTAL_OUTPUT_LIMIT,
                 chunk_bytes: int = DEFAULT_PCM_CHUNK_BYTES,
                 read_samples: Callable[[int, int], bytes] | None = None,
                 temp_root: Path | str | None = None,
                 check_interval_s: float = 0.25,
                 db=None,
                 release_poll_timeout_s: float = 0.5,
                 group_alive: Callable[[int], bool] | None = None,
                 started_at_fn: Callable[[int], float | None] | None = None,
                 process_lock_path: Path | str | None = None) -> PipelineResult:
    """v2 複数工程を直列に隔離実行する。部分結果では絶対に成功させない。"""
    stage_tuple = tuple(stages)
    if (not stage_tuple
            or any(s not in STAGE_LIMITS for s in stage_tuple)
            or len(set(stage_tuple)) != len(stage_tuple)
            or not _valid_samples(total_samples)):
        raise ValueError("invalid_fields")

    digest = ProtocolV3.digest(stage_tuple)
    budget = StageBudget.start(timeout_s=total_timeout, output_limit=total_output_limit)
    if not current():
        raise AudioStageTimeout("audio_cancelled")

    # 無音 PCM はチャンク走査のみで検出し、重い子プロセスを起動しない。
    scanned_samples, nonzero = scan_pcm(
        pcm_source, total_samples=total_samples,
        chunk_bytes=chunk_bytes, read_samples=read_samples,
    )
    if scanned_samples != total_samples:
        raise ValueError("invalid_fields")
    if not nonzero:
        return PipelineResult(silent=True, stages={s: [] for s in stage_tuple},
                              total_output_bytes=0, protocol_digest=digest)

    completed: dict[str, list[dict]] = {}

    for stage in stage_tuple:
        if not current():
            raise AudioStageTimeout("audio_cancelled", stage=stage)
        stage_deadline, stage_output = budget.limits(stage)
        argv = command_for_stage(stage)
        rows, _ = run_stage(
            stage,
            pcm_source,
            total_samples,
            argv,
            deadline=stage_deadline,
            current=current,
            launch_guard=launch_guard,
            verify_entity=verify_entity,
            output_limit=stage_output,
            budget=budget,
            chunk_bytes=chunk_bytes,
            read_samples=read_samples,
            asr_rows=completed.get("asr"),
            temp_root=temp_root,
            check_interval_s=check_interval_s,
            db=db,
            release_poll_timeout_s=release_poll_timeout_s,
            group_alive=group_alive,
            started_at_fn=started_at_fn,
            process_lock_path=process_lock_path,
        )
        budget.check_deadline(stage)
        completed[stage] = rows

    # 全工程が揃い、かつ最終時点でも取消されていない場合のみ成功を返す。
    if not current():
        raise AudioStageTimeout("audio_cancelled")
    return PipelineResult(
        silent=False,
        stages=completed,
        total_output_bytes=total_output_limit - budget.output_left,
        protocol_digest=digest,
    )
