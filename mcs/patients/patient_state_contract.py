"""Lightweight patient-state report declarations owned by home-care occupations.

This module deliberately has no home-care import.  Patient aggregation, notification and
extraction can receive these small values without loading a module's routes, screens or
ledger code; the occupation module points at the same value in its own declaration.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re

_OWNER = re.compile(r"^[a-z][a-z0-9]{1,30}$")
_KEY = re.compile(r"^[a-z][a-z0-9_]{1,62}$")


@dataclass(frozen=True)
class PatientStateItem:
    """One source-grounded report attribute an occupation adopts.

    ``key`` is the extraction detail key. ``label`` is the staff-facing display label;
    extraction keys stay stable and are never translated. ``limit`` is an optional cap for
    this item inside one patient aggregation. ``None`` keeps the module's whole-report cap only.
    """
    key: str
    label: str
    limit: int | None = None

    def __post_init__(self):
        if (not isinstance(self.key, str) or not _KEY.fullmatch(self.key)
                or not isinstance(self.label, str) or not self.label.strip()
                or self.limit is not None and (type(self.limit) is not int or self.limit < 1)):
            raise ValueError("malformed patient state item")

    def definition(self):
        out = {"key": self.key, "label": self.label}
        if self.limit is not None:
            out["limit"] = self.limit
        return out


@dataclass(frozen=True)
class PatientStateModule:
    """The report items one occupation adopts from source-bound patient context.

    ``limit`` caps the module's retained rows in a rollup. Item keys may repeat in another
    occupation; the owner is part of the row identity. They may not repeat inside one module.
    """
    owner: str
    label: str
    items: tuple[PatientStateItem, ...]
    limit: int = 100

    def __post_init__(self):
        if (not isinstance(self.owner, str) or not _OWNER.fullmatch(self.owner)
                or not isinstance(self.label, str) or not self.label.strip()
                or not isinstance(self.items, tuple) or not self.items
                or any(not isinstance(item, PatientStateItem) for item in self.items)
                or len({item.key for item in self.items}) != len(self.items)
                or type(self.limit) is not int or self.limit < 1):
            raise ValueError("malformed patient state module")

    @property
    def keys(self):
        return frozenset(item.key for item in self.items)

    def item(self, key):
        return next((item for item in self.items if item.key == key), None)

    def definition(self):
        return {"owner": self.owner, "label": self.label, "limit": self.limit,
                "items": [item.definition() for item in self.items]}


def validate_modules(modules):
    """Return ``modules`` as a tuple after owner/shape validation, or raise ValueError."""
    if not isinstance(modules, (tuple, list)):
        raise ValueError("patient_state_modules_invalid")
    modules = tuple(modules)
    if any(not isinstance(module, PatientStateModule) for module in modules):
        raise ValueError("patient_state_modules_invalid")
    owners = [module.owner for module in modules]
    if len(set(owners)) != len(owners):
        raise ValueError("patient_state_module_owner_duplicate")
    return modules


def definitions(modules):
    """JSON-stable lightweight definitions, in declaration order."""
    return [module.definition() for module in validate_modules(modules)]


def signature(modules):
    """A stable identity of the exact declarations, for cache/context invalidation."""
    payload = json.dumps(definitions(modules), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def frozen(definition):
    """Rebuild one module from its JSON-stable definition, or None when it is malformed."""
    try:
        if not isinstance(definition, dict) or set(definition) - {"owner", "label", "items", "limit"}:
            return None
        items = definition.get("items")
        if not isinstance(items, list):
            return None
        if any(not isinstance(item, dict) or set(item) - {"key", "label", "limit"} for item in items):
            return None
        return PatientStateModule(definition.get("owner"), definition.get("label"),
            tuple(PatientStateItem(item.get("key"), item.get("label"), item.get("limit"))
                  for item in items), definition.get("limit", 100))
    except (TypeError, ValueError):
        return None


def frozen_modules(value):
    """Rebuild a tuple of modules from JSON-stable definitions, or raise for malformed input."""
    if not isinstance(value, list):
        raise ValueError("patient_state_modules_invalid")
    modules = tuple(frozen(item) for item in value)
    if any(module is None for module in modules):
        raise ValueError("patient_state_modules_invalid")
    return validate_modules(modules)
