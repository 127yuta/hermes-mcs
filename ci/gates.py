#!/usr/bin/env python3
"""Static CI gates distilled from this repo's incident history.

Each gate encodes a defect class that actually bit this codebase (see
docs/dev-records/ and ci/gates-coverage.json). A gate returns a list of
human-readable violations; empty means pass. Run: ``python3 ci/gates.py``
(exit 1 on any violation, 0 when clean). Stdlib only, offline.
"""
from __future__ import annotations

import ast
import gc
import json
from concurrent.futures import ProcessPoolExecutor
import os
import re
import runpy
import sys
from collections import ChainMap, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MCS = ROOT / "mcs"
PLUGIN = ROOT / "hermes_plugin"
ADAPTERS = ROOT / "adapters"
STANDALONE = ROOT / "mcs_standalone"

# Files allowed to construct a write-mode Ledger. Anything else opening
# the ledger read-write is a regression of the snapshot/read-only contract.
LEDGER_WRITERS = {
    "extract.py", "extract_llm.py", "init_data.py", "rollup.py",
    "run_check.py", "semantic.py", "semantic_drain.py", "mcs_update.py",
    "project_metadata.py",
    "cross_lists.py", "cloud_backlog.py", "locked_command.py", "mcs_ocr.py",
}

_LOCAL_MODULES = {p.stem for p in MCS.rglob("*.py")} | {"hermes_plugin", "adapters", "lineworks_adapter", "mcs_standalone", "mcs"}

# Only independent connectors own official SDK clients. Core and Hermes
# adapters retain their original restrictions; SDK imports stay deferred.
_STANDALONE_SDK = {
    "mcs_discord/standalone.py": {"discord"},
    "mcs_slack/standalone.py": {"aiohttp", "slack_sdk", "slack_bolt"},
}
# Exactly the discord.py surface each independent file uses; "" and
# "ext.commands" let standalone.py's _sdk() hand the verified modules back.
_STANDALONE_DISCORD_MEMBERS = {
    "mcs_discord/standalone.py": {"", "__version__", "Intents.none", "AllowedMentions.none",
                                  "app_commands.Command", "ext.commands", "ext.commands.Bot"},
}
_STANDALONE_ASYNC = {"Event", "FIRST_COMPLETED", "create_task", "current_task", "gather",
                     "get_running_loop", "wait", "wait_for", "TimeoutError"}

# These adapters use the messaging SDK already owned by Hermes. Core
# collectors must remain dependency-free, and importing /mcs must work
# without an SDK installed. No new client/token ownership is delegated.
_SDK_FILES = {"mcs_discord/actions.py", "mcs_discord/cards.py"}
_ASYNC_FILES = {"common/commands.py", "mcs_discord/actions.py", "mcs_discord/delivery.py",
                "mcs_discord/tasks.py", "common/worker.py",
                "common/worker_journal.py", "common/worker_parts.py",
                "mcs_slack/actions.py", "mcs_slack/delivery.py",
                "mcs_slack/wire.py", "mcs_slack/delivery_files.py",
                "mcs_slack/tasks.py", "mcs_slack/provision.py"}
_ASYNC_MEMBERS = {"sleep", "to_thread", "CancelledError"}
_SDK_MEMBERS = {
    "ui.LayoutView", "ui.TextDisplay", "ui.ActionRow", "ui.Button",
    "ui.Modal", "ui.TextInput", "ui.View", "ui.Container",
    "ui.Label", "ui.Select", "SelectOption",
    "ui.Separator", "SeparatorSpacing.small", "ui.Section",
    "ui.MediaGallery", "ui.File", "MediaGalleryItem",
    "File", "AllowedMentions.none",
    "ButtonStyle", "ButtonStyle.success", "ButtonStyle.secondary",
    "ButtonStyle.primary", "ButtonStyle.link",
    "TextStyle.short", "TextStyle.paragraph",
    "Webhook.partial", "WebhookType.application",
}


class _Source:
    """One file's text and, on first use, its tree and node index.

    ``by_type`` lists the nodes of each class in ``ast.walk`` order, so a gate
    that reads one class reports in the order a full walk would. Nodes without
    fields (contexts, operators, ``pass``) are shared or carry nothing: left out.
    """

    def __init__(self, path: Path) -> None:
        self.text = path.read_text(encoding="utf-8")
        self._tree = self._by_type = self._parents = None

    @property
    def tree(self) -> ast.Module:
        if self._tree is None:
            self._tree = ast.parse(self.text)
        return self._tree

    def _index(self) -> None:
        by_type, parents, nodes = defaultdict(list), {}, [self.tree]
        for node in nodes:  # grows while iterating: breadth first, like ast.walk
            kind = node.__class__
            by_type[ast.Import if kind is ast.ImportFrom else kind].append(node)
            if kind is ast.Name or kind is ast.Constant:
                continue
            for field in kind._fields:
                value = getattr(node, field, None)
                for child in value if value.__class__ is list else (value,):
                    if isinstance(child, ast.AST) and child._fields:
                        parents[child] = node
                        nodes.append(child)
        self._by_type, self._parents = by_type, parents

    def nodes(self, kind: type) -> list:
        """Nodes of one class; ``ast.Import`` also covers ``ast.ImportFrom``."""
        if self._by_type is None:
            self._index()
        return self._by_type.get(kind, [])

    @property
    def parents(self) -> dict:
        if self._parents is None:
            self._index()
        return self._parents


# Filled only while main() or one of its pool workers runs, so gates share one
# read and one parse per file. A gate called on its own always reads the file
# again. Only success is kept: a file that cannot be read or parsed fails again
# in every gate.
_run_sources: dict[Path, _Source] | None = None


def _source(path: Path) -> _Source:
    if _run_sources is None:
        return _Source(path)
    if path not in _run_sources:
        _run_sources[path] = _Source(path)
    return _run_sources[path]


def _plugin_path(path: Path) -> str:
    if path.is_relative_to(PLUGIN):
        return path.relative_to(PLUGIN).as_posix()
    if path.is_relative_to(ADAPTERS):
        rel = path.relative_to(ADAPTERS)
        if rel.parts[0] in ("slack", "discord"):
            return "mcs_" + rel.as_posix()
        return rel.as_posix()
    if path.is_relative_to(STANDALONE):
        return "standalone/" + path.relative_to(STANDALONE).as_posix()
    return ""


def _lazy_sdk_import(path, node, parents) -> bool:
    identity = _plugin_path(path)
    native = path.is_relative_to(ADAPTERS) or path.is_relative_to(STANDALONE)
    if native and identity in _STANDALONE_SDK:
        mods = ([a.name.split(".")[0] for a in node.names] if isinstance(node, ast.Import)
                else [node.module.split(".")[0]] if isinstance(node, ast.ImportFrom) else [])
        allowed = bool(mods) and all(m in _STANDALONE_SDK[identity] for m in mods)
    else:
        allowed = (identity in _SDK_FILES and isinstance(node, ast.Import)
                   and all(a.name == "discord" for a in node.names))
    if not allowed:
        return False
    ancestor = parents.get(node)
    while ancestor is not None:
        if isinstance(ancestor, ast.FunctionDef | ast.AsyncFunctionDef):
            return True
        ancestor = parents.get(ancestor)
    return False


def _module_surface(source: _Source, module: str, permitted: set[str]) -> list[str]:
    """Check imported module aliases without granting dynamic API access."""
    tree, parents, imported = source.tree, source.parents, source.nodes(ast.Import)
    aliases = {alias.asname or module for node in imported
               if isinstance(node, ast.Import) for alias in node.names
               if alias.name == module}
    bad = []
    for node in source.nodes(ast.Name) if aliases else ():
        if node.id not in aliases:
            continue
        member, current = [], node
        while isinstance(parents.get(current), ast.Attribute) \
                and parents[current].value is current:
            current = parents[current]
            member.append(current.attr)
        if ".".join(member) not in permitted:
            bad.append(f"{node.lineno} forbidden {module} surface")
    # ``from module[.sub] import name`` binds a member path, not the module;
    # check it within the import's own function so unrelated locals reusing
    # the name elsewhere in the file are not mistaken for the SDK.
    for node in imported:
        if not (isinstance(node, ast.ImportFrom) and not node.level and node.module
                and (node.module == module or node.module.startswith(module + "."))):
            continue
        scope = parents.get(node)
        while scope is not None and not isinstance(scope, ast.FunctionDef | ast.AsyncFunctionDef):
            scope = parents.get(scope)
        for alias in node.names:
            prefix = node.module.split(".")[1:] + [alias.name]
            path = ".".join(prefix)
            if path not in permitted and not any(p.startswith(path + ".") for p in permitted):
                bad.append(f"{node.lineno} forbidden {module} surface")
                continue
            for use in ast.walk(scope or tree):
                if not isinstance(use, ast.Name) or use.id != (alias.asname or alias.name):
                    continue
                member, current = list(prefix), use
                while isinstance(parents.get(current), ast.Attribute) \
                        and parents[current].value is current:
                    current = parents[current]
                    member.append(current.attr)
                # A bare name is the exact import path, so it must be permitted too.
                if ".".join(member) not in permitted:
                    bad.append(f"{use.lineno} forbidden {module} surface")
    return bad


def _py_files(*dirs: Path) -> list[Path]:
    # mcs/ modules live in subdirs at any depth (flat import namespace —
    # the filename stays the identity); skip __pycache__ artifacts.
    out = []
    for d in dirs:
        out.extend(sorted(p for p in d.rglob("*.py")
                          if "__pycache__" not in p.parts))
    return out


def _matching_lines(pattern: re.Pattern, text: str) -> list[int]:
    """Numbers of the lines that match. Every pattern used here matches inside
    one line, so a text without a match has no such line and is not split."""
    if not pattern.search(text):
        return []
    return [i for i, line in enumerate(text.splitlines(), 1) if pattern.search(line)]


def gate_stdlib_only() -> list[str]:
    """Stdlib/local only, with deferred SDK imports limited to declared connector boundaries."""
    bad = []
    stdlib = sys.stdlib_module_names
    for path in _py_files(MCS, PLUGIN, ADAPTERS, STANDALONE):
        try:
            source = _source(path)
            imported = source.nodes(ast.Import)
        except SyntaxError as e:
            bad.append(f"{path.name}: unparseable ({e})")
            continue
        for node in imported:
            if isinstance(node, ast.Import):
                mods = [a.name.split(".")[0] for a in node.names]
            else:
                mods = [] if node.level else [node.module.split(".")[0]]
            for m in mods:
                if _lazy_sdk_import(path, node, source.parents):
                    continue
                if m not in stdlib and m not in _LOCAL_MODULES:
                    bad.append(f"{path.name}:{node.lineno} imports {m}")
        native = path.is_relative_to(ADAPTERS) or path.is_relative_to(STANDALONE)
        members = (_STANDALONE_DISCORD_MEMBERS.get(_plugin_path(path), set())
                   if native and _plugin_path(path) in _STANDALONE_SDK else _SDK_MEMBERS)
        if _plugin_path(path) == "mcs_discord/cards.py":
            members = members | {"Embed", "ui.Thumbnail"}
        bad.extend(f"{path.name}:{v}" for v in _module_surface(source, "discord", members))
    return bad


_PLATFORM_URLS = re.compile(
    r"discord\.com/api|api\.telegram\.org|slack\.com/api|discordapp\.com|"
    r"worksapis\.com|auth\.worksmobile\.com|(?:apis-)?storage\.worksmobile\.com")
_PLATFORM_TOKENS = re.compile(
    r"DISCORD_BOT_TOKEN|DISCORD_TOKEN|TELEGRAM_BOT_TOKEN|"
    r"SLACK_BOT_TOKEN|SLACK_APP_TOKEN")


def gate_no_direct_platform_api() -> list[str]:
    """Delivery goes through the configured CLI. Direct platform REST/env-token
    code in mcs/ is the removed pre-standard implementation — forbid it."""
    bad = []
    for path in _py_files(MCS):
        source = _source(path)
        text, tree = source.text, source.tree
        # Setup provisions the serving Hermes profile via its public CLI, and the
        # standalone .env; it does not own a platform transport. Keep token names
        # limited to those exact definitions, while still checking every platform URL.
        provisioning = set()
        if path in {MCS / "ops" / "mcs_setup.py", MCS / "ops/setup/setup_integration.py"}:
            for node in tree.body:
                if isinstance(node, ast.FunctionDef) and node.name in {
                        "_apply_plugin_integration", "_hermes_config_set",
                        "_apply_standalone_credentials"}:
                    provisioning.update(range(node.lineno, node.end_lineno + 1))
        elif path == MCS / "ops" / "hermes_credential_setup.py":
            # only the table of keys it asks for; the rest of the module stays checked
            for node in tree.body:
                if (isinstance(node, ast.Assign) and len(node.targets) == 1
                        and isinstance(node.targets[0], ast.Name) and node.targets[0].id == "TOKENS"):
                    provisioning.update(range(node.lineno, node.end_lineno + 1))
        for i in _matching_lines(_PLATFORM_URLS, text):
            bad.append(f"{path.name}:{i} direct platform API URL")
        docstrings = {id(node.value) for node in source.nodes(ast.Expr)
                      if isinstance(node.value, ast.Constant)}
        bad += [
            f"{path.name}:{node.lineno} platform token env read"
            for node in source.nodes(ast.Constant)
            if isinstance(node.value, str)
            and id(node) not in docstrings
            and node.lineno not in provisioning
            and _PLATFORM_TOKENS.search(node.value)]
    return bad


# Modules the plugin must never import (network/process surfaces). Checked
# via AST so the local `mcs_requests` alias bound as `requests` is not a
# false positive.
_PLUGIN_FORBIDDEN_IMPORTS = {
    "subprocess", "socket", "urllib", "requests", "http", "ftplib",
    "smtplib", "asyncio",
}
_PLUGIN_FORBIDDEN_TEXT = re.compile(r"\bos\.environ\b|\bshutil\.rmtree\b")

# User-requested independent LINE WORKS transport; native Hermes adapters
# retain their exact existing sandbox. Privileges belong only to these files.
_LINEWORKS_IMPORTS = {
    "sdc/transport.py": {"urllib"},  # Fixed-origin SDC transport only.
    "sdc/release_auto_transport.py": {"urllib"},  # Fixed-origin v3 device transport only.
    "sdc/keychain_owner.py": {"subprocess"},  # Fixed local native Keychain owner child only.
    "sdc/telemetry.py": {"subprocess"},  # Fixed /usr/sbin/sysctl probes only.
    "lineworks/client.py": {"subprocess", "urllib"},
    "lineworks/server.py": {"http"},
    "lineworks/__main__.py": {"asyncio"},
    "lineworks/actions.py": {"asyncio"},
    "lineworks/delivery.py": {"asyncio"},
}


def gate_plugin_sandbox() -> list[str]:
    """The Hermes plugin is an untrusted-context adapter: no ambient env,
    no direct network, no subprocess; the native Discord adapter uses
    only the host's client plus sleep/to_thread/cancellation primitives."""
    bad = []
    for path in _py_files(PLUGIN, ADAPTERS):
        source = _source(path)
        text = source.text
        try:
            tree = source.tree
        except SyntaxError:
            bad.append(f"{path.name}: unparseable")
            continue
        identity = _plugin_path(path)
        permitted = _LINEWORKS_IMPORTS.get(identity, set())
        independent = path.is_relative_to(ADAPTERS) and identity in _STANDALONE_SDK
        if independent:
            permitted |= {"asyncio"}
        environment_lines = set()
        if independent and identity == "mcs_slack/standalone.py":
            # Only this negative membership guard is allowed. Token/value
            # reads from the ambient environment remain forbidden.
            guard = ast.dump(ast.parse(
                'if "SLACK_CLIENT_ID" in os.environ and "SLACK_CLIENT_SECRET" in os.environ:\n'
                '    raise ValueError("slack_ambient_oauth_not_allowed")').body[0])
            environment_lines.update(node.lineno for node in source.nodes(ast.If)
                                     if ast.dump(node) == guard)
        if identity == "lineworks/client.py":
            for node in tree.body:
                if isinstance(node, ast.FunctionDef) and node.name == "_runtime_environment":
                    allowed_keys = {"PATH", "LANG", "LC_ALL", "SYSTEMROOT"}
                    literals = {n.value for n in ast.walk(node)
                                if isinstance(n, ast.Constant) and isinstance(n.value, str)}
                    if literals == allowed_keys:
                        environment_lines.update(range(node.lineno, node.end_lineno + 1))
        for node in source.nodes(ast.Import):
            if isinstance(node, ast.Import):
                mods = [a.name.split(".")[0] for a in node.names]
            else:
                if node.module == "urllib.parse":
                    continue  # Pure URI encoding, no network transport.
                if (path == ADAPTERS / "lineworks" / "server.py"
                        and not node.level and node.module == "socket"
                        and len(node.names) == 1
                        and node.names[0].name == "SHUT_RDWR"
                        and node.names[0].asname is None):
                    continue  # Only closing an already-owned callback connection.
                mods = [] if node.level else [node.module.split(".")[0]]
            for m in mods:
                if m in permitted:
                    continue
                if (m == "asyncio" and _plugin_path(path) in _ASYNC_FILES
                        and isinstance(node, ast.Import)
                        and all(a.name == "asyncio" for a in node.names)):
                    continue
                if m in _PLUGIN_FORBIDDEN_IMPORTS:
                    bad.append(f"{path.name}:{node.lineno} imports {m}")
        async_members = _ASYNC_MEMBERS | ({"Event", "get_running_loop", "wait_for", "run", "TimeoutError", "create_task"}
                                         if identity == "lineworks/__main__.py" else set())
        if independent:
            async_members |= _STANDALONE_ASYNC
        if identity == "mcs_slack/provision.py":
            # One authorized setup request, using only the caller-owned native client.
            async_members |= {"wait_for"}
        if identity == "mcs_slack/standalone.py":
            # Synchronous setup entry owns one finite guarded SDK session.
            async_members |= {"run"}
        if identity == "common/commands.py":
            # Native command cancellation must await its owned synchronous work.
            async_members = {"to_thread", "create_task", "wait", "CancelledError"}
        if identity == "common/worker.py":
            # Hold scope ownership until the real delivery pass settles.
            async_members |= {"create_task", "shield"}
        bad.extend(f"{path.name}:{v}" for v in
                   _module_surface(source, "asyncio", async_members))
        for i, line in enumerate(text.splitlines(), 1):
            if _PLUGIN_FORBIDDEN_TEXT.search(line) and i not in environment_lines:
                bad.append(f"{path.name}:{i} forbidden surface: "
                           f"{line.strip()[:60]}")
            if re.search(r"\bLedger\s*\(", line):
                bad.append(f"{path.name}:{i} write-mode Ledger open")
    return bad


# local_backup.py opens backup targets (fresh tmp files) read-write.
# maintenance.py opens, in prune_attachments, the live ledger itself — that
# write is only safe because run_check._housekeeping calls it under run.lock.
# The exemption is file-wide, so any new RW connect added there needs the same lock.
# llm_admission.py's broker owns a dedicated admission store
# (admission.db), not the ledger/snapshot surface.
# patient_disclosure.py: the erase path writes the homecare ledger under
# human approval (#1195); its read paths open mode=ro explicitly.
_SQLITE_RW_OK = {"local_backup.py", "maintenance.py", "llm_admission.py", "patient_disclosure.py"}


# The former entrypoints retained these exact writer responsibilities after splitting.
_SPLIT_LEDGER_WRITERS = {
    "extract/llm/extract_llm_resident.py": {"_open_current_ledger", "_main"},
    "ops/update/update_execution.py": {"_postcheck"},
    # The pre-restart write-mode open builds additive indexes while writers
    # are still quiesced, so the build never stalls restarted writers (#898).
    "ops/update/update_runtime_migration.py": {"_ledger_prepare_write_open"},
    "ops/update/update_lifecycle_context.py": {"_enqueue_notice", "_NOTICE_CHILD"},
    "ops/update/update_services.py": {"_deliver_update_notices_before_restart"},
    "ops/update/update_restore.py": {"_reconcile_restored"},
    # run_check's consent-only, commands-only and snapshot-only modes open the writer Ledger.
    "ingest/run_command_modes.py": {"_consent_store", "_commands_only", "_snapshot_only"},
}
_SPLIT_SQLITE_WRITERS = {
    # The home-care records database is separate from the ledger and its snapshots; only its opener writes.
    "homecare/core/homecare_store.py": {"connect"},
    # The bounded auto-repair pass writes only proof-reproved tracking receipts under run.lock.
    "notify/notify_auto_repair.py": {"run"},
    "ops/ocr_failure_ack.py": {"apply"},
    # The consent drain writes its receipt through the live ledger opened bare (rw).
    "ingest/run_command_modes.py": {"_consent_store"},
    "ops/update/update_restore.py": {"_cancel_unsent_notices", "_replace_database"},
}


def _writer_scope_nodes(path, tree, permitted):
    names = permitted.get(path.relative_to(MCS).as_posix(), ()) if path.is_relative_to(MCS) else ()
    return [node for node in tree.body
            if (isinstance(node, ast.FunctionDef) and node.name in names)
            or (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name) and node.targets[0].id in names)]


def gate_snapshot_readonly() -> list[str]:
    """Only whitelisted modules may construct a write-mode Ledger(); any
    sqlite3.connect elsewhere must carry mode=ro/immutable (snapshot
    contract — mcs_view/brain_export/plugin read published snapshots)."""
    bad = []
    for path in _py_files(MCS, PLUGIN, ADAPTERS):
        source = _source(path)
        text = source.text
        if path.is_relative_to(MCS) \
                and path.name in LEDGER_WRITERS | {"ledger.py"}:
            continue
        tree = source.tree
        ledger_write_lines = {
            node.lineno for fn in tree.body
            if isinstance(fn, ast.FunctionDef) and (
                (path == MCS / "ops/cloud_cli.py" and fn.name == "command")
                or (path == MCS / "semantic/semantic_jev.py" and fn.name == "_reserve_live_usage"))
            for node in ast.walk(fn)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id == "Ledger"}
        ledger_write_lines.update(line for node in _writer_scope_nodes(path, tree, _SPLIT_LEDGER_WRITERS)
                                  for line in range(node.lineno, node.end_lineno + 1))
        for m in re.finditer(r"\bLedger\s*\(", text):
            line = text.count("\n", 0, m.start()) + 1
            if line not in ledger_write_lines:
                bad.append(f"{path.name}:{line} write-mode Ledger(")
        if path.name in _SQLITE_RW_OK:
            continue
        # Only the locked apply function may write; the cancellation plan
        # remains subject to the same read-only checks as every other view.
        operator_writes = {node for fn in tree.body
                           if isinstance(fn, ast.FunctionDef) and (
                               (path == MCS / "ops/notification_cancel.py" and fn.name == "apply")
                               or (path == MCS / "core/snapshots.py" and fn.name == "_prepare_snapshot"))
                           for node in ast.walk(fn)}
        operator_writes.update(child for owner in _writer_scope_nodes(path, tree, _SPLIT_SQLITE_WRITERS)
                               for child in ast.walk(owner))
        for node in source.nodes(ast.Call):
            if not (isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "sqlite3" and node.func.attr == "connect"):
                continue
            if node in operator_writes:
                continue
            uri_enabled = any(k.arg == "uri" and isinstance(k.value, ast.Constant)
                              and k.value.value is True for k in node.keywords)
            database = node.args[0] if node.args else next(
                (k.value for k in node.keywords if k.arg == "database"), None)
            # A literal in-memory database cannot open the live ledger or a snapshot.
            if isinstance(database, ast.Constant) and database.value == ":memory:":
                continue
            # Examine the URI argument itself, across line breaks. A marker
            # in a comment, another argument or another assignment proves
            # nothing about this connection (FIX-G1).
            fragments = []
            while isinstance(database, ast.BinOp) and isinstance(database.op, ast.Add):
                database = database.right
            if isinstance(database, ast.JoinedStr):
                tail = database.values[-1] if database.values else None
                if isinstance(tail, ast.Constant) and isinstance(tail.value, str):
                    fragments.append(tail.value)
            elif isinstance(database, ast.Constant) and isinstance(database.value, str):
                fragments.append(database.value)
            readonly = any(re.search(r"[?&](?:mode=ro|immutable=1)(?:&|$)", part)
                           and not re.search(r"[?&]mode=(?!ro(?:&|$))", part)
                           for part in fragments)
            if not uri_enabled or not readonly:
                bad.append(f"{path.name}:{node.lineno} sqlite3.connect without "
                           f"mode=ro/immutable")
    return bad


def gate_writer_lock() -> list[str]:
    """Require a lock on every statically resolved caller path, including explicit module aliases."""
    sources = {}
    for path in _py_files(MCS):
        if path.name != "ledger.py":
            sources[path] = _source(path)
            sources[path].tree  # an unparseable file stops here, before the next is read
    modules = {}
    for path in sources:
        modules.setdefault(path.stem, []).append(path)
    modules = {name: paths[0] for name, paths in modules.items() if len(paths) == 1}
    functions, bindings, calls, locks, sites = {}, {}, {}, set(), []

    def imports(node, table):
        if isinstance(node, ast.Import):
            for alias in node.names:
                table[alias.asname or alias.name.split('.')[0]] = ('module', alias.name)
        elif isinstance(node, ast.ImportFrom) and not node.level:
            for alias in node.names:
                table[alias.asname or alias.name] = ('member', node.module, alias.name)

    for path, source in sources.items():
        table = {}
        for node in source.tree.body:
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                identity = (path, node.name)
                functions[identity], calls[identity] = node, set()
                table[node.name] = ('function', identity)
            elif isinstance(node, ast.Assign | ast.AnnAssign):
                for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                    for name in ast.walk(target):
                        if isinstance(name, ast.Name):
                            table[name.id] = None
            else:
                imports(node, table)
        bindings[path] = table

    def member(module, name, seen):
        path = modules.get(module)
        if path is None:
            return ('lock',) if module == 'writer_lock' and name == 'acquire_run_lock' else None
        if (path, name) in seen:
            return None
        target = resolve(bindings[path].get(name), seen | {(path, name)})
        return ('lock',) if module == 'writer_lock' and name == 'acquire_run_lock' and target else target

    def resolve(binding, seen=frozenset()):
        if binding is None:
            return None
        if binding[0] == 'member':
            return member(binding[1], binding[2], seen)
        return binding

    def arguments(fn):
        args = fn.args
        return [*args.posonlyargs, *args.args, *args.kwonlyargs, *filter(None, (args.vararg, args.kwarg))]

    for path, source in sources.items():
        tree, parents = source.tree, source.parents
        # Each top-level function sees the module bindings under its own: arguments
        # and assigned names hide them, then its imports (nested ones too) bind.
        local = {fn: ChainMap(dict.fromkeys(arg.arg for arg in arguments(fn)), bindings[path])
                 for fn in tree.body if isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef)}

        def enclosing(node, tree=tree, parents=parents, local=local):
            """The table of the top-level function holding ``node``, if any."""
            while (parent := parents[node]) is not tree:
                node = parent
            return local.get(node)

        for node in source.nodes(ast.Name):
            if isinstance(node.ctx, ast.Store) and (table := enclosing(node)) is not None:
                table[node.id] = None
        for node in source.nodes(ast.Import):
            if (table := enclosing(node)) is not None:
                imports(node, table)
        for node in source.nodes(ast.Call):
            owner = parents.get(node)
            while owner is not None and not isinstance(owner, ast.FunctionDef | ast.AsyncFunctionDef):
                owner = parents.get(owner)
            identity = (path, owner.name) if owner is not None and functions.get((path, owner.name)) is owner else None
            callee = node.func.id if isinstance(node.func, ast.Name) else node.func.attr if isinstance(node.func, ast.Attribute) else None
            if callee == 'Ledger' or (path == MCS / 'ops/notification_cancel.py'
                    and identity == (path, 'apply') and callee == 'connect'
                    and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == 'sqlite3'):
                sites.append((path, identity, node.lineno))
            if identity is None:
                continue
            table = local[owner]
            target = None
            if isinstance(node.func, ast.Name):
                name = node.func.id
                target = resolve(table.get(name))
                # Preserve the legacy synthetic/unimported lock surface, never a shadowed binding.
                if name == 'acquire_run_lock' and name not in table:
                    target = ('lock',)
            elif isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
                module = resolve(table.get(node.func.value.id))
                if module is not None and module[0] == 'module':
                    target = member(module[1], node.func.attr, set())
            if target is not None and target[0] == 'lock':
                locks.add(identity)
            elif target is not None and target[0] == 'function':
                calls[identity].add(target[1])
    callers = {identity: set() for identity in functions}
    for caller, callees in calls.items():
        for callee in callees:
            callers[callee].add(caller)

    reach_cache = {}

    def reaches_lock(identity):
        if identity in reach_cache:
            return reach_cache[identity]
        seen = set()
        stack = [identity]
        while stack:
            current = stack.pop()
            if current in locks:
                reach_cache[identity] = True
                return True
            if current in seen:
                continue
            seen.add(current)
            stack.extend(calls[current] - seen)
        reach_cache[identity] = False
        return False

    protected_cache = {}
    protected_active = set()

    def protected(identity):
        if identity in protected_cache:
            return protected_cache[identity]
        if identity in protected_active:
            return False
        protected_active.add(identity)
        try:
            result = reaches_lock(identity) or bool(callers[identity]) and all(
                protected(caller) for caller in callers[identity])
        finally:
            protected_active.remove(identity)
        protected_cache[identity] = result
        return result

    return [f"{path.name}:{line} write-mode Ledger without acquire_run_lock on every caller path"
            for path, identity, line in sites if identity is None or not protected(identity)]


_CHANNEL_LITERAL = re.compile(r"discord:\d{10,}|\b\d{17,20}\b")
# A whole string constant naming a Slack conversation (optionally a thread).
# Anchoring to the entire constant leaves help-text placeholders such as
# "e.g. slack:C0CHANNELID" and the built '"slack:" + channel_id' alone.
_SLACK_TARGET = re.compile(r"slack:[CDGUW][A-Z0-9]{8,}(?:[:/]\S+)?")


def gate_notify_fail_closed() -> list[str]:
    """No hardcoded delivery destination: a missing notify_target must
    skip, never fall back to a baked-in channel (patient-content risk)."""
    bad = []
    for path in _py_files(MCS, PLUGIN, ADAPTERS, STANDALONE, ROOT / "lineworks_adapter"):
        if "test" in path.name:
            continue
        source = _source(path)
        for i in _matching_lines(_CHANNEL_LITERAL, source.text):
            bad.append(f"{path.name}:{i} hardcoded channel/chat id")
        try:
            constants = source.nodes(ast.Constant)
        except SyntaxError as e:
            bad.append(f"{path.name}: unparseable ({e})")
            continue
        bad += [f"{path.name}:{node.lineno} hardcoded Slack destination"
                for node in constants
                if isinstance(node.value, str)
                and _SLACK_TARGET.fullmatch(node.value)]
    return bad


def gate_install_pin() -> list[str]:
    """install.sh must pin hermes-agent to a 40-hex commit, not float."""
    bad = []
    text = (ROOT / "install.sh").read_text(encoding="utf-8")
    m = re.search(r'^HERMES_PIN="([0-9a-f]{40})"$', text, re.M)
    if not m:
        bad.append("install.sh: HERMES_PIN missing or not a 40-hex commit")
    if 'HERMES_REPO="https://github.com/' not in text:
        bad.append("install.sh: HERMES_REPO pin missing")
    return bad


def gate_records_isolation() -> list[str]:
    """docs/dev-records must not gain executable config or secrets —
    they are evidence, not runtime input."""
    bad = []
    # rglob — a record nested in a subdirectory must be audited too, not
    # silently skipped (FIX-G2)
    for path in sorted((ROOT / "docs" / "dev-records").rglob("*")):
        if not path.is_file():
            continue
        if path.suffix not in {".md", ".json"}:
            bad.append(f"{path.name}: unexpected file type in dev-records")
        if path.suffix == ".json":
            try:
                json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as e:
                bad.append(f"{path.name}: invalid JSON ({e})")
    return bad


# C1 export layer: the contract/schema
# modules stay pure transforms, and the 10-minute tick never loads them.
# Both gates check direct imports/references only: mcs_util (imported by
# ext_contract/c1_receiver) loads urllib.request transitively.
_EXT_REFERENCE = re.compile(r"\b(?:ext_contract|export_contract|export_delivery|export_schema|c1_\w+)\b")


def _is_ext_module(stem: str) -> bool:
    return stem in {"ext_contract", "export_contract", "export_delivery", "export_schema"} or stem.startswith("c1_")


def gate_ext_contract_offline() -> list[str]:
    """The C1 contract/export modules directly import no network or subprocess
    module (transitive imports such as mcs_util -> urllib are not checked)."""
    bad = []
    for path in _py_files(MCS):
        if not _is_ext_module(path.stem):
            continue
        for node in _source(path).nodes(ast.Import):
            if isinstance(node, ast.Import):
                mods = [a.name.split(".")[0] for a in node.names]
            elif isinstance(node, ast.ImportFrom) and not node.level:
                mods = [node.module.split(".")[0]]
            else:
                continue
            bad.extend(f"{path.name}:{node.lineno} imports {m}"
                       for m in mods if m in _PLUGIN_FORBIDDEN_IMPORTS)
    return bad


def gate_tick_no_ext() -> list[str]:
    """The tick path (mcs/ingest, mcs/notify, mcs_standalone/, deployment/)
    never directly references the manual-only C1 export modules."""
    bad = []
    for base in (MCS / "ingest", MCS / "notify", ROOT / "mcs_standalone",
                 ROOT / "deployment"):
        for path in sorted(p for p in base.rglob("*") if p.is_file()
                           and "__pycache__" not in p.parts):
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            if path == ROOT / "deployment" / "sdc-release-owner.json":
                try:
                    validator = runpy.run_path(str(Path(__file__).resolve().parents[1]
                        / "mcs" / "ops" / "release_owner_source.py"))["validate_manifest"]
                    inventory = validator(text)
                    # The closed file table describes bytes; its path column is not an invocation.
                    text = json.dumps({**inventory, "files": [
                        {key: value for key, value in row.items() if key != "path"}
                        for row in inventory["files"]]})
                except (OSError, ValueError, TypeError, KeyError, RecursionError):
                    bad.append(f"{path.name}: invalid release source inventory")
                    continue
            for i, line in enumerate(text.splitlines(), 1):
                if _EXT_REFERENCE.search(line):
                    bad.append(f"{path.name}:{i} references C1 export module")
    return bad


# Tracked directories are part of the repository's layout. A new top-level or
# docs/ directory, or a plan/archive-style directory anywhere, is a decision to
# make in review, not a side effect: work plans and records belong in issues,
# and the only archives are the ones code and the release procedure read.
_TOP_LEVEL_DIRS = frozenset({
    ".claude", ".github", "adapters", "changes", "ci", "deployment", "docs", "evaluation",
    "hermes_plugin", "integration", "lineworks_adapter", "mcs", "mcs_standalone",
    "resources", "scripts", "tests"})
_DOCS_DIRS = frozenset({
    "assets", "dev-records", "development", "guides", "prototypes", "releases", "roadmap",
    "screenshots", "specs"})
_PLAN_DIR_NAMES = frozenset({
    "archive", "archives", "audit", "audit-working", "dev-records", "plans",
    "planning", "notes", "records", "worklog", "work-logs"})
# Archives read by code or the release procedure (release_notes.py build/export),
# and code packages, whose directory names are module names (mcs/core/records).
# docs/dev-records keeps only the records whose incident IDs ci/mine_gates.py mines.
_PLAN_DIR_ALLOWED = ("changes/archive/", "docs/releases/", "docs/dev-records/", "mcs/", "mcs_standalone/",
                     "adapters/", "hermes_plugin/", "lineworks_adapter/", "tests/",
                     "integration/", "ci/", "scripts/")


def _tracked_files() -> list[str] | None:
    import subprocess
    try:
        out = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z"], check=True,
                             capture_output=True, timeout=60).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return [p for p in out.decode("utf-8", "surrogateescape").split("\0") if p]


def gate_repo_layout() -> list[str]:
    """No new tracked top-level or docs/ directory, and no plan/archive-style
    directory outside the archives that code and the release procedure read."""
    files = _tracked_files()
    if files is None:
        return ["git ls-files unavailable"]
    bad = set()
    for path in files:
        parts = path.split("/")
        if len(parts) > 1 and parts[0] not in _TOP_LEVEL_DIRS:
            bad.add(f"{parts[0]}/: top-level directory not in the layout")
        if parts[0] == "docs" and len(parts) > 2 and parts[1] not in _DOCS_DIRS:
            bad.add(f"docs/{parts[1]}/: docs directory not in the layout")
        if path.startswith(_PLAN_DIR_ALLOWED):
            continue
        for depth, name in enumerate(parts[:-1]):
            if name.lower() in _PLAN_DIR_NAMES:
                bad.add(f"{'/'.join(parts[:depth + 1])}/: plan or archive directory")
                break
    return sorted(bad)


_SENTENCE_END = (".", "。", "!", "?", ")", "]")
# Existing modules kept exempt by name with the docstring they had when this
# gate was added. A docstring edit no longer restales stored results: page
# results follow attachment_extraction.GENERATION and the versions, holds follow
# HOLD_EPOCH, and the candidate fingerprint reads only module constants plus
# MEANING_CONTRACT_VERSION (no docstring, no code bytes). Every other module,
# and every new one, is checked.
_DOCSTRING_BASELINE = frozenset({
    # In extract_llm_source_contract._HOLD_SOURCES: its file bytes are recorded in
    # tests/extract/test_attachment_contract_generation.py, so a docstring edit
    # only asks for the digest to be recorded again.
    "mcs/extract/clinical/clinical_allergies.py",
    # In semantic_candidate._MODULES: the fingerprint reads its constants, not its docstring.
    "mcs/semantic/semantic_policy.py",
})


def gate_docstring_summary() -> list[str]:
    """Every mcs/**/*.py module docstring opens with one complete summary
    sentence of at most 120 characters: update_readme publishes it."""
    bad = []
    for path in sorted(MCS.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        rel = path.relative_to(ROOT)
        if rel.as_posix() in _DOCSTRING_BASELINE:
            continue
        try:
            doc = ast.get_docstring(_source(path).tree)
        except (SyntaxError, UnicodeDecodeError) as e:
            bad.append(f"{rel}: unparseable ({e.__class__.__name__})")
            continue
        if not doc:
            bad.append(f"{rel}: no module docstring")
            continue
        parts = []
        for line in doc.strip().splitlines():
            line = line.strip()
            if not line:
                break
            parts.append(line)
            if line.endswith(_SENTENCE_END):
                break
        first = " ".join(parts)
        if not first.endswith(_SENTENCE_END):
            bad.append(f"{rel}: first sentence does not end")
        elif len(first) > 120:
            bad.append(f"{rel}: first sentence is {len(first)} characters (max 120)")
    return bad


_EVAL_DIRS = (MCS / "extract" / "eval", MCS / "semantic" / "eval", MCS / "homecare" / "eval")
# Operator-run setup commands (never scheduled) may read evaluation results.
_EVAL_IMPORT_OPERATOR_DIR = MCS / "ops" / "setup"


def _imports_among(path: Path, names: set[str]) -> list[tuple[int, str]]:
    """The absolute imports in path of a module in names, as (line, dotted name)."""
    try:
        imported = _source(path).nodes(ast.Import)
    except (SyntaxError, UnicodeDecodeError):
        return []
    hits = []
    for node in imported:
        if isinstance(node, ast.Import):
            hits.extend((node.lineno, a.name) for a in node.names if a.name.split(".")[0] in names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            if node.module.split(".")[0] in names:
                hits.append((node.lineno, node.module))
    return hits


def gate_no_eval_import() -> list[str]:
    """Scheduled jobs and runtime code never import evaluation modules;
    only the eval packages and operator-run setup commands do."""
    names = {p.stem for d in _EVAL_DIRS for p in d.glob("*.py")}
    bad = []
    for base in (MCS, ROOT / "mcs_standalone", ROOT / "adapters", ROOT / "hermes_plugin",
                 ROOT / "lineworks_adapter", ROOT / "deployment"):
        for path in sorted(base.rglob("*.py")):
            if ("__pycache__" in path.parts or any(d in path.parents for d in _EVAL_DIRS)
                    or _EVAL_IMPORT_OPERATOR_DIR in path.parents):
                continue
            bad.extend(f"{path.relative_to(ROOT)}:{line} imports eval module {name}"
                       for line, name in _imports_among(path, names))
    return bad


# The files directly under mcs/homecare/ that may join the core to the occupations' code.
_HOMECARE_BRIDGES = {"homecare_catalog.py", "homecare_backup_tables.py"}
# Minimal explicit allowlist for non-docstring string literals in mcs/homecare/core/
# that legitimately mention an occupation (migration compatibility and external org kinds).
# Any occupation code literal or branch in core/ is strictly forbidden. Each entry names the
# exact literal and the file; the reason is recorded here:
# - homecare_coverages.py: ``pharmacy``/``pharmacy_patient_coverages`` are the historical names of the
#   coverage rows written before occupations existed; the rows must keep migrating under their old names.
# - homecare_organizations.py: ``pharmacy`` is an external organization kind (a counterparty's type),
#   not a reference to the occupation module.
_HOMECARE_CORE_LITERAL_ALLOWLIST = {
    "homecare/core/homecare_coverages.py": frozenset({"pharmacy", "pharmacy_patient_coverages"}),
    "homecare/core/homecare_organizations.py": frozenset({"pharmacy"}),
}
# Compat entries in the common screens, with the reason and location recorded (#1201):
# - summary.js: ``pharmacy`` is the tone key of a summary kind that predates occupation declarations;
#   the shared renderer must keep reading the saved kind until the kinds move to declarations.
_HOMECARE_JS_LITERAL_ALLOWLIST = {
    "summary.js": frozenset({"pharmacy"}),
}


def _occupation_literal_pattern(occupations):
    names = "|".join(re.escape(name) for name in sorted(occupations, key=len, reverse=True))
    return re.compile(r"(?:^|[^a-z0-9_])(?:" + names + r")(?:[._]|$)", re.IGNORECASE)


def _homecare_occupation_names(homecare):
    return {entry.name for entry in homecare.iterdir()
            if entry.is_dir() and entry.name not in {"core", "eval", "__pycache__"}}


def _homecare_neutral_python_scan(homecare):
    """Import and literal violations under one homecare tree, with paths relative to the tree's parent.

    Occupation names are read from the tree itself, so a renamed or additional occupation is scanned
    without editing this scan. Table operations in core SQL are covered through the literal scan as long
    as occupation tables carry the occupation's prefix, which the migration declarations enforce."""
    owners = {p: p.relative_to(homecare).parts[0] for p in _py_files(homecare)}
    modules = {p.stem: owner for p, owner in owners.items()
               if owner not in {"core", "eval", *_HOMECARE_BRIDGES}}
    names = set(modules)
    literals = _occupation_literal_pattern(_homecare_occupation_names(homecare)) if _homecare_occupation_names(homecare) else None
    bad = []
    for path, owner in owners.items():
        rel = path.relative_to(homecare.parent).as_posix()
        if owner == "eval" or path.parent == homecare:
            continue
        for line, name in _imports_among(path, names):
            if modules[name.split(".")[0]] != owner:
                bad.append(f"{rel}:{line} imports occupation module {name}")
        if owner != "core" or literals is None:
            continue
        allowed = _HOMECARE_CORE_LITERAL_ALLOWLIST.get(rel, frozenset())
        try:
            source = _source(path)
            docstrings = {id(node.value) for node in source.nodes(ast.Expr)
                          if isinstance(node.value, ast.Constant)}
            constants = source.nodes(ast.Constant)
        except (SyntaxError, UnicodeDecodeError):
            continue
        for node in constants:
            if (isinstance(node.value, str) and id(node) not in docstrings
                    and literals.search(node.value)
                    and node.value not in allowed):
                bad.append(f"{rel}:{node.lineno} references occupation literal {node.value!r}")
    return bad


_JS_LINE_COMMENT = re.compile(r"//[^\n]*")


def _homecare_neutral_js_scan(views, occupations):
    """Common screen files may not reference an occupation's assets, globals or names directly.

    A file belongs to an occupation when its name is the occupation's or starts with its prefix;
    every other file is common. Line comments are stripped before the scan."""
    if not views.is_dir() or not occupations:
        return []
    literal = re.compile(r"\b(?:" + "|".join(re.escape(name) for name in sorted(occupations)) + r")\b")
    bad = []
    for path in sorted(views.glob("*.js")):
        stem = path.stem
        if stem in occupations or any(stem.startswith(name + "_") for name in occupations):
            continue
        allowed = _HOMECARE_JS_LITERAL_ALLOWLIST.get(path.name, frozenset())
        for number, line in enumerate(path.read_text().splitlines(), 1):
            stripped = _JS_LINE_COMMENT.sub("", line)
            for match in literal.finditer(stripped):
                if match.group(0).lower() not in allowed and match.group(0) not in allowed:
                    bad.append(f"{path.name}:{number} references occupation name {match.group(0)!r}")
    return bad


def gate_homecare_core_neutral() -> list[str]:
    """Neither the core nor another occupation may depend on an occupation's implementation.

    The core meets occupation modules only through _HOMECARE_BRIDGES; any other file outside core/ and eval/
    counts as an occupation's (gate_no_eval_import covers eval/). Non-docstring string literals in core/
    referencing an occupation are forbidden unless explicitly allowlisted, as are references in the common
    screens. Occupation names come from the tree, so the scan covers every registered or added occupation."""
    homecare = MCS / "homecare"
    return (_homecare_neutral_python_scan(homecare)
            + ["views/local_chat/" + error
               for error in _homecare_neutral_js_scan(MCS / "views" / "local_chat", _homecare_occupation_names(homecare))])


# Only transport constructors are restricted. Catching HTTPException or
# annotating a response does not make a module a transport owner.
_HTTP_OWNERS = {
    "urllib.request.build_opener": {"mcs/core/mcs_util.py"},
    "http.client.HTTPConnection": {
        "mcs/llm/transport/llm_switch.py", "mcs/ops/update/update_preflight.py",
        "mcs/ops/local_chat/tailnet_https.py", "mcs/ops/setup/remote_access_setup.py",
        "mcs/ops/backup/cloud_s3.py",
    },
    "http.client.HTTPSConnection": {"mcs/ops/backup/cloud_s3.py"},
}
_FORBIDDEN_CALLS = {
    "os.system", "os.popen", "asyncio.create_subprocess_shell", "subprocess.getoutput",
    "subprocess.getstatusoutput", "yaml.load", "urllib.request.urlopen",
    "urllib.request.urlretrieve", "urllib.request.OpenerDirector", "urllib.request.install_opener",
}


def _qualified(expr, aliases):
    if isinstance(expr, ast.Name):
        return aliases.get(expr.id, expr.id)
    if isinstance(expr, ast.Attribute):
        return _qualified(expr.value, aliases) + "." + expr.attr
    return ""


def _unbounded(decorator, aliases):
    if not isinstance(decorator, ast.Call):
        return _qualified(decorator, aliases) == "functools.cache"
    if _qualified(decorator.func, aliases) != "functools.lru_cache":
        return False
    sizes = list(decorator.args[:1]) + [kw.value for kw in decorator.keywords if kw.arg == "maxsize"]
    return any(isinstance(size, ast.Constant) and size.value is None for size in sizes)


def _runtime_violations(path, source):
    aliases = {}
    for node in source.nodes(ast.Import):
        if isinstance(node, ast.ImportFrom) and node.level:
            continue
        for item in node.names:
            if isinstance(node, ast.ImportFrom):
                name = f"{node.module}.{item.name}"
                aliases[item.asname or item.name] = name
            else:
                name = item.name
                if item.asname:
                    aliases[item.asname] = name
            if name.split(".")[0] in {"pickle", "_pickle"}:
                yield f"{path}:{node.lineno} pickle import"

    for node in source.nodes(ast.Call):
        name = _qualified(node.func, aliases)
        if name in _FORBIDDEN_CALLS or name in _HTTP_OWNERS and path not in _HTTP_OWNERS[name]:
            yield f"{path}:{node.lineno} prohibited call {name}"
        if name.startswith("subprocess."):
            flags = [kw.value for kw in node.keywords if kw.arg == "shell"]
            if name == "subprocess.Popen":
                flags.extend(node.args[8:9])
            if any(not isinstance(flag, ast.Constant) or flag.value is not False for flag in flags):
                yield f"{path}:{node.lineno} shell must be off"
    for cls in source.nodes(ast.ClassDef):
        for base in cls.bases:
            name = _qualified(base, aliases)
            if name in _HTTP_OWNERS and path not in _HTTP_OWNERS[name]:
                yield f"{path}:{cls.lineno} prohibited transport base {name}"
    for item in source.nodes(ast.withitem):
        expr = item.context_expr
        if isinstance(expr, ast.Call) and _qualified(expr.func, aliases) == "sqlite3.connect":
            yield f"{path}:{expr.lineno} use closing() to close the connection"
    for fn in source.nodes(ast.FunctionDef) + source.nodes(ast.AsyncFunctionDef):
        args = fn.args
        if args.posonlyargs or args.args or args.vararg or args.kwonlyargs or args.kwarg:
            for deco in fn.decorator_list:
                if _unbounded(deco, aliases):
                    yield f"{path}:{deco.lineno} unbounded cache with arguments"


def gate_runtime_policy() -> list[str]:
    """Use declared network owners, argument-list processes and bounded resources."""
    return [error for path in _py_files(MCS, ADAPTERS)
            for error in _runtime_violations(path.relative_to(ROOT).as_posix(), _source(path))]


# Count INSERT column lists with an interpolated identifier, not bound
# parameters in VALUES or table selection. Baseline at 25207197b.
_INTERPOLATED_COLUMNS = re.compile(r"\bINSERT\s+(?:OR\s+\w+\s+)?INTO\b[^(]*\([^)]*\x00", re.I)
_COLUMN_LIMITS = {"core": 10, "pharmacy": 33}


def gate_homecare_sql_columns() -> list[str]:
    """Prevent growth in dynamic INSERT column lists within each home-care module."""
    homecare = MCS / "homecare"
    sites = defaultdict(list)
    for path in _py_files(homecare):
        owner = path.relative_to(homecare).parts[0]
        if owner == "eval":
            continue
        for node in _source(path).nodes(ast.JoinedStr):
            sql = "".join(part.value if isinstance(part, ast.Constant) else "\x00" for part in node.values)
            if _INTERPOLATED_COLUMNS.search(sql):
                sites[owner].append(f"{path.name}:{node.lineno}")
    return [f"{owner}: {len(rows)} dynamic column lists (max {_COLUMN_LIMITS.get(owner, 0)}): {', '.join(rows)}"
            for owner, rows in sites.items() if len(rows) > _COLUMN_LIMITS.get(owner, 0)]


_DOM_CALL = re.compile(r"""\.\s*(?:innerHTML|insertAdjacentHTML)\b|\[\s*['"](?:innerHTML|insertAdjacentHTML)['"]\s*\]"""
                       r"""|\bdocument\s*(?:\.\s*write(?:ln)?|\[\s*['"]write(?:ln)?['"]\s*\])\s*\("""
                       r"|\beval\s*\(|\bnew\s+Function\s*\(")


def gate_dom_policy() -> list[str]:
    """Cover every tracked web source, including demos and inline HTML scripts."""
    files = _tracked_files()
    if files is None:
        return ["git ls-files unavailable"]
    bad = []
    for name in files:
        if name.endswith((".js", ".mjs", ".cjs", ".html", ".htm")):
            text = (ROOT / name).read_text(encoding="utf-8")
            for match in _DOM_CALL.finditer(text):
                line = text.count("\n", 0, match.start()) + 1
                bad.append(f"{name}:{line} prohibited DOM API")
    return bad


_ACTION = re.compile(r"""(?:^\s*(?:-\s+)?|[{,]\s*)['"]?uses['"]?\s*:\s*['"]?([^'"\s#,}]+)""")
_PERMISSIONS = re.compile(r"""^['"]?permissions['"]?[ \t]*:[ \t]*(?:\{|read-all|write-all|"""
                          r"(?:#[^\n]*)?\n(?:[ \t]*(?:#[^\n]*)?\n)*[ \t]+[\w-]+[ \t]*:)", re.M)


def gate_workflow_policy() -> list[str]:
    """Require top-level permissions and immutable external action refs, including composite steps."""
    bad = []
    github = ROOT / ".github"
    for folder, stem in (("workflows", "*"), ("actions", "action")):
        for path in sorted((github / folder).rglob(stem + ".y*ml")):
            if path.suffix not in (".yml", ".yaml"):
                continue
            name = path.relative_to(ROOT)
            text = path.read_text(encoding="utf-8")
            if folder == "workflows" and not _PERMISSIONS.search(text):
                bad.append(f"{name}: declare top-level permissions")
            for line, raw in enumerate(text.splitlines(), 1):
                for ref in _ACTION.findall(raw.partition("#")[0]):
                    if not ref.startswith("./") and not re.fullmatch(r"[\w./-]+@[0-9a-fA-F]{40}", ref):
                        bad.append(f"{name}:{line} pin the external action to a full SHA")
    return bad


# Every agent session loads the whole file, so it holds rules and points to
# the documents that own the explanations.
_AGENTS_MAX_BYTES = 16 * 1024


def gate_agents_size() -> list[str]:
    """AGENTS.md stays within the size every agent session loads."""
    try:
        size = (ROOT / "AGENTS.md").stat().st_size
    except OSError as e:
        return [f"AGENTS.md: unreadable ({e.__class__.__name__})"]
    if size > _AGENTS_MAX_BYTES:
        return [f"AGENTS.md: {size} bytes (max {_AGENTS_MAX_BYTES}); move explanations to the owning document"]
    return []


GATES = {
    "stdlib_only": gate_stdlib_only,
    "no_direct_platform_api": gate_no_direct_platform_api,
    "plugin_sandbox": gate_plugin_sandbox,
    "snapshot_readonly": gate_snapshot_readonly,
    "writer_lock": gate_writer_lock,
    "notify_fail_closed": gate_notify_fail_closed,
    "install_pin": gate_install_pin,
    "records_isolation": gate_records_isolation,
    "ext_contract_offline": gate_ext_contract_offline,
    "tick_no_ext": gate_tick_no_ext,
    "repo_layout": gate_repo_layout,
    "docstring_summary": gate_docstring_summary,
    "no_eval_import": gate_no_eval_import,
    "homecare_core_neutral": gate_homecare_core_neutral,
    "runtime_policy": gate_runtime_policy,
    "homecare_sql_columns": gate_homecare_sql_columns,
    "dom_policy": gate_dom_policy,
    "workflow_policy": gate_workflow_policy,
    "agents_size": gate_agents_size,
}


def _start_source_cache() -> bool:
    """Start sharing file reads and trees; return whether GC was on."""
    global _run_sources
    _run_sources = {}
    # The kept trees hold no garbage; collecting would only rescan them.
    collecting = gc.isenabled()
    gc.disable()
    return collecting


def _worker_source_cache() -> None:
    """Keep one source cache per pool worker for the worker's lifetime."""
    _start_source_cache()


def _gate_results():
    """Run independent checks on the four CI cores, keeping registry order and propagating errors."""
    if os.environ.get("GITHUB_ACTIONS") != "true":
        for name, check in GATES.items():
            yield name, check()
        return
    with ProcessPoolExecutor(max_workers=4, initializer=_worker_source_cache) as pool:
        pending = {name: pool.submit(check) for name, check in GATES.items()}
        for name, future in pending.items():
            yield name, future.result()


def main() -> int:
    global _run_sources
    collecting = _start_source_cache()
    try:
        return _run_gates()
    finally:
        _run_sources = None
        if collecting:
            gc.enable()


def _run_gates() -> int:
    failed = 0
    for name, violations in _gate_results():
        if violations:
            failed += 1
            print(f"FAIL {name} ({len(violations)} violations)")
            for v in violations[:20]:
                print(f"  - {v}")
        else:
            print(f"pass {name}")
    print(f"\n{len(GATES) - failed}/{len(GATES)} gates pass")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
