"""Collect the resident page's public dependencies without copying the whole asset directory."""
from functools import cache
import html
from html.parser import HTMLParser
import importlib.util
from pathlib import Path
import posixpath
import re

from .site_layout import MANIFEST, RESERVED, SHELL, TYPES, UI, WORKER

_MIME = {suffix: mime for suffix, mime in TYPES.items()
         if mime in ("text/javascript", "text/css") or mime.startswith(("image/", "font/"))}
_SHELL_FILES = {SHELL + name for name in ("demo.js", "demo.css", "demo.svg")}
_NAME = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*")
_PRIVATE = re.compile(r"(?:developer|admin|enroll)(?:[._-]|$)", re.I)


def media_type(name: str) -> str:
    """Accept canonical relative paths to public UI assets only."""
    if name == "index.html":
        return "text/html"
    mime = _MIME.get(posixpath.splitext(name)[1].lower())
    if not mime or any(not _NAME.fullmatch(part) or _PRIVATE.match(part) for part in name.split("/")):
        raise ValueError(f"invalid UI asset: {name!r}")
    return mime


def _relative(name, url):
    url = url.strip()
    if url.startswith(("#", "data:image/")):
        return None
    path = url.partition("#")[0].partition("?")[0]
    if not path or path.startswith("/") or "\\" in path or ":" in path or "%" in path:
        raise ValueError(f"invalid reference in {name}: {url!r}")
    target = posixpath.normpath(posixpath.join(posixpath.dirname(name), path))
    media_type(target)
    return target


# A quoted string (e.g. content: "url(...)") or comment is not a dependency.
_CSS = re.compile(
    r"""/\*.*?\*/|@import(?:\s|/\*.*?\*/)*+["'](?P<sheet>[^"']+)["']"""
    r"""|\burl\(\s*(?P<quote>['"]?)(?P<url>.*?)(?P=quote)\s*\)"""
    r"""|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'""", re.I | re.S,
)


def _css(source):
    for match in _CSS.finditer(source):
        if match["sheet"] is not None or match["url"] is not None:
            yield match["sheet"] or match["url"]


@cache
def _tokenizer():
    # Use the same offline tokenizer as the production manifest check. Never execute page scripts.
    path = Path(__file__).resolve().parents[3] / "ci/local_chat_script_manifest.py"
    spec = importlib.util.spec_from_file_location("local_chat_script_manifest", path)
    scanner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(scanner)
    return scanner.tokenize


def _tokens(source):
    # The CI lexer deliberately discards template text. Stand in for plain, interpolation-free
    # URLs with identifiers so the lexer still discards comments and ignores string contents.
    templates = {}
    prefix = "__careboard_url_"
    while prefix in source:
        prefix += "_"

    def mark(match):
        key = prefix + str(len(templates))
        templates[key] = '"' + match[1] + '"'
        return key

    marked = re.sub(r"`([a-zA-Z0-9_./#-][a-zA-Z0-9_./#?&=:%@+-]*)`", mark, source)
    return [templates.get(t.text, t.text) for t in _tokenizer()(marked)] + [""] * 5


def _literal(token):
    return token[1:-1] if token.startswith(("'", '"')) else None


def _el_sources(tokens, start):
    """el(tag, text, cls, ...rest) treats plain objects and arrays in rest as attributes."""
    if _literal(tokens[start + 2]) not in {"img", "input", "source", "video", "audio", "script", "track"}:
        return
    stack, argument = [], 0
    for i in range(start + 2, len(tokens)):
        t = tokens[i]
        if t == "," and not stack:
            argument += 1
        elif t in ("{", "(", "["):
            stack.append(t)
        elif t in ("}", ")", "]"):
            if not stack:
                break
            stack.pop()
        elif (argument >= 3 and stack and stack[-1] == "{" and all(x == "[" for x in stack[:-1])
              and tokens[i - 1] in ("{", ",") and tokens[i + 1] == ":"
              and (_literal(t) or t).lower() in ("src", "poster")):
            if (url := _literal(tokens[i + 2])) is not None:
                yield _relative("index.html", url)


# The page's scripts share its address. Only import.meta.url names the script's own folder.
_BASES = {
    ("document", ".", "baseURI"): "index.html", ("location", ".", "href"): "index.html", ("location",): "index.html",
    ("import", ".", "meta", ".", "url"): None,
}


def _based(name, tokens, at, kind):
    """Return the base of new URL(literal, base) and the position after it. Never guess an unknown base."""
    for words, base in _BASES.items():
        after = at + 2 + len(words)
        if tokens[at + 1:after + 1] == [",", *words, ")"]:
            return base or name, after + 1
    raise ValueError(f"unresolved UI {kind} URL")


def _module(name, tokens, at, kind):
    """Only literal script URLs or a URL resolved against a known base may load executable code."""
    base, end = name if kind in ("import", "importScripts") else "index.html", at + 1
    if tokens[at:at + 3] == ["new", "URL", "("]:
        at += 3
        base, end = _based(name, tokens, at, kind)
    url = _literal(tokens[at])
    if url is None or tokens[end] not in (")", ","):
        raise ValueError(f"unresolved dynamic UI {kind}")
    target = _relative(base, url)
    if not target or media_type(target) != "text/javascript":
        raise ValueError(f"invalid UI {kind} module")
    return target


def _scripts(name, source):
    tokens = _tokens(source)
    for i, token in enumerate(tokens):
        if token == "el" and tokens[i + 1] == "(":
            yield from _el_sources(tokens, i)
        elif token in ("import", "Worker", "SharedWorker", "addModule") and tokens[i + 1] == "(":
            yield _module(name, tokens, i + 2, token)
        elif token == "importScripts" and tokens[i + 1] == "(":
            at = i + 2
            while tokens[at] != ")":
                if _literal(tokens[at]) is None:
                    raise ValueError("unresolved UI importScripts")
                yield _module(name, tokens, at, token)
                if tokens[at + 1] != ",":
                    break
                at += 2
        elif token == "setAttribute" and tokens[i + 1] == "(" and tokens[i + 3] == ",":
            if (_literal(tokens[i + 2]) or "").lower() in ("src", "poster"):
                if (url := _literal(tokens[i + 4])) is not None:
                    yield _relative("index.html", url)
        elif token in (".", "?.") and tokens[i + 1] in ("src", "poster") and tokens[i + 2] == "=":
            if (url := _literal(tokens[i + 3])) is not None:
                yield _relative("index.html", url)
        elif token in ("import", "from") and (url := _literal(tokens[i + 1])) is not None:
            yield _relative(name, url)
        elif token == "new" and tokens[i + 1:i + 3] == ["URL", "("]:
            if (url := _literal(tokens[i + 3])) is not None:
                yield _relative(_based(name, tokens, i + 3, "asset")[0], url)


_INERT = {"template", "noscript", "textarea", "iframe", "noembed", "noframes", "xmp"}
_SCRIPT_TYPES = {
    "", "module", "text/javascript", "application/javascript", "text/ecmascript", "application/ecmascript",
    "application/x-javascript", "application/x-ecmascript", "text/x-ecmascript", "text/x-javascript",
    "text/jscript", "text/livescript", *(f"text/javascript1.{i}" for i in range(6)),
}


_ATTRIBUTE = re.compile(r"""(?P<key>[^\s=>/"']+)(?:\s*=\s*(?P<value>"[^"]*"|'[^']*'|[^\s>]+))?""")


class _Page(HTMLParser):
    """Remember source offsets so inserting demo metadata preserves all other release markup."""

    def __init__(self, source):
        super().__init__()
        self.source = source
        self.starts = [0] + [m.end() for m in re.finditer("\n", source)]
        self.refs = []
        self.moves = []  # where a script or style sheet names its file
        self.first_resource = len(source)
        self.first_script = len(source)
        self.inert = 0
        self.titles, self.ends, self.scripts, self.headers = [], [], [], []
        self.head = self.style = False
        self.feed(source)
        self.close()

    def _offset(self):
        line, column = self.getpos()
        return self.starts[line - 1] + column

    def _move(self, key, url):
        """Remember the exact place of an attribute value, whatever its quoting."""
        text, start = self.get_starttag_text(), self._offset()
        for match in _ATTRIBUTE.finditer(text, re.match(r"<[^\s/>]+", text).end()):
            if match["key"].lower() == key:
                self.moves.append((start + match.start("value"), start + match.end("value"), url))
                return

    def _script(self, attrs):
        kind = (attrs.get("type") or "").strip().lower()
        if "type" not in attrs and attrs.get("language"):
            kind = "text/" + attrs["language"].strip().lower()
        inactive = self.inert or "nomodule" in attrs or kind not in _SCRIPT_TYPES
        src = attrs.get("src")
        if inactive:
            if src and posixpath.basename(re.split("[?#]", src.strip(), maxsplit=1)[0]) == "workspace.js":
                raise ValueError("inactive workspace.js")
            return
        script = _relative("index.html", src) if src else None
        if not script or media_type(script) != "text/javascript":
            raise ValueError("invalid UI script")
        if "async" in attrs or ("defer" not in attrs and kind != "module"):
            raise ValueError("UI scripts must run after demo.js")
        if script == SHELL + "demo.js" and self.first_script != len(self.source):
            raise ValueError("demo.js must be the first executable script")
        self.first_script = min(self.first_script, self._offset())
        if posixpath.basename(script) == "workspace.js":
            self.scripts.append(self._offset())
        self._move("src", src)
        self.refs.append(src)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "base" or len(a) != len(attrs):
            raise ValueError(f"ambiguous UI tag: {tag}")
        if tag in _INERT:
            self.inert += 1
        if tag == "script":
            self._script(a)
        if tag == "head" and not self.inert:
            self.head = True
        if tag in ("link", "style", "script", "img") and not self.inert:
            self.first_resource = min(self.first_resource, self._offset())
        if tag == "style":
            self.style = True
        if tag == "title" and self.head and not self.inert:
            self.titles.append(self._offset())
        if tag == "header" and a.get("id") == "site-header" and not self.inert:
            self.headers.append(self._offset() + len(self.get_starttag_text()))
        if tag == "script":
            return
        if tag in ("link", "image", "use"):
            self.refs.append(a.get("href") or a.get("xlink:href") or "")
            if tag == "link" and "stylesheet" in (a.get("rel") or "").lower().split() and not self.inert:
                self._move("href", self.refs[-1])
        for key in ("src", "poster"):
            if key in a:
                self.refs.append(a[key] or "")
        if "srcset" in a:
            for candidate in (a["srcset"] or "").split(","):
                self.refs.append(candidate.strip().partition(" ")[0])
        self.refs.extend(_css(a.get("style") or ""))

    def handle_endtag(self, tag):
        if tag == "style":
            self.style = False
        if self.inert:
            if tag in _INERT:
                self.inert -= 1
            return
        if tag == "head":
            self.head = False
        if tag == "title" and self.head:
            self.ends.append(self.source.index(">", self._offset()) + 1)

    def handle_data(self, data):
        if self.style:
            self.refs.extend(_css(data))


def references(name: str, data: bytes) -> set[str]:
    """Recompute direct static UI dependencies from a source file or the built bytes."""
    mime = media_type(name)
    if name == "index.html" or mime == "image/svg+xml":
        refs = _Page(data.decode()).refs
    elif mime == "text/css":
        refs = _css(data.decode())
    elif mime == "text/javascript":
        return {target for target in _scripts(name, data.decode()) if target is not None}
    else:
        return set()
    return {target for ref in refs if (target := _relative(name, ref)) is not None}


def _file(root, name):
    media_type(name)
    path = root
    for part in name.split("/"):
        path = path / part
        if path.is_symlink():
            raise ValueError(f"symlink in UI path: {name}")
    if not path.is_file():
        raise ValueError(f"missing UI file: {name}")
    return path


def _placed(page: str) -> str:
    """Scripts and style sheets move to the folder that is kept for a year. Other links stay beside the page."""
    for start, end, url in sorted(_Page(page).moves, reverse=True):
        if target := _relative("index.html", url):
            page = page[:start] + f'"{UI}{target}"' + page[end:]
    return page


def collect(assets_module):
    """Only a reachable BUNDLES or FILES entry can publish bytes from the release.

    Return the page, the files of the immutable UI folder and those a script loads relative to the page.
    """
    root = assets_module.ASSETS
    if root.is_symlink() or not root.is_dir():
        raise ValueError("invalid UI root")
    private = set()
    for scripts in getattr(assets_module, "PAGE_SCRIPTS", {}).values():
        private.update(alias.casefold() for alias, _ in scripts)
        if scripts:  # Only the last backing script belongs exclusively to this other page.
            private.add(scripts[-1][1].casefold())
    # resident_page() itself reads these inputs before it returns the combined bytes.
    if hasattr(assets_module, "asset_layout"):
        _file(root, "index.html")
        layout = assets_module.asset_layout()
        for source in (*layout.scripts, *layout.styles):
            _file(root, source)
            if source.casefold() in private:
                raise ValueError(f"non-public UI bundle input: {source}")
    elif hasattr(assets_module, "_SCRIPTS") or hasattr(assets_module, "_STYLES"):
        _file(root, "index.html")
        for key in ("_SCRIPTS", "_STYLES"):
            for source in getattr(assets_module, key, ()):
                _file(root, source)
                if source.casefold() in private or source not in assets_module.FILES:
                    raise ValueError(f"non-public UI bundle input: {source}")
    resident = assets_module.resident_page()
    page = _placed(resident[""][0].decode())
    pending = sorted(references("index.html", page.encode()))
    files, used = {}, set()
    while pending:
        path = pending.pop()
        if path in files:
            continue
        name = path.removeprefix(UI)
        key = path.casefold()
        if (name.casefold() in private or path == name and name.split("/")[0].casefold() in RESERVED
                or any(key == other or key.startswith(other + "/") or other.startswith(key + "/") for other in used)
                or name in assets_module.BUNDLES and name in assets_module.FILES):
            raise ValueError(f"reserved or duplicate UI asset: {name}")
        used.add(key)
        mime = media_type(name)
        if name in assets_module.BUNDLES and name in resident:
            data, declared = resident[name][0], assets_module.BUNDLES[name]
        elif name in assets_module.FILES:
            source, declared = assets_module.FILES[name]
            if media_type(source) != mime or source.casefold() in private:
                raise ValueError(f"invalid backing file for {name}")
            data = _file(root, source).read_bytes()
        else:
            raise ValueError(f"unresolved UI dependency: {name}")
        if not data or declared.partition(";")[0].strip().lower() != mime:
            raise ValueError(f"invalid UI bytes or MIME type: {name}")
        files[path] = data
        pending.extend(sorted(references(path, data) - files.keys()))
    ui = {path.removeprefix(UI): data for path, data in files.items() if path.startswith(UI)}
    return page, ui, {path: data for path, data in files.items() if not path.startswith(UI)}


def check_references(page: bytes, ui: dict[str, bytes], top: dict[str, bytes]) -> None:
    """Every published UI file must be reachable from the finished page, and nothing else may be named."""
    files = {**{UI + name: data for name, data in ui.items()}, **top, "index.html": page}
    pending, seen = {"index.html"}, set()
    while pending:
        name = pending.pop()
        seen.add(name)
        found = references(name, files[name])
        if name == "index.html":
            if not _SHELL_FILES <= found:
                raise ValueError("missing_shell_reference")
            found -= _SHELL_FILES
        if not found <= files.keys():
            raise ValueError("undeclared_ui_reference")
        pending |= found - seen
    if seen != files.keys():
        raise ValueError("unreachable_ui_asset")


def render(page: str, *, version: str, demo: str, policy: str) -> str:
    """Insert at unique structural anchors, independent of the release's title and quoting."""
    parsed = _Page(page)
    for label, points in (("title", parsed.titles), ("/title", parsed.ends),
                          ("workspace.js", parsed.scripts), ("site-header", parsed.headers)):
        if len(points) != 1:
            raise ValueError(f"expected exactly one {label} in resident page")
    start, end, header = parsed.titles[0], parsed.ends[0], parsed.headers[0]
    if not start < end <= parsed.scripts[0] < header:
        raise ValueError("invalid order of resident page anchors")
    policy = html.escape(policy, quote=False).replace('"', "&quot;")
    title = f"""<title>まちそいを試す | {html.escape(version)}</title>
  <meta http-equiv="Content-Security-Policy" content="{policy}">
  <meta name="referrer" content="no-referrer">
  <meta name="description" content="患者の登録、処方の入力、訪問の準備を架空の事業所で試せます。アカウント登録は不要です。">
  <link rel="icon" type="image/svg+xml" href="{SHELL}demo.svg">
  <link rel="icon" type="image/vnd.microsoft.icon" href="favicon.ico">"""
    bootstrap = (f'<link rel="stylesheet" href="{SHELL}demo.css">\n  <script src="{SHELL}demo.js" defer '
                 f'data-worker="{WORKER}worker.js" data-manifest="{MANIFEST}"></script>\n  ')
    # Apply the policy before any resource, even if the release moves its title past a link.
    at = min(parsed.first_resource, start)
    script = parsed.first_script
    edits = [(header, header, "\n" + demo), (start, end, ""), (script, script, bootstrap), (at, at, title)]
    for left, right, replacement in sorted(edits, key=lambda item: item[0], reverse=True):
        page = page[:left] + replacement + page[right:]
    return page
