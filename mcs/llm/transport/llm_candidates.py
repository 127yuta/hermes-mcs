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
import struct
import subprocess
import sys
import tempfile
import time
import urllib.parse
from xml.parsers.expat import ExpatError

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

CHANGED = "llm_entity_changed"        # 検査した時点の実体と違う
UNVERIFIED = "llm_entity_unverified"  # 読めない・記録が無いなどで、同じとも違うとも言えない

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
_LLAMA_FILES = {"-m": "weights", "--model": "weights", "-mm": "vision", "--mmproj": "vision",
                "-md": "draft", "--model-draft": "draft"}
_LLAMA_IGNORED = {"--log-file", "--api-key-file"}  # モデルの動作に関わらず、変わり得るファイル
_LLAMA_ADAPTERS = {"--lora", "--lora-scaled", "--control-vector", "--control-vector-scaled"}
_LOG = ".log"                     # 動いている間に変わるので、識別に含めない
_SYSTEM_LIBRARIES = ("/usr/lib/", "/System/")
_LARGE = 1024**3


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
    """登録1件の検査結果。files は (役割, 実パス, ハッシュ)、paths は登録に
    書かれたままのパス、identity は実体の識別子で、確かめられなければ空。

    stamps は files と同じ並びの、検査した時点のファイルの状態。targets は paths と同じ並びの、リンクの向き先。argv と cwd は登録に書かれたパスでの起動方法、
    config_sha256 は設定ファイル（qwen では LaunchAgent）の内容。verify と running_matches はこの1件だけを見る。"""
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
    engine_build: str = ""
    config: str = ""
    config_sha256: str = ""
    files: tuple = ()
    stamps: tuple = ()
    paths: tuple = ()
    targets: tuple = ()
    argv: tuple = ()
    cwd: str = ""
    weights_identity: str = ""
    identity: str = ""
    status: str = UNSUPPORTED
    reasons: tuple = ()
    notes: tuple = ()
    size: int = 0

    @property
    def opaque(self):
        """画面用の不透明ID。登録名と実体に結び付くので、差し替えの後は別のIDになる。"""
        return candidate_id(self.key, self.slot, self.identity or self.status)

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


def candidate_id(key, slot, identity):
    """登録と測定時の識別情報を、計画に記録した不透明IDと照合するための値。"""
    return "c-" + _hash([key, slot, identity])[:20]


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def _read(path):
    with open(path, "rb") as stream:
        data = stream.read(JSON_LIMIT + 1)
    if len(data) > JSON_LIMIT:
        raise ValueError("too large")
    return data


def _parse(data):
    value = json.loads(data, object_pairs_hook=_unique)
    if not isinstance(value, dict):
        raise ValueError("not an object")
    return value


def _load(path):
    return _parse(_read(path))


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


def _strata_engine():
    """profile.json の strata の実行ファイルとライブラリ。どの候補も使えない端末でも識別子を示すため。"""
    try:
        return _engine({}, _load(sw.ROOT / "profile.json").get("strata"))
    except (OSError, ValueError, RecursionError, _Unfit):
        return []


def engine_build():
    """いまの Strata の識別子。candidates.json の engine_builds に書く値で、計算前なら None。"""
    store = _digests()
    rows = [(path, _known(store, path, os.stat(path))) for path in _strata_engine()]
    return _build(rows) if rows and all(value for _path, value in rows) else None


def _build(rows):
    return _hash([[os.path.basename(path), value] for path, value in rows])


def fingerprint(keys=None):
    """登録済みファイルのハッシュを1つずつ計算して保存し、計算した件数を返す。keys で候補を絞れる。

    数GBを読むので、管理者が候補を登録・差し替えたときに実行する。モデルは読み込まない。"""
    count = 0
    with sw.guard(sw.ROOT / "digests.lock"):
        store = _digests()
        paths = _strata_engine() + [
            path for item in inventory(baseline=False).candidates if keys is None or item.key in keys
            for _role, path, _value in item.files]
        for path in dict.fromkeys(paths):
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

def _file(item, value, reason):
    """登録に書かれたパスを実ファイルに解決する。書かれたパスは、稼働中の照合のために残す。"""
    if not isinstance(value, str) or not value or not os.path.isabs(value):
        raise _Unfit(UNSUPPORTED, "path_invalid")
    try:
        real = os.path.realpath(value, strict=True)
        info = os.stat(real)
        if not stat.S_ISREG(info.st_mode) or not info.st_size or not os.access(real, os.R_OK):
            raise _Unfit(MISSING, reason)
    except (OSError, ValueError):
        raise _Unfit(MISSING, reason) from None
    item.setdefault("paths", []).append(value)
    return real


def _load_commands(path):
    """Mach-O が読み込むライブラリと検索先。ほかの形式なら None。ファイルの先頭だけを読む。"""
    with open(path, "rb") as stream:
        magic = stream.read(4)
        if magic == b"\xca\xfe\xba\xbe":  # 複数の CPU 向け。この Mac の CPU の分だけを見る
            wanted = 0x0100000C if os.uname().machine == "arm64" else 0x01000007
            for _ in range(min(struct.unpack(">I", stream.read(4))[0], 16)):
                cpu, _sub, offset, _size, _align = struct.unpack(">5I", stream.read(20))
                if cpu == wanted:
                    stream.seek(offset)
                    magic = stream.read(4)
                    break
        if magic != b"\xcf\xfa\xed\xfe":
            return None
        header = stream.read(28)
        count, size = struct.unpack("<2I", header[12:20])
        data = stream.read(min(size, BLOCK))
    libraries, search, offset = [], [], 0
    for _ in range(count):
        command, length = struct.unpack_from("<2I", data, offset)
        if length < 8:
            break
        rows = (libraries if command in (0xC, 0x80000018, 0x8000001F) else
                search if command == 0x8000001C else None)
        if rows is not None:
            start = struct.unpack_from("<I", data, offset + 8)[0]
            rows.append(data[offset + start:offset + length].split(b"\0")[0].decode())
        offset += length
    return libraries, search


def _engine(item, value):
    """実行ファイルと、それが読み込むシステム以外のライブラリ。本体の処理がライブラリ側にある構成もある。"""
    main = _file(item, value, "engine_missing")
    if not os.access(main, os.X_OK):
        raise _Unfit(MISSING, "engine_missing")
    if os.stat(main).st_mode & stat.S_IWOTH:
        raise _Unfit(UNSUPPORTED, "engine_permission")
    found, queue, search = [main], [main], []
    while queue:
        path = queue.pop(0)
        try:
            libraries, paths = _load_commands(path) or (["@rpath/unknown"], [])
        except (OSError, ValueError, struct.error):
            raise _Unfit(UNSUPPORTED, "engine_unreadable") from None

        def expand(text, folder=os.path.dirname(path)):
            return text.replace("@loader_path", folder).replace("@executable_path", os.path.dirname(main))
        search += [expand(text) for text in paths]
        for library in libraries:
            if library.startswith(_SYSTEM_LIBRARIES):
                continue
            places = ([library.replace("@rpath", folder, 1) for folder in search] if library.startswith("@rpath")
                      else [expand(library)])
            place = next((row for row in places if os.path.isfile(row)), None)
            if place is None:
                if not all(row.startswith(_SYSTEM_LIBRARIES) for row in places) or not places:
                    item.setdefault("notes", []).append("engine_library_unresolved")
                continue
            real = _file(item, place, "engine_missing")
            if real not in found:
                if len(found) >= 64:
                    raise _Unfit(UNSUPPORTED, "engine_unreadable")
                found.append(real)
                queue.append(real)
    return found


def _walk(value, keys=()):
    """文字列の値と、そこまでのキー。監視・ブラウザ・遅延ロードは、どの階層で有効でも拒む。"""
    if isinstance(value, dict):
        for name, item in value.items():
            if name in _FORBIDDEN and item:
                raise _Unfit(UNSUPPORTED, "config_unsafe")
            if name != "$schema":
                yield from _walk(item, (*keys, name))
    elif isinstance(value, list):
        for item in value:
            yield from _walk(item, keys)
    elif isinstance(value, str):
        yield keys, value


def _replaced(value, names):
    """ファイルを指す値を中身の識別子に置き換える。置き場所だけが違う同じ構成を同じ実体にするため。"""
    if isinstance(value, dict):
        return {key: _replaced(item, names) for key, item in value.items()}
    if isinstance(value, list):
        return [_replaced(item, names) for item in value]
    return ["file", names[value]] if isinstance(value, str) and value in names else value


def _host(value):
    text = value.strip()
    if text.startswith("["):
        return text[1:].split("]")[0]
    return text.rsplit(":", 1)[0] if text.count(":") == 1 else text


def _settings(item, path, declared, engine, adopt):
    """起動設定を構造として読み、(設定, {値: 参照しているパス}, 登録に無いファイル) を返す。

    Strata の設定の項目名は仮定しない。値がパスとして指すファイルと、宣言されたファイルを照合する。
    設定にフォルダの値があれば、ファイル名だけの値はそのフォルダからも探す。adopt は、補助ファイルを書く欄の
    無い既存形式で、登録に無いファイルを拒まずに識別へ含めること。"""
    try:
        body = _read(path)
        data = _parse(body)
        leaves = list(_walk(data))
    except (OSError, ValueError, RecursionError):
        raise _Unfit(UNSUPPORTED, "config_invalid") from None
    item["config_sha256"] = hashlib.sha256(body).hexdigest()
    used, extra, names, home = {}, [], {os.path.basename(row) for row in declared}, os.path.dirname(path)
    texts = []
    for keys, value in leaves:
        if _HOST_KEYS & set(keys) and _host(value) not in _LOOPBACK:
            raise _Unfit(UNSUPPORTED, "remote_endpoint")
        if "://" in value:
            try:
                host = urllib.parse.urlsplit(value).hostname
            except ValueError:
                host = None
            if host not in _LOOPBACK:
                raise _Unfit(UNSUPPORTED, "remote_endpoint")
        elif value and "\0" not in value and len(value) < 1024:
            texts.append(value)
    folders = [value for value in texts if os.path.isabs(value) and os.path.isdir(value)]
    if folders:
        item.setdefault("notes", []).append("config_folder_reference")
    for value in texts:
        found = {}
        for folder in (home, *folders):
            path = os.path.join(folder, value)
            if os.path.isfile(path):
                found.setdefault(os.path.realpath(path), path)
        if not found:
            unknown = value.lower().endswith(_MODEL_SUFFIX) or os.path.basename(value) in names
        elif set(found) <= set(engine) or value.lower().endswith(_LOG):
            continue
        else:
            real = next(iter(found))
            own = real in declared
            unknown = len(found) != 1 or not own and (not adopt or os.path.basename(value) in names)
            if not unknown:
                used[value] = real
                item["paths"].append(found[real])  # 設定の中のリンクも、稼働中の照合で確かめる
                if not own and real not in extra:
                    extra.append(_file(item, found[real], "extra_missing"))
        if unknown:
            # 宣言していないファイルや、同じ名前の別の場所のファイルを読む設定。
            raise _Unfit(UNSUPPORTED, "config_undeclared_file")
    return data, used, extra


def _parts(paths):
    return [_SHARD.fullmatch(os.path.basename(path)) for path in paths]


def _shards(paths):
    """分割した重みが全部そろっているかを確かめ、番号の順に並べる添字を返す。

    名前はリンク先ではなく登録に書かれたもので見る。登録の並びが違うだけの同じ構成を、同じ実体にするため。"""
    parts = _parts(paths)
    if not any(parts):
        parts = _parts([os.path.realpath(path) for path in paths])
    if not any(parts):
        return range(len(paths))
    if (not all(parts) or len({(part[1], part[3], part[4]) for part in parts}) != 1
            or sorted(int(part[2]) for part in parts) != list(range(1, int(parts[0][3]) + 1))):
        raise _Unfit(MISSING, "shards_incomplete")
    return sorted(range(len(paths)), key=lambda index: parts[index][2])


def _siblings(value):
    """重みを1つしか書けない登録で、残りの分割を同じフォルダから挙げる。"""
    if not isinstance(value, str):
        return [value]
    if not _parts([value])[0]:
        value = os.path.realpath(value) if _parts([os.path.realpath(value)])[0] else value
    part = _parts([value])[0]
    if not part or not 0 < int(part[3]) <= 64:
        return [value]
    folder = os.path.dirname(value)
    return [os.path.join(folder, f"{part[1]}-{number:05d}-of-{part[3]}{part[4]}")
            for number in range(1, int(part[3]) + 1)]


def _bind(item, store, *, engine, settings, used, files):
    """ファイルの保存済みハッシュから実体の識別子を作る。1つでも無ければ recheck にする。

    settings は起動設定か引数、used はその中でファイルを指す値と実パスの対応。"""
    rows, stamps, size = [], [], 0
    for role, path in [*(("engine", path) for path in engine), *files]:
        info = os.stat(path)
        rows.append((role, path, _known(store, path, info)))
        stamps.append(tuple(_stamp(info)))
        size += info.st_size if role != "engine" else 0
    item.update(files=tuple(rows), stamps=tuple(stamps), size=size)
    if not all(row[2] for row in rows):
        raise _Unfit(RECHECK, "fingerprint_needed")
    values = {path: value for _role, path, value in rows}
    build = _build([(path, value) for role, path, value in rows if role == "engine"])
    extras = [[role, value] for role, _path, value in rows if role not in ("engine", "weights")]
    if item["launch"] == LAUNCH_STRATA:  # Qwen では、引数の順が LoRA の中身と倍率の対応を表す
        extras.sort()
    weights = _hash([[value for role, _path, value in rows if role == "weights"], extras])
    config = _hash(_replaced(settings, {text: values[path] for text, path in used.items()}))
    item.update(engine_build=build, weights_identity=weights,
                identity=_hash([item["launch"], build, config, weights]))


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
    item["notes"] = tuple(dict.fromkeys(item.get("notes", ())))
    item["paths"] = tuple(item.get("paths", ()))
    item["targets"] = tuple(map(os.path.realpath, item["paths"]))
    if status == UNSUPPORTED:
        item.update(identity="", weights_identity="")
    return Candidate(**item, status=status, reasons=reasons)


# ---- 登録の読取り ----

def _llama(settings, store):
    """元の LaunchAgent。引数から実行ファイルと重みを読み取れる構成だけを扱う。"""
    item = {"key": "qwen", "slot": "qwen", "launch": LAUNCH_LLAMA, "model": settings.get("qwen")}

    def check(item):
        path = _original(settings)
        command, folder, digest = _original_command(path)
        item.update(config=str(path), config_sha256=digest, argv=tuple(command), cwd=folder)
        files, used, index = [], {}, 1
        while index < len(command):
            option, joined, value = command[index].partition("=")
            role = _LLAMA_FILES.get(option)
            if role and not joined:
                index += 1
                value = command[index] if index < len(command) else ""
            if role == "weights":
                paths = [_file(item, row, "weights_missing") for row in _siblings(value)]
                files += [(role, path) for path in paths]
                used[value] = paths[0]
            elif role:
                files.append((role, _file(item, value, f"{role}_missing")))
                used[value] = files[-1][1]
            elif option in _LLAMA_IGNORED:
                index += not joined
            else:
                # ほかの引数が指すファイル（LoRA やひな形など）も中身で識別する。
                adapter = option in _LLAMA_ADAPTERS
                if adapter and not joined:
                    index += 1
                    value = command[index] if index < len(command) else ""
                elif not joined:
                    value = option
                found = 0
                for part in value.split(","):
                    name = re.sub(r":-?[0-9.]+$", "", part) if adapter else part
                    path = os.path.join(folder, name)
                    if part and os.path.isfile(path):
                        files.append(("extra", _file(item, path, "extra_missing")))
                        found += 1
                        if name == part:  # 倍率の付いた値は、倍率ごと識別に残す
                            used[part] = files[-1][1]
                if adapter and found != len(value.split(",")):
                    raise _Unfit(UNSUPPORTED, "launch_agent_unsupported")
            index += 1
        if sum(_LLAMA_FILES.get(part.partition("=")[0]) == "weights" for part in command[1:]) != 1:
            raise _Unfit(UNSUPPORTED, "launch_agent_unsupported")
        _bind(item, store, engine=_engine(item, command[0]),
              settings=_strip_llama_log_verbosity(command[1:]), used=used, files=files)
        _space(files)
    return _checked(item, check)


def _strip_llama_log_verbosity(args):
    """Exclude log-verbosity flags from candidate identity since they do not affect model outputs."""
    out = []
    index = 0
    while index < len(args):
        part = args[index]
        if part in ("-lv", "--log-verbosity"):
            index += 2
            continue
        if part.startswith(("-lv=", "--log-verbosity=")):
            index += 1
            continue
        out.append(part)
        index += 1
    return out


def _original(settings):
    label = settings.get("label")
    if label not in sw.LABELS:
        raise _Unfit(UNSUPPORTED, "launch_agent_unsupported")
    return Path.home() / "Library/LaunchAgents" / (label + ".plist")


def _original_command(path):
    """記録用の外側のコマンド（run_log exec … --）を除いた、常駐サーバー自身の引数・作業フォルダと、定義のハッシュ。"""
    try:
        body = _read(path)
        data = plistlib.loads(body)
        command, folder = data["ProgramArguments"], data.get("WorkingDirectory", "/")
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ExpatError):
        raise _Unfit(UNSUPPORTED, "launch_agent_unsupported") from None
    if not isinstance(command, list) or not isinstance(folder, str):
        raise _Unfit(UNSUPPORTED, "launch_agent_unsupported")
    if "--" in command and "exec" in command[:command.index("--")]:
        command = command[command.index("--") + 1:]
    if not command or not all(isinstance(part, str) for part in command):
        raise _Unfit(UNSUPPORTED, "launch_agent_unsupported")
    return command, folder, hashlib.sha256(body).hexdigest()


def _strata(item, store, *, engine, config, weights, aux, default=False, adopt=False):
    """strata serve で起動する構成の共通の検査。weights の先頭が入口のファイル。"""
    written = engine, config
    engine = _engine(item, engine)
    config = item["config"] = _file(item, config, "config_missing")
    # 切替が起動する形（llm_switch.preflight）と同じ引数。リンクは解決せず、向き先が変わったかは別に確かめる。
    binary, profile = map(Path, written)
    item.update(argv=(str(binary), "serve", "--profile", str(profile), "--port", "8080"), cwd=str(profile.parent))
    paths = [_file(item, value, "weights_missing") for value in weights]
    entry = paths[0]
    paths = [paths[index] for index in _shards(weights)]
    files = [("weights", path) for path in paths]
    for role, value, required in aux:
        try:
            files.append((role, _file(item, value, f"{role}_missing")))
        except _Unfit as exc:
            if required or exc.status != MISSING:
                raise
            item.setdefault("notes", []).append(f"{role}_absent")
    declared = {path for _role, path in files}
    if len(declared) != len(files):
        raise _Unfit(UNSUPPORTED, "file_role_conflict")
    data, used, extra = _settings(item, config, declared, engine, adopt)
    if default:
        text = json.dumps(data, ensure_ascii=False).lower()
        if "inkling" not in text or "sq-10" not in text:
            raise _Unfit(UNSUPPORTED, "expected_sq10")
        for role, path in files:
            if os.stat(path).st_size < SQ10_MINIMUM[role]:
                raise _Unfit(MISSING, f"{role}_missing")
    files += [("extra", path) for path in extra]
    referenced = set(used.values())
    if entry not in referenced and (
            referenced & declared or not default or any(path.lower().endswith(_MODEL_SUFFIX) for path in extra)):
        raise _Unfit(UNSUPPORTED, "config_weights_mismatch")
    if entry not in referenced:
        item.setdefault("notes", []).append("config_binding_unverified")
    item.setdefault("notes", []).extend(f"{role}_unreferenced" for role, path in files
                                        if entry in referenced and role != "weights" and path not in referenced)
    _bind(item, store, engine=engine, settings=data, used=used, files=files)
    _space(files)


def _legacy(settings, key, store):
    """profile.json の inkling と profiles。登録の規則は llm_switch.read_profile が正本。"""
    valid = isinstance(key, str) and _ID.fullmatch(key) is not None
    item = {"key": key if valid else "", "slot": "inkling", "launch": LAUNCH_STRATA}

    def check(item):
        if not valid:
            raise _Unfit(UNSUPPORTED, "id_invalid" if key else "catalog_invalid")
        try:
            entry = sw.read_profile(key)
        except sw.Refused:
            raise _Unfit(UNSUPPORTED, "catalog_invalid") from None
        item["model"] = entry["inkling"]
        _strata(item, store, engine=entry["strata"], config=entry["config"], weights=_siblings(entry["weights"]),
                aux=[("draft", entry["draft"], True)], default=key == "inkling", adopt=True)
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
        if item["engine_build"] not in builds:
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


def _running(candidates):
    """稼働中の実体に当たる候補。モデルIDに加えて、起動時の引数と、起動後にファイルが変わっていないことを確かめる。"""
    sw.verified_backend(require_idle=False)
    service = sw.current()
    key = sw.read_profile().get("preset", "inkling") if (sw.ROOT / "active").exists() else "qwen"
    item = next((row for row in candidates if row.key == key), None)
    if item is None or item.status != READY:
        raise _Unfit(RECHECK, "baseline_" + (item.status if item else "unverified"))
    code, notes = running_matches(item, service[2])
    if code:
        raise _Unfit(RECHECK, "baseline_changed" if code == CHANGED else "baseline_unverified")
    return replace(item, notes=tuple(dict.fromkeys((*item.notes, *notes))))


def _place(info):
    return info.st_dev, info.st_ino


def _links(path):
    """パスの途中を含むリンク。"""
    result, pending, current = [], list(Path(path).parts), ""
    while pending and len(result) < 40:
        current = os.path.join(current, pending.pop(0))
        if os.path.islink(current):
            result.append(current)
            target = os.path.join(os.path.dirname(current), os.readlink(current))
            pending, current = [*Path(os.path.normpath(target)).parts, *pending], ""
    return result


def _opened(group):
    """稼働中のプロセス群が開いているか割り当てているファイルの (場所, 大きさ, 名前, PID)。"""
    result = sw.run("/usr/sbin/lsof", "-nP", "-a", "-g", str(group), "-FtDisn")
    rows, row, pid = [], {}, ""
    for line in [*result.stdout.splitlines(), "f"]:
        if line[:1] in ("f", "p"):
            if row.get("t") == "REG" and row.get("D", "").startswith("0x") and row.get("i", "").isdecimal():
                size = int(row["s"]) if row.get("s", "").isdecimal() else 0
                rows.append(((int(row["D"], 16), int(row["i"])), size, row.get("n", ""), pid))
            row, pid = {}, line[1:] if line[0] == "p" else pid
        elif line:
            row[line[0]] = line[1:]
    return rows


# ---- 1件だけの起動方法と照合 ----

def _launchable(item):
    """起動方法とファイルがそろった、この版で扱える構成か。ハッシュが未計算のものも含む。"""
    return bool(item.launch in (LAUNCH_LLAMA, LAUNCH_STRATA) and item.status in (READY, RECHECK) and item.argv
                and item.files and len(item.files) == len(item.stamps) and item.config_sha256)


def launch_spec(item):
    """検査した時点の起動方法 {argv, cwd}。argv は記録用の外側のコマンドを除いた、サーバー自身の引数。

    ほかの登録や設定は読まない。起動できる形がそろっていなければ PlanRefused。"""
    if not _launchable(item):
        raise PlanRefused(UNVERIFIED)
    return {"argv": list(item.argv), "cwd": item.cwd}


def verify(item, *, rehash=False):
    """検査した時点から実体が変わっていなければ None、変わっていれば固定コード。何も書かない。

    見るのはこの1件だけで、ほかの登録や profile.json は読まない。rehash は、状態が変わったファイルに限り内容の
    ハッシュを計算し直して、検査した時点の値と比べる。その値が無ければ、確かめられないと返す。"""
    try:
        if not _launchable(item) or not os.access(item.argv[0], os.X_OK):
            return UNVERIFIED
        # 設定は小さいので毎回読む。内容と参照先が同じなら、ファイルと合わせて識別子も同じになる。
        if hashlib.sha256(_read(item.config)).hexdigest() != item.config_sha256:
            return CHANGED
        # リンクは1本ずつ比べる。向き先を互いに入れ替えると、ファイルの集まりは同じでも役割や倍率の対応が変わる。
        real = {item.config, *(row[1] for row in item.files)}
        if any(os.path.realpath(path, strict=True) != target or target not in real
               for path, target in zip(item.paths, item.targets, strict=True)):
            return CHANGED
        for (_role, path, value), stamp in zip(item.files, item.stamps, strict=True):
            info = os.stat(path)
            if _stamp(info) == list(stamp):
                continue
            if not rehash:
                return CHANGED
            if not value:
                return UNVERIFIED
            if info.st_size != stamp[1] or _digest(path)[-1] != value:
                return CHANGED
    except (_Unfit, OSError, ValueError):
        return UNVERIFIED
    return None


def running_matches(item, pid):
    """pid がこの実体を動かしているかを (固定コードか None, 注記) で返す。active と preset は読まない。

    None は食い違いが無いことだけを表す。注記に running_files_unobserved があれば、重みを開いているところは
    観測できていないので、起動や解放に成功した証拠にしない。pid はプロセス群の先頭でなければ観測できない。
    応答しているサーバーがこの pid であることは、呼び出し側が別に確かめる。"""
    if not _launchable(item):
        return UNVERIFIED, ()
    try:
        return _compared(item, pid)
    except (_Unfit, sw.Refused, OSError, ValueError, subprocess.SubprocessError):
        return UNVERIFIED, ()


def _compared(item, pid):
    # 言語の指定が無い常駐では ps が日本語のパスを崩すため、文字コードを決めて呼ぶ。
    result = sw.run("/usr/bin/env", "LC_ALL=en_US.UTF-8", "/bin/ps", "-ww", "-o", "etime=,args=", "-p", str(pid))
    elapsed, _gap, args = result.stdout.strip().partition(" ")
    args = args.strip()
    with open(item.files[0][1], "rb") as stream:
        wrapped = stream.read(2) == b"#!"  # 起動用のスクリプトは、別の実行ファイルの引数として見える
    if result.returncode or not (args == " ".join(item.argv)
                                 or wrapped and args.endswith(" " + " ".join(item.argv[1:]))):
        return UNVERIFIED, ()
    started = time.time() - _seconds(elapsed)
    changed = [os.stat(path).st_ctime for path in (item.config, *(row[1] for row in item.files))]
    changed += [os.lstat(link).st_ctime for path in item.paths for link in _links(path)]
    if any(stamp > started + 2 for stamp in changed):
        return CHANGED, ()
    opened = _opened(pid)
    declared = {_place(os.stat(row[1])) for row in item.files}
    weights = {_place(os.stat(path)) for role, path, _value in item.files if role == "weights"}
    held = {place for place, _size, _name, _pid in opened}
    if any((size >= _LARGE or name.lower().endswith(_MODEL_SUFFIX)) and place not in declared
           for place, size, name, _pid in opened) or held & weights and not weights <= held:
        return CHANGED, ()
    notes = []
    if not held & weights:
        # 重みを読み終えて閉じるサーバーでは照合できない。起動後の変更の検査だけに頼ることを示す。
        notes.append("running_files_unobserved")
    if any(name.endswith((".so", ".dylib")) and not name.startswith(_SYSTEM_LIBRARIES) and place not in declared
           and owner == str(pid) for place, _size, name, owner in opened):  # 記録用の子プロセスは数えない
        notes.append("engine_library_unresolved")
    return None, tuple(notes)


def inventory(*, baseline=True):
    """登録済みの候補を1件ずつ検査する。壊れた登録は理由を付けて残し、ほかの候補の検査は続ける。"""
    try:
        settings = _load(sw.ROOT / "profile.json")
    except (OSError, ValueError, RecursionError):
        raise PlanRefused("profile_unreadable") from None
    store = _digests()
    catalog = settings.get("profiles", {})
    legacy = list(catalog) if isinstance(catalog, dict) else [""]
    items = [_llama(settings, store)]
    items += [_legacy(settings, key, store) for key in ("inkling", *(k for k in legacy if k not in SLOTS))]
    rows = _definitions()
    keys = [row.get("id") for row in rows or () if isinstance(row, dict)]
    reserved = {item.key for item in items if item.key}
    for index, row in enumerate(rows or ()):
        key = row.get("id") if isinstance(row, dict) else None
        items.append(_registered(settings, row, store, taken=isinstance(key, str) and (key in reserved or keys.count(key) > 1),
                                 room=len(legacy) + index < LIMIT))
    items = _separable(items)
    current, reason = None, "" if baseline else "not_checked"
    if baseline:
        try:
            current = _running(items)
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
        if opaque == found.baseline.opaque:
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
    print(json.dumps(dict(found.public(), engine_builds=[build] if (build := engine_build()) else []),
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (sw.Refused, OSError) as exc:
        sys.exit(getattr(exc, "code", None) or type(exc).__name__)
