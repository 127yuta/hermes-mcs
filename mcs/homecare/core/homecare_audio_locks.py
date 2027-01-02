"""訪問録音の重い処理とLLM比較・切替・OCR・更新復旧の競合を防ぐホスト排他制御を提供する。

既存ホスト排他（llm_operation）を一度だけ取得し、再入やロック順序違反を即座に拒否する。
Strata 未導入と admission 無効の 4 通りの組合せすべてで安全に動作し、保護不能なら
重い音声処理のみを機械可読コードで保留する。通常 LLM の最後の枠・手入力・録音停止・
同意取消・期限削除を妨げず、LLM の設定や restore 記録を自動生成・上書きしない。
"""
from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
import fcntl
import json
import math
import os
from pathlib import Path
import re
import secrets
import sqlite3
import subprocess
import sys
import threading
import time

import llm_admission
import llm_operation
import safe_io
import writer_lock

OPERATIONS = (
    "audio_job",
    "audio_compare",
    "audio_switch",
    "llm_normal",
    "llm_compare",
    "llm_switch",
    "ocr",
    "update_recover",
)
HEAVY_AUDIO_OPERATIONS = frozenset({"audio_job", "audio_compare", "audio_switch"})
EXEMPT_OPERATIONS = frozenset({
    "manual_input",
    "recording_stop",
    "consent_revoke",
    "retention_delete",
})

RELATION_ALLOW = "allow"
RELATION_DEFER_AUDIO = "defer_audio"
RELATION_EXCLUSIVE = "exclusive"
_VALID_RELATIONS = frozenset({RELATION_ALLOW, RELATION_DEFER_AUDIO, RELATION_EXCLUSIVE})

# 対象 8 操作の明示的な対称競合マトリクス。
# llm_normal は audio_* に対して一律停止させず、重い音声側が余裕不足・最終枠保護で譲る（defer_audio）。
CONFLICT_MATRIX: dict[str, dict[str, str]] = {
    "audio_job": {
        "audio_job": RELATION_EXCLUSIVE,
        "audio_compare": RELATION_EXCLUSIVE,
        "audio_switch": RELATION_EXCLUSIVE,
        "llm_normal": RELATION_DEFER_AUDIO,
        "llm_compare": RELATION_EXCLUSIVE,
        "llm_switch": RELATION_EXCLUSIVE,
        "ocr": RELATION_EXCLUSIVE,
        "update_recover": RELATION_EXCLUSIVE,
    },
    "audio_compare": {
        "audio_job": RELATION_EXCLUSIVE,
        "audio_compare": RELATION_EXCLUSIVE,
        "audio_switch": RELATION_EXCLUSIVE,
        "llm_normal": RELATION_DEFER_AUDIO,
        "llm_compare": RELATION_EXCLUSIVE,
        "llm_switch": RELATION_EXCLUSIVE,
        "ocr": RELATION_EXCLUSIVE,
        "update_recover": RELATION_EXCLUSIVE,
    },
    "audio_switch": {
        "audio_job": RELATION_EXCLUSIVE,
        "audio_compare": RELATION_EXCLUSIVE,
        "audio_switch": RELATION_EXCLUSIVE,
        "llm_normal": RELATION_DEFER_AUDIO,
        "llm_compare": RELATION_EXCLUSIVE,
        "llm_switch": RELATION_EXCLUSIVE,
        "ocr": RELATION_EXCLUSIVE,
        "update_recover": RELATION_EXCLUSIVE,
    },
    "llm_normal": {
        "audio_job": RELATION_DEFER_AUDIO,
        "audio_compare": RELATION_DEFER_AUDIO,
        "audio_switch": RELATION_DEFER_AUDIO,
        "llm_normal": RELATION_ALLOW,
        "llm_compare": RELATION_EXCLUSIVE,
        "llm_switch": RELATION_EXCLUSIVE,
        "ocr": RELATION_ALLOW,
        "update_recover": RELATION_EXCLUSIVE,
    },
    "llm_compare": {
        "audio_job": RELATION_EXCLUSIVE,
        "audio_compare": RELATION_EXCLUSIVE,
        "audio_switch": RELATION_EXCLUSIVE,
        "llm_normal": RELATION_EXCLUSIVE,
        "llm_compare": RELATION_EXCLUSIVE,
        "llm_switch": RELATION_EXCLUSIVE,
        "ocr": RELATION_EXCLUSIVE,
        "update_recover": RELATION_EXCLUSIVE,
    },
    "llm_switch": {
        "audio_job": RELATION_EXCLUSIVE,
        "audio_compare": RELATION_EXCLUSIVE,
        "audio_switch": RELATION_EXCLUSIVE,
        "llm_normal": RELATION_EXCLUSIVE,
        "llm_compare": RELATION_EXCLUSIVE,
        "llm_switch": RELATION_EXCLUSIVE,
        "ocr": RELATION_EXCLUSIVE,
        "update_recover": RELATION_EXCLUSIVE,
    },
    "ocr": {
        "audio_job": RELATION_EXCLUSIVE,
        "audio_compare": RELATION_EXCLUSIVE,
        "audio_switch": RELATION_EXCLUSIVE,
        "llm_normal": RELATION_ALLOW,
        "llm_compare": RELATION_EXCLUSIVE,
        "llm_switch": RELATION_EXCLUSIVE,
        "ocr": RELATION_EXCLUSIVE,
        "update_recover": RELATION_EXCLUSIVE,
    },
    "update_recover": {
        "audio_job": RELATION_EXCLUSIVE,
        "audio_compare": RELATION_EXCLUSIVE,
        "audio_switch": RELATION_EXCLUSIVE,
        "llm_normal": RELATION_EXCLUSIVE,
        "llm_compare": RELATION_EXCLUSIVE,
        "llm_switch": RELATION_EXCLUSIVE,
        "ocr": RELATION_EXCLUSIVE,
        "update_recover": RELATION_EXCLUSIVE,
    },
}

DEFER_MEMORY = "audio_deferred_memory"
DEFER_SWAP = "audio_deferred_swap"
DEFER_UPDATE = "audio_deferred_update"
DEFER_LLM_BUSY = "audio_deferred_llm_busy"
DEFER_OCR = "audio_deferred_ocr"
DEFER_UNVERIFIABLE = "audio_deferred_unverifiable"
DEFER_RECOVERY = "audio_deferred_recovery"
DEFER_BUSY = "audio_deferred_busy"

DEFER_CODES = frozenset({
    DEFER_MEMORY,
    DEFER_SWAP,
    DEFER_UPDATE,
    DEFER_LLM_BUSY,
    DEFER_OCR,
    DEFER_UNVERIFIABLE,
    DEFER_RECOVERY,
    DEFER_BUSY,
})

DEFER_RESOLUTIONS: dict[str, dict[str, str]] = {
    DEFER_MEMORY: {
        "code": DEFER_MEMORY,
        "category": "resource",
        "resolution": "wait_memory_headroom",
        "message": "空きメモリに余裕が戻るまで音声処理を保留しています",
    },
    DEFER_SWAP: {
        "code": DEFER_SWAP,
        "category": "resource",
        "resolution": "wait_swap_settled",
        "message": "スワップ使用量の増加が落ち着くまで音声処理を保留しています",
    },
    DEFER_UPDATE: {
        "code": DEFER_UPDATE,
        "category": "lifecycle",
        "resolution": "wait_update_settled",
        "message": "プログラムの更新・再起動が完了するまで音声処理を保留しています",
    },
    DEFER_LLM_BUSY: {
        "code": DEFER_LLM_BUSY,
        "category": "llm",
        "resolution": "wait_llm_capacity",
        "message": "ローカルAIの通常業務または比較・切替が終わるまで音声処理を保留しています",
    },
    DEFER_OCR: {
        "code": DEFER_OCR,
        "category": "ocr",
        "resolution": "wait_ocr_finished",
        "message": "添付ファイルの読み取りが終わるまで音声処理を保留しています",
    },
    DEFER_UNVERIFIABLE: {
        "code": DEFER_UNVERIFIABLE,
        "category": "verification",
        "resolution": "verify_host_state",
        "message": "メモリまたは競合状態を確認できないため音声処理を保留しています",
    },
    DEFER_RECOVERY: {
        "code": DEFER_RECOVERY,
        "category": "recovery",
        "resolution": "complete_llm_recovery",
        "message": "ローカルAIの復旧記録が残っているため音声処理を保留しています",
    },
    DEFER_BUSY: {
        "code": DEFER_BUSY,
        "category": "audio",
        "resolution": "wait_audio_lock_released",
        "message": "別の音声処理が終わるまで新しい音声処理を保留しています",
    },
}

LOCK_ORDER = ("host", "ledger", "short_db_tx")
LOCK_RANK = {"host": 1, "ledger": 2, "short_db_tx": 3}

MIN_AUDIO_HEADROOM_BYTES = 2 * 1024**3
MAX_PRESSURE_LEVEL = 1
MAX_SWAP_GROWTH_BYTES = 256 * 1024**2
AUDIO_HOST_LOCK_NAME = "homecare_audio_host.lock"
OCR_LOCK_NAME = "attachment_ocr_job.lock"
_TOKEN_RE = re.compile(r"^[a-f0-9]{32}$")

_LOCK_STACK: ContextVar[tuple[str, ...]] = ContextVar("homecare_audio_lock_stack", default=())
_IN_INFERENCE: ContextVar[bool] = ContextVar("homecare_audio_in_inference", default=False)
_PROCESS_HOST_GUARD = threading.Lock()
_PROCESS_HOST_OWNER: int | None = None


@dataclass(frozen=True)
class Deferral:
    """保留理由と解消条件の機械可読表現。"""

    code: str
    resolution: str
    category: str
    operation: str
    retryable: bool = True

    def as_dict(self) -> dict[str, object]:
        return {
            "code": self.code,
            "resolution": self.resolution,
            "category": self.category,
            "operation": self.operation,
            "retryable": self.retryable,
        }


class AudioLockError(RuntimeError):
    """音声排他・順序・保留に関する安全なエラー基底クラス。"""

    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code


class LockOrderError(AudioLockError):
    """ロック取得順序（host -> ledger -> short_db_tx）違反。"""

    def __init__(self, detail: str = "lock order host -> ledger -> short_db_tx violated"):
        super().__init__("audio_lock_order_violation", detail)


class LockReentryError(AudioLockError):
    """同一プロセス・同一スレッド内での排他ロック二重取得拒否。"""

    def __init__(self, level: str):
        super().__init__("audio_lock_reentry", f"re-entry into {level} lock is refused")
        self.level = level


class AudioDeferred(AudioLockError):
    """重い音声処理のみを保留する際の機械可読エラー。"""

    def __init__(self, code: str, *, operation: str = "audio_job"):
        spec = DEFER_RESOLUTIONS.get(code, DEFER_RESOLUTIONS[DEFER_UNVERIFIABLE])
        super().__init__(spec["code"], spec["message"])
        self.resolution = spec["resolution"]
        self.category = spec["category"]
        self.operation = operation
        self.deferral = Deferral(
            code=spec["code"],
            resolution=spec["resolution"],
            category=spec["category"],
            operation=operation,
            retryable=True,
        )


@dataclass(frozen=True)
class ResourceSnapshot:
    """ホスト資源の観測値。いずれかが None なら計測不能としてフェイルクローズする。"""

    pressure: int | None
    headroom_bytes: int | None
    swap_bytes: int | None
    observed_at: float


@dataclass(frozen=True)
class AdmissionStatus:
    """admission ストアの読み取り専用状態。"""

    enabled: bool
    state: str | None
    slots: int
    occupied: int
    rt_waiting: int


@dataclass(frozen=True)
class HostLockLease:
    """取得済みホスト排他リースの診断サマリ（機密・パス非含有）。"""

    operation: str
    switch_dir_present: bool
    admission_enabled: bool
    protection_mode: str
    resources: ResourceSnapshot


def make_deferral(code: str, *, operation: str = "audio_job") -> Deferral:
    """保留コードから機械可読な Deferral を組み立てる。"""
    spec = DEFER_RESOLUTIONS.get(code, DEFER_RESOLUTIONS[DEFER_UNVERIFIABLE])
    return Deferral(
        code=spec["code"],
        resolution=spec["resolution"],
        category=spec["category"],
        operation=operation,
        retryable=True,
    )


def conflict_relation(op_a: str, op_b: str) -> str:
    """2 つの操作の競合区分（allow / defer_audio / exclusive）を返す。"""
    if op_a not in CONFLICT_MATRIX or op_b not in CONFLICT_MATRIX[op_a]:
        raise ValueError("invalid_fields")
    return CONFLICT_MATRIX[op_a][op_b]


def conflicts(op_a: str, op_b: str) -> bool:
    """2 つの操作が相互排他（exclusive）かどうか。"""
    return conflict_relation(op_a, op_b) == RELATION_EXCLUSIVE


def validate_conflict_matrix() -> None:
    """競合マトリクスの完全性・対称性・通常 LLM 優先不変条件を検証する。"""
    ops = set(OPERATIONS)
    if set(CONFLICT_MATRIX.keys()) != ops:
        raise ValueError("invalid_fields")
    for op_a in OPERATIONS:
        row = CONFLICT_MATRIX[op_a]
        if set(row.keys()) != ops:
            raise ValueError("invalid_fields")
        for op_b in OPERATIONS:
            rel = row[op_b]
            if rel not in _VALID_RELATIONS or CONFLICT_MATRIX[op_b][op_a] != rel:
                raise ValueError("invalid_fields")
    # 通常 LLM は重い音声操作のために一律停止させない（音声側が譲る設計）。
    for audio_op in HEAVY_AUDIO_OPERATIONS:
        if CONFLICT_MATRIX[audio_op]["llm_normal"] != RELATION_DEFER_AUDIO:
            raise ValueError("invalid_fields")


def is_exempt_operation(operation: str) -> bool:
    """手入力・録音停止・同意取消・期限削除など音声排他で妨げない操作か。"""
    return operation in EXEMPT_OPERATIONS


def held_lock_levels() -> tuple[str, ...]:
    """現在コンテキストが保持中のロック階層を返す。"""
    return _LOCK_STACK.get()


def assert_no_db_transaction(db=None) -> None:
    """推論中に DB トランザクションを握っていないことを検証する。"""
    if "short_db_tx" in _LOCK_STACK.get():
        raise LockOrderError("short_db_tx is held during inference")
    if db is not None and getattr(db, "in_transaction", False):
        raise LockOrderError("database transaction is active during inference")


@contextmanager
def enter_lock_level(level: str, *, db=None):
    """host -> ledger -> short_db_tx の単調昇順と非再入を強制する。"""
    if level not in LOCK_RANK:
        raise ValueError("invalid_fields")
    stack = _LOCK_STACK.get()
    rank = LOCK_RANK[level]
    if stack and max(LOCK_RANK[item] for item in stack) > rank:
        raise LockOrderError(f"cannot acquire {level} while holding {stack}")
    if level in stack:
        raise LockReentryError(level)
    if level in ("host", "ledger") and db is not None and getattr(db, "in_transaction", False):
        raise LockOrderError(f"cannot acquire {level} inside an active db transaction")
    if level == "short_db_tx" and _IN_INFERENCE.get():
        raise LockOrderError("cannot acquire short_db_tx during inference phase")
    token = _LOCK_STACK.set((*stack, level))
    try:
        yield
    finally:
        _LOCK_STACK.reset(token)


@contextmanager
def inference_phase(db=None):
    """推論区間を明示し、開始前および区間中の DB トランザクション保持を禁止する。"""
    assert_no_db_transaction(db)
    token = _IN_INFERENCE.set(True)
    try:
        yield
    finally:
        _IN_INFERENCE.reset(token)


@contextmanager
def short_db_tx(db, *, tx_factory: Callable | None = None):
    """ロック順の最下層（short_db_tx）として短い DB 更新トランザクションを実行する。"""
    with enter_lock_level("short_db_tx"):
        if tx_factory is not None:
            with tx_factory(db):
                yield db
        else:
            import homecare_store
            with homecare_store.transaction(db):
                yield db


def _default_sysctl_observe() -> tuple[int | None, int | None]:
    if sys.platform != "darwin":
        return None, None
    try:
        result = subprocess.run(
            ["/usr/bin/env", "LC_ALL=C", "/usr/sbin/sysctl", "-n",
             "kern.memorystatus_vm_pressure_level", "vm.swapusage"],
            capture_output=True, text=True, timeout=2.0, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None, None
    if result.returncode != 0:
        return None, None
    level_str, _, usage = result.stdout.strip().partition("\n")
    if level_str not in ("1", "2", "4"):
        return None, None
    match = re.search(r"used\s*=\s*([0-9]+(?:\.[0-9]+)?)([KMGT])", usage)
    if match is None:
        return None, None
    swap_bytes = round(float(match[1]) * (1024 ** (" KMGT".index(match[2]))))
    return int(level_str), swap_bytes


def _default_headroom_bytes() -> int | None:
    try:
        import cloud_backlog_pool
        return cloud_backlog_pool.memory_headroom()
    except (ImportError, OSError, ValueError):
        return None


def observe_resources(*, sysctl_observer: Callable[[], tuple[int | None, int | None]] | None = None,
                      headroom_fn: Callable[[], int | None] | None = None) -> ResourceSnapshot:
    """メモリ圧迫度・空き余裕・swap 使用量を安全に観測する（失敗時は None を返す）。"""
    obs_sysctl = _default_sysctl_observe if sysctl_observer is None else sysctl_observer
    obs_headroom = _default_headroom_bytes if headroom_fn is None else headroom_fn
    pressure: int | None = None
    swap_bytes: int | None = None
    headroom: int | None = None
    with suppress(OSError, ValueError, TypeError, subprocess.SubprocessError):
        pressure, swap_bytes = obs_sysctl()
    with suppress(OSError, ValueError, TypeError, subprocess.SubprocessError):
        headroom = obs_headroom()
    return ResourceSnapshot(
        pressure=pressure,
        headroom_bytes=headroom,
        swap_bytes=swap_bytes,
        observed_at=time.monotonic(),
    )


def _valid_nonneg_int(value) -> bool:
    return type(value) is int and value >= 0


def _valid_int(value) -> bool:
    return type(value) is int


def check_resources(snapshot: ResourceSnapshot | None, *,
                    baseline_swap_bytes: int | None = None,
                    min_headroom_bytes: int = MIN_AUDIO_HEADROOM_BYTES,
                    max_pressure: int = MAX_PRESSURE_LEVEL,
                    max_swap_growth_bytes: int = MAX_SWAP_GROWTH_BYTES) -> str | None:
    """資源観測を検査し、問題があれば保留コードを返す。欠測は必ず unverifiable で保留。"""
    if (not isinstance(snapshot, ResourceSnapshot)
            or not _valid_int(snapshot.pressure)
            or snapshot.pressure not in (1, 2, 4)
            or not _valid_int(snapshot.headroom_bytes)
            or not _valid_nonneg_int(snapshot.swap_bytes)
            or not isinstance(snapshot.observed_at, (int, float))
            or isinstance(snapshot.observed_at, bool)
            or not math.isfinite(snapshot.observed_at)):
        return DEFER_UNVERIFIABLE
    if baseline_swap_bytes is not None and not _valid_nonneg_int(baseline_swap_bytes):
        return DEFER_UNVERIFIABLE
    if snapshot.pressure > max_pressure or snapshot.headroom_bytes < min_headroom_bytes:
        return DEFER_MEMORY
    if baseline_swap_bytes is not None and (snapshot.swap_bytes - baseline_swap_bytes) > max_swap_growth_bytes:
        return DEFER_SWAP
    return None


def read_admission_status(db_path: Path | str | None, *,
                          state_dir: Path | str | None = None,
                          slots: int = 2,
                          enabled: bool = True) -> AdmissionStatus:
    """admission.db を読み取り専用で参照する（作成・変更は一切行わない）。"""
    if not enabled:
        return AdmissionStatus(enabled=False, state=None, slots=max(1, int(slots)), occupied=0, rt_waiting=0)
    if not db_path:
        return AdmissionStatus(enabled=True, state=None, slots=max(1, int(slots)), occupied=0, rt_waiting=0)
    path = Path(db_path)
    state = llm_admission.recorded_state(str(path), None if state_dir is None else str(state_dir))
    if state is None:
        return AdmissionStatus(enabled=True, state=None, slots=max(1, int(slots)), occupied=0, rt_waiting=0)
    try:
        conn = sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=2)
        try:
            meta = conn.execute("SELECT epoch, rt_waiting FROM admission_meta WHERE singleton=1").fetchone()
            if meta is None:
                return AdmissionStatus(enabled=True, state=None, slots=max(1, int(slots)), occupied=0, rt_waiting=0)
            epoch, rt_waiting = int(meta[0]), int(meta[1])
            placeholders = ",".join("?" * len(llm_admission.OCCUPYING))
            occupied = int(conn.execute(
                f"SELECT COUNT(*) FROM permits WHERE epoch=? AND state IN ({placeholders})",
                (epoch, *llm_admission.OCCUPYING),
            ).fetchone()[0])
        finally:
            conn.close()
    except (OSError, ValueError, sqlite3.Error):
        return AdmissionStatus(enabled=True, state=None, slots=max(1, int(slots)), occupied=0, rt_waiting=0)
    return AdmissionStatus(
        enabled=True,
        state=state,
        slots=max(1, int(slots)),
        occupied=occupied,
        rt_waiting=rt_waiting,
    )


def protection_mode_label(*, switch_dir_present: bool, admission_enabled: bool) -> str:
    """切替ディレクトリ有無 × admission 有無の 4 通りの保護モード識別子を返す。"""
    s = "switch_dir" if switch_dir_present else "no_switch_dir"
    a = "admission_on" if admission_enabled else "admission_off"
    return f"{s}:{a}"


def check_llm_protection(operation: str, *,
                         switch_dir_present: bool,
                         admission_enabled: bool,
                         admission_status: AdmissionStatus | None = None,
                         llm_probe: Callable[[], dict | None] | None = None,
                         reserve_llm_slots: int = 1) -> str | None:
    """4 通りの構成すべてで通常 LLM の最後の枠を保護できるか検証する。

    保護条件:
    - admission 有効時: 読み取り専用の admission 状態が open、rt_waiting == 0、かつ
      audio_job は稼働中の通常 LLM から最後の枠（reserve_llm_slots）を奪わないこと。
      audio_compare / audio_switch は通常 LLM が完全アイドル（occupied == 0）であること。
    - admission 無効時: 明示的な llm_probe で通常 LLM のアイドルまたは余剰枠を観測できること。
      観測不能（probe 欠如・例外・欠測）は保護不能とみなし audio_deferred_unverifiable で
      重い音声操作のみを保留する。
    """
    if operation not in HEAVY_AUDIO_OPERATIONS:
        raise ValueError("invalid_fields")
    if not _valid_nonneg_int(reserve_llm_slots):
        return DEFER_UNVERIFIABLE

    if admission_enabled:
        if (not isinstance(admission_status, AdmissionStatus)
                or not admission_status.enabled
                or admission_status.state is None
                or not _valid_int(admission_status.slots) or admission_status.slots < 1
                or not _valid_nonneg_int(admission_status.occupied)
                or not _valid_nonneg_int(admission_status.rt_waiting)):
            return DEFER_UNVERIFIABLE
        if admission_status.state != "open" or admission_status.rt_waiting > 0:
            return DEFER_LLM_BUSY
        if operation in ("audio_compare", "audio_switch"):
            return DEFER_LLM_BUSY if admission_status.occupied > 0 else None
        free_slots = admission_status.slots - admission_status.occupied
        if free_slots <= 0:
            return DEFER_LLM_BUSY
        # 通常推論が動いているときに最後の枠を奪わない。
        if admission_status.occupied > 0 and free_slots <= reserve_llm_slots:
            return DEFER_LLM_BUSY
        return None

    # admission 無効時: Strata 未導入（switch_dir_present=False）であっても
    # LLM の空き枠を観測できなければ安全側に倒して重い音声操作のみ保留する。
    if llm_probe is None:
        return DEFER_UNVERIFIABLE
    try:
        probed = llm_probe()
    except Exception:  # noqa: BLE001 -- 観測失敗はすべて保護不能として扱う
        return DEFER_UNVERIFIABLE
    if not isinstance(probed, dict):
        return DEFER_UNVERIFIABLE
    if "rt_waiting" in probed:
        if type(probed["rt_waiting"]) is not bool:
            return DEFER_UNVERIFIABLE
        if probed["rt_waiting"]:
            return DEFER_LLM_BUSY
    if "busy" in probed:
        if type(probed["busy"]) is not bool:
            return DEFER_UNVERIFIABLE
        if probed["busy"]:
            return DEFER_LLM_BUSY
    elif "idle" in probed:
        if type(probed["idle"]) is not bool:
            return DEFER_UNVERIFIABLE
        if not probed["idle"]:
            return DEFER_LLM_BUSY
    else:
        return DEFER_UNVERIFIABLE

    if "total_slots" in probed or "occupied_slots" in probed:
        total_slots = probed.get("total_slots")
        occupied_slots = probed.get("occupied_slots")
        if (not _valid_int(total_slots) or total_slots < 1
                or not _valid_nonneg_int(occupied_slots)):
            return DEFER_UNVERIFIABLE
        if operation in ("audio_compare", "audio_switch") and occupied_slots > 0:
            return DEFER_LLM_BUSY
        free_slots = total_slots - occupied_slots
        if free_slots <= 0 or (occupied_slots > 0 and free_slots <= reserve_llm_slots):
            return DEFER_LLM_BUSY
    return None


def _open_exclusive_lock(path: Path, *, wait_s: float = 0.0) -> int | None:
    """O_NOFOLLOW / 0600 で非ブロッキング排他 flock を取得する。競合時は None。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = safe_io.open_lock_file(str(path))
    deadline = time.monotonic() + max(0.0, wait_s)
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return fd
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    os.close(fd)
                    return None
                time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
    except BaseException:
        os.close(fd)
        raise


def _check_update_and_restart(data_dir: Path, runtime_home: Path, *,
                              update_check: Callable[[], str | None] | None = None,
                              restart_check: Callable[[], bool] | None = None) -> str | None:
    if update_check is not None:
        try:
            code = update_check()
        except Exception:  # noqa: BLE001 -- 更新状態が読めなければ保留
            return DEFER_UNVERIFIABLE
    else:
        code = llm_operation.update_pending(str(data_dir), str(runtime_home))
    if code == "llm_update_pending":
        return DEFER_UPDATE
    if code is not None:
        return DEFER_UNVERIFIABLE

    if restart_check is not None:
        try:
            restarting = bool(restart_check())
        except Exception:  # noqa: BLE001
            return DEFER_UNVERIFIABLE
    else:
        restarting = (
            writer_lock.gateway_restart_pause(str(data_dir)) is not None
            or writer_lock.restart_intent_active(str(data_dir))
        )
    if restarting:
        return DEFER_UPDATE
    return None


@contextmanager
def acquire_audio_host_lock(operation: str, *,
                            data_dir: Path | str,
                            runtime_home: Path | str | None = None,
                            switch_root: Path | str | None = None,
                            admission_enabled: bool = False,
                            admission_db_path: Path | str | None = None,
                            admission_state_dir: Path | str | None = None,
                            admission_slots: int = 2,
                            admission_status: AdmissionStatus | None = None,
                            llm_probe: Callable[[], dict | None] | None = None,
                            resource_probe: Callable[[], ResourceSnapshot] | None = None,
                            baseline_swap_bytes: int | None = None,
                            min_headroom_bytes: int = MIN_AUDIO_HEADROOM_BYTES,
                            max_pressure: int = MAX_PRESSURE_LEVEL,
                            max_swap_growth_bytes: int = MAX_SWAP_GROWTH_BYTES,
                            update_check: Callable[[], str | None] | None = None,
                            restart_check: Callable[[], bool] | None = None,
                            ocr_lock_path: Path | str | None = None,
                            wait_s: float = 0.0,
                            db=None,
                            reserve_llm_slots: int = 1):
    """既存ホスト排他を一度だけ取得し、資源・更新・OCR・LLM保護を確認するコンテキストマネージャ。

    - 同じプロセス/スレッドからの二重取得は LockReentryError で即拒否する。
    - 別プロセスからの同時開始は flock で排他する。
    - switch_root が存在しない環境でもディレクトリ・LLM設定・restore 記録を作成しない。
    """
    global _PROCESS_HOST_OWNER
    if operation not in HEAVY_AUDIO_OPERATIONS:
        raise ValueError("invalid_fields")

    data_path = Path(data_dir)
    home_path = data_path.parent if runtime_home is None else Path(runtime_home)
    switch_path = llm_operation.ROOT if switch_root is None else Path(switch_root)
    ocr_path = (data_path / OCR_LOCK_NAME) if ocr_lock_path is None else Path(ocr_lock_path)
    audio_host_path = data_path / AUDIO_HOST_LOCK_NAME

    with enter_lock_level("host", db=db):
        tid = threading.get_ident()
        with _PROCESS_HOST_GUARD:
            if _PROCESS_HOST_OWNER is not None:
                if _PROCESS_HOST_OWNER == tid:
                    raise LockReentryError("host")
                raise AudioDeferred(DEFER_BUSY, operation=operation)
            _PROCESS_HOST_OWNER = tid

        audio_fd: int | None = None
        op_fd: int | None = None
        ocr_fd: int | None = None
        try:
            # 1. MCS 側の音声ホストロック（Strata 未導入でも別プロセス同時開始を防ぐ）。
            try:
                audio_fd = _open_exclusive_lock(audio_host_path, wait_s=wait_s)
            except OSError:
                raise AudioDeferred(DEFER_UNVERIFIABLE, operation=operation) from None
            if audio_fd is None:
                raise AudioDeferred(DEFER_BUSY, operation=operation)

            # 2. 既存の llm_operation ホスト排他を一度だけ取得（ディレクトリ未存在時は作らない）。
            try:
                op_fd = llm_operation.hold(switch_path, wait_s=wait_s)
            except llm_operation.OperationRefused as refusal:
                if refusal.code == "llm_operation_busy":
                    raise AudioDeferred(DEFER_LLM_BUSY, operation=operation) from None
                raise AudioDeferred(DEFER_UNVERIFIABLE, operation=operation) from None
            switch_dir_present = op_fd is not None

            # 3. 残存復旧記録（restore.json / pending）の確認。
            if switch_dir_present:
                leftover = llm_operation.leftover(switch_path)
                if leftover is not None:
                    raise AudioDeferred(DEFER_RECOVERY, operation=operation)

            # 4. 更新待ち・ゲートウェイ再起動の確認。
            update_defer = _check_update_and_restart(
                data_path, home_path,
                update_check=update_check,
                restart_check=restart_check,
            )
            if update_defer is not None:
                raise AudioDeferred(update_defer, operation=operation)

            # 5. OCR ロックとの排他（OCR 実行中なら音声側を保留）。
            try:
                ocr_fd = _open_exclusive_lock(ocr_path, wait_s=0.0)
            except OSError:
                raise AudioDeferred(DEFER_UNVERIFIABLE, operation=operation) from None
            if ocr_fd is None:
                raise AudioDeferred(DEFER_OCR, operation=operation)

            # 6. 4 通りの構成（switch_dir × admission）での通常 LLM 保護検査。
            resolved_admission = admission_status
            if admission_enabled and resolved_admission is None:
                resolved_admission = read_admission_status(
                    admission_db_path,
                    state_dir=admission_state_dir,
                    slots=admission_slots,
                    enabled=True,
                )
            llm_defer = check_llm_protection(
                operation,
                switch_dir_present=switch_dir_present,
                admission_enabled=admission_enabled,
                admission_status=resolved_admission,
                llm_probe=llm_probe,
                reserve_llm_slots=reserve_llm_slots,
            )
            if llm_defer is not None:
                raise AudioDeferred(llm_defer, operation=operation)

            # 7. 空きメモリ・メモリ圧迫・swap 増加・欠測の検査。
            snapshot = observe_resources() if resource_probe is None else resource_probe()
            res_defer = check_resources(
                snapshot,
                baseline_swap_bytes=baseline_swap_bytes,
                min_headroom_bytes=min_headroom_bytes,
                max_pressure=max_pressure,
                max_swap_growth_bytes=max_swap_growth_bytes,
            )
            if res_defer is not None:
                raise AudioDeferred(res_defer, operation=operation)

            yield HostLockLease(
                operation=operation,
                switch_dir_present=switch_dir_present,
                admission_enabled=admission_enabled,
                protection_mode=protection_mode_label(
                    switch_dir_present=switch_dir_present,
                    admission_enabled=admission_enabled,
                ),
                resources=snapshot,
            )
        finally:
            if ocr_fd is not None:
                with suppress(OSError):
                    os.close(ocr_fd)
            if op_fd is not None:
                with suppress(OSError):
                    os.close(op_fd)
            if audio_fd is not None:
                with suppress(OSError):
                    os.close(audio_fd)
            with _PROCESS_HOST_GUARD:
                if _PROCESS_HOST_OWNER == tid:
                    _PROCESS_HOST_OWNER = None


@contextmanager
def acquire_audio_ledger_lock(lock_path: Path | str, *,
                              operation: str = "audio_job",
                              require_host: bool = True,
                              wait_s: float = 0.0,
                              db=None):
    """台帳単位の音声排他ロックを取得する（host -> ledger の順序を強制）。"""
    if require_host and "host" not in _LOCK_STACK.get():
        raise LockOrderError("host lock must be held before ledger lock")
    with enter_lock_level("ledger", db=db):
        try:
            fd = _open_exclusive_lock(Path(lock_path), wait_s=wait_s)
        except OSError:
            raise AudioDeferred(DEFER_UNVERIFIABLE, operation=operation) from None
        if fd is None:
            raise AudioDeferred(DEFER_BUSY, operation=operation)
        try:
            yield fd
        finally:
            with suppress(OSError):
                os.close(fd)


class DeferralTokenRegistry:
    """保留解除時に重複起動を起こさない単一使用トークン管理。

    state_path を指定するとファイルロック付きの永続 JSON に保存し、
    別プロセスからの同時解除でも 1 回しか起動トークンを払い出さない。
    """

    def __init__(self, state_path: Path | str | None = None):
        self._path = None if state_path is None else Path(state_path)
        self._lock = threading.Lock()
        self._entries: dict[str, dict[str, object]] = {}

    @contextmanager
    def _locked_state(self):
        with self._lock:
            if self._path is None:
                yield self._entries
                return
            self._path.parent.mkdir(parents=True, exist_ok=True)
            lock_fd = safe_io.open_lock_file(str(self._path) + ".lock")
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX)
                state = self._load_disk()
                yield state
                self._save_disk(state)
            finally:
                os.close(lock_fd)

    def _load_disk(self) -> dict[str, dict[str, object]]:
        if self._path is None or not self._path.exists():
            return {}
        try:
            raw = safe_io.read_json_nofollow(str(self._path), 256 * 1024)
        except (OSError, ValueError, RecursionError):
            return {}
        return raw if isinstance(raw, dict) else {}

    def _save_disk(self, state: dict[str, dict[str, object]]) -> None:
        if self._path is None:
            return
        safe_io.atomic_write(
            str(self._path),
            lambda handle: json.dump(state, handle, ensure_ascii=True, sort_keys=True),
            mode=0o600,
        )

    def record_deferral(self, job_key: str, deferral: Deferral, *, launch_token: str | None = None) -> str:
        """ジョブの保留を記録し、保留解除用のトークンを返す（既存保留なら更新、起動権保持中は一致トークン必須）。"""
        if not isinstance(job_key, str) or not job_key.strip():
            raise ValueError("invalid_fields")
        with self._locked_state() as state:
            existing = state.get(job_key)
            if isinstance(existing, dict) and existing.get("status") == "claimed":
                if not launch_token or existing.get("launch_token") != launch_token:
                    raise ValueError("run_busy")
            if isinstance(existing, dict) and existing.get("status") == "deferred":
                token = str(existing["defer_token"])
                existing["deferral"] = deferral.as_dict()
                existing["updated_at"] = time.time()
                return token
            token = secrets.token_hex(16)
            state[job_key] = {
                "status": "deferred",
                "defer_token": token,
                "launch_token": None,
                "deferral": deferral.as_dict(),
                "updated_at": time.time(),
            }
            return token

    def get(self, job_key: str) -> dict[str, object] | None:
        """ジョブの現在の保留・起動状態スナップショットを返す。"""
        with self._locked_state() as state:
            entry = state.get(job_key)
            return dict(entry) if isinstance(entry, dict) else None

    def claim_resume(self, job_key: str, *, defer_token: str | None = None) -> str | None:
        """保留解除を 1 回だけ確定して起動トークンを返す。二重解除・古いトークンは None。"""
        if not isinstance(job_key, str) or not job_key.strip():
            raise ValueError("invalid_fields")
        if defer_token is not None and (not isinstance(defer_token, str) or not _TOKEN_RE.fullmatch(defer_token)):
            return None
        with self._locked_state() as state:
            entry = state.get(job_key)
            if not isinstance(entry, dict) or entry.get("status") != "deferred":
                return None
            if defer_token is not None and entry.get("defer_token") != defer_token:
                return None
            launch_token = secrets.token_hex(16)
            entry["status"] = "claimed"
            entry["launch_token"] = launch_token
            entry["claimed_at"] = time.time()
            return launch_token

    def re_defer(self, job_key: str, launch_token: str, deferral: Deferral) -> str | None:
        """起動前検査で再度保留になった場合、現行起動トークンのみ新保留へ戻す。"""
        if not isinstance(launch_token, str) or not _TOKEN_RE.fullmatch(launch_token):
            return None
        with self._locked_state() as state:
            entry = state.get(job_key)
            if (not isinstance(entry, dict)
                    or entry.get("status") != "claimed"
                    or entry.get("launch_token") != launch_token):
                return None
            new_token = secrets.token_hex(16)
            entry["status"] = "deferred"
            entry["defer_token"] = new_token
            entry["launch_token"] = None
            entry["deferral"] = deferral.as_dict()
            entry["updated_at"] = time.time()
            return new_token

    def complete(self, job_key: str, launch_token: str) -> bool:
        """現行起動トークンでの完了を記録し、保留エントリを閉じる。"""
        if not isinstance(launch_token, str) or not _TOKEN_RE.fullmatch(launch_token):
            return False
        with self._locked_state() as state:
            entry = state.get(job_key)
            if (not isinstance(entry, dict)
                    or entry.get("status") != "claimed"
                    or entry.get("launch_token") != launch_token):
                return False
            del state[job_key]
            return True

    def cancel(self, job_key: str) -> bool:
        """同意取消・期限削除などで保留エントリを破棄する。"""
        with self._locked_state() as state:
            if job_key in state:
                del state[job_key]
                return True
            return False
