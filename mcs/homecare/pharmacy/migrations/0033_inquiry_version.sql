-- Earlier reflections have no verifiable version.
ALTER TABLE pharmacy_inquiries ADD COLUMN reflected_version INTEGER CHECK (reflected_version > 0);
