-- Deliveries from the pharmacy to the patient's side (#438): one header per run and one line per
-- instruction line it carries. Returns, removals and collections at the home are NOT deliveries.
-- Rows are versioned; every transition is audited. Lines are the fact of what the run carries:
-- correcting one line never rewrites another, and nothing is silently recalculated.
CREATE TABLE pharmacy_deliveries (
  delivery_id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  order_id INTEGER NOT NULL REFERENCES pharmacy_dispensing_orders(order_id),
  order_version INTEGER NOT NULL CHECK(order_version>0),
  visit_id INTEGER REFERENCES visits(visit_id),
  kind TEXT NOT NULL CHECK(kind IN ('regular','extraordinary','partial')),
  state TEXT NOT NULL CHECK(state IN ('preparing','ready','out_for_delivery','delivered','confirmed','failed','returned','cancelled')),
  planned_on TEXT CHECK(planned_on IS NULL OR date(planned_on) IS planned_on),
  time_band TEXT CHECK(time_band IS NULL OR length(time_band)<=40),
  assignee INTEGER REFERENCES staff(staff_id),
  method TEXT CHECK(method IS NULL OR length(method)<=100),
  recipient_kind TEXT CHECK(recipient_kind IS NULL OR recipient_kind IN ('self','family','facility_staff','other')),
  recipient_name TEXT CHECK(recipient_name IS NULL OR length(recipient_name)<=100),
  recipient_note TEXT CHECK(recipient_note IS NULL OR length(recipient_note)<=200),
  delivered_at REAL, delivered_by INTEGER REFERENCES staff(staff_id),
  confirmed_at REAL, confirmed_by INTEGER REFERENCES staff(staff_id),
  failure_reason TEXT CHECK(failure_reason IS NULL OR length(failure_reason)<=200),
  redelivers INTEGER REFERENCES pharmacy_deliveries(delivery_id),
  version INTEGER NOT NULL DEFAULT 1,
  created_by INTEGER NOT NULL REFERENCES staff(staff_id),
  created_at REAL NOT NULL, updated_at REAL NOT NULL,
  CHECK ((delivered_at IS NULL)=(delivered_by IS NULL)),
  CHECK ((confirmed_at IS NULL)=(confirmed_by IS NULL)),
  CHECK (confirmed_at IS NULL OR delivered_at IS NOT NULL),
  CHECK (state!='confirmed' OR confirmed_at IS NOT NULL),
  CHECK (state NOT IN ('delivered') OR delivered_at IS NOT NULL),
  CHECK (state NOT IN ('failed','returned') OR failure_reason IS NOT NULL)
);
CREATE INDEX pharmacy_deliveries_order ON pharmacy_deliveries(order_id) ;
CREATE INDEX pharmacy_deliveries_patient ON pharmacy_deliveries(patient_id,planned_on);
CREATE TABLE pharmacy_delivery_lines (
  delivery_id INTEGER NOT NULL REFERENCES pharmacy_deliveries(delivery_id),
  line_key TEXT NOT NULL CHECK(length(line_key)<=40),
  unit TEXT NOT NULL CHECK(length(unit)<=20),
  quantity INTEGER NOT NULL CHECK(quantity>0),
  total INTEGER CHECK(total IS NULL OR total>=quantity),
  PRIMARY KEY (delivery_id, line_key)
);
CREATE TRIGGER pharmacy_delivery_lines_immutable_update BEFORE UPDATE ON pharmacy_delivery_lines
BEGIN SELECT RAISE(ABORT,'append_only'); END;
CREATE TRIGGER pharmacy_delivery_lines_immutable_delete BEFORE DELETE ON pharmacy_delivery_lines
BEGIN SELECT RAISE(ABORT,'append_only'); END;
