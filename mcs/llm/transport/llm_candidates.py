"""登録済みのローカルモデルを実体で識別し、比較の候補と計画を読み取り専用で決める（#1323）。

モデル名は、別の量子化や差し替えた重みを区別できない。ここでは重み・補助ファイル・設定・実行ファイルの
ハッシュで実体を識別し、現行を先頭に、選んだ順で比較の計画を作る。サービスの停止・起動、選択の変更、
モデルの読込みはしない。切替と復旧は llm_switch と比較の実行側が受け持つ。

大きなファイルのハッシュは fingerprint() だけが計算して保存する。計画の作成は保存済みの値を使い、
無いか古ければ recheck を返す。画面へ渡す値（public()）にパス・コマンド・例外の文は入らない。
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field, replace
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.parse

import llm_switch as sw

DEFINITIONS = "candidates.json"   # 新しい形式の登録。旧版は profile.json だけを読むので誤って起動しない
DIGESTS = "digests.json"
VERSION = 1
SLOTS = ("qwen", "inkling")         # 切替の内部で使う枠の名前。登録IDには使えない
LIMIT = 16                        # 新旧の登録を合わせた上限（qwen と inkling を除く）
BLOCK = 1024 * 1024
JSON_LIMIT = 1024 * 1024
SQ10_MINIMUM = {"weights": 10_000_000_000, "draft": 500_000_000}

READY = "ready"                   # 計画に入れられる
UNSUPPORTED = "unsupported"       # この版では扱えない定義・構成
MISSING = "missing"               # ファイルか容量が足りない
RECHECK = "recheck"               # 識別情報が無いか古い。fingerprint() で確かめ直す

# 検証済みの起動方式。検査・起動・照合・停止・計測の手順をこの名前で選ぶ。定義にコマンドは書けない。
LAUNCH_LLAMA = "llama-launchagent"    # 元の LaunchAgent（切替の qwen 側）
LAUNCH_STRATA = "strata-serve-v1"     # strata serve --profile <設定>
_REGISTRABLE = frozenset({LAUNCH_STRATA})
METRICS = frozenset({"server_timings", "process_rss"})
STRUCTURED = frozenset({"native", "post_validated"})

_ID = re.compile(r"[a-z0-9_-]{1,40}")
_SHA = re.compile(r"[0-9a-f]{64}")
_ROLE = re.compile(r"[a-z0-9_]{1,20}")
_SHARD = re.compile(r"(.+)-(\d{5})-of-(\d{5})(\.[^.]+)")
_MODEL_SUFFIX = (".strata", ".gguf", ".safetensors")
_FIELDS = {"id", "name", "model", "launch", "engine_builds", "config", "weights", "context"}
_OPTIONAL = {"quantization", "revision", "aux", "structured_output", "metrics"}
_HOST_KEYS = {"host", "bind", "listen"}
_LOOPBACK = {"127.0.0.1", "localhost", "::1"}
_FORBIDDEN = ("api_monitor", "open_browser", "lazy_load")


class PlanRefused(sw.Refused):
    """計画を作れない理由の固定コード。excluded は除外した候補と理由。"""
    def __init__(self, code, excluded=()):
        super().__init__(code)
        self.code, self.excluded = code, tuple(excluded)


class _Unfit(Exception):
    def __init__(self, status, reason):
        super().__init__(reason)
        self.status, self.reason = status, reason


@dataclass(frozen=True)
class Candidate:
    """登録1件の検査結果。files は (役割, 実パス, ハッシュ)、identity は実体の識別子で、確かめられなければ空。"""
    key: str
    slot: str
    launch: str
    model: str = ""
    name: str = ""
    quantization: str = ""
    revision: str = ""
    context: int | None = None
    structured_output: str | None = None
    metrics: tuple = ()
    engine: str = ""
    config: str = ""
    files: tuple = ()
    weights_identity: str = ""
    identity: str = ""
    status: str = UNSUPPORTED
    reasons: tuple = ()
    notes: tuple = ()
    size: int = 0

    @property
    def opaque(self):
        """画面用の不透明ID。登録名と実体に結び付くので、差し替えの後は別のIDになる。"""
        return "c-" + _hash([self.key, self.slot, self.identity or self.status])[:20]

    def public(self):
        return {"candidate": self.opaque, "key": self.key, "slot": self.slot, "launch": self.launch,
                "name": sw.model_label(self.name or self.model), "model": sw.model_label(self.model),
                "quantization": sw.model_label(self.quantization), "revision": sw.model_label(self.revision),
                "context": self.context, "structured_output": self.structured_output,
                "metrics": list(self.metrics), "status": self.status, "reasons": list(self.reasons),
                "notes": list(self.notes), "bytes": self.size}


@dataclass(frozen=True)
class Inventory:
    """登録の一覧。baseline は現行の候補で、確かめられなければ None と理由。"""
    candidates: tuple
    baseline: Candidate | None
    baseline_reason: str = ""
    definitions_broken: bool = False

    def public(self):
        return {"version": VERSION, "candidates": [item.public() for item in self.candidates],
                "baseline": self.baseline and self.baseline.opaque, "baseline_reason": self.baseline_reason,
                "definitions_broken": self.definitions_broken}


@dataclass(frozen=True)
class Plan:
    """比較の計画。order の先頭は現行。plan_id は内容だけで決まり、空き容量やメモリの値では変わらない。"""
    plan_id: str
    order: tuple
    excluded: tuple
    volumes: tuple
    memory: dict = field(default_factory=dict)

    def public(self):
        first = self.order[0]
        return {"version": VERSION, "plan": self.plan_id, "baseline": first.opaque,
                "order": [dict(item.public(), config_only=item is not first
                               and item.weights_identity == first.weights_identity) for item in self.order],
                "excluded": [dict(row) for row in self.excluded],
                "volumes": [dict(row) for row in self.volumes], "memory": dict(self.memory)}


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=True, sort_keys=True).encode()).hexdigest()


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def _load(path):
    with open(path, "rb") as stream:
        data = stream.read(JSON_LIMIT + 1)
    if len(data) > JSON_LIMIT:
        raise ValueError("too large")
    value = json.loads(data, object_pairs_hook=_unique)
    if not isinstance(value, dict):
        raise ValueError("not an object")
    return value


# ---- ファイルの識別情報 ----

def _stamp(info):
    # 装置番号は外付けの再接続で変わるため含めない。
    return [info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def _digests():
    try:
        data = _load(sw.ROOT / DIGESTS)
    except (OSError, ValueError, RecursionError):
        return {}
    files = data.get("files")
    return files if data.get("version") == VERSION and isinstance(files, dict) else {}


def _known(store, path, info):
    row = store.get(path)
    if (isinstance(row, list) and len(row) == 5 and row[:4] == _stamp(info)
            and isinstance(row[4], str) and _SHA.fullmatch(row[4])):
        return row[4]
    return None


def _digest(path):
    """小さな固定バッファで読む。読んでいる間に変わったファイルの値は採らない。"""
    digest, buffer = hashlib.sha256(), bytearray(BLOCK)
    with open(path, "rb", buffering=0) as stream:
        if hasattr(fcntl, "F_NOCACHE"):
            fcntl.fcntl(stream, fcntl.F_NOCACHE, 1)  # 稼働中のモデルをキャッシュから追い出さない
        before = _stamp(os.fstat(stream.fileno()))
        while size := stream.readinto(buffer):
            digest.update(memoryview(buffer)[:size])
        if before != _stamp(os.fstat(stream.fileno())) or before != _stamp(os.stat(path)):
            raise _Unfit(RECHECK, "file_changed")
    return [*before, digest.hexdigest()]


def _store(files):
    with tempfile.NamedTemporaryFile("w", dir=sw.ROOT, prefix=DIGESTS, delete=False) as staged:
        try:
            json.dump({"version": VERSION, "files": files}, staged)
            staged.flush()
            os.replace(staged.name, sw.ROOT / DIGESTS)
        except BaseException:
            os.unlink(staged.name)
            raise


def fingerprint(keys=None):
    """登録済みファイルのハッシュを1つずつ計算して保存し、計算した件数を返す。keys で候補を絞れる。

    数GBを読むので、管理者が候補を登録・差し替えたときに実行する。モデルは読み込まない。"""
    count = 0
    with sw.guard(sw.ROOT / "digests.lock"):
        store = _digests()
        for item in inventory(baseline=False).candidates:
            if keys is not None and item.key not in keys:
                continue
            for _role, path, _value in item.files:
                try:
                    if _known(store, path, os.stat(path)):
                        continue
                    store[path] = _digest(path)
                except (OSError, _Unfit):
                    continue  # 外付けを外しただけの記録は残す。変わったファイルは照合で無効になる
                count += 1
                _store(store)
    return count


# ---- 設定とファイルの検査 ----

def _file(value, reason):
    if not isinstance(value, str) or not value or not os.path.isabs(value):
        raise _Unfit(UNSUPPORTED, "path_invalid")
    try:
        real = os.path.realpath(value, strict=True)
        info = os.stat(real)
        if not stat.S_ISREG(info.st_mode) or not info.st_size or not os.access(real, os.R_OK):
            raise _Unfit(MISSING, reason)
    except (OSError, ValueError):
        raise _Unfit(MISSING, reason) from None
    return real, info


def _engine(value):
    real, info = _file(value, "engine_missing")
    if not os.access(real, os.X_OK):
        raise _Unfit(MISSING, "engine_missing")
    if info.st_mode & stat.S_IWOTH:
        raise _Unfit(UNSUPPORTED, "engine_permission")
    return real


def _walk(value, key=""):
    if isinstance(value, dict):
        for name, item in value.items():
            if name != "$schema":
                yield from _walk(item, name)
    elif isinstance(value, list):
        for item in value:
            yield from _walk(item, key)
    else:
        yield key, value


def _host(value):
    text = value.strip()
    if text.startswith("["):
        return text[1:].split("]")[0]
    return text.rsplit(":", 1)[0] if text.count(":") == 1 else text


def _settings(path, declared, engine):
    """起動設定を構造として読み、(正規化した値のハッシュ, 参照している宣言済みのパス, 文字列の値) を返す。

    Strata の設定の項目名は仮定しない。値がパスとして指すファイルと、宣言されたファイルを照合する。"""
    try:
        data = _load(path)
        leaves = list(_walk(data))
    except (OSError, ValueError, RecursionError):
        raise _Unfit(UNSUPPORTED, "config_invalid") from None
    used, names = set(), {os.path.basename(item) for item in declared}
    for key, value in leaves:
        if key in _FORBIDDEN and value:
            raise _Unfit(UNSUPPORTED, "config_unsafe")
        if not isinstance(value, str):
            continue
        if key in _HOST_KEYS and _host(value) not in _LOOPBACK:
            raise _Unfit(UNSUPPORTED, "remote_endpoint")
        if "://" in value:
            try:
                host = urllib.parse.urlsplit(value).hostname
            except ValueError:
                host = None
            if host not in _LOOPBACK:
                raise _Unfit(UNSUPPORTED, "remote_endpoint")
            continue
        target = os.path.realpath(os.path.join(os.path.dirname(path), value)) if "\0" not in value else ""
        if target in declared:
            used.add(target)
        elif target != engine and (value.lower().endswith(_MODEL_SUFFIX) or os.path.basename(value) in names):
            # 同じ名前の別の場所のファイルや、宣言していないモデルを読む設定。
            raise _Unfit(UNSUPPORTED, "config_undeclared_file")
    return _hash(data), used, [value for _key, value in leaves if isinstance(value, str)]


def _shards(paths):
    """分割した重みが全部そろっているか。"""
    parts = [_SHARD.fullmatch(os.path.basename(path)) for path in paths]
    if not any(parts):
        if len(set(paths)) != len(paths):
            raise _Unfit(UNSUPPORTED, "weights_duplicate")
        return
    if (not all(parts) or len({(part[1], part[3], part[4]) for part in parts}) != 1
            or sorted(int(part[2]) for part in parts) != list(range(1, int(parts[0][3]) + 1))):
        raise _Unfit(MISSING, "shards_incomplete")


def _bind(item, store, *, engine, config_digest, files):
    """ファイルの保存済みハッシュから実体の識別子を作る。1つでも無ければ recheck にする。"""
    rows, size = [], 0
    for role, path in [("engine", engine), *files]:
        info = os.stat(path)
        rows.append((role, path, _known(store, path, info)))
        size += info.st_size if role != "engine" else 0
    item.update(files=tuple(rows), size=size, engine=engine)
    if not all(row[2] for row in rows):
        raise _Unfit(RECHECK, "fingerprint_needed")
    weights = _hash([[role, value] for role, _path, value in rows[1:]])
    item.update(weights_identity=weights,
                identity=_hash([item["launch"], rows[0][2], config_digest, weights]))


def _space(files):
    for _role, path in files:
        if shutil.disk_usage(os.path.dirname(path)).free < sw.RESERVE:
            raise _Unfit(MISSING, "model_volume_space")


def _checked(item, check):
    try:
        check(item)
        if not _text(item.get("model")):
            raise _Unfit(UNSUPPORTED, "definition_invalid")
        status, reasons = READY, ()
    except _Unfit as exc:
        status, reasons = exc.status, (exc.reason,)
    except OSError:
        status, reasons = MISSING, ("file_unreadable",)
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        status, reasons = UNSUPPORTED, ("definition_invalid",)
    item["model"] = item["model"] if _text(item.get("model")) else ""
    item["notes"] = tuple(item.get("notes", ()))
    if status == UNSUPPORTED:
        item.update(identity="", weights_identity="")
    return Candidate(**item, status=status, reasons=reasons)


# ---- 登録の読取り ----

def _llama(settings, store):
    """元の LaunchAgent。引数から実行ファイルと重みを読み取れる構成だけを扱う。"""
    item = {"key": "qwen", "slot": "qwen", "launch": LAUNCH_LLAMA, "model": settings.get("qwen")}

    def check(item):
        command = _original_command(settings)
        files, index = [], 1
        roles = {"-m": "weights", "--model": "weights", "-mm": "vision", "--mmproj": "vision",
                 "-md": "draft", "--model-draft": "draft"}
        while index < len(command):
            option, joined, value = command[index].partition("=")
            role = roles.get(option)
            if role and not joined:
                index += 1
                value = command[index] if index < len(command) else ""
            if role:
                files.append((role, _file(value, f"{role}_missing")[0]))
            index += 1
        weights = [path for role, path in files if role == "weights"]
        if len(weights) != 1:
            raise _Unfit(UNSUPPORTED, "launch_agent_unsupported")
        part = _SHARD.fullmatch(os.path.basename(weights[0]))
        if part:
            folder = os.path.dirname(weights[0])
            files = [row for row in files if row[0] != "weights"] + [
                ("weights", _file(f"{folder}/{part[1]}-{number:05d}-of-{part[3]}{part[4]}", "shards_incomplete")[0])
                for number in range(1, int(part[3]) + 1)]
        item["config"] = str(_original(settings))
        _bind(item, store, engine=_engine(command[0]), config_digest=_hash(command[1:]), files=files)
        _space(files)
    return _checked(item, check)


def _original(settings):
    label = settings.get("label")
    if label not in sw.LABELS:
        raise _Unfit(UNSUPPORTED, "launch_agent_unsupported")
    return Path.home() / "Library/LaunchAgents" / (label + ".plist")


def _original_command(settings):
    """記録用の外側のコマンド（run_log exec … --）を除いた、常駐サーバー自身の引数。"""
    try:
        with open(_original(settings), "rb") as stream:
            command = plistlib.load(stream)["ProgramArguments"]
    except (OSError, ValueError, KeyError, TypeError, plistlib.InvalidFileException):
        raise _Unfit(UNSUPPORTED, "launch_agent_unsupported") from None
    if "--" in command and "exec" in command[:command.index("--")]:
        command = command[command.index("--") + 1:]
    if not command or not all(isinstance(part, str) for part in command):
        raise _Unfit(UNSUPPORTED, "launch_agent_unsupported")
    return command


def _strata(item, store, *, engine, config, weights, aux, default=False):
    """strata serve で起動する構成の共通の検査。weights の先頭が入口のファイル。"""
    engine = _engine(engine)
    config = _file(config, "config_missing")[0]
    item["config"] = config
    paths = [_file(value, "weights_missing")[0] for value in weights]
    _shards(paths)
    files = [("weights", path) for path in paths]
    for role, value, required in aux:
        try:
            files.append((role, _file(value, f"{role}_missing")[0]))
        except _Unfit as exc:
            if required or exc.status != MISSING:
                raise
            item.setdefault("notes", []).append(f"{role}_absent")
    declared = {path for _role, path in files}
    if len(declared) != len(files):
        raise _Unfit(UNSUPPORTED, "file_role_conflict")
    digest, used, strings = _settings(config, declared, engine)
    if default:
        text = "\n".join(strings).lower()
        if "inkling" not in text or "sq-10" not in text:
            raise _Unfit(UNSUPPORTED, "expected_sq10")
        for role, path in files:
            if os.stat(path).st_size < SQ10_MINIMUM[role]:
                raise _Unfit(MISSING, f"{role}_missing")
    if paths[0] not in used and (used or not default):
        raise _Unfit(UNSUPPORTED, "config_weights_mismatch")
    if not used:
        item.setdefault("notes", []).append("config_binding_unverified")
    item.setdefault("notes", []).extend(f"{role}_unreferenced" for role, path in files
                                        if used and role != "weights" and path not in used)
    _bind(item, store, engine=engine, config_digest=digest, files=files)
    _space(files)


def _legacy(settings, key, store):
    """profile.json の inkling と profiles。登録の規則は llm_switch.read_profile が正本。"""
    item = {"key": key, "slot": "inkling", "launch": LAUNCH_STRATA}

    def check(item):
        try:
            entry = sw.read_profile(key)
        except sw.Refused:
            raise _Unfit(UNSUPPORTED, "catalog_invalid") from None
        item["model"] = entry["inkling"]
        _strata(item, store, engine=entry["strata"], config=entry["config"], weights=[entry["weights"]],
                aux=[("draft", entry["draft"], True)], default=key == "inkling")
    return _checked(item, check)


def _definitions():
    """新しい形式の登録。無ければ空、全体が読めなければ None。"""
    path = sw.ROOT / DEFINITIONS
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return []
    except OSError:
        return None
    try:
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
            return None
        data = _load(path)
    except (OSError, ValueError, RecursionError):
        return None
    rows = data.get("candidates")
    if set(data) != {"version", "candidates"} or type(data["version"]) is not int or data["version"] != VERSION:
        return None
    return rows if isinstance(rows, list) else None


def _text(value):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 200


def _registered(settings, row, store, *, taken, room):
    key = row.get("id") if isinstance(row, dict) else None
    valid = isinstance(key, str) and _ID.fullmatch(key) is not None
    item = {"key": key if valid else "", "slot": "inkling", "launch": ""}

    def check(item):
        if not valid:
            raise _Unfit(UNSUPPORTED, "id_invalid")
        if taken:
            raise _Unfit(UNSUPPORTED, "id_conflict")
        if not room:
            raise _Unfit(UNSUPPORTED, "catalog_limit")
        # 定義に書けるのは決まった項目だけ。コマンドや環境変数を書いた定義は動かさない。
        if not _FIELDS <= set(row) <= _FIELDS | _OPTIONAL:
            raise _Unfit(UNSUPPORTED, "definition_fields")
        if row["launch"] not in _REGISTRABLE:
            raise _Unfit(UNSUPPORTED, "launch_unsupported")
        if (not all(_text(row[name]) for name in ("name", "model"))
                or not all(_text(row.get(name, "-")) for name in ("quantization", "revision"))):
            raise _Unfit(UNSUPPORTED, "definition_invalid")
        weights, aux, builds = row["weights"], row.get("aux", []), row["engine_builds"]
        if (not isinstance(weights, list) or not 0 < len(weights) <= 64 or not isinstance(aux, list) or len(aux) > 16
                or not isinstance(builds, list) or not builds
                or not all(isinstance(build, str) and _SHA.fullmatch(build) for build in builds)):
            raise _Unfit(UNSUPPORTED, "definition_invalid")
        for part in aux:
            if (not isinstance(part, dict) or set(part) != {"role", "path", "required"}
                    or type(part["required"]) is not bool or not isinstance(part["role"], str)
                    or not _ROLE.fullmatch(part["role"]) or part["role"] in ("weights", "engine")):
                raise _Unfit(UNSUPPORTED, "definition_invalid")
        item.update(launch=row["launch"], name=row["name"], model=row["model"],
                    quantization=row.get("quantization", ""), revision=row.get("revision", ""))
        if type(row["context"]) is not int:
            raise _Unfit(UNSUPPORTED, "definition_invalid")
        item["context"] = row["context"]
        if not sw.sufficient_context(row["context"]):
            raise _Unfit(UNSUPPORTED, "context_too_small")
        structured, metrics = row.get("structured_output"), row.get("metrics", [])
        if (structured is not None and structured not in STRUCTURED or not isinstance(metrics, list)
                or not set(metrics) <= METRICS):
            raise _Unfit(UNSUPPORTED, "capability_unknown")
        item.update(structured_output=structured, metrics=tuple(sorted(set(metrics))))
        _strata(item, store, engine=settings.get("strata"), config=row["config"], weights=weights,
                aux=[(part["role"], part["path"], part["required"]) for part in aux])
        if item["files"][0][2] not in builds:
            raise _Unfit(UNSUPPORTED, "engine_unverified")
    return _checked(item, check)


def _separable(items):
    """同じモデルIDの別構成は、設定ファイルも分かれている場合だけ認める。

    サーバーが返すのはモデルIDだけなので、設定が同じだと起動した実体を見分けられない。"""
    seen, result = {}, []
    for item in items:
        if item.status == READY and item.slot != "qwen":
            if seen.setdefault((item.model, item.config), item.identity) != item.identity:
                item = replace(item, status=UNSUPPORTED, reasons=("entity_indistinct",), identity="",
                               weights_identity="")
        result.append(item)
    return result


# ---- 現行の実体 ----

def _seconds(text):
    match = re.fullmatch(r"(?:(?:(\d+)-)?(\d+):)?(\d+):(\d+)", text)
    if not match:
        raise _Unfit(RECHECK, "baseline_unverified")
    days, hours, minutes, seconds = (int(part or 0) for part in match.groups())
    return ((days * 24 + hours) * 60 + minutes) * 60 + seconds


def _running(settings, candidates):
    """稼働中の実体に当たる候補。モデルIDに加えて、起動時の引数と、起動後にファイルが変わっていないことを確かめる。"""
    sw.verified_backend(require_idle=False)
    service = sw.current()
    inkling = (sw.ROOT / "active").exists()
    key = sw.read_profile().get("preset", "inkling") if inkling else "qwen"
    item = next((row for row in candidates if row.key == key), None)
    if item is None or item.status != READY:
        raise _Unfit(RECHECK, "baseline_" + (item.status if item else "unverified"))
    result = sw.run("/bin/ps", "-ww", "-o", "etime=,args=", "-p", str(service[2]))
    elapsed, _gap, args = result.stdout.strip().partition(" ")
    command = _original_command(settings) if not inkling else [
        settings["strata"], "serve", "--profile", sw.read_profile()["config"], "--port", "8080"]
    if result.returncode or args.strip() != " ".join(command):
        raise _Unfit(RECHECK, "baseline_unverified")
    started = time.time() - _seconds(elapsed)
    if any(os.stat(path).st_ctime > started + 2 for path in (item.config, *(row[1] for row in item.files))):
        raise _Unfit(RECHECK, "baseline_changed")
    return item


def inventory(*, baseline=True):
    """登録済みの候補を1件ずつ検査する。壊れた登録は理由を付けて残し、ほかの候補の検査は続ける。"""
    try:
        settings = _load(sw.ROOT / "profile.json")
    except (OSError, ValueError, RecursionError):
        raise PlanRefused("profile_unreadable") from None
    store = _digests()
    catalog = settings.get("profiles", {})
    legacy = [key for key in catalog if _ID.fullmatch(key)] if isinstance(catalog, dict) else []
    items = [_llama(settings, store)]
    items += [_legacy(settings, key, store) for key in ("inkling", *(k for k in legacy if k not in SLOTS))]
    rows = _definitions()
    keys = [row.get("id") for row in rows or () if isinstance(row, dict)]
    reserved = {item.key for item in items}
    for index, row in enumerate(rows or ()):
        key = row.get("id") if isinstance(row, dict) else None
        items.append(_registered(settings, row, store, taken=isinstance(key, str) and (key in reserved or keys.count(key) > 1),
                                 room=len(legacy) + index < LIMIT))
    items = _separable(items)
    current, reason = None, "" if baseline else "not_checked"
    if baseline:
        try:
            current = _running(settings, items)
        except _Unfit as exc:
            reason = exc.reason
        except (sw.Refused, OSError, ValueError, KeyError, TypeError, AttributeError,
                subprocess.SubprocessError, http.client.HTTPException):
            reason = "baseline_unverified"
    return Inventory(tuple(items), current, reason, rows is None)


# ---- 計画 ----

def _volumes(order):
    """ボリュームごとの、既存ファイルの容量と追加で要る空き。同じボリュームの用途はまとめる。"""
    places = [("home", sw.ROOT, 0), ("temporary", Path(tempfile.gettempdir()), 0)]
    seen = set()
    for item in order:
        for role, path, _value in item.files:
            if role != "engine" and path not in seen:
                seen.add(path)
                places.append(("models", Path(path).parent, os.stat(path).st_size))
    grouped = {}
    for role, path, size in places:
        row = grouped.setdefault(os.stat(path).st_dev, {"roles": [], "existing": 0, "required_free": sw.RESERVE,
                                                        "free": shutil.disk_usage(path).free})
        row["existing"] += size
        if role not in row["roles"]:
            row["roles"].append(role)
    return tuple(grouped.values())


def plan(selection, *, memory=None):
    """選んだ候補（Candidate.opaque の並び）の比較計画を作る。何も止めず、何も書かない。

    memory は呼び出し側が測ったメモリ圧迫と swap の初期値。RAM に収まることは保証しない。
    現行を確かめられない・候補が変わった・比べる相手が無いときは PlanRefused。"""
    if (not isinstance(selection, (list, tuple)) or not all(isinstance(row, str) for row in selection)
            or len(selection) > LIMIT + 2):
        raise PlanRefused("selection_invalid")
    found = inventory()
    if found.baseline is None:
        raise PlanRefused(found.baseline_reason)
    known = {item.opaque: item for item in found.candidates}
    if not set(selection) <= set(known):
        raise PlanRefused("candidate_changed")
    order, excluded = [found.baseline], []
    for opaque in dict.fromkeys(selection):
        item = known[opaque]
        if item is found.baseline:
            continue
        reason = (item.reasons[0] if item.status != READY else
                  "same_entity" if any(item.identity == other.identity for other in order) else "")
        if reason:
            excluded.append({"candidate": opaque, "key": item.key, "reason": reason})
        else:
            order.append(item)
    if len(order) < 2:
        raise PlanRefused("no_comparison", excluded)
    try:
        volumes = _volumes(order)
    except OSError:
        raise PlanRefused("candidate_changed", excluded) from None
    if any(row["free"] < row["required_free"] for row in volumes):
        raise PlanRefused("volume_space", excluded)
    memory = memory if isinstance(memory, dict) else {}
    state = {name: memory.get(name) if type(memory.get(name)) is int else None for name in ("pressure", "swap")}
    plan_id = "p-" + _hash([VERSION, found.definitions_broken, [_terms(item) for item in order],
                            [[row["key"], row["reason"]] for row in excluded]])
    return Plan(plan_id, tuple(order), tuple(excluded), volumes, dict(state, ram_fit="unverified"))


def _terms(item):
    return [item.key, item.slot, item.launch, item.model, item.identity, item.config, item.quantization,
            item.revision, item.context, item.structured_output, list(item.metrics), list(item.notes)]


def confirm(plan_id, selection, *, memory=None):
    """確認した計画が今も同じかを確かめて返す。実行側が最初の停止の前に呼ぶ。"""
    current = plan(selection, memory=memory)
    if current.plan_id != plan_id:
        raise PlanRefused("plan_changed", current.excluded)
    return current


def main():
    parser = argparse.ArgumentParser(description="登録済みモデルの一覧と識別情報の計算")
    parser.add_argument("action", choices=["list", "fingerprint"])
    parser.add_argument("keys", nargs="*", help="識別情報を計算する登録ID（省略時は全部）")
    args = parser.parse_args()
    if args.action == "fingerprint":
        print("計算したファイル:", fingerprint(args.keys or None))
    found = inventory(baseline=False)
    # エンジンのハッシュは candidates.json の engine_builds に書く値。
    engines = sorted({row[2] for item in found.candidates for row in item.files if row[0] == "engine" and row[2]
                      and item.launch == LAUNCH_STRATA})
    print(json.dumps(dict(found.public(), engine_builds=engines), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (sw.Refused, OSError) as exc:
        sys.exit(getattr(exc, "code", None) or type(exc).__name__)
