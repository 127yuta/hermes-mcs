"""Read-only acceptance check for the old Pages guide and its original, flat distribution.

Pass --archive DIR with the reviewed Pages copies of version.json, NOTICE.txt and
kitakyushu.sqlite.gz. Never obtain the reference from the host under test or the current demo.
No argument, redirect or link in a response can change where this check sends requests.
"""
import argparse
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))
try:
    from scripts.development.careboard_demo import map_cache, site_layout
    from scripts.development.careboard_demo.bundle_contract import ROAD
    from scripts.development.careboard_demo.cloudflare import deploy
finally:
    sys.path.pop(0)

PAGES = "https://127yuta.github.io/hermes-mcs/"
FILES = ("version.json", ROAD, "NOTICE.txt")
_LINKS = {prefix + name: name for prefix in ("", "./", urlsplit(PAGES).path, PAGES) for name in FILES}
_PASSIVE = frozenset("html head title body header main footer nav article section h1 h2 h3 p a ul ol li "
                     "div span em strong b i code small br hr meta".split())


class _Guide(HTMLParser):
    """Only passive markup and a deliberate link can take a visitor to the configured public demo."""

    def __init__(self, target, headers):
        super().__init__()
        self.target = target
        self.no_referrer = headers.get("referrer-policy", "").strip().lower() == "no-referrer"
        self.link = None
        self.links = set()

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if (tag not in _PASSIVE or len(attrs) != len(attributes)
                or any(key.startswith("on") or key in {"style", "hidden", "ping"} for key in attrs)
                or "http-equiv" in attrs and (attrs["http-equiv"] or "").lower() != "content-security-policy"):
            raise ValueError("active guide")
        if tag == "meta" and (attrs.get("name") or "").lower() == "referrer":
            if (attrs.get("content") or "").lower() != "no-referrer":
                raise ValueError("referrer policy")
            self.no_referrer = True
        if tag == "a":
            address = attrs.get("href") or ""
            if self.link is not None or (address != self.target and address not in _LINKS):
                raise ValueError("unexpected link")
            policy = (attrs.get("referrerpolicy") or "").lower()
            if ("noreferrer" not in (attrs.get("rel") or "").lower().split()
                    and not (policy == "no-referrer" or not policy and self.no_referrer)):
                raise ValueError("referrer")
            self.link = self.target if address == self.target else _LINKS[address]

    def handle_data(self, data):
        if self.link and data.strip():
            self.links.add(self.link)

    def handle_endtag(self, tag):
        if tag == "a":
            self.link = None


def _archive(root):
    if root.is_symlink() or not root.is_dir():
        raise FileNotFoundError
    raw = map_cache._read(root / "version.json", 1024 * 1024)
    version = json.loads(raw)
    if (not isinstance(version, dict) or set(version) not in ({"tag", "commit", "map"}, {"tag", "commit", "map", "bundle"})
            or not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", version["tag"])
            or not re.fullmatch("[0-9a-f]{40}", version["commit"])
            or "bundle" in version and version["bundle"]["format"] != "office-v1"):
        raise ValueError("not a released Pages archive")
    region = version["map"]
    if not {"compressed_bytes", "compressed_sha256", "format"}.intersection(region):
        # Earlier Pages versions recorded just the expanded digest. Pin the original gzip as well.
        original = map_cache._read(root / ROAD, site_layout.LIMIT_BYTES)
        region = {**region, "format": "gzip", "compressed_sha256": site_layout.digest(original),
                  "compressed_bytes": len(original)}
    roads = map_cache._checked_gzip(root / ROAD, region)
    notice = map_cache._read(root / "NOTICE.txt", site_layout.LIMIT_BYTES)
    if not all(marker in notice for marker in (ROAD.encode(), b"OpenStreetMap", b"ODbL", b"version.json")):
        raise ValueError("not the Pages notice")
    return {"version.json": raw, ROAD: roads, "NOTICE.txt": notice}


def _matches(name, headers, body, expected, target):
    kind = headers.get("content-type", "").partition(";")[0].strip().lower()
    if "refresh" in headers:
        return False
    if name:
        if name == ROAD:
            return (kind in {"application/gzip", "application/x-gzip", "application/octet-stream"}
                    and not headers.get("content-encoding") and body == expected[name])
        return kind == site_layout.media_type(name) and body == expected[name]
    if kind != "text/html":
        return False
    parser = _Guide(target, headers)
    try:
        parser.feed(body.decode("utf-8"))
        parser.close()
    except ValueError:
        return False
    return parser.link is None and {target, ROAD, "NOTICE.txt"} <= parser.links


def check(archive: Path, *, fetch):
    """Compare fixed old URLs independently. Neither a missing reference nor an outage proves a mismatch."""
    result = {"schema": 1, "state": "unknown", "failures": [], "unknown": []}
    try:
        expected = _archive(archive)
    except FileNotFoundError:
        result["unknown"].append("archive_missing")
        return result
    except (OSError, ValueError, TypeError, KeyError, RecursionError, zlib.error):
        result["unknown"].append("archive_invalid")
        return result
    result["reference"] = {name: site_layout.digest(body) for name, body in expected.items()}
    try:
        public = deploy.settings()
        if public["worker"] != deploy.LAUNCH_WORKER or not public["url"]:
            raise ValueError("public target")
    except (deploy.Stop, OSError, ValueError, TypeError, KeyError, AttributeError):
        result["unknown"].append("site_settings")
        return result
    for name in ("", *FILES):
        label = name or "guide"
        try:
            status, headers, body = fetch(PAGES + name)
        except OSError:
            result["unknown"].append(label)
            continue
        if status in (403, 429) or status >= 500:
            result["unknown"].append(label)
        elif status != 200 or not _matches(name, headers, body, expected, public["url"]):
            result["failures"].append(label)
    result["state"] = "failed" if result["failures"] else "unknown" if result["unknown"] else "passed"
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True, help="Reviewed copy of the previous Pages distribution")
    result = check(parser.parse_args(argv).archive, fetch=deploy._fetch)
    print(json.dumps(result))
    return {"passed": 0, "failed": 1, "unknown": deploy.UNDECIDED}[result["state"]]


if __name__ == "__main__":
    raise SystemExit(main())
