"""Check a finished static care-board site: exact files, addresses, contents and per-file size."""
import argparse
from datetime import date
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sys
import zipfile
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
try:
    from scripts.development.careboard_demo import bundle_contract, operations, site_layout, synthetic_seed, ui_assets
finally:
    sys.path.pop(0)

WARNING_BYTES, LIMIT_BYTES = site_layout.WARNING_BYTES, site_layout.LIMIT_BYTES
MAX_FILES = 100_000
_MAX_SEED = 16 * 1024 * 1024
_MAX_MAP_EXPANDED = 2 * 1024**3
_REGION_KEYS = {"edition", "center", "radius", "digest", "bytes", "lines", "arcs",
                "format", "compressed_bytes", "compressed_sha256"}
# Never copy a payload or an arbitrary error message to the report.
_INVALID = (ValueError, KeyError, TypeError, OSError, EOFError, RuntimeError, zipfile.BadZipFile, zlib.error)


def _files(site, errors):
    if site.is_symlink() or not site.is_dir():
        errors.append("invalid_site")
        return []
    rows = []
    for directory, folders, names in site.walk(on_error=lambda _: errors.append("unreadable_directory")):
        for name in (*names, *(folder for folder in folders if (directory / folder).is_symlink())):
            path = directory / name
            relative = path.relative_to(site).as_posix()
            if path.is_symlink() or not path.is_file():
                errors.append("not_regular:" + relative)
                continue
            if len(rows) >= MAX_FILES:
                errors.append("too_many_files")
                return sorted(rows, key=lambda row: row["path"])
            try:
                data = path.read_bytes()
            except OSError:
                errors.append("unreadable:" + relative)
                continue
            if not data:
                errors.append("empty:" + relative)
            if len(data) > LIMIT_BYTES:
                errors.append("too_large:" + relative)
            state = "too_large" if len(data) > LIMIT_BYTES else "warning" if len(data) >= WARNING_BYTES else "ok"
            rows.append({"path": relative, "bytes": len(data), "sha256": sha256(data).hexdigest(), "size": state})
    return sorted(rows, key=lambda row: row["path"])


def _metadata(stream):
    # The converted-road cache keeps its record in a small JSON file.
    data = stream.read(1024 * 1024 + 1)
    if len(data) > 1024 * 1024:
        raise ValueError("metadata_size")
    manifest = json.loads(data)
    if not isinstance(manifest, dict):
        raise ValueError("metadata_shape")
    return manifest


def _check_region(region):
    # Registration in the demo's ledger needs all of these fields.
    if not isinstance(region, dict) or region.keys() != _REGION_KEYS:
        raise ValueError("map_fields")
    edition = region["edition"]
    if not isinstance(edition, str) or date.fromisoformat(edition).isoformat() != edition:
        raise ValueError("map_edition")
    center = region["center"]
    if (not isinstance(center, list) or len(center) != 2 or
            any(type(value) not in (int, float) or not -limit <= value <= limit
                for value, limit in zip(center, (180, 90)))):
        raise ValueError("map_center")
    if any(type(region[key]) is not int or region[key] <= 0
           for key in ("radius", "bytes", "lines", "arcs", "compressed_bytes")):
        raise ValueError("map_size")


def _single_gzip(region, asset):
    return (region["format"] == "gzip" and region["compressed_bytes"] == asset["bytes"]
            and region["compressed_sha256"] == asset["sha256"])


def _expand(data, limit):
    """Yield at most limit bytes from exactly one complete, CRC-checked gzip member."""
    decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
    # zlib copies unconsumed_tail, so bound the input as well as the output.
    view = memoryview(data)
    chunk = 64 * 1024
    for start in range(0, len(view), chunk):
        pending = view[start:start + chunk]
        while pending:
            block = decoder.decompress(pending, min(1024 * 1024, limit + 1))
            limit -= len(block)
            if limit < 0:
                raise ValueError("expanded_size")
            # At a chunk boundary the next member or padding is still outside zlib.
            if decoder.unused_data or (decoder.eof and start + chunk < len(view)):
                raise ValueError("trailing_data")
            if block:
                yield block
            pending = decoder.unconsumed_tail
    if not decoder.eof:
        raise ValueError("expanded_size")


def _check_map(parts):
    region, packed = parts.region, parts.files["map"]
    _check_region(region)
    if region["bytes"] > _MAX_MAP_EXPANDED:
        raise ValueError("map_size")
    if not _single_gzip(region, {"bytes": len(packed), "sha256": sha256(packed).hexdigest()}):
        raise ValueError("map_archive")
    size, digest = 0, sha256()
    for block in _expand(packed, region["bytes"]):
        size += len(block)
        digest.update(block)
    if size != region["bytes"] or digest.hexdigest() != region["digest"]:
        raise ValueError("map_content")


def _check_office(parts):
    with zipfile.ZipFile(BytesIO(parts.files["office"])) as archive:
        members = bundle_contract.office_members(archive)
        table = archive.read("operations.json")
    # A finished site may only allow routes this generator's table has reviewed.
    shipped, _ = operations.select(set(json.loads(table)["allow"]), operations.load())
    if site_layout.canonical(shipped) != table or parts.folders["worker"]["operations.js"] != operations.script(table):
        raise ValueError("unreviewed_operations")
    return members


def _check_stdlib(parts):
    with zipfile.ZipFile(BytesIO(parts.folders["runtime"]["python_stdlib.zip"])) as archive:
        bundle_contract.check_stdlib(archive)


def _check_wasm(parts):
    runtime = parts.folders["runtime"]
    if site_layout.PACKED_WASM in runtime:
        blocks = _expand(runtime[site_layout.PACKED_WASM], LIMIT_BYTES)
        header = next(blocks, b"")[:8]
        for _ in blocks:  # Check the rest of the member, including the trailer.
            pass
    else:
        header = runtime[site_layout.WASM][:8]
    if header != b"\0asm\x01\0\0\0":
        raise ValueError("wasm_header")


CHECKS = {
    "office": _check_office, "stdlib": _check_stdlib, "wasm": _check_wasm, "map": _check_map,
    "seed": lambda parts: synthetic_seed.verify_public_seed(b"".join(_expand(parts.files["seed"], _MAX_SEED))),
    "ui_references": lambda parts: ui_assets.check_references(
        parts.page, parts.folders["ui"], {name: data for name, data in parts.top.items() if name != "NOTICE.txt"}),
}


def _compare(files, expected, errors):
    actual = {row["path"]: row["sha256"] for row in files}
    errors.extend("missing:" + name for name in expected.keys() - actual.keys())
    errors.extend("unexpected:" + name for name in actual.keys() - expected.keys())
    errors.extend("mismatch:" + name for name in expected.keys() & actual.keys()
                  if sha256(expected[name]).hexdigest() != actual[name])


def inspect_artifact(site: Path) -> dict:
    """Rebuild every address and record from the site's own parts and require the same bytes."""
    site = Path(site)
    errors = []
    files = _files(site, errors)
    parts = members = None
    if "invalid_site" not in errors and "too_many_files" not in errors:
        try:
            parts = site_layout.read(site)
            _compare(files, site_layout.render(parts), errors)
        except site_layout.LayoutError as error:
            errors.append(f"layout:{error}")
        except OSError:
            errors.append("layout:unreadable")
    if parts:
        for name, check in CHECKS.items():
            try:
                found = check(parts)
            except _INVALID:
                errors.append("invalid:" + name)
                continue
            if name == "office":
                members = found
    valid = not errors
    version = json.loads((site / "version.json").read_bytes()) if valid else {}
    sizes = {row["path"]: row["bytes"] for row in files}
    largest = max(sizes, key=sizes.get, default=None)
    return {
        "schema": 1, "format": site_layout.FORMAT, "tag": version.get("tag"), "commit": version.get("commit"),
        "ci_only": version.get("ci_only"), "manifest": version.get("manifest"),
        "site_digest": site_layout.site_digest(version) if valid else None,
        "valid": valid, "publishable": valid and "ci_only" not in version,
        "errors": sorted(set(errors)), "files": files, "total_bytes": sum(sizes.values()),
        "largest_file": {"path": largest, "bytes": sizes[largest]} if largest else None,
        "map": version.get("map"), "office_members": dict(sorted((members or {}).items())),
        "warning_bytes": WARNING_BYTES, "limit_bytes": LIMIT_BYTES,
        "warning_files": [row["path"] for row in files if row["size"] == "warning"],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("site", type=Path)
    parser.add_argument("--output", type=Path, required=True, help="New JSON report outside the site")
    parser.add_argument("--publishable", action="store_true", help="Also refuse a site built only for tests")
    args = parser.parse_args(argv)
    try:
        if args.output.resolve().is_relative_to(args.site.resolve()):
            parser.error("report must be outside the site")
        report = inspect_artifact(args.site)
        with args.output.open("x", encoding="utf-8") as output:
            json.dump(report, output, indent=2)
            output.write("\n")
    except OSError:
        print("Cannot inspect site or create a new report.", file=sys.stderr)
        return 2
    for error in report["errors"]:
        print("Rejected:", error, file=sys.stderr)
    if args.publishable and report["valid"] and not report["publishable"]:
        print(f"Rejected: ci_only:{report['ci_only']}", file=sys.stderr)
    if report["warning_files"]:
        print(f"Size warning: {len(report['warning_files'])} asset(s) at or above 20 MiB.", file=sys.stderr)
    return 0 if report["publishable" if args.publishable else "valid"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
