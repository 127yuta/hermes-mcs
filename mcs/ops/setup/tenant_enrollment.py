"""Coordinate the first device registration with each database's existing writer."""
from __future__ import annotations

from contextlib import ExitStack, closing
import os
from pathlib import Path
import secrets
import sqlite3

import mcs_tenant
import tenant_database
import tenant_record
from tenant_record import INVALID, NAME, PENDING, TenantError, login_digest


def _bind_existing(root, record, sources, stack):
    """Each database owns its writer. Check both under reservation before marking either."""
    databases = {}
    if "ledger" in sources:
        import ledger
        databases["ledger"] = stack.enter_context(ledger.enrollment_writer(root, record))
    if "homecare" in sources:
        import homecare_store
        databases["homecare"] = stack.enter_context(closing(homecare_store.connect(
            sources["homecare"], (), migrate=False, existing_only=True, timeout=1, enrollment=record)))
    for kind, db in databases.items():
        tenant_database.bind(db, kind, record["tenant_id"])
    for db in databases.values():
        db.commit()


def enroll(root, cfg):
    """Publish once under the setup lock. A partial setup can resume only with the identical account."""
    root = Path(root)
    existing = tenant_record.read(root / NAME)
    pending = tenant_record.read(root / PENDING)
    if existing:
        tenant_record.check_device(root, existing)
        mcs_tenant.validate_registration(existing, cfg)
        if pending is not None:
            if pending != existing:
                raise TenantError(INVALID)
            mcs_tenant.finish_registration(root)
        return
    if not pending:
        tenant_record.check_device(root, None)
        ident = secrets.token_hex(16)
        pending = {"schema_version": 1, "profession": "pharmacy", "tenant_id": ident,
                   "login_sha256": login_digest(cfg.get("mcs_login_id"), ident), "account_id": mcs_tenant.configured_account(cfg)}
    mcs_tenant.validate_registration(pending, cfg)
    try:
        with mcs_tenant.registration_lock(root), ExitStack() as stack:
            sources = mcs_tenant.registration_sources(root, pending)
            if not os.path.lexists(root / PENDING):
                tenant_record.save(root / PENDING, pending, new=True)
            tenant_record.check_device(root, pending, reserve=True)
            _bind_existing(root, pending, sources, stack)
            tenant_record.save(root / NAME, pending, new=True)
            mcs_tenant.finish_registration(root)
    except TenantError:
        raise
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as error:
        raise mcs_tenant.registration_error(error) from None
