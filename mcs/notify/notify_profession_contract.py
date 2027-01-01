"""Lightweight notification-profession declarations owned by home-care occupations (#2001).

The notification surfaces — morning brief, periodic summary, digest and assignment — must
not carry a pharmacy-shaped copy of the office's profession. One occupation's declaration
names the qualification behind the unassigned-patient office default and the display of the
profession's clinical bucket and request-addressee lines, so every surface compares the same
values. The declaration is inert data: importing it never imports the occupation's API,
routes, screens or ledger code, and the occupation module points at the same value.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class NotifyProfession:
    """One occupation's notification displays and assignment default.

    ``office_default_qualification`` is the qualification code whose active holders count as
    'everyone responsible' for a patient with no care-team rows at all. ``None`` declares that
    this occupation never widens an unassigned patient to a default — the unassigned stay
    visibly unassigned rather than being silently routed. ``clinical_icon``/``clinical_label``/
    ``clinical_full`` are the display of the office-profession clinical bucket in the morning
    brief, the periodic summary and the digest. ``request_addressee`` is the role display of
    'addressed to us' request lines (薬剤師宛 for the pharmacy).
    """
    owner: str
    office_default_qualification: str | None
    clinical_icon: str
    clinical_label: str
    clinical_full: str
    request_addressee: str

    def __post_init__(self):
        if (not isinstance(self.owner, str) or not self.owner.strip()
                or self.office_default_qualification is not None
                and (not isinstance(self.office_default_qualification, str)
                     or not self.office_default_qualification.strip())
                or not isinstance(self.clinical_icon, str) or not self.clinical_icon
                or not isinstance(self.clinical_label, str) or not self.clinical_label.strip()
                or not isinstance(self.clinical_full, str) or not self.clinical_full.strip()
                or not isinstance(self.request_addressee, str) or not self.request_addressee.strip()):
            raise ValueError("malformed notify profession")


def validate_modules(modules):
    """Return ``modules`` as a tuple after shape validation, raising ValueError otherwise."""
    if not isinstance(modules, (tuple, list)):
        raise ValueError("malformed notify professions")
    modules = tuple(modules)
    if any(not isinstance(module, NotifyProfession) for module in modules):
        raise ValueError("malformed notify professions")
    if len({module.owner for module in modules}) != len(modules):
        raise ValueError("malformed notify professions")
    return modules
