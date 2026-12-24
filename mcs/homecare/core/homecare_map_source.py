"""薬局や患者の座標を送らず、Geofabrik の日本向け公開データだけを取得する。"""
from contextlib import suppress
from datetime import date, timedelta, timezone, datetime
import hashlib
import http.client
import math
import re
import shutil
import tempfile
import urllib.error
import urllib.request

import homecare_locations as locations
from mcs_util import NoRedirect, no_proxy_opener, strict_json

REGIONS = ("chubu", "chugoku", "hokkaido", "kansai", "kanto", "kyushu", "shikoku", "tohoku")
ROOT = "https://download.geofabrik.de/asia/japan/"
MIB = 1024 * 1024
MAX_FILE = 1024 * MIB
MIN_FREE = 512 * MIB
CHUNK = 256 * 1024


class MapError(Exception):
    """Only these application-defined reasons reach job history. Never store transport exceptions."""


def check_space(path, extra=0):
    if shutil.disk_usage(path).free < MIN_FREE + extra:
        raise MapError("space")


def _point_in_region(ring, center, radius):
    """Include neighbouring extracts where the requested circle reaches a boundary."""
    x, y = center
    inside = False
    scale = math.cos(math.radians(y))
    if not isinstance(ring, list) or len(ring) < 4 or ring[0] != ring[-1]:
        raise MapError("format")
    for a, b in zip(ring, ring[1:]):
        u, v = a
        s, t = b
        if not locations.valid_coordinates(v, u) or not locations.valid_coordinates(t, s):
            raise MapError("format")
        if (v > y) != (t > y) and x < (s - u) * (y - v) / (t - v) + u:
            inside = not inside
        dx, dy = (s - u) * scale, t - v
        length = dx * dx + dy * dy
        f = min(1, max(0, ((x - u) * scale * dx + (y - v) * dy) / length)) if length else 0
        # A little overlap at seams is harmless. Only in-circle data can enter the local graph.
        if locations.distance_km((y, x), (v + dy * f, u + (s - u) * f)) <= radius + 0.1:
            return True
    return inside


def _covers(data, center, radius):
    shape = strict_json(data.decode("utf-8"))
    if not isinstance(shape, dict) or shape.get("type") not in ("Polygon", "MultiPolygon"):
        raise MapError("format")
    polygons = shape["coordinates"]
    if shape["type"] == "Polygon":
        polygons = [polygons]
    if not isinstance(polygons, list) or not polygons:
        raise MapError("format")
    return any(_point_in_region(polygon[0], center, radius) for polygon in polygons)


def _url(region, name):
    if region not in REGIONS or not (name in (region + ".geojson", "index.html")
                                     or re.fullmatch(region + r"-[0-9]{6}\.osm\.pbf(?:\.md5)?", name)):
        raise MapError("source")
    return f"{ROOT}{region}/{name}"


def _open(region, name):
    url = _url(region, name)
    request = urllib.request.Request(url, headers={"User-Agent": "hermes-mcs/visit-map", "Accept-Encoding": "identity"})
    try:
        response = no_proxy_opener(NoRedirect()).open(request, timeout=20)
        if (response.geturl() != url or response.status != 200
                or response.headers.get("Content-Encoding", "identity").lower() != "identity"):
            response.close()
            raise MapError("source")
        return response
    except (OSError, http.client.HTTPException) as error:
        # HTTPError owns the response stream. Keep its status available for retry decisions.
        if isinstance(error, urllib.error.HTTPError):
            with suppress(OSError, http.client.HTTPException):
                error.close()
        raise MapError("network") from error


def _read(response, count):
    try:
        return response.read1(count)
    except (OSError, http.client.HTTPException) as error:
        raise MapError("network") from error


def _metadata(region, name, report):
    with _open(region, name) as response:
        data = bytearray()
        while True:
            report("checking")
            part = _read(response, min(CHUNK, MIB + 1 - len(data)))
            if not part:
                return bytes(data)
            data.extend(part)
            if len(data) > MIB:
                raise MapError("format")


def editions(center, radius, report):
    """Select a common dated extract. Never follow the redirect behind a '-latest' link."""
    days = None
    regions = []
    today = datetime.now(timezone.utc).date()
    for region in REGIONS:
        report("checking")
        if not _covers(_metadata(region, region + ".geojson", report), center, radius):
            continue
        regions.append(region)
        page = _metadata(region, "index.html", report)
        stamps = re.findall(region.encode() + rb"-([0-9]{6})\.osm\.pbf[\"'<]", page)
        recent = set()
        for stamp in stamps:
            day = date(2000 + int(stamp[:2]), int(stamp[2:4]), int(stamp[4:]))
            if today - timedelta(days=14) <= day <= today:
                recent.add(day)
        days = recent if days is None else days.intersection(recent)
    if not regions:
        raise MapError("outside")
    if not days:
        raise MapError("edition")
    return regions, max(days).isoformat()


def download(region, edition, folder, report):
    """Verify the complete public file before parsing. MD5 is the publisher's transfer checksum only."""
    name = f"{region}-{date.fromisoformat(edition):%y%m%d}.osm.pbf"
    checksum = _metadata(region, name + ".md5", report).split()
    if (len(checksum) != 2 or not re.fullmatch(rb"[0-9a-f]{32}", checksum[0])
            or checksum[1].lstrip(b"*") != name.encode()):
        raise MapError("format")
    digest = hashlib.md5(usedforsecurity=False)
    with _open(region, name) as response:
        length = int(response.headers.get("Content-Length", "0"))
        if not 0 < length <= MAX_FILE:
            raise MapError("size")
        check_space(folder, length)
        report("downloading", size=length, done=0)
        stream = tempfile.TemporaryFile(dir=folder)
        try:
            while stream.tell() < length:
                part = _read(response, min(CHUNK, length - stream.tell()))
                if not part:
                    raise MapError("network")
                stream.write(part)
                digest.update(part)
                report("downloading", size=length, done=stream.tell())
            if digest.hexdigest().encode() != checksum[0]:
                raise MapError("checksum")
            stream.seek(0)
            return stream
        except BaseException:
            stream.close()
            raise
