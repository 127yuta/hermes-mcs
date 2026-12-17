"""台帳の現在の住所に対応する保存済みの位置だけを読み取る。外部検索はしない。"""
import hashlib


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
