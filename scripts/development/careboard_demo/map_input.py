"""Read a reviewed public road edition. Checking later editions never changes the selected input."""
from contextlib import ExitStack, redirect_stdout, suppress
import csv
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import ssl
import sys
import tempfile
import time
import urllib.error

PIN_PATH = Path(__file__).with_suffix(".json")


def pinned():
    data = json.loads(PIN_PATH.read_bytes())
    if (not isinstance(data, dict) or set(data) != {"region", "edition", "bytes", "sha256"}
            or data["region"] != "kyushu"
            or not isinstance(data["edition"], str) or date.fromisoformat(data["edition"]).isoformat() != data["edition"]
            or type(data["bytes"]) is not int or not 0 < data["bytes"] <= 1024 ** 3
            or not isinstance(data["sha256"], str) or not re.fullmatch("[0-9a-f]{64}", data["sha256"])):
        raise ValueError("invalid public map pin")
    return data


def read_source(fetch, *args, delays):
    import homecare_map_source as source

    # Retry only transient transport errors. Some older releases leave their response on the exception.
    for attempt in range(len(delays) + 1):
        try:
            return fetch(*args)
        except source.MapError as error:
            cause = error.__cause__
            if isinstance(cause, urllib.error.HTTPError) and not cause.closed:
                cause.close()
            if (error.args != ("network",) or attempt == len(delays)
                    or isinstance(cause, ssl.SSLError) or isinstance(getattr(cause, "reason", None), ssl.SSLError)
                    or getattr(cause, "code", None) not in (None, 408, 500, 502, 503, 504)):
                raise
            print("Kitakyushu map: temporary network failure, retrying in", delays[attempt], "s", flush=True)
            time.sleep(delays[attempt])


def check_edition(center, radius, progress):
    """For the separate scheduled report only. Never silently advance a release."""
    import homecare_map_source as source

    regions, edition = read_source(source.editions, center, radius, progress, delays=(5, 15))
    if "kyushu" not in regions:
        raise ValueError("the office must be in the Kyushu extract")
    return date.fromisoformat(edition).isoformat()


def _valid(stream, pin):
    if stream.seek(0, os.SEEK_END) != pin["bytes"]:
        return False
    stream.seek(0)
    digest = hashlib.file_digest(stream, "sha256").hexdigest()
    stream.seek(0)
    return digest == pin["sha256"]


def _network_state(error):
    """Classify only whether this runner reached the public source; keep transport details out of reports."""
    cause = error.__cause__
    if (isinstance(cause, urllib.error.HTTPError) or isinstance(cause, ssl.SSLError)
            or isinstance(getattr(cause, "reason", None), ssl.SSLError)):
        return "reachable"
    return "unavailable"


def open_extract(root, cache, pin, progress, timing):
    """Recheck even a local PBF before streaming it to the release's map converter."""
    import homecare_map_source as source

    # Share only this verified input between the candidate and compatibility build in one job.
    path = cache / (pin["sha256"] + ".osm.pbf") if cache is not None else None
    if path is not None:
        with suppress(OSError), ExitStack() as files:
            if not path.is_symlink() and path.is_file():
                stream = files.enter_context(path.open("rb"))
                if _valid(stream, pin):
                    if timing:
                        timing.map_input = "hit"
                        timing.map_network = "not_needed"
                    files.pop_all()
                    return stream
    if timing:
        timing.map_input = "download"
        timing.map_network = "untested"
    try:
        stream = read_source(source.download, pin["region"], pin["edition"], root, progress, delays=(5,))
    except source.MapError as error:
        if timing and error.args == ("network",):
            missing = getattr(error.__cause__, "code", None) in (404, 410)
            timing.map_error = "input_missing" if missing else "source_unavailable"
            timing.map_network = _network_state(error)
        elif timing and error.args in (("checksum",), ("size",), ("format",)):
            timing.map_error = "input_invalid"
            timing.map_network = "reachable"
        raise
    if timing:
        timing.map_network = "reachable"
    try:
        if timing:
            timing.pbf_bytes = stream.seek(0, os.SEEK_END)
        if not _valid(stream, pin):
            if timing:
                timing.map_error = "input_invalid"
            raise ValueError("pinned map input size or digest mismatch")
        if path is not None:
            # A cache is optional. A failed save must not truncate the verified input for conversion.
            with suppress(OSError), tempfile.TemporaryDirectory(dir=cache) as folder:
                saved = Path(folder) / "input"
                with saved.open("xb") as output:
                    shutil.copyfileobj(stream, output, length=1024**2)
                saved.replace(path)
            stream.seek(0)
        return stream
    except BaseException:
        stream.close()
        raise


def _report():
    """Inspect public metadata only. A failure of the index says nothing about the pinned file."""
    import homecare_map_source as source
    from scripts.development.careboard_demo.build import area

    try:
        pin = pinned()
        center, radius = area()
    except FileNotFoundError:
        return 2, {"error": "input_missing"}
    except (OSError, ValueError, TypeError, KeyError, StopIteration, csv.Error, RecursionError):
        return 2, {"error": "input_invalid"}

    def quiet(*args, **kwargs):
        pass

    selected = pin["edition"]
    try:
        latest = check_edition(center, radius, quiet)
        metadata = getattr(source, "_metadata", None)
        if latest != selected and metadata:
            # An older edition can fall off the index while its reviewed extract is still served.
            name = f"{pin['region']}-{date.fromisoformat(selected):%y%m%d}.osm.pbf"
            try:
                fields = read_source(metadata, pin["region"], name + ".md5", quiet, delays=(5,)).split()
            except source.MapError as error:
                if getattr(error.__cause__, "code", None) in (404, 410):
                    return 2, {"error": "input_missing"}
                raise
            if (len(fields) != 2 or not re.fullmatch(rb"[0-9a-f]{32}", fields[0])
                    or fields[1].lstrip(b"*") != name.encode()):
                return 1, {"error": "source_unavailable"}
    except (source.MapError, OSError, ValueError, TypeError, LookupError, OverflowError, RecursionError):
        return 1, {"error": "source_unavailable"}
    status = "current" if latest == selected else "newer" if latest > selected else "older"
    return 0, {"status": status, "pinned": selected, "latest": latest}


def main():
    # Keep build-time retry logs out of this command's one-line machine-readable report.
    with redirect_stdout(None):
        code, result = _report()
    print(json.dumps(result, sort_keys=True))
    return code


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "mcs"))
    import _mcs_path  # noqa: F401

    raise SystemExit(main())
