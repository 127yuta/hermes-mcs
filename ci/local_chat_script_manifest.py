#!/usr/bin/env python3
"""Gate the implicit global contract between the care-board scripts.

The files in mcs/views/local_chat/ have no import/export: they share one global
scope and depend on their load order. ci/local_chat_scripts.json records, in load
order, what each script provides and which symbols of which other script it needs.

  python3 ci/local_chat_script_manifest.py           # check (exit 1 on a violation)
  python3 ci/local_chat_script_manifest.py --write   # record the current scripts
  python3 ci/local_chat_script_manifest.py --write --sync-page  # also derive tags from _SCRIPTS

The check fails on: a script missing from the manifest, the server's allowlist or
index.html, listed twice or in a different order; script tags the asset server
cannot bundle; a cross-file reference the manifest does not declare; a global
defined by two scripts; a load-time reference to a later script (typeof included
when that script declares the name with const, let or class); globalThis.name for a
const, let or class; and a free name that neither a script nor "environment" has.
Entries that merely became unnecessary, and new globals no other script uses, are
printed as notices: --write brings the manifest up to date.

A page in PAGE_SCRIPTS of the asset server is a separate global scope and is not
in the manifest. Its own script, the last one, may use only the scripts that page
loads, may not redefine their globals, and must match the page's script tags.

"max_mutual_needs" limits how many pairs of scripts need each other. Such a pair
cannot be changed or tested apart, so new code must not add one: register a screen
with hcScreens or officeScreens, or move the shared function to the script both
already use. --write lowers the limit when pairs disappear and never raises it.

"environment" is the allowlist of browser names. --write keeps it as it is and
refuses to record a script with any other undefined name: add one by hand.

This is a tokenizer with bracket-based scopes, not a JavaScript parser. Known
limits: names reached through strings, eval or computed access are invisible;
object properties are not checked; and code inside any function counts as running
after load, even when a top-level statement calls that function immediately.
Standard library only, offline; the scripts are read, never executed. Only the
asset server's module (standard library, no side effects) is loaded.
"""
from __future__ import annotations

import argparse
import bisect
import json
import re
import runpy
import sys
from collections import namedtuple
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VIEWS = "mcs/views/local_chat"
ASSETS = "mcs/ops/local_chat/local_chat_assets.py"
MANIFEST = "ci/local_chat_scripts.json"
SCRIPT_TAG = '<script src="{}" defer></script>'     # as in resident_page() of ASSETS

Token = namedtuple("Token", "kind text line")
# lexical: const/let/class globals, unreadable before their line and never properties of globalThis.
# properties: var/function/window.x globals, which are. typeof_references: load-time "typeof name".
Script = namedtuple("Script", "provides duplicates lexical properties references load_references typeof_references")

_IDENT = re.compile(r"[^\W\d][\w$]*|\$[\w$]*")
_NUMBER = re.compile(r"0[xXbBoO][\da-fA-F_]+n?|(?:\d[\d_]*\.?[\d_]*|\.\d[\d_]*)(?:[eE][+-]?\d+)?n?")
_PUNCT = re.compile(r"\.\.\.|=>|\?\.(?!\d)|\?\?=?|&&=?|\|\|=?|[=!]==?|\*\*=?|\+\+|--|<<=?|>>>?=?"
                    r"|[-+*/%&|^<>]=|[-+*/%&|^<>=!~?:;,.(){}\[\]#@]")
_REGEX = re.compile(r"/(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\[\n])+/[a-z]*")
_KEYWORDS = frozenset(
    "await async break case catch class const continue debugger default delete do else export extends false finally "
    "for function if import in instanceof let new null of return static super switch this throw true try typeof var "
    "void while with yield arguments undefined NaN Infinity".split())
# After these words a "/" starts a regular expression, not a division.
_OPERAND_NEXT = frozenset("return typeof case in of delete void throw new else do instanceof await yield".split())
_PAREN_HEADS = frozenset("if for while switch with catch".split())
_OPEN = {"(": ")", "[": "]", "{": "}"}
_GLOBAL_OBJECTS = frozenset({"window", "globalThis", "self"})


class ScanError(ValueError):
    """The scanner cannot read this script reliably, so the check must fail."""


def tokenize(source: str) -> list[Token]:
    """Tokens without comments; template text is one token and its ${} parts are code."""
    tokens: list[Token] = []
    starts = [0] + [m.end() for m in re.finditer("\n", source)]
    parens: list[bool] = []       # per open "(": is it the head of if/for/while?
    braces: list[bool] = []       # per open "{": is it a template's "${"?
    after_head = False            # the last ")" closed such a head
    pos = 0

    def add(kind, text, at):
        tokens.append(Token(kind, text, bisect.bisect_right(starts, at)))

    def template(at):
        """Consume template text from `at`; return the position after it."""
        i = at
        while i < len(source):
            if source[i] == "\\":
                i += 2
            elif source[i] == "`":
                add("string", "`", at)
                return i + 1
            elif source.startswith("${", i):
                add("string", "`", at)
                # An operator keeps the parts one expression for the scope rules.
                add("punct", "+", i)
                add("punct", "(", i)
                braces.append(True)
                return i + 2
            else:
                i += 1
        raise ScanError(f"line {bisect.bisect_right(starts, at)}: unterminated template")

    while pos < len(source):
        char = source[pos]
        if char.isspace() or char == "\ufeff":
            pos += 1
            continue
        if source.startswith("//", pos):
            end = source.find("\n", pos)
            pos = len(source) if end < 0 else end
            continue
        if source.startswith("/*", pos):
            end = source.find("*/", pos + 2)
            if end < 0:
                raise ScanError("unterminated comment")
            pos = end + 2
            continue
        if char in "'\"":
            end = pos + 1
            while end < len(source) and source[end] != char and source[end] != "\n":
                end += 2 if source[end] == "\\" else 1
            if end >= len(source) or source[end] != char:
                raise ScanError(f"line {bisect.bisect_right(starts, pos)}: unterminated string")
            add("string", source[pos:end + 1], pos)
            pos = end + 1
            continue
        if char == "`":
            pos = template(pos + 1)
            continue
        last = tokens[-1] if tokens else None
        if char == "/":
            operand = last is None or (
                last.kind == "ident" and last.text in _OPERAND_NEXT
                or last.kind == "punct" and last.text not in (")", "]", "}", "++", "--")
                or last.text == ")" and after_head)
            match = _REGEX.match(source, pos) if operand else None
            if operand and not match:
                raise ScanError(f"line {bisect.bisect_right(starts, pos)}: unreadable regular expression")
            if match:
                add("string", match.group(), pos)
                pos = match.end()
                continue
        match = _IDENT.match(source, pos)
        if match:
            add("ident", match.group(), pos)
            pos = match.end()
            continue
        if char.isdigit() or char == "." and source[pos + 1:pos + 2].isdigit():
            match = _NUMBER.match(source, pos)
            add("number", match.group(), pos)
            pos = match.end()
            continue
        match = _PUNCT.match(source, pos)
        if not match:
            raise ScanError(f"line {bisect.bisect_right(starts, pos)}: unexpected character {char!r}")
        text = match.group()
        if text == "(":
            parens.append(last is not None and last.kind == "ident" and last.text in _PAREN_HEADS)
        elif text == ")":
            after_head = bool(parens) and parens.pop()
        elif text == "{":
            braces.append(False)
        elif text == "}" and braces and braces.pop():
            add("punct", ")", pos)
            add("punct", "+", pos)
            pos = template(pos + 1)
            continue
        add("punct", text, pos)
        pos = match.end()
    return tokens


class _Scan:
    """Declarations and references of one script, with block and function scopes."""

    def __init__(self, source):
        self.tokens = tokenize(source)
        self.close, self.parent = self._brackets()
        self.open = {end: start for start, end in self.close.items()}
        self.blocks = []       # (start, end, names, is_function): names visible in tokens[start:end]
        self.functions = []    # (start, end): token ranges that do not run while loading
        self.declared = set()  # token indexes that are binding names, not references
        self.globals = {}
        self.duplicates = set()
        self.lexical, self.properties = set(), set()
        self._functions()
        self._declarations()

    def text(self, i):
        return self.tokens[i].text if 0 <= i < len(self.tokens) and self.tokens[i].kind != "string" else ""

    def is_name(self, i):
        return (0 <= i < len(self.tokens) and self.tokens[i].kind == "ident"
                and self.tokens[i].text not in _KEYWORDS)

    def _brackets(self):
        close, parent, stack = {}, [], []
        for i, token in enumerate(self.tokens):
            if token.kind == "punct" and token.text in ")]}":
                if not stack or _OPEN[self.tokens[stack[-1]].text] != token.text:
                    raise ScanError(f"line {token.line}: unbalanced {token.text!r}")
                close[stack.pop()] = i
            parent.append(stack[-1] if stack else None)
            if token.kind == "punct" and token.text in _OPEN:
                stack.append(i)
        if stack:
            raise ScanError(f"line {self.tokens[stack[-1]].line}: unclosed bracket")
        return close, parent

    def _expression_end(self, i, stops=(",", ";")):
        """Index after the expression starting at i (stops at an outer bracket or separator)."""
        ternaries = 0
        while i < len(self.tokens):
            text = self.text(i)
            if text in _OPEN:
                i = self.close[i] + 1
                continue
            if text in (")", "]", "}") or text in stops:
                return i
            if text == "?":
                ternaries += 1
            elif text == ":":
                if not ternaries:
                    return i
                ternaries -= 1
            i += 1
        return i

    def _statement_end(self, i):
        """Index after the statement starting at i."""
        text = self.text(i)
        if text == "{":
            return self.close[i] + 1
        if text in ("if", "for", "while", "with", "switch"):
            head = i + 1 + (self.text(i + 1) == "await")
            end = self._statement_end(self.close[head] + 1)
            while text == "if" and self.text(end) == "else":
                end = self._statement_end(end + 1)
            return end
        if text == "try":
            end = self._statement_end(i + 1)
            while self.text(end) in ("catch", "finally"):
                end += 1
                if self.text(end) == "(":
                    end = self.close[end] + 1
                end = self._statement_end(end)
            return end
        return self._expression_end(i, stops=(";",)) + 1

    def _pattern(self, i, names):
        """Collect the names bound by the pattern at i; return the index after it."""
        if self.text(i) == "...":
            i += 1
        text = self.text(i)
        if text not in ("{", "["):
            if self.is_name(i):
                names.append(i)
            return i + 1
        end, item = self.close[i], i + 1
        while item < end:
            if self.text(item) == ",":
                item += 1
                continue
            if text == "{" and self.text(item) != "...":
                key_end = self.close[item] + 1 if self.text(item) == "[" else item + 1
                if self.text(key_end) == ":":
                    item = key_end + 1
            item = self._pattern(item, names)
            if self.text(item) == "=":
                item = self._expression_end(item + 1)
            if item < end and self.text(item) != ",":
                raise ScanError(f"line {self.tokens[item].line}: unreadable binding pattern")
        return end + 1

    def _bind(self, start, end, indexes, function=False):
        self.blocks.append((start, end, {self.tokens[i].text for i in indexes}, function))
        self.declared.update(indexes)

    def _parameters(self, opening):
        names, i, end = [], opening + 1, self.close[opening]
        while i < end:
            i = self._pattern(i, names)
            if self.text(i) == "=":
                i = self._expression_end(i + 1)
            if i < end and self.text(i) != ",":
                raise ScanError(f"line {self.tokens[i].line}: unreadable parameter list")
            i += 1
        return names

    def _functions(self):
        for i in range(len(self.tokens)):
            text = self.text(i)
            if text == "=>":
                if self.text(i - 1) == ")":
                    start = self.open[i - 1]
                    names = self._parameters(start)
                else:
                    start, names = i - 1, [i - 1]
                body = i + 1
                end = self.close[body] + 1 if self.text(body) == "{" else self._expression_end(body)
            elif text == "{" and self.text(i - 1) == ")":
                start = self.open[i - 1]
                if self.text(start - 1) in _PAREN_HEADS or self.text(start - 1) == "await":
                    if self.text(start - 1) == "catch":
                        self._bind(start, self.close[i] + 1, self._parameters(start))
                    continue
                names, end = self._parameters(start), self.close[i] + 1
                name = start - 1
                before = name - 1
                if self.text(before) == "*":
                    before -= 1
                if self.text(name) in ("function", "*"):
                    pass                              # anonymous function
                elif self.text(before) == "function":
                    statement = before - (self.text(before - 1) == "async")
                    if self._starts_statement(statement):
                        self.declared.add(name)       # bound in the enclosing scope below
                    else:
                        self._bind(name, end, [name])
                else:
                    self.declared.add(name)           # method: a property, not a binding
            else:
                continue
            self._bind(start, end, names, True)
            self.functions.append((start, end))

    def _starts_statement(self, i):
        return i == 0 or self.text(i - 1) in ("{", "}", ";", ")", "else") or (
            self.text(i - 1) == ":" or self.tokens[i - 1].kind == "string" and i == 1)

    def _declarations(self):
        for i in range(len(self.tokens)):
            text = self.text(i)
            if self.text(i - 1) in (".", "?.") or self.text(i + 1) == ":":
                continue
            if text in ("const", "let", "var"):
                names, item = [], i + 1
                while True:
                    item = self._pattern(item, names)
                    if self.text(item) == "=":
                        item = self._expression_end(item + 1)
                    if self.text(item) != ",":
                        break
                    item += 1
                self._declare(i, names, text == "var")
            elif text == "function":
                name = i + 1 + (self.text(i + 1) == "*")
                if name in self.declared and self.is_name(name) and self._starts_statement(
                        i - (self.text(i - 1) == "async")):
                    self._declare(i, [name])
            elif text == "class" and self.is_name(i + 1):
                self._declare(i, [i + 1])

    def _declare(self, i, names, var=False):
        block = self.parent[i]
        if var:
            for start, end, _, is_function in sorted(self.blocks, reverse=True, key=lambda b: b[0]):
                if is_function and start <= i < end:
                    self._bind(start, end, names)
                    return
            block = None
        if block is None:
            self.declared.update(names)
            for name in names:
                text = self.tokens[name].text
                if text in self.globals and not var:
                    self.duplicates.add(text)
                self.globals.setdefault(text, self.tokens[name].line)
                (self.lexical if self.text(i) in ("const", "let", "class") else self.properties).add(text)
        elif self.text(block) == "(":                 # for (const x of rows) body
            self._bind(block, self._statement_end(self.close[block] + 1), names)
        else:
            self._bind(block, self.close[block] + 1, names)

    def _is_reference(self, i):
        if not self.is_name(i) or i in self.declared:
            return False
        before, after = self.text(i - 1), self.text(i + 1)
        if self.text(i) in ("get", "set", "static") and self.is_name(i + 1):
            return False                              # accessor keyword
        if before in (".", "?."):
            return self.text(i - 2) in _GLOBAL_OBJECTS and self.text(i - 3) not in (".", "?.")
        if after == ":" and before in ("{", ",", ";", "}"):
            opening = self.parent[i]
            return not (opening is None or self.text(opening) == "{")   # property key or label
        return before not in ("break", "continue", "#")

    def result(self):
        visible = {}
        for start, end, names, _ in self.blocks:
            for name in names:
                visible.setdefault(name, []).append((start, end))
        deferred = bytearray(len(self.tokens))
        for start, end in self.functions:
            deferred[start:end] = b"\1" * (end - start)
        references, load, probes = {}, {}, {}

        def bound(name, at):
            return name in self.globals or any(start <= at < end for start, end in visible.get(name, ()))

        for i, token in enumerate(self.tokens):
            if not self._is_reference(i):
                continue
            through_global = self.text(i - 1) in (".", "?.")
            if through_global and bound(self.text(i - 2), i):
                continue                                             # const self = this; self.name
            if through_global and self.text(i + 1) == "=":
                self.globals.setdefault(token.text, token.line)      # window.name = ...
                self.properties.add(token.text)
                continue
            if not through_global and bound(token.text, i):
                continue
            references.setdefault((token.text, through_global), token.line)
            if deferred[i]:
                continue
            # "typeof name" tolerates a missing name; "typeof name.key" reads it.
            probe = self.text(i - 1) == "typeof" and self.text(i + 1) not in (".", "?.", "[", "(")
            (probes if probe else load).setdefault(token.text, token.line)
        return Script(self.globals, self.duplicates, self.lexical, self.properties, references, load, probes)


def scan(source: str) -> Script:
    return _Scan(source).result()


class _PageScripts(HTMLParser):
    """The src of every script element in document order; a commented-out tag is not an element."""

    def __init__(self, page):
        super().__init__()
        self.sources = []
        self.feed(page)
        self.close()

    def handle_starttag(self, tag, attrs):
        source = dict(attrs).get("src")
        if tag == "script" and source:
            self.sources.append(source)


def _page_from_allowlist(root: Path, recorded: dict) -> str:
    """Replace only an intact, known script block. Leave all other page markup alone."""
    page = (root / VIEWS / "index.html").read_text(encoding="utf-8")
    old = [row["name"] for row in recorded["scripts"]]
    listed = list(runpy.run_path(str(root / ASSETS))["_SCRIPTS"])
    if not listed or any(not re.fullmatch(r"[A-Za-z0-9_-]+\.js", name) for name in listed):
        raise ValueError("invalid script name in _SCRIPTS")
    if _PageScripts(page).sources == listed:
        return page

    def tags(names):
        return "\n".join("  " + SCRIPT_TAG.format(name) for name in names)

    if not old or _PageScripts(page).sources != old or page.count(tags(old)) != 1:
        raise ValueError("refusing to replace a modified script block in index.html")
    return page.replace(tags(old), tags(listed), 1)


def _load_order(root: Path, files: set[str], errors: list[str], page=None) -> tuple[list[str], dict]:
    """The scripts in load order, each once; what the server could not bundle goes to errors."""
    server = runpy.run_path(str(root / ASSETS))      # its allowlist and its own bundling rule
    listed = list(server["_SCRIPTS"])
    order = list(dict.fromkeys(listed))
    if page is None:
        page = (root / VIEWS / "index.html").read_text(encoding="utf-8")
    for name in order:
        if listed.count(name) > 1:
            errors.append(f"{name}: listed twice in _SCRIPTS of {ASSETS}")
    own = {scripts[-1][1] for scripts in server["PAGE_SCRIPTS"].values()}
    # Scripts a module declares load only when that module is enabled, so they are absent from _SCRIPTS
    # and index.html. They share the same global scope when they do load: scan them where their declared
    # anchor puts them. A group whose anchor is not part of the page does not load there and is skipped.
    pending = [(owner, group) for owner, declaration in server.get("MODULE_ASSETS", {}).items()
               for group in declaration.scripts]
    while pending:
        waiting = []
        progress = False
        pending_names = {name for _, group in pending for name in group.files}
        for owner, group in pending:
            if group.before in order:
                at = order.index(group.before)
                for name in reversed(group.files):
                    if name not in order:
                        order.insert(at, name)
                progress = True
            elif group.before in pending_names:
                waiting.append((owner, group))
        if not progress:
            break
        pending = waiting
    for name in sorted(files - set(order) - own):
        errors.append(f"{name}: not in _SCRIPTS or the module asset declarations of {ASSETS}")
    for name in sorted(set(order) - files):
        if name in listed:
            errors.append(f"{name}: in _SCRIPTS but the file is gone")
        else:
            errors.append(f"{name}: in the module asset declarations but the file is gone")
    loaded = _PageScripts(page).sources
    missing = [name for name in listed if name not in loaded]
    if missing:
        errors.append(f"index.html does not load {len(missing)} script(s) of _SCRIPTS: {', '.join(missing[:5])}"
                      + (", ..." if len(missing) > 5 else ""))
    elif loaded != listed:
        errors.append(f"index.html and _SCRIPTS of {ASSETS} load different scripts or orders")
    if files.issuperset(order):
        try:
            server["_combine"](page, listed, SCRIPT_TAG, "workspace.js", b"")
        except ValueError as error:
            errors.append(f"index.html: the server cannot bundle these script tags ({error}): "
                          "keep one exact tag per script on consecutive lines")
    return order, server


def inventory(root: Path, *, page=None):
    """(manifest for the current scripts, violations no manifest can declare away)."""
    errors = []
    files = {path.name for path in (root / VIEWS).glob("*.js")}
    order, asset_server = _load_order(root, files, errors, page)
    scripts = {}
    for name in order:
        if name in files:
            try:
                scripts[name] = scan((root / VIEWS / name).read_text(encoding="utf-8"))
            except ScanError as error:
                errors.append(f"{name}: cannot analyze: {error}")
    owner = {}
    for name, script in scripts.items():
        for symbol in sorted(script.duplicates):
            errors.append(f"{name}: global {symbol} is declared twice")
        for symbol, line in script.provides.items():
            if symbol in owner:
                errors.append(f"{name}:{line}: global {symbol} is already defined by {owner[symbol]}")
            owner.setdefault(symbol, name)
    properties = {symbol for script in scripts.values() for symbol in script.properties}
    rows, environment, position = [], set(), {name: i for i, name in enumerate(order)}
    declared_owners = asset_server.get("_SCRIPT_OWNERS", {})

    def asset_owner(name):
        return declared_owners.get(name, "core")

    for name, script in scripts.items():
        needs = {}
        for (symbol, through_global), line in script.references.items():
            if symbol in owner:
                if through_global and symbol not in properties:
                    errors.append(f"{name}:{line}: globalThis.{symbol} does not exist: "
                                  f"{owner[symbol]} declares it with const, let or class")
                if owner[symbol] != name:
                    needs.setdefault(owner[symbol], set()).add(symbol)
            elif not through_global:
                environment.add(symbol)
        for provider, symbols in needs.items():
            if asset_owner(provider) not in ("core", asset_owner(name)):
                errors.append(f"{name}: use module hooks for {provider}: {', '.join(sorted(symbols))}")
        at_load = {}
        for symbol, line in script.load_references.items():
            provider = owner.get(symbol, name)
            if provider != name:
                at_load.setdefault(provider, set()).add(symbol)
                if position[provider] > position[name]:
                    errors.append(f"{name}:{line}: uses {symbol} while loading, but {provider} loads later")
        for symbol, line in script.typeof_references.items():
            provider = owner.get(symbol, name)
            if position[provider] > position[name] and symbol in scripts[provider].lexical:
                errors.append(f"{name}:{line}: typeof {symbol} throws while loading: "
                              f"{provider} declares it later with const, let or class")
        rows.append({"name": name, "provides": sorted(script.provides),
                     "needs": _ordered(needs, position), "needs_at_load": _ordered(at_load, position)})
    return {"environment": sorted(environment), "scripts": rows}, errors, scripts


def separate_pages(root: Path, environment) -> list[str]:
    """Violations of the pages that load their scripts outside the resident bundle."""
    errors = []
    for page, listed in runpy.run_path(str(root / ASSETS))["PAGE_SCRIPTS"].items():
        if _PageScripts((root / VIEWS / page).read_text(encoding="utf-8")).sources != [name for name, _ in listed]:
            errors.append(f"{page} and PAGE_SCRIPTS of {ASSETS} load different scripts or orders")
        owner, own = {}, listed[-1][1]
        for _, name in listed:
            script = scan((root / VIEWS / name).read_text(encoding="utf-8"))
            errors += [f"{name}: global {symbol} is declared twice" for symbol in sorted(script.duplicates)]
            for symbol, line in script.provides.items():
                if symbol in owner:
                    errors.append(f"{name}:{line}: global {symbol} is already defined by {owner[symbol]} on {page}")
                owner.setdefault(symbol, name)
        errors += [f"{own}:{line}: {symbol} is defined by no script of {page} and is not a declared browser name"
                   for (symbol, _), line in script.references.items()
                   if symbol not in owner and symbol not in environment]
    return errors


def _ordered(needs, position):
    return {name: sorted(needs[name]) for name in sorted(needs, key=position.get)}


def undefined_names(environment, current: dict, scripts: dict) -> list[str]:
    """References to names that no script defines and the browser allowlist does not have."""
    unknown = set(current["environment"]) - set(environment)
    return [f"{name}:{line}: {symbol} is defined by no script and is not a declared browser name"
            for name, script in scripts.items()
            for (symbol, through_global), line in script.references.items()
            if symbol in unknown and not through_global]


def _mutual(manifest: dict) -> set[tuple[str, str]]:
    """The pairs of scripts that need each other, each pair once in load order."""
    needs = {row["name"]: row["needs"] for row in manifest["scripts"]}
    order = {name: i for i, name in enumerate(needs)}
    return {(a, b) for a in needs for b in needs[a] if b in needs and a in needs[b] and order[a] < order[b]}


def mutual_growth(recorded: dict, current: dict) -> list[str]:
    """The violation when more pairs of scripts need each other than the recorded limit allows."""
    limit, pairs = recorded["max_mutual_needs"], _mutual(current)
    if type(limit) is not int or limit < 0:
        raise ValueError("max_mutual_needs must be a count")
    if len(pairs) <= limit:
        return []
    known = {frozenset(pair) for pair in _mutual(recorded)}
    added = sorted(f"{a} and {b}" for a, b in pairs if frozenset((a, b)) not in known)
    return [f"{len(pairs)} pairs of scripts need each other, the limit is {limit}"
            + (f"; new: {', '.join(added)}" if added else "")]


def compare(recorded: dict, current: dict, scripts: dict):
    """(violations, notices) of the current scripts against the recorded manifest."""
    errors, notices = [], []
    old = {row["name"]: row for row in recorded["scripts"]}
    new = {row["name"]: row for row in current["scripts"]}
    for name in new.keys() - old.keys():
        errors.append(f"{name}: not in the manifest")
    for name in old.keys() - new.keys():
        errors.append(f"{name}: in the manifest but not loaded")
    if len(old) != len(recorded["scripts"]):
        errors.append("the manifest lists a script twice")
    if old.keys() == new.keys() and list(old) != list(new):
        errors.append("the manifest order differs from the load order")
    for symbol in sorted(set(recorded["environment"]) - set(current["environment"])):
        notices.append(f"environment name {symbol} is no longer used: remove it by hand")
    for name in [name for name in new if name in old]:
        for field, why in (("needs", "undeclared reference to"), ("needs_at_load", "undeclared load-time use of")):
            before, after = _pairs(old[name][field]), _pairs(new[name][field])
            lines = scripts[name].load_references if field == "needs_at_load" else {
                symbol: line for (symbol, _), line in scripts[name].references.items()}
            for provider, symbol in sorted(after - before):
                errors.append(f"{name}:{lines[symbol]}: {why} {symbol} ({provider})")
            for provider, symbol in sorted(before - after):
                notices.append(f"{name}: {field} {symbol} ({provider}) is no longer used")
        before, after = set(old[name]["provides"]), set(new[name]["provides"])
        notices += [f"{name}: new global {symbol} is not recorded" for symbol in sorted(after - before)]
        notices += [f"{name}: recorded global {symbol} is gone" for symbol in sorted(before - after)]
    return sorted(errors), notices


def _pairs(needs):
    return {(provider, symbol) for provider, symbols in needs.items() for symbol in symbols}


def main(argv=None, root: Path = ROOT) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--write", action="store_true", help="record the current scripts in the manifest")
    parser.add_argument("--sync-page", action="store_true", help="with --write, derive the script block from _SCRIPTS")
    args = parser.parse_args(argv)
    if args.sync_page and not args.write:
        parser.error("--sync-page requires --write")
    path = root / MANIFEST
    try:
        recorded = json.loads(path.read_text(encoding="utf-8"))
        page = _page_from_allowlist(root, recorded) if args.sync_page else None
        current, errors, scripts = inventory(root, page=page)
        errors += undefined_names(recorded["environment"], current, scripts)
        errors += separate_pages(root, recorded["environment"])
        growth = mutual_growth(recorded, current)
        found, notices = [], []
        if args.write and not errors and not growth:
            current = {"environment": sorted(set(recorded["environment"])),
                       "max_mutual_needs": min(recorded["max_mutual_needs"], len(_mutual(current))),
                       "scripts": current["scripts"]}
            if page is not None:
                (root / VIEWS / "index.html").write_text(page, encoding="utf-8")
            path.write_text(json.dumps(current, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        elif not args.write:
            found, notices = compare(recorded, current, scripts)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"FAIL local_chat_script_manifest: {type(error).__name__}: {error}")
        return 1
    for notice in notices:
        print(f"notice: {notice}")
    if errors or growth or found:
        print(f"FAIL local_chat_script_manifest ({len(errors) + len(growth) + len(found)} violations)")
        for error in errors + growth + found:
            print(f"  - {error}")
        if errors:
            print(f"--write cannot record {'the first ' + str(len(errors)) if found else 'these'}: fix the scripts "
                  "or their load order. Only a real browser API may be added to \"environment\", by hand.")
        if growth:
            print("--write does not raise the limit. Remove one direction of a new pair: register the screen with "
                  "hcScreens or officeScreens, or move the shared function to a script both already use. If the pair "
                  "is needed, raise \"max_mutual_needs\" by hand and give the reason in the pull request.")
        if found:
            print("Prefer an existing dependency. If the new one is intended, record it with: "
                  "python3 ci/local_chat_script_manifest.py --write")
        return 1
    rows = current["scripts"]
    print(f"pass local_chat_script_manifest: {len(rows)} scripts, "
          f"{sum(len(row['provides']) for row in rows)} globals, "
          f"{sum(len(_pairs(row['needs'])) for row in rows)} cross-file needs, "
          f"{len(_mutual(current))} pairs need each other (limit {recorded['max_mutual_needs']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
