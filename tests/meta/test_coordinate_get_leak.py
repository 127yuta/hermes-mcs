"""Coordinates never travel in GET URLs, so neither the browser history nor a Referer can leak them (#1152).

The v1.5.1 removal made every coordinate-carrying call a POST body. This scan pins that state: a GET
helper invocation mentioning coordinates, and a read route handler reading coordinate parameters,
both fail the test. The scan is line-based and deliberately simple: a false positive costs a comment
in the allowlist, a false negative is unlikely because coordinate values have coordinate names."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VIEWS = ROOT / "mcs" / "views" / "local_chat"
API = ROOT / "mcs" / "homecare" / "core" / "homecare_api.py"

COORDINATE = re.compile(r"\b(lat|lon|lng|latitude|longitude|bounds|origin)\b", re.IGNORECASE)
GET_CALL = re.compile(r"\bhcGet\s*\(")


def _statements(text, start):
    """The lines of one call expression, joining continuations crudely until the parentheses close."""
    lines = []
    depth = 0
    for line in text[start:].splitlines():
        lines.append(line)
        depth += line.count("(") - line.count(")")
        if depth <= 0 and "(" in "".join(lines):
            break
        if len(lines) > 30:
            break
    return "\n".join(lines)


def test_no_get_call_carries_coordinates():
    bad = []
    for path in sorted(VIEWS.glob("*.js")):
        text = path.read_text()
        for match in GET_CALL.finditer(text):
            statement = _statements(text, match.start())
            hit = COORDINATE.search(statement)
            if hit:
                bad.append(f"{path.name}: hcGet mentions {hit.group(0)!r}")
    assert bad == []


def test_no_read_route_handler_reads_coordinate_parameters():
    """Read routes are the GET surface. A handler pulling lat/lon/bounds/origin from params would
    put coordinates back into URLs."""
    read_section = API.read_text()
    bad = []
    # handlers are simple functions: scan each def for params.get/extraction of coordinate names
    for match in re.finditer(r"\ndef (_read_\w+)\(([^)]*)\):", read_section):
        name = match.group(1)
        end = read_section.find("\ndef ", match.end())
        body = read_section[match.end(): end if end != -1 else len(read_section)]
        for line in body.splitlines():
            if "params" in line and COORDINATE.search(line):
                bad.append(f"{name}: {line.strip()[:80]}")
    assert bad == []


def test_coordinate_writes_are_posts():
    """The writes that carry coordinates must stay POSTs: the op surface of positions and the map."""
    bad = []
    for path in sorted(VIEWS.glob("*.js")):
        for number, line in enumerate(path.read_text().splitlines(), 1):
            if GET_CALL.search(line) and any(
                    word in line for word in ("position", "point", "office")) and COORDINATE.search(line):
                bad.append(f"{path.name}:{number}")
    assert bad == []
