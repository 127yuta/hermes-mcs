"""The visiting-clinic module's declaration: care-team roles, visit kinds and their completion scope (#2007).

Stage 1 ships the registration surface alone: the attending and deputy roles, the regular and house-call
visit kinds, and who may complete them. Records, documents, contacts and imports arrive with their own
issues (#2008, #2009, #2013, #2014); nothing here names another occupation, and the module has no tables yet.
"""
from __future__ import annotations

from homecare_modules import Module, Role

# The design table of docs/roadmap/occupation-module-designs.md fixed by the owner on 12/20: the attending and
# the deputy are clinic.attending / clinic.deputy, the regular visit is clinic.regular, the house call is
# clinic.house_call. No director role and no clinic.emergency kind are added from the older survey examples.
MODULE = Module(
    "clinic", "訪問診療",
    shared_qualifications=("core.physician", "core.nurse"),
    roles={"clinic.attending": Role("主治医", ("core.physician",)),
           "clinic.deputy": Role("代医", ("core.physician",))},
    visit_kinds={"clinic.regular": "定期診療", "clinic.house_call": "往診"},
    regular_kinds=("clinic.regular",), urgent_kinds=("clinic.house_call",),
    done_requires={"clinic.regular": ("core.physician",), "clinic.house_call": ("core.physician",)},
    done_roles={"clinic.regular": ("clinic.attending", "clinic.deputy"),
                "clinic.house_call": ("clinic.attending", "clinic.deputy")})
