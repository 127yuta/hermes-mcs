"""Collect the browser worker's Python dependencies from one extracted release, without importing them."""
import ast
from collections.abc import Iterable
import hashlib
import json
from pathlib import Path
import re
import sys


DICTIONARIES = {
    "resources/rx-usage/usage.tsv": "pharmacy_usage_master",
    "resources/rx-products/exclusions.json": "pharmacy_rx_exclusions",
}
ENTRIES = ("browser.py", "board_gateway.py", "scenarios.py", "conversation_practice.py")
DATA = ("mcs/views/local_chat/enroll.html", "mcs/extract/llm/extract_llm_historical_contracts.json")
# 同梱職種の宣言が無かった版（v1.5.x まで）の固定した履歴。体験版の生成は対象の版の宣言だけを見る。
_LEGACY_MIGRATIONS = ("mcs/homecare/core/migrations", "mcs/homecare/pharmacy/migrations")


def shipped_modules(root):
    """The occupations this tree declares in ``homecare_shipped.SHIPPED``, parsed, never imported.

    Older trees without the declaration file follow the fixed history."""
    decl = root / "mcs/homecare/homecare_shipped.py"
    if not decl.is_file():
        return tuple(location.split("/")[2] for location in _LEGACY_MIGRATIONS[1:])
    tree = ast.parse(decl.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "SHIPPED" for t in node.targets):
            try:
                names = ast.literal_eval(node.value)
            except (TypeError, ValueError):
                break
            if (not isinstance(names, tuple) or not names
                    or any(not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_]*", name) for name in names)
                    or len(set(names)) != len(names) or "core" in names):
                break
            return names
    raise ValueError("invalid_shipped_declaration")


def migration_locations(root):
    """The migration folders of the occupations this tree declares in ``homecare_shipped.SHIPPED``.

    SQL files never decide the occupations on their own: a folder the declaration does not name is not
    collected here and is rejected as an unknown location by the caller. Older trees without the
    declaration file follow the fixed history."""
    decl = root / "mcs/homecare/homecare_shipped.py"
    if not decl.is_file():
        return _LEGACY_MIGRATIONS
    names = shipped_modules(root)
    return ("mcs/homecare/core/migrations",
            *(f"mcs/homecare/{name}/migrations" for name in names if _needs_migrations(root, name)))


def _needs_migrations(root, name):
    """A module whose table classification is the empty literal declares no tables of its own (#2007:
    clinic stage 1 reuses the core care tables), so it has no migrations folder. Anything else — a
    missing or unparseable classification included — keeps the folder mandatory, so a real module's
    forgotten migrations still fail the build."""
    tables = root / f"mcs/homecare/{name}/{name}_tables.py"
    if not tables.is_file():
        return True
    try:
        tree = ast.parse(tables.read_text(encoding="utf-8"))
    except (SyntaxError, ValueError):
        return True
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "TABLES" for t in node.targets):
            return not (isinstance(node.value, ast.Dict) and not node.value.keys)
    return True
# The browser has no host services, delivery clients or external card commands. Do not
# include a host SDK just because an off-browser handler imports it on demand.
HOST_ONLY = {
    "adapters/common/dispatch.py": {"metadata_report"},
    "mcs/ingest/health_recovery.py": {"mcs_standalone.service"},
    "mcs/notify/notify_attachment_confirm.py": {"adapters.slack.cards"},
    "mcs/notify/notify_card_renders.py": {"adapters.lineworks.cards"},
    "mcs/notify/notify_recovery.py": {"adapters.slack.cards"},
    "mcs/notify/private_previsit.py": {"adapters.lineworks.private_previsit"},
}
HOST_SERVICES = frozenset("""
    adapters.sdc.connector adapters.sdc.diagnostic_contract adapters.sdc.diagnostic_sender
    adapters.sdc.diagnostic_state adapters.sdc.inventory_sender adapters.sdc.protocol adapters.sdc.provision
    adapters.sdc.release_apply_contract adapters.sdc.release_artifact adapters.sdc.release_auto_contract
    adapters.sdc.release_auto_state adapters.sdc.release_auto_transport adapters.sdc.release_contract
    adapters.sdc.release_registration_contract adapters.sdc.release_state adapters.sdc.restart_client
    adapters.sdc.restart_contract adapters.sdc.storage adapters.sdc.support_client adapters.sdc.support_contract
    adapters.sdc.support_state adapters.sdc.telemetry_sender adapters.sdc.transport
    adapters.slack.standalone mcs_standalone.__main__ mcs_standalone.config
    mcs_standalone.credential_gate mcs_standalone.service
""".split())


def _checked(root, path, *, directory=False):
    if not path.is_relative_to(root) or ".." in path.parts:
        raise ValueError("outside_release")
    relative = path.relative_to(root)
    if path.resolve() != path or not (path.is_dir() if directory else path.is_file()):
        raise ValueError(f"missing_or_linked: {relative}")
    return path


def _sources(root):
    """Match _mcs_path's flat namespace. Keep adapters.common in its own package."""
    modules, packages, common = {}, {}, []
    base = _checked(root, root / "mcs", directory=True)
    for folder, dirs, files in base.walk():
        dirs[:] = [name for name in dirs if not name.startswith((".", "_")) and
                   not (folder == base / "extract" and name in {"v2", "v3"})]
        for name in files:
            path = folder / name
            if path.is_symlink():
                raise ValueError(f"linked_source: {path.relative_to(root)}")
            if (path.suffix == ".sql" and path.is_relative_to(base / "homecare")
                    and folder.relative_to(root).as_posix() not in migration_locations(root)):
                raise ValueError(f"unknown_migration_location: {path.relative_to(root)}")
            if path.suffix != ".py":
                continue
            _checked(root, path)
            if name != "__init__.py":
                if path.stem in modules or path.stem in sys.stdlib_module_names:
                    raise ValueError(f"duplicate_module: {path.relative_to(root)}")
                modules[path.stem] = path
            packages[".".join(path.relative_to(root).with_suffix("").parts)] = path
    folder = _checked(root, root / "adapters/common", directory=True)
    _checked(root, folder / "__init__.py")
    for path in folder.glob("*.py"):
        common.append(_checked(root, path))
        packages["adapters.common." + path.stem] = path
    return modules, packages, common


def _migrations(root):
    for name in migration_locations(root):
        folder = _checked(root, root / name, directory=True)
        files = sorted(folder.glob("*.sql"))
        if not files:
            raise ValueError(f"missing_migrations: {folder.relative_to(root)}")
        for number, path in enumerate(files, 1):
            try:
                sql = _checked(root, path).read_text(encoding="utf-8")
            except UnicodeDecodeError:
                raise ValueError(f"invalid_migration: {path.relative_to(root)}") from None
            if not re.fullmatch(f"{number:04d}_[a-z0-9_]+[.]sql", path.name) or not sql.strip():
                raise ValueError(f"invalid_migration: {path.relative_to(root)}")
            yield path


def _declaration_modules(tree):
    """The importable module names of a module's ``_DECLARATIONS`` table, or None when it has none.

    The table values are (module, attribute) tuples; a None value means the occupation ships
    no declaration. Anything else refuses the file as an invalid declaration table.
    """
    try:
        node = _assignment_node(tree, "_DECLARATIONS")
    except ValueError:
        return None
    if not isinstance(node, ast.Dict) or not node.values:
        raise ValueError("invalid_dependency_table")
    modules = []
    for pair in node.values:
        if isinstance(pair, ast.Constant) and pair.value is None:
            continue
        if (not isinstance(pair, ast.Tuple) or len(pair.elts) != 2
                or any(not isinstance(part, ast.Constant) or not isinstance(part.value, str) for part in pair.elts)):
            raise ValueError("invalid_dependency_table")
        modules.append(pair.elts[0].value)
    return tuple(modules)


def _assignment_node(tree, name):
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return node.value
    raise ValueError("missing_dependency_table")


def _constants(tree, name, caller):
    found = False
    for node in tree.body:
        if ((isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets))
                or (isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name) and node.target.id == name
                    and isinstance(node.op, ast.Add))):
            try:
                value = ast.literal_eval(node.value)
            except (TypeError, ValueError):
                raise ValueError(f"invalid_dependency_table: {caller}") from None
            if name != "_SHA256" and (not isinstance(value, (tuple, list)) or not value):
                raise ValueError(f"invalid_dependency_table: {caller}")
            if name.startswith("QUALITY_") and not all(isinstance(pair, tuple) and len(pair) == 2 for pair in value):
                raise ValueError(f"invalid_dependency_table: {caller}")
            found = True
            yield value
    if not found:
        raise ValueError(f"missing_dependency_table: {caller}")


def _dynamic(tree, caller, node, method, shipped=None, adapters=()):
    """Handle literal targets and the known tables of names used in deferred imports."""
    first = node.args[0] if node.args else None
    if method == "spec_from_file_location":
        if caller == "adapters/common/card_budget.py" and isinstance(first, ast.Constant) and first.value == "notify_card_budget":
            return ("notify_card_budget",)
    elif (isinstance(first, ast.Constant) and isinstance(first.value, str)
          and all(part.isidentifier() for part in first.value.split("."))):
        return (first.value,)
    elif caller == "mcs/notify/notify_render_layout.py" and first and ast.unparse(first) == "'present_' + transport":
        return ("present_slack", "present_discord", "present_lineworks")
    elif caller == "mcs/semantic/semantic_candidate.py" and isinstance(first, ast.Name) and first.id == "name":
        # These two import trees run only on the host when approving a semantic candidate.
        names = (name for group in _constants(tree, "_MODULES", caller) for name in group)
        return (name for name in names if name not in ("rollup_scan", "semantic"))
    elif caller == "mcs/patients/patient_context_quality_identity.py" and isinstance(first, ast.Name) and first.id == "module":
        return (m for key in ("QUALITY_FUNCTIONS", "QUALITY_CONSTANTS")
                for group in _constants(tree, key, caller) for m, _ in group)
    declarations = _declaration_modules(tree)
    if declarations is not None:
        # The per-occupation declaration tables ({occupation: (importable module, attribute)}) are the
        # shared configuration convention; every dynamic import in such a module iterates this table.
        return iter(declarations)
    if (caller == "mcs/ops/local_chat/local_chat_module_http.py" and adapters
            and isinstance(first, ast.Name) and first.id == "name"):
        # import_module(name) where name is each shipped module's declared local_chat_adapter.
        return iter(adapters)
    if isinstance(first, ast.JoinedStr) and caller.startswith("mcs/homecare/") and shipped is not None:
        parts = []
        holes = []
        for value in first.values:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                parts.append(value.value)
            elif isinstance(value, ast.FormattedValue) and isinstance(value.value, ast.Name):
                holes.append(len(parts))
                parts.append(None)
            else:
                break
        else:
            if len(holes) == 1:
                # f"{name}_module" and f"{name}_tables" iterate homecare_shipped.SHIPPED.
                return tuple("".join(name if part is None else part for part in parts) for name in shipped)
    raise ValueError(f"unresolved_dynamic_import: {caller}")


_IMPORT_METHODS = ("__import__", "import_module", "spec_from_file_location")


def _method(expr, aliases):
    if isinstance(expr, ast.Attribute) and expr.attr in _IMPORT_METHODS:
        return expr.attr
    if isinstance(expr, ast.Name):
        return aliases.get(expr.id)


def _imports(tree, caller, namespaces, *, qualified, shipped=None, adapters=()):
    package = Path(caller).parent.parts if qualified else ()
    dynamic = {"__import__": "__import__"}
    calls, bindings = [], []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.module in ("importlib", "importlib.util", "builtins"):
                for alias in node.names:
                    if alias.name in _IMPORT_METHODS:
                        dynamic[alias.asname or alias.name] = alias.name
            name = node.module or ""
            if node.level:
                if node.level > len(package):
                    raise ValueError(f"invalid_relative_import: {caller}")
                prefix = package[:len(package) - node.level + 1]
                name = ".".join((*prefix, name)) if name else ".".join(prefix)
            if node.module is None or name in namespaces or name in ("adapters.sdc", "mcs_standalone", "adapters.lineworks"):
                yield from (name + "." + alias.name for alias in node.names)
            else:
                yield name
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
            if isinstance(node.value, ast.Name) or _method(node.value, dynamic):
                bindings.append(node)
        elif isinstance(node, ast.Call) and isinstance(node.func, (ast.Name, ast.Attribute)):
            calls.append(node)
    # ast.walk is breadth first. A deferred function can reference a chain of aliases
    # whose assignments occur later in this walk.
    while bindings:
        unresolved = []
        for node in bindings:
            method = _method(node.value, dynamic)
            if not method:
                unresolved.append(node)
                continue
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                if not isinstance(target, ast.Name) or dynamic.get(target.id, method) != method:
                    raise ValueError(f"unresolved_dynamic_import: {caller}")
                dynamic[target.id] = method
        if len(unresolved) == len(bindings):
            break
        bindings = unresolved
    for node in calls:
        if method := _method(node.func, dynamic):
            yield from _dynamic(tree, caller, node, method, shipped=shipped, adapters=adapters)


def _parents(name):
    while "." in name:
        name = name.rpartition(".")[0]
        yield name


def runtime_files(root: Path, *, entries: tuple[Path, ...], resources: tuple[str, ...],
                  loaded: Iterable[Path]) -> Iterable[Path]:
    """Return all non-entry Python, migration and data files required by this pinned application."""
    if not root.is_absolute() or root.is_symlink() or not root.is_dir():
        raise ValueError("invalid_release_root")
    root = root.resolve(strict=True)
    if (sorted(e.name for e in entries) != sorted(ENTRIES)
            or len({e.parent for e in entries}) != 1 or not entries[0].is_absolute()):
        raise ValueError("invalid_generator_entries")
    if set(resources) != DICTIONARIES.keys() or len(resources) != len(DICTIONARIES):
        raise ValueError("invalid_dictionaries")
    modules, packages, common = _sources(root)
    namespaces = {parent for name in packages for parent in _parents(name)}
    generators = {e.stem: _checked(e.parent, e) for e in entries}
    if modules.keys() & generators.keys():
        raise ValueError("duplicate_entry_module")
    hashed = {Path(p) for p in loaded}
    if not hashed or not hashed.issubset(modules.values()):
        raise ValueError("invalid_hashed_source")
    pending = [(path, False) for path in (*entries, *hashed)]
    pending.extend((path, True) for path in common)
    files = set(_migrations(root))
    for name in (*DATA, *resources):
        path = _checked(root, root / name)
        if not path.stat().st_size:
            raise ValueError(f"empty_resource: {name}")
        if name in DATA and path.suffix == ".json":
            try:
                if not isinstance(json.loads(path.read_bytes()), dict):
                    raise ValueError
            except ValueError:
                raise ValueError(f"invalid_resource: {name}") from None
        files.add(path)
    seen = set()
    shipped = shipped_modules(root)
    adapters = []
    for name in shipped:
        module_file = root / f"mcs/homecare/{name}/{name}_module.py"
        if not module_file.is_file():
            continue
        try:
            module_tree = ast.parse(module_file.read_bytes())
        except (SyntaxError, ValueError):
            continue
        for node in ast.walk(module_tree):
            if not isinstance(node, ast.Call):
                continue
            for keyword in node.keywords:
                if keyword.arg == "local_chat_adapter":
                    try:
                        value = ast.literal_eval(keyword.value)
                    except (TypeError, ValueError):
                        continue
                    if isinstance(value, str):
                        adapters.append(value)
    adapters = tuple(adapters)
    dictionaries = {v: key for key, v in DICTIONARIES.items()}
    while pending:
        path, qualified = pending.pop()
        if (path, qualified) in seen:
            continue
        seen.add((path, qualified))
        if path not in entries:
            files.add(path)
        caller = path.name if path in entries else path.relative_to(root).as_posix()
        try:
            tree = ast.parse(path.read_bytes(), filename=caller)
        except (SyntaxError, ValueError):
            raise ValueError(f"invalid_python: {caller}") from None
        if path.stem in dictionaries:
            resource = dictionaries.pop(path.stem)
            if list(_constants(tree, "_SHA256", caller)) != [hashlib.sha256((root / resource).read_bytes()).hexdigest()]:
                raise ValueError(f"dictionary_digest: {resource}")
        for name in _imports(tree, caller, namespaces, qualified=qualified, shipped=shipped, adapters=adapters):
            if not isinstance(name, str):
                raise ValueError(f"invalid_dependency_table: {caller}")
            if name.partition(".")[0] in sys.stdlib_module_names or name in HOST_ONLY.get(caller, ()):
                continue
            if name in HOST_SERVICES and (caller.startswith("mcs/ops/") or caller == "mcs/core/runtime_entry.py"):
                continue
            if target := modules.get(name) or generators.get(name):
                pending.append((target, False))
                continue
            if name in packages:
                pending.append((packages[name], True))
            elif name not in namespaces:
                public = name.isascii() and all(part.isidentifier() for part in name.split("."))
                raise ValueError(f"unresolved_import: {caller}" + (f" ({name})" if public else ""))
            # Python executes each parent package's __init__ before loading its child.
            for prefix in (name, *_parents(name)):
                if init := packages.get(prefix + ".__init__"):
                    pending.append((init, True))
    if dictionaries:
        raise ValueError("missing_dictionary_reader")
    return sorted(files)
