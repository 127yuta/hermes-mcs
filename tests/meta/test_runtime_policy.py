"""Exercise runtime and workflow policies against isolated source text only."""
import pytest

from ci import gates


def _tree(monkeypatch, root, files):
    monkeypatch.setattr(gates, "ROOT", root)
    monkeypatch.setattr(gates, "MCS", root / "mcs")
    monkeypatch.setattr(gates, "ADAPTERS", root / "adapters")
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def test_occupation_imports_allow_own_helpers_and_core_only(monkeypatch, tmp_path):
    _tree(monkeypatch, tmp_path, {
        "mcs/homecare/core/common.py": "",
        "mcs/homecare/pharmacy/rx.py": "import common",
        "mcs/homecare/nursing/notes/item.py": "import common",
        "mcs/homecare/nursing/notes/view.py": "import item\ndef load():\n    from rx import lookup",
        "mcs/homecare/homecare_catalog.py": "import rx, item",
    })
    assert gates.gate_homecare_core_neutral() == [
        "homecare/nursing/notes/view.py:3 imports occupation module rx"]


@pytest.mark.parametrize("source", [
    "from os import system as invoke\ninvoke(command)",
    "import subprocess as sp\nsp.run(command, shell=True)",
    "from subprocess import Popen\nPopen(command, shell=flag)",
    "from asyncio import create_subprocess_shell as create\ncreate(command)",
    "import pickle as codec",
    "from yaml import load as read\nread(text)",
    "import urllib.request as request\nrequest.build_opener()",
    "from urllib import request\nrequest.urlopen(url)",
    "from http.client import HTTPConnection as Client\nClient(host)",
    "import http.client as httpc\nclass Client(httpc.HTTPSConnection): pass",
    "from sqlite3 import connect as db\nwith db(path): pass",
    "import functools as ft\n@ft.cache\ndef read(*args): pass",
    "from functools import lru_cache\n@lru_cache(typed=True, maxsize=None)\ndef read(*, key): pass",
    "from functools import lru_cache as cache\n@cache(None)\ndef read(key): pass",
])
def test_runtime_boundaries_include_aliases(monkeypatch, tmp_path, source):
    _tree(monkeypatch, tmp_path, {"adapters/extra.py": source})
    assert any(err.startswith("adapters/extra.py:") for err in gates.gate_runtime_policy())


def test_runtime_owners_and_bounded_lifetimes(monkeypatch, tmp_path):
    _tree(monkeypatch, tmp_path, {
        "mcs/core/mcs_util.py": "import urllib.request\nurllib.request.build_opener(handler)",
        "mcs/ops/backup/cloud_s3.py": "from http.client import HTTPSConnection\nHTTPSConnection(host)",
        "mcs/ops/setup/remote_access_setup.py":
            "import http.client\nclass Client(http.client.HTTPConnection): pass",
        "mcs/other.py": """
from contextlib import closing
from functools import cache, lru_cache
import http.client, sqlite3, subprocess
with closing(sqlite3.connect(path)) as connection:
    with connection: pass
subprocess.run(command, shell=False)
error = http.client.HTTPException
@cache
def singleton(): pass
@lru_cache(maxsize=8)
def bounded(key): pass
@lru_cache()
def default_size(key): pass
""",
    })
    assert gates.gate_runtime_policy() == []
    (tmp_path / "mcs/core/mcs_util.py").write_text("import urllib.request\nurllib.request.urlopen(url)")
    assert len(gates.gate_runtime_policy()) == 1


def test_homecare_insert_column_limit_is_per_occupation(monkeypatch, tmp_path):
    columns = 'db.execute(f"INSERT INTO events({columns}) VALUES({params})")\n'
    values = 'db.execute(f"INSERT INTO events(code) VALUES({params})")\n'
    _tree(monkeypatch, tmp_path, {
        "mcs/homecare/core/core_events.py": columns * 10 + values,
        "mcs/homecare/pharmacy/rx_events.py": columns * 33,
    })
    assert gates.gate_homecare_sql_columns() == []
    (tmp_path / "mcs/homecare/core/extra.py").write_text(columns)
    assert len(gates.gate_homecare_sql_columns()) == 1
    (tmp_path / "mcs/homecare/core/extra.py").unlink()
    new = tmp_path / "mcs/homecare/nursing"
    new.mkdir()
    (new / "events.py").write_text(columns)
    assert len(gates.gate_homecare_sql_columns()) == 1


def test_dom_checks_cover_new_scripts_and_inline_html(monkeypatch, tmp_path):
    files = {
        "mcs/views/new.js": "node.textContent = text;\nnode.innerHTML = markup;",
        "scripts/demo.html": "<script>document.write(markup)</script>",
        "docs/new.js": "target.insertAdjacentHTML(position, markup);",
        "tests/nested/new.js": "eval(text);\nnew Function(text);",
        "mcs/new.mjs": "node[\n'innerHTML'] = content;",
        "scripts/other.js": "node.append(text);\n// innerHTML",
    }
    _tree(monkeypatch, tmp_path, files)
    monkeypatch.setattr(gates, "_tracked_files", lambda: list(files))
    assert [s.split(" ", 1)[0] for s in gates.gate_dom_policy()] == [
        "mcs/views/new.js:2", "scripts/demo.html:1", "docs/new.js:1",
        "tests/nested/new.js:1", "tests/nested/new.js:2", "mcs/new.mjs:1"]


def test_workflows_require_pins_and_explicit_permissions(monkeypatch, tmp_path):
    workflows = ".github/workflows/"
    _tree(monkeypatch, tmp_path, {
        workflows + "ok.yml": "permissions: {}\njobs:\n  build:\n    steps:\n"
        "      - uses: ./.github/actions/example\n      - uses: 'actions/checkout@" + "a" * 40 + "' # pinned",
        workflows + "bad.yaml": "permissions:\njobs:\n  build:\n    permissions: {}\n    steps:\n"
        "      - uses: actions/checkout@v1\n      - {uses: owner/repo@abcdef}",
        ".github/actions/example/action.yml": "runs:\n  steps:\n    - name: preparation\n"
        "      uses: actions/setup-python@main",
    })
    errors = gates.gate_workflow_policy()
    assert len(errors) == 4
    assert any("bad.yaml" in e and "permissions" in e for e in errors)
    assert sum("bad.yaml" in e and "pin" in e for e in errors) == 2
    assert any("action.yml" in e and "pin" in e for e in errors)
