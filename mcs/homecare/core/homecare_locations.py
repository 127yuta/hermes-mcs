"""台帳の現在の住所に対応する保存済みの位置だけを読み取る。外部検索はしない。"""
import hashlib
import math


def valid_coordinates(lat, lon):
    return (type(lat) in (float, int) and type(lon) in (float, int)
            and -90 <= lat <= 90 and -180 <= lon <= 180)


def optional_coordinates(lat, lon):
    """Read a query's latitude and longitude together. Only an absent pair means no override."""
    if lat in (None, "") and lon in (None, ""):
        return None
    if type(lat) not in (str, float, int) or type(lon) not in (str, float, int):
        raise ValueError("bad_request")
    try:
        lat, lon = float(lat), float(lon)
    except (ValueError, OverflowError):
        raise ValueError("bad_request") from None
    if not valid_coordinates(lat, lon):
        raise ValueError("bad_request")
    return lat, lon


def distance_km(a, b):
    """Great-circle distance between two (latitude, longitude) pairs."""
    lat1, lon1 = map(math.radians, a)
    lat2, lon2 = map(math.radians, b)
    cosine = math.sin(lat1) * math.sin(lat2) + math.cos(lat1) * math.cos(lat2) * math.cos(lon1 - lon2)
    return 6371.0 * math.acos(max(-1.0, min(1.0, cosine)))


def address_digest(address):
    """Match the exact address sent for lookup, ignoring only surrounding whitespace."""
    address = (address or "").strip()
    return hashlib.sha256(address.encode()).hexdigest() if address else None


def matches_address(address, digest):
    return digest is not None and digest == address_digest(address)


def cached_point(address, row):
    """Return (longitude, latitude) only for the address used to obtain the point."""
    if row is None or not matches_address(address, row["address_sha256"]):
        return None
    return row["lon"], row["lat"]


def confirmed_point(address, row):
    """A withdrawn or invalidated point stays invalid even if a prior address or cache still matches."""
    if row is None or row["purpose"] == "withdrawn" or row["outdated"]:
        return None
    return cached_point(address, row)


def patient_points(db, *, patient_id=None, active_only=False, day=None, parking=False):
    """Return patient, position and input revision. A parking spot is never the clinical address.

    Use the residence on the visit day for scheduling. The older distance and statistics views
    remain address-based. An explicit confirmation or withdrawal always supersedes the old cache.
    """
    from homecare_facilities import RESIDENT_ON
    args = []
    personal = "(SELECT MAX(v.point_id) FROM visit_points v WHERE v.patient_id=p.patient_id)"
    join, latest, address, stay = "", personal, "p.address", "NULL"
    if day is not None:
        join = (" LEFT JOIN patient_residencies r ON r.patient_id=p.patient_id AND " + RESIDENT_ON
                + " LEFT JOIN facilities f USING(facility_id)")
        args.extend([day, day])
        shared = "(SELECT MAX(v.point_id) FROM visit_points v WHERE v.facility_id=r.facility_id)"
        latest = f"CASE WHEN r.facility_id IS NULL THEN {personal} ELSE {shared} END"
        address = "CASE WHEN r.facility_id IS NULL THEN p.address WHEN f.active=1 THEN f.address END"
        stay = "r.residency_id"
    where = " WHERE p.status='active'" if active_only else " WHERE 1"
    if patient_id is not None:
        where += " AND p.patient_id=?"
        args.append(patient_id)
    for row in db.execute(
            f"SELECT p.patient_id,{address} AS address,{stay} AS stay,q.point_id,q.purpose,q.outdated,"
            "q.lon,q.lat,q.address_sha256,l.address_sha256 AS legacy_address,l.lon AS legacy_lon,"
            "l.lat AS legacy_lat,l.located_at FROM patients p" + join +
            " LEFT JOIN patient_locations l ON l.patient_id=p.patient_id"
            f" LEFT JOIN visit_points q ON q.point_id={latest}"
            + where, args):
        if row["point_id"] is not None:
            point = confirmed_point(row["address"], row) if parking or row["purpose"] == "entrance" else None
            revision = [row["stay"], row["point_id"], row["outdated"]]
        else:
            point = None
            if row["stay"] is None and matches_address(row["address"], row["legacy_address"]):
                point = (row["legacy_lon"], row["legacy_lat"])
            revision = [row["stay"], None, row["located_at"] if point else None]
        yield row["patient_id"], point, revision


def patient_point(db, patient_id, *, day=None):
    """Resolve the address in the same snapshot as the saved point."""
    return next((point for _, point, _ in patient_points(db, patient_id=patient_id, day=day, parking=day is not None)), None)


def saved_points(db, addresses):
    """Read matching locations only for the selected patients, bounded for large facility rounds."""
    ids = list(addresses)
    for start in range(0, len(ids), 500):
        batch = ids[start:start + 500]
        for row in db.execute("SELECT patient_id,address_sha256,lon,lat,located_at FROM patient_locations "
                              f"WHERE patient_id IN ({','.join('?' * len(batch))})", batch):
            patient_id = row["patient_id"]
            point = cached_point(addresses[patient_id], row)
            if point is not None:
                yield patient_id, point, row["located_at"]
