-- Confirmed positions are separate from address-search caches (which are only candidates).
CREATE TABLE visit_points (
  point_id INTEGER PRIMARY KEY,
  patient_id INTEGER REFERENCES patients(patient_id),
  facility_id INTEGER REFERENCES facilities(facility_id),
  address_sha256 TEXT NOT NULL CHECK(length(address_sha256)=64),
  purpose TEXT NOT NULL CHECK(purpose IN ('entrance','parking','withdrawn')),
  lon REAL,
  lat REAL,
  walk_minutes INTEGER NOT NULL CHECK(walk_minutes BETWEEN 0 AND 60),
  source TEXT NOT NULL CHECK(source IN ('manual','region','legacy')),
  edition TEXT,
  confirmed_by INTEGER NOT NULL REFERENCES staff(staff_id),
  confirmed_at REAL NOT NULL,
  outdated INTEGER NOT NULL DEFAULT 0 CHECK(outdated IN (0,1)),
  CHECK ((patient_id IS NULL) != (facility_id IS NULL)),
  CHECK ((purpose='withdrawn' AND lon IS NULL AND lat IS NULL) OR
         (purpose!='withdrawn' AND lon IS NOT NULL AND lat IS NOT NULL
          AND lon BETWEEN 122 AND 154 AND lat BETWEEN 20 AND 46))
);
CREATE INDEX visit_points_patient ON visit_points(patient_id, point_id DESC);
CREATE INDEX visit_points_facility ON visit_points(facility_id, point_id DESC);
CREATE TRIGGER visit_points_no_delete BEFORE DELETE ON visit_points
BEGIN
  SELECT RAISE(ABORT,'immutable_visit_point');
END;
CREATE TRIGGER visit_points_no_edit BEFORE UPDATE ON visit_points
WHEN OLD.outdated!=0 OR NEW.outdated!=1 OR NEW.point_id IS NOT OLD.point_id
  OR NEW.patient_id IS NOT OLD.patient_id OR NEW.facility_id IS NOT OLD.facility_id
  OR NEW.address_sha256 IS NOT OLD.address_sha256 OR NEW.purpose IS NOT OLD.purpose
  OR NEW.lon IS NOT OLD.lon OR NEW.lat IS NOT OLD.lat OR NEW.walk_minutes IS NOT OLD.walk_minutes
  OR NEW.source IS NOT OLD.source OR NEW.edition IS NOT OLD.edition
  OR NEW.confirmed_by IS NOT OLD.confirmed_by OR NEW.confirmed_at IS NOT OLD.confirmed_at
BEGIN
  SELECT RAISE(ABORT,'immutable_visit_point');
END;
-- Changing an address back does not silently reinstate the earlier entrance or parking spot.
CREATE TRIGGER visit_point_patient_moved AFTER UPDATE OF address ON patients
WHEN NEW.address IS NOT OLD.address
BEGIN
  UPDATE visit_points SET outdated=1 WHERE patient_id=NEW.patient_id AND outdated=0;
END;
CREATE TRIGGER visit_point_facility_moved AFTER UPDATE OF address ON facilities
WHEN NEW.address IS NOT OLD.address
BEGIN
  UPDATE visit_points SET outdated=1 WHERE facility_id=NEW.facility_id AND outdated=0;
END;
