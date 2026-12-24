"""Change exactly one kind of asset in a finished site, to test updates. Such a site is never published."""
import argparse
from io import BytesIO
from pathlib import Path
import sys
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
try:
    from scripts.development.careboard_demo import bundle_contract, site_layout
finally:
    sys.path.pop(0)

CHANGES = ("ui", "python", "seed", "map", "runtime", "tag")
TAG = "v0.0.1"


def _repacked(data):
    """The same contents under another address: only the gzip header's time differs."""
    return data[:4] + bytes((data[4] ^ 1,)) + data[5:]


def _python(office):
    with zipfile.ZipFile(BytesIO(office)) as archive:
        contents = {name: archive.read(name) for name in archive.namelist()}
    contents["browser.py"] += b"\n# variant\n"
    return bundle_contract.pack_office(contents)


def change(parts, kind):
    if kind == "ui":
        parts.folders["ui"]["workspace.js"] += b"\n// variant\n"
    elif kind == "python":
        parts.files["office"] = _python(parts.files["office"])
    elif kind == "seed":
        parts.files["seed"] = _repacked(parts.files["seed"])
    elif kind == "map":
        parts.files["map"] = _repacked(parts.files["map"])
        parts.region["compressed_sha256"] = site_layout.digest(parts.files["map"])
    elif kind == "runtime":
        parts.folders["runtime"]["pyodide.mjs"] += b"\n// variant\n"
    else:
        label = f"| {parts.release['tag']}</title>".encode()
        if parts.page.count(label) != 1:
            raise ValueError("expected one release label in the title")
        parts.page = parts.page.replace(label, f"| {TAG}</title>".encode())
        parts.release["tag"] = TAG
    parts.release["ci_only"] = "variant"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("site", type=Path)
    parser.add_argument("output", type=Path, help="New directory")
    parser.add_argument("--change", choices=CHANGES, required=True)
    args = parser.parse_args(argv)
    parts = site_layout.read(args.site)
    change(parts, args.change)
    site_layout.assemble(parts, args.output)


if __name__ == "__main__":
    main()
