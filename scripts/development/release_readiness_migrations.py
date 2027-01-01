"""固定した公開版と候補の台帳更新資料を照合する。履歴の Python と SQL は実行しない。"""
from __future__ import annotations

import ast
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import re
import sys

import release_notes
import release_readiness_git as git

# 検査器と同じ checkout の純粋なファイル解析だけを使う。検査対象を import path に入れない。
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcs/homecare/core"))
try:
    from homecare_store import shipped_migrations
finally:
    sys.path.pop(0)


_SCHEMA = "tests/fixtures/schema_upgrade/"
_ORIGINS = _SCHEMA + "origins.json"
_PATHS = _SCHEMA + "update-paths.json"
_LEDGER = "mcs/core/ledger.py"
_ENTRIES = {"mcs/ops/mcs_update.py", "mcs_standalone/__main__.py", "mcs/core/mcs_runtime.py"}
_PATH_TEST = "tests/ops/test_supported_update_paths.py"
_HOME_TEST = "tests/homecare/test_homecare_schema_contract.py"
_HOME = "tests/fixtures/homecare_released_migrations.json"
_SHIPPED_DECL = "mcs/homecare/homecare_shipped.py"
# 同梱職種の宣言が無かった版（v1.5.x まで）の固定した履歴。新しい版は宣言ファイルだけを見る。
_LEGACY_MODULES = ("core", "pharmacy")
_TESTS = {
    "tests/core/test_supported_schema_upgrade.py": "test_the_latest_release_upgrades_to_the_fresh_ledger_schema",
    "tests/ops/test_release_origin_tick.py": "test_origin_migration_tick_extract_snapshot_view",
    "tests/homecare/test_released_migrations.py": "test_released_migration_files_are_unchanged",
}


def _require(condition):
    if not condition:
        raise ValueError


@contextmanager
def _check(blockers, code):
    """不正な記録や Git の失敗を、入力値を含めず検査項目ごとに報告する。"""
    try:
        yield
    except (ValueError, KeyError, TypeError, IndexError, SyntaxError, RecursionError, OverflowError):
        blockers.append(code)


def _unique(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result)
        result[key] = value
    return result


def _json(raw):
    obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    _require(isinstance(obj, dict))
    return obj


def _manifest(repo, sha, path):
    doc = _json(git.blob(repo, sha, path))
    _require(doc["synthetic"] is True and type(doc["format"]) is int and doc["format"] == 1)
    return doc


def _assignment(body, name):
    value, = [stmt.value for stmt in body if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1
              and isinstance(stmt.targets[0], ast.Name) and stmt.targets[0].id == name]
    return value


def _constant(node):
    _require(isinstance(node, ast.Constant) and type(node.value) in (int, str))
    return node.value


def _test(tree, name):
    test, = [stmt for stmt in tree.body if isinstance(stmt, ast.FunctionDef) and stmt.name == name]
    _require(any(isinstance(node, ast.Assert) for node in ast.walk(test)))
    _require(all(isinstance(d, ast.Call) and ast.unparse(d.func) == "pytest.mark.parametrize"
                 for d in test.decorator_list))
    return test


def _schema_version(source):
    version = _constant(_assignment(ast.parse(source.decode("utf-8")).body, "SCHEMA_VERSION"))
    _require(type(version) is int and version > 0)
    return version


def _sources(origin):
    deps = _unique((item["source"], item["source_sha256"]) for item in origin["dependencies"])
    _require(origin["source"] == _LEDGER and _LEDGER not in deps
             and "mcs/core/ledger_schema.py" in deps
             and all(re.fullmatch(r"mcs/core/[a-z0-9_]+\.py", name) for name in deps))
    return {_LEDGER: origin["source_sha256"], **deps}


def _origins(repo, previous_sha, candidate_sha, previous_tag, before, after):
    previous = before["releases"]
    origin = after["releases"][-1]
    _require(before["pre_release_shapes"] == after["pre_release_shapes"]
             and after["releases"][:-1] == previous
             and len({row["release"] for row in after["releases"]}) == len(previous) + 1
             and origin["release"] == previous_tag and origin["commit"] == previous_sha
             and origin["update_route"] == "automatic")
    recorded = _sources(origin)
    _require(_sources(previous[-1]).keys() <= recorded.keys() <= git.files(repo, candidate_sha))
    sources = git.blobs(repo, previous_sha, recorded)
    _require({name: hashlib.sha256(raw).hexdigest() for name, raw in sources.items()} == recorded)
    schema = _schema_version(sources[_LEDGER])
    _require(type(origin["schema_version"]) is int and origin["schema_version"] == schema
             and _schema_version(git.blob(repo, candidate_sha, _LEDGER)) >= schema)


def _fixtures(repo, previous_sha, sha, origins):
    tree = git.tree(repo, sha)
    for path, info in git.tree(repo, previous_sha).items():
        if path.startswith(_SCHEMA) and path.endswith(".sql"):
            _require(tree.get(path) == info)
    shapes = origins["pre_release_shapes"] + origins["releases"]
    names = {row["fixture"] for row in shapes}
    _require(all(re.fullmatch(r"shape-[1-9][0-9]*\.sql", name) for name in names))
    files = git.blobs(repo, sha, [_SCHEMA + name for name in names])
    for row in shapes:
        raw = files[_SCHEMA + row["fixture"]]
        _require(hashlib.sha256(raw).hexdigest() == row["fixture_sha256"]
                 and re.search(rb"(?im)^CREATE\s+TABLE\s+", raw))
        pragma, = re.findall(rb"(?im)^PRAGMA\s+user_version\s*=\s*([0-9]+)\s*;", raw)
        _require(int(pragma) == row["schema_version"])
    latest = shapes[-1]
    if all(row["fixture"] != latest["fixture"] for row in shapes[:-1]):
        header = f"-- Audit-only schema from the exact {latest['release']} tag {latest['commit']} "
        _require(files[_SCHEMA + latest["fixture"]].startswith(header.encode()))
    return files


def _reuse(origins, files, proof, candidate):
    """既存の DDL を共有するときは、同じ番号でも生成元が変わっていれば別途照合を求める。"""
    latest = origins["releases"][-1]

    def ddl(row):
        raw = files[_SCHEMA + row["fixture"]]
        return raw.partition(b"\n")[2].strip() if raw.startswith(b"--") else raw.strip()

    current = ddl(latest)
    reused = [r for r in origins["releases"][:-1] if ddl(r) == current]
    if reused:
        # 初期 DDL は ledger_schema と ledger_* の各定義が生成する。
        # ledger.py は schema 番号を渡すため、番号を _origins で別に照合する。
        def inputs(row):
            return {path: digest for path, digest in _sources(row).items()
                    if path.startswith("mcs/core/ledger_")}

        if inputs(reused[-1]) != inputs(latest):
            # Only the output of the isolated extraction is supplied. Compare it with
            # the committed shape, independently of the historical source hashes.
            digest = hashlib.sha256(current).hexdigest()
            _require(isinstance(proof, dict) and proof.get("release_sha") == latest["commit"]
                     and proof.get("candidate_sha") == candidate and proof.get("ddl_sha256") == digest
                     and proof.get("result") == "passed"
                     and all(type(proof[k]) is int and 0 < proof[k] < 2**53 for k in ("run_id", "attempt")))
            return {"run_id": proof["run_id"], "attempt": proof["attempt"], "ddl_sha256": digest}


def _paths(before, after, previous_tag, target):
    _require(before["target"]["version"] == previous_tag
             and after["target"] == {**before["target"], "version": target}
             and after["origins"] == "origins.json"
             and before["historical_paths"] == after["historical_paths"])
    features = {"release": previous_tag, "updater": True, "standalone": True}
    routes = [{"source": previous_tag, "runtime": "hermes", "entry": "target_bootstrap", "external_plan": None},
              {"source": previous_tag, "runtime": "standalone", "entry": "host",
               "external_plan": "standalone_external_apply"}]
    _require(after["source_features"][-1]["updater"] is True
             and after["source_features"][-1]["standalone"] is True
             and after["source_features"] == before["source_features"] + [features]
             and after["current_paths"][:-2] == before["current_paths"]
             and all(route in after["current_paths"][-2:] for route in routes))


def _expected_sources(node):
    # 既存テストの固定した集合内包表記のみ認識する。任意の range や式は実行しない。
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        prefix = ast.parse('{f"v1.0.{n}" for n in range(30)}', mode="eval").body
        _require(ast.dump(node.left) == ast.dump(prefix))
        return {f"v1.0.{n}" for n in range(30)} | _expected_sources(node.right)
    _require(isinstance(node, ast.Set))
    return {_constant(item) for item in node.elts}


def _tests(repo, sha, target, origins):
    files = git.blobs(repo, sha, [_PATH_TEST, *_TESTS])
    for path, name in _TESTS.items():
        _test(ast.parse(files[path].decode("utf-8")), name)
    tree = ast.parse(files[_PATH_TEST].decode("utf-8"))
    test = _test(tree, "test_manifest_preserves_exact_historical_26_and_supported_sources")
    latest = origins["releases"][-1]
    expected = {"MANIFEST['target']['version']": target,
                **{f"RELEASES[-1]['{key}']": latest[key] for key in ("release", "schema_version", "fixture")}}
    for stmt in test.body:
        if isinstance(stmt, ast.Assert) and isinstance(stmt.test, ast.Compare):
            cmp = stmt.test
            key = ast.unparse(cmp.left)
            if key in expected:
                _require(len(cmp.ops) == 1 and isinstance(cmp.ops[0], ast.Eq)
                         and _constant(cmp.comparators[0]) == expected.pop(key))
    _require(not expected)
    _require(any(isinstance(stmt, ast.Assert)
                 and ast.unparse(stmt.test) == "{origin['release'] for origin in RELEASES} == expected_sources"
                 for stmt in test.body))
    _require(_expected_sources(_assignment(test.body, "expected_sources"))
             == {row["release"] for row in origins["releases"]})


def _declared_modules(repo, sha):
    """その版が同梱すると宣言した職種の並び。宣言の無い古い版だけ固定の履歴へたどる。

    SQL ファイルの有無から職種を推測しない。宣言は文字列の組だけを持つ純粋な資料で、
    実行時の職種 API をこちらへ import しない。"""
    if _SHIPPED_DECL not in git.tree(repo, sha):
        return _LEGACY_MODULES
    raw, = git.blobs(repo, sha, [_SHIPPED_DECL]).values()
    value = _assignment(ast.parse(raw.decode("utf-8")).body, "SHIPPED")
    _require(isinstance(value, ast.Tuple) and value.elts)
    names = tuple(_constant(item) for item in value.elts)
    _require(all(type(name) is str and re.fullmatch(r"[a-z][a-z0-9_]*", name) for name in names)
             and len(set(names)) == len(names) and "core" not in names)
    return ("core", *names)


def _shipped(repo, sha):
    """その版の宣言どおりの同梱集合と移行順。未登録・欠番・宣言外の SQL はここで拒否する。"""
    declared = _declared_modules(repo, sha)
    paths = [p for p in git.tree(repo, sha) if p.startswith("mcs/homecare/") and "/migrations/" in p]
    migrations = shipped_migrations(git.blobs(repo, sha, paths).items())
    _require(set(migrations) == set(declared) and sum(map(len, migrations.values())) == len(paths))
    files = {name: {file: digest for _, file, digest in entries} for name, entries in migrations.items()}
    return declared, files


def _counts(tree, legacy=False):
    def literal(node):
        if isinstance(node, ast.Dict):
            return _unique((_constant(k), literal(v)) for k, v in zip(node.keys, node.values))
        return _constant(node)

    # v1.5.1 のテストは v1.5.0 の件数だけを固定していた。
    if legacy:
        return {"v1.5.0": literal(_assignment(tree.body, "RELEASED_V150"))}
    return literal(_assignment(tree.body, "RELEASED_COUNTS"))


def _homecare(repo, previous_sha, candidate_sha, previous_tag, released, candidate):
    """前版と対象版それぞれの同梱集合で照合する。継続は追加のみ、新規は比較なし、無効化は履歴に残す。"""
    released_declared, released = released
    candidate_declared, candidate = candidate
    old = git.blobs(repo, previous_sha, [_HOME, _HOME_TEST])
    new = git.blobs(repo, candidate_sha, [_HOME, _HOME_TEST])
    prior = _json(old[_HOME])
    # 無効化された職種を含め、前版の同梱集合はそっくり資料へ写す。復旧時の台帳照合がこの記録を使う。
    _require(_json(new[_HOME]) == {"release": previous_tag, "modules": released})
    # 同梱集合は版をまたいで増えるだけなので、前々版の記録は前版の部分集合でなければならない。
    _require("core" in prior["modules"] and set(prior["modules"]) <= set(released_declared))
    for module, old_files in prior["modules"].items():
        if module in released:
            # 継続: 前版は前々版の記録を末尾へ足すだけで、既存の移行は一字も変わらない。
            _require(old_files and old_files == dict(list(released[module].items())[:len(old_files)]))
    for module in released:
        if module in candidate_declared:
            # 継続: 候補は前版の移行をそのまま引き継ぐ。無効化された職種には何も求めない。
            _require(released[module].items() <= candidate[module].items())
    old_counts = _counts(ast.parse(old[_HOME_TEST].decode("utf-8")), legacy=previous_tag == "v1.5.1")
    tree = ast.parse(new[_HOME_TEST].decode("utf-8"))
    counts = _counts(tree)
    _require(isinstance(counts, dict) and isinstance(old_counts, dict))
    _require(all(counts[key] == value for key, value in old_counts.items()))
    _require(counts[prior["release"]] == {name: len(files) for name, files in prior["modules"].items()})
    _require(counts[previous_tag] == {name: len(files) for name, files in released.items()})
    ever = set(released)
    preceding = {}
    for label, row in counts.items():
        _require(isinstance(label, str))
        tags = label.split("–")
        _require(len(tags) <= 2 and all(tag.startswith("v") and git.VERSION.fullmatch(tag[1:]) for tag in tags))
        versions = [tuple(map(int, tag[1:].split("."))) for tag in tags]
        _require(versions[0] <= versions[-1] <= tuple(map(int, previous_tag[1:].split("."))))
        # 各行はその時代に同梱した職種だけを数える。新しい職種を古い版へ遡って数えない。
        _require("core" in row and set(row) <= ever
                 and all(type(row[key]) is int and 0 < row[key] <= len(released[key]) for key in row))
        # 版が進むほど同梱集合と件数は増えるだけで、過去の行は書き換わらない。
        _require(set(preceding) <= set(row)
                 and all(row[key] >= preceding[key] for key in preceding))
        preceding = row
    test = _test(tree, "test_a_released_ledger_upgrades_to_the_fresh_schema_or_not_at_all")
    _require(any(ast.unparse(d) == "pytest.mark.parametrize('release', RELEASED_COUNTS)"
                 for d in test.decorator_list))
    _require(any(isinstance(node, ast.Subscript) and ast.unparse(node) == "RELEASED_COUNTS[release]"
                 for node in ast.walk(test)))


def check_migrations(repo: Path, previous_tag: str, previous_sha: str, version: str, candidate_sha: str,
                     *, extraction=None) -> dict:
    """直近の正式版を更新元として固定し、合成検証の入力と期待値を静的に照合する。"""
    blockers = []
    result = {"ok": False, "blockers": blockers, "released_counts": {}, "candidate_counts": {}}
    with _check(blockers, "migration_reference_invalid"):
        _require(isinstance(previous_tag, str) and previous_tag.startswith("v")
                 and git.VERSION.fullmatch(previous_tag[1:]) and git.VERSION.fullmatch(version)
                 and git.SHA.fullmatch(previous_sha) and git.SHA.fullmatch(candidate_sha)
                 and previous_sha != candidate_sha)
        release_notes.check_version_bump(previous_tag[1:], version)
    if blockers:
        return result
    modules = {}
    for label, sha in (("released", previous_sha), ("candidate", candidate_sha)):
        with _check(blockers, f"migration_{label}_files_invalid"):
            modules[label] = _shipped(repo, sha)
            result[label + "_counts"] = {k: len(v) for k, v in modules[label][1].items()}
    if len(modules) == 2:
        with _check(blockers, "migration_homecare_history_invalid"):
            _homecare(repo, previous_sha, candidate_sha, previous_tag, **modules)
    target = f"v{version}"
    with _check(blockers, "migration_paths_invalid"):
        for sha in (previous_sha, candidate_sha):
            _require(_ENTRIES <= git.files(repo, sha))
        _paths(_manifest(repo, previous_sha, _PATHS), _manifest(repo, candidate_sha, _PATHS),
               previous_tag, target)
    with _check(blockers, "migration_origins_invalid"):
        before = _manifest(repo, previous_sha, _ORIGINS)
        after = _manifest(repo, candidate_sha, _ORIGINS)
        _origins(repo, previous_sha, candidate_sha, previous_tag, before, after)
        with _check(blockers, "migration_fixture_invalid"):
            files = _fixtures(repo, previous_sha, candidate_sha, after)
            with _check(blockers, "migration_ddl_recheck_required"):
                proof = _reuse(after, files, extraction, candidate_sha)
                if proof:
                    result["ddl_extraction"] = proof
        with _check(blockers, "migration_tests_invalid"):
            _tests(repo, candidate_sha, target, after)
    result["ok"] = not blockers
    return result
