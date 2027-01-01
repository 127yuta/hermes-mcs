"""The visiting-clinic module's table declarations: the house-call requests of #2009."""
from __future__ import annotations

from homecare_schema_contract import MUTABLE_ROOT, Table

TABLES = {
    "clinic_requests": Table(MUTABLE_ROOT, audit="audited as clinic.request.* through the writing staff member"),
}

# The tables a backup inventory counts (homecare_backup_tables), with the introducing migration.
BACKUP_TABLES = {
    "clinic_requests": 1,
}
