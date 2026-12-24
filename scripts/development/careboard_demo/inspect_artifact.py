"""Inspect a static care-board build and optionally require Cloudflare delivery eligibility."""
import argparse
from datetime import date
import gzip
import hashlib
import json
from pathlib import Path
import re
import sys
import zipfile
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
try:
    from scripts.development.careboard_demo import bundle_contract
finally:
    sys.path.pop(0)

REQUIRED = bundle_contract.LEGACY
MIME_BY_SUFFIX = {Path(name).suffix: mime for name, mime in REQUIRED.items()}
WARNING_BYTES = 20 * 1024 * 1024
LIMIT_BYTES = 25 * 1024 * 1024
MAP_FILE = "kitakyushu.sqlite.gz"
LEGACY_MAP_KEYS = {"edition", "center", "radius", "digest", "bytes", "lines", "arcs"}


def _measure(stream, *, limit=None):
    digest = hashlib.sha256()
    size = 0
    while chunk := stream.read(1024 * 1024):
        size += len(chunk)
        if limit is not None and size > limit:
            raise ValueError("map_too_large")
        digest.update(chunk)
    return size, digest.hexdigest()


def _files(site, errors):
    if site.is_symlink() or not site.is_dir():
        errors.append("invalid_site")
        return []
    rows = []
    for directory, _, names in site.walk(on_error=lambda _: errors.append("unreadable_directory")):
        for name in names:
            path = directory / name
            relative = path.relative_to(site).as_posix()
            if path.is_symlink() or not path.is_file():
                errors.append("not_regular:" + relative)
                continue
            try:
                with path.open("rb") as stream:
                    size, digest = _measure(stream)
            except OSError:
                errors.append("unreadable:" + relative)
                continue
            if not size:
                errors.append("empty:" + relative)
            status = "too_large" if size > LIMIT_BYTES else "warning" if size >= WARNING_BYTES else "ok"
            mime = REQUIRED.get(relative) or MIME_BY_SUFFIX.get(path.suffix.lower(), "application/octet-stream")
            rows.append({"path": relative, "bytes": size, "mime": mime, "sha256": digest, "cloudflare": status})
    return sorted(rows, key=lambda row: row["path"])


def _metadata(stream):
    # Only small build manifests are JSON. Never copy a payload, a URL or an arbitrary error message to the report.
    data = stream.read(1024 * 1024 + 1)
    if len(data) > 1024 * 1024:
        raise ValueError("metadata_size")
    manifest = json.loads(data)
    if not isinstance(manifest, dict):
        raise ValueError("metadata_shape")
    return manifest


def _version(path):
    with path.open("rb") as stream:
        version = _metadata(stream)
    tag, commit = version.get("tag"), version.get("commit")
    if not isinstance(tag, str) or not re.fullmatch(r"HEAD|v[0-9]+\.[0-9]+\.[0-9]+", tag):
        raise ValueError("tag")
    if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("commit")
    _check_region(version.get("map"))
    return version


def _check_region(region):
    # Registration needs all of these fields even if the two manifests agree.
    if not isinstance(region, dict) or not LEGACY_MAP_KEYS.issubset(region):
        raise ValueError("map_fields")
    edition = region["edition"]
    if not isinstance(edition, str) or date.fromisoformat(edition).isoformat() != edition:
        raise ValueError("map_edition")
    center = region["center"]
    if (not isinstance(center, list) or len(center) != 2 or
            any(type(value) not in (int, float) or not -limit <= value <= limit
                for value, limit in zip(center, (180, 90)))):
        raise ValueError("map_center")
    if any(type(region[key]) is not int or region[key] <= 0 for key in ("radius", "bytes", "lines", "arcs")):
        raise ValueError("map_size")
    if "compressed_bytes" in region and type(region["compressed_bytes"]) is not int:
        raise ValueError("compressed_map_size")


def _archive(path, size, *, legacy):
    with zipfile.ZipFile(path) as archive:
        if path.name != "office.zip":
            bundle_contract.check_stdlib(archive)
            return None, None, {}
        members = bundle_contract.office_members(archive, legacy=legacy)
        with archive.open("map.json") as stream:
            region = _metadata(stream)
        _check_region(region)
        return {"compressed_bytes": size, "expanded_bytes": sum(entry.file_size for entry in archive.infolist()),
                "entries": len(members)}, region, members


def _distribution(site, files, version, members, errors):
    """Keep diagnostics for the old single-file inventory while enforcing declared, reachable assets."""
    expected = REQUIRED
    bundle = version.get("bundle")
    if "bundle" in version:
        try:
            if (not isinstance(bundle, dict) or bundle.keys() != {"format", "ui", "hashes"}
                    or bundle["format"] != bundle_contract.FORMAT):
                raise ValueError("unsupported_format")
            expected = bundle_contract.public_types(bundle["ui"])
        except (KeyError, ValueError, TypeError):
            errors.append("invalid:bundle")
    actual = {file["path"]: file["sha256"] for file in files}
    unlisted = sorted(actual.keys() - expected.keys())
    errors.extend("missing:" + name for name in expected.keys() - actual.keys())
    errors.extend("unapproved:" + name for name in unlisted)
    for file in files:
        if file["path"] in expected:
            file["mime"] = expected[file["path"]]
    if not errors and bundle is not None:
        try:
            bundle_contract.check_references(site, bundle["ui"])
        except (OSError, ValueError, RecursionError):
            errors.append("invalid:ui_references")
        if bundle["hashes"] != bundle_contract.fingerprints(actual, members, bundle["ui"]):
            errors.append("bundle_content_mismatch")
    return unlisted


def _single_gzip(manifest, asset):
    # Earlier builds named only the expanded database. Reject partial upgrades
    # and unknown layouts rather than verifying a leftover single file as a new map.
    archive = {k: v for k, v in manifest.items() if k not in LEGACY_MAP_KEYS}
    if not archive:
        return True
    return archive == {
        "format": "gzip", "compressed_bytes": asset["bytes"], "compressed_sha256": asset["sha256"]}


def inspect_artifact(site: Path) -> dict:
    """Return a path-independent inventory. An oversized asset affects Cloudflare eligibility only."""
    site = Path(site)
    errors = []
    files = _files(site, errors)
    sizes = {row["path"]: row["bytes"] for row in files}
    members = {}
    version = {}
    office = embedded = region = None
    for name in ("version.json", "office.zip", "python_stdlib.zip", MAP_FILE):
        if not sizes.get(name):
            continue
        try:
            if name == "version.json":
                version = _version(site / name)
            elif name == MAP_FILE:
                metadata = embedded if embedded is not None else version.get("map")
                with gzip.open(site / name, "rb") as stream:
                    if metadata is None:
                        # Neither manifest is valid. Diagnose a broken header without expanding the file.
                        if not stream.read(1):
                            raise ValueError("empty_map")
                        continue
                    size, digest = _measure(stream, limit=metadata["bytes"])
                if not size:
                    raise ValueError("empty_map")
                region = {"compressed_bytes": sizes[name], "expanded_bytes": size, "sha256": digest}
            else:
                archive, manifest, entries = _archive(site / name, sizes[name], legacy=bool(version) and "bundle" not in version)
                if name == "office.zip":
                    office, embedded, members = archive, manifest, entries
        except (OSError, ValueError, KeyError, EOFError, RuntimeError, zipfile.BadZipFile, zlib.error):
            errors.append("invalid:" + name)
    agreed = version.get("map") == embedded and embedded is not None
    if version and embedded is not None and not agreed:
        errors.append("map_manifest_mismatch")
    elif agreed and region:
        region["edition"] = embedded["edition"]
    map_format = None
    if region and embedded is not None:
        if not _single_gzip(embedded, next(row for row in files if row["path"] == MAP_FILE)):
            errors.append("map_archive_mismatch")
        elif agreed:
            map_format = "gzip"
        if embedded.get("bytes") != region["expanded_bytes"] or embedded.get("digest") != region["sha256"]:
            errors.append("map_content_mismatch")
    unlisted = _distribution(site, files, version, members, errors)
    largest = max(sizes, key=sizes.get, default=None)
    warnings = [row["path"] for row in files if row["cloudflare"] == "warning"]
    oversized = [row["path"] for row in files if row["cloudflare"] == "too_large"]
    return {
        "schema": 1, "tag": version.get("tag"), "commit": version.get("commit"),
        "valid": not errors, "errors": sorted(errors), "files": files, "total_bytes": sum(sizes.values()),
        "largest_file": {"path": largest, "bytes": sizes[largest]} if largest else None,
        "unlisted_files": unlisted, "office": office, "map": region,
        "office_members": dict(sorted(members.items())),
        "cloudflare": {"eligible": not errors and not oversized, "warning_bytes": WARNING_BYTES,
                       "map_format": map_format, "map_split_required": MAP_FILE in oversized,
                       "limit_bytes": LIMIT_BYTES, "warning_files": warnings, "oversized_files": oversized},
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("site", type=Path)
    parser.add_argument("--output", type=Path, required=True, help="New JSON report outside the site")
    parser.add_argument("--require-cloudflare", action="store_true",
                        help="Also fail if a file exceeds the per-asset limit. Never deploys.")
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
    cloud = report["cloudflare"]
    if cloud["oversized_files"]:
        print(f"Cloudflare delivery on hold: {len(cloud['oversized_files'])} oversized asset(s).", file=sys.stderr)
    elif cloud["warning_files"]:
        print(f"Cloudflare size warning: {len(cloud['warning_files'])} asset(s) at or above 20 MiB.", file=sys.stderr)
    accepted = cloud["eligible"] if args.require_cloudflare else report["valid"]
    return 0 if accepted else 1


if __name__ == "__main__":
    raise SystemExit(main())
