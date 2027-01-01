"""The occupation modules bundled with this code, in declaration order.

This is the one list every consumer derives from: ``homecare_catalog`` builds the runtime
registry from it, ``homecare_backup_tables`` composes the backup inventory from it, and the
release checks parse it statically at each compared tag. It is pure data on purpose — importing
it must never pull a module's code in — so the updater, the health check and the static analysis
of another version's tree can all read the same answer. Adding an occupation module means adding
its package and its line here, never editing the distribution or backup scripts.
"""
from __future__ import annotations

SHIPPED = ("pharmacy", "clinic")
