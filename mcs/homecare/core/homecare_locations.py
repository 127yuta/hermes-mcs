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


def patient_point(db, patient_id):
    """Read the patient's current address and its cached coordinates in the same snapshot."""
    row = db.execute("SELECT p.address,l.address_sha256,l.lon,l.lat FROM patients p "
                     "JOIN patient_locations l USING(patient_id) WHERE p.patient_id=?", (patient_id,)).fetchone()
    return cached_point(row["address"], row) if row is not None else None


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
