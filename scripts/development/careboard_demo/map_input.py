"""Read a reviewed public road edition. Checking later editions never changes the selected input."""
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import ssl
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


def open_extract(root, cache, pin, progress, timing):
    """Recheck even a local PBF before streaming it to the release's map converter."""
    import homecare_map_source as source

    # Share only this verified input between the candidate and compatibility build in one job.
    path = cache / (pin["sha256"] + ".osm.pbf") if cache is not None else None
    if path is not None and not path.is_symlink() and path.is_file():
        stream = path.open("rb")
        try:
            valid = _valid(stream, pin)
        except BaseException:
            stream.close()
            raise
        if valid:
            if timing:
                timing.map_input = "hit"
            return stream
        stream.close()
    if timing:
        timing.map_input = "download"
    stream = read_source(source.download, pin["region"], pin["edition"], root, progress, delays=(5,))
    try:
        if timing:
            timing.pbf_bytes = stream.seek(0, os.SEEK_END)
        if not _valid(stream, pin):
            raise ValueError("pinned map input size or digest mismatch")
        if path is not None:
            with tempfile.TemporaryDirectory(dir=cache) as folder:
                saved = Path(folder) / "input"
                with saved.open("xb") as output:
                    shutil.copyfileobj(stream, output, length=1024**2)
                saved.replace(path)
                stream.seek(0)
        return stream
    except BaseException:
        stream.close()
        raise
