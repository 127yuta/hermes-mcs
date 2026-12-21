"""Aggregate the office counts the shipped modules contribute, without returning identities (#1025).

Each module declares its part through ``Module.statistics`` (see homecare_modules). The core only gathers them:
every shipped module's part is asked, enabled or not, because each reads its own tables and the counts have always
followed which tables the ledger holds.
"""
import sqlite3


def _parts(registry, name):
    return [part for module in registry.bundled
            if (part := getattr(module.statistics, name, None)) is not None]


def merge(target, extra, where):
    """Add a module's keys to ``target``; a key already present (the core's or another module's) is refused."""
    clash = set(target) & set(extra)
    if clash:
        raise ValueError(f"a module repeats a statistics key in {where}: {', '.join(sorted(clash))}")
    target.update(extra)
    return target


def office_labels(registry):
    """The section labels the modules give the office counts screen."""
    labels = {}
    for part in _parts(registry, "LABELS"):
        merge(labels, part, "labels")
    return labels


def _missing_table(exc):
    """Only an absent table means an older ledger; a lock, corruption or a schema mismatch is a read failure."""
    return isinstance(exc, sqlite3.OperationalError) and "no such table" in str(exc)


def office_counts(db, registry):
    """The modules' office counts; a module whose tables are missing adds nothing, so an older ledger keeps them
    distinct from observed zeros.

    Any other read failure names the module under the reserved ``unavailable_modules`` key (a list of
    ``{"module", "label"}``), so a broken read never looks like a module whose items are merely absent (#1221)."""
    out = {}
    failed = []
    for module in registry.bundled:
        collect = getattr(module.statistics, "office_counts", None)
        if collect is None:
            continue
        try:
            found = collect(db)
        except sqlite3.Error as exc:
            if _missing_table(exc):
                continue
            failed.append({"module": module.name, "label": module.label or module.name})
            continue
        merge(out, found, "office counts")
    if failed:
        merge(out, {"unavailable_modules": failed}, "office counts")
    return out
