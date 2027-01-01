"""Compare the reviewed care-board routes with those one extracted release really declares."""
import ast
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

TABLE = Path(__file__).with_name("operations.json")
SHIPPED = ("read", "write", "simulate")
REFUSED = ("replay", "deny")
SUBSETS = ("needs_map", "large_body")
LIMITS = {"target", "query_fields", "body", "large_body", "header", "search_header", "pending"}
_ROUTE = re.compile(r"(?:GET|POST) api/[a-z0-9][a-z0-9._/-]*")


def load(path=TABLE):
    """Read the only hand-edited table. An ambiguous row must not decide what visitors may run."""
    table = json.loads(path.read_bytes())
    if (not isinstance(table, dict) or table.keys() != {"schema", "limits", *SHIPPED, *REFUSED, *SUBSETS}
            or table["schema"] != 1 or not isinstance(table["limits"], dict) or table["limits"].keys() != LIMITS
            or any(type(value) is not int or value <= 0 for value in table["limits"].values())):
        raise ValueError("invalid_operations_table")
    for name in (*SHIPPED, *REFUSED, *SUBSETS):
        rows = table[name]
        if (not isinstance(rows, list) or any(not isinstance(row, str) or not _ROUTE.fullmatch(row) for row in rows)
                or rows != sorted(set(rows))):
            raise ValueError("invalid_operations: " + name)
    classified = [row for name in (*SHIPPED, *REFUSED) for row in table[name]]
    if len(classified) != len(set(classified)):
        raise ValueError("operation_classified_twice")
    allowed = {row for name in SHIPPED for row in table[name]}
    for name in SUBSETS:
        if not allowed.issuperset(table[name]):
            raise ValueError("operation_not_allowed: " + name)
    return table


def select(declared, table):
    """Keep only what this release has. An unknown route is reported and stays refused."""
    allowed = {row for name in SHIPPED for row in table[name]} & declared
    known = {row for name in (*SHIPPED, *REFUSED) for row in table[name]}
    shipped = {"schema": 1, "limits": table["limits"], "allow": sorted(allowed),
               **{name: sorted(allowed.intersection(table[name])) for name in SUBSETS}}
    report = {**{name: len(declared.intersection(table[name])) for name in (*SHIPPED, *REFUSED)},
              "unclassified": sorted(declared - known), "absent": sorted(known - declared)}
    return shipped, report


def script(shipped: bytes) -> bytes:
    """The worker checks the same table before a request reaches Python."""
    return b"export const operations = " + shipped + b";\n"


def declared(root: Path, modules=None) -> set[str]:
    """Import the release only in a child whose home is empty. The default root is an installed ledger.

    ``modules`` is the enabled occupation set the routes are extracted for; absent means the demo's own
    configuration — the occupations this release both ships and permits — which the gateway, the asset
    generation and the initialization all share."""
    with TemporaryDirectory(prefix="careboard-routes-") as private:
        env = {"PATH": os.defpath, "HOME": private, "MCS_ROOT": private, "TMPDIR": private}
        argv = [sys.executable, "-I", "-B", __file__, str(root.resolve())]
        if modules is not None:
            argv.append(json.dumps(sorted(modules)))
        result = subprocess.run(argv, cwd=private, env=env, check=True, stdout=subprocess.PIPE)
    return set(json.loads(result.stdout))


def _modules(homecare_api, registry):
    yield homecare_api, "api/hc/"
    for module in registry.modules:
        if module.api is not None:  # the core module's API is homecare_api itself
            yield module.api, f"api/hc/{module.name}/"


def _compared(root, board):
    """Read the literal routes the two dispatchers compare against, and the named sets they consult."""
    tree = ast.parse((root / "mcs/ops/mcs_local_chat.py").read_bytes())
    handler = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "ChatHandler")
    methods = [node for node in handler.body if isinstance(node, ast.FunctionDef) and node.name in ("do_GET", "do_POST")]
    if len(methods) != 2:
        raise ValueError("request_dispatcher_not_found")
    for method in methods:
        for node in ast.walk(method):
            values = ()
            if isinstance(node, ast.Constant):
                values = (node.value,)
            elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.attr.isupper():
                values = getattr(getattr(board, node.value.id, None), node.attr, None)
            elif isinstance(node, ast.Name) and node.id.isupper():
                values = getattr(board, node.id, None)
            if not isinstance(values, (set, frozenset, tuple, dict, list)):
                values = (values,)
            for value in values:
                if isinstance(value, str) and value.startswith("api/") and not value.endswith("/"):
                    yield f"{method.name[3:]} {value}"


def _list(root):
    sys.path.insert(0, str(root / "mcs"))
    import _mcs_path  # noqa: F401
    import mcs_util

    if Path(mcs_util.HOME).resolve() != Path(os.environ["MCS_ROOT"]).resolve():
        raise ValueError("unexpected_application_root")
    import homecare_api
    import homecare_catalog
    import mcs_local_chat as board

    if len(sys.argv) > 2:
        enabled = json.loads(sys.argv[2])
    else:
        shipped = getattr(homecare_catalog, "shipped", None)
        permitted = getattr(homecare_catalog, "permitted_modules", None)
        if shipped is None or permitted is None:
            enabled = sorted(homecare_catalog.AVAILABLE)  # older releases permitted everything they shipped
        else:
            keep = permitted()
            enabled = [name for name in shipped() if name in keep]
    routes = set(_compared(root, board))
    for api, prefix in _modules(homecare_api, homecare_catalog.registry(enabled)):
        routes.update("GET " + prefix + name for name in api.READS)
        routes.update("POST " + prefix + name for name in api.WRITES)
    # Older releases have no _TAKES. Every chat view counts, not only those one reader may open.
    views = board.SNAPSHOT_ROUTES | board.ROOM_ROUTES | board.SCOPED_VIEWS | set(getattr(board, "_TAKES", ()))
    routes.update("GET api/" + name for name in views)
    routes.update("POST " + name for name in board.REQUEST_OPS)
    return routes


if __name__ == "__main__":  # Only declared() starts this child.
    print(json.dumps(sorted(_list(Path(sys.argv[1])))))
