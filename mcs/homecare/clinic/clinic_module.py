"""The visiting-clinic module's declaration: care-team roles, visit kinds and their completion scope (#2007).

Stage 1 ships the registration surface alone: the attending and deputy roles, the regular and house-call
visit kinds, and who may complete them. Records, documents, contacts and imports arrive with their own
issues (#2008, #2009, #2013, #2014); nothing here names another occupation, and the module has no tables yet.
"""
from __future__ import annotations

from pathlib import Path

import clinic_api
import clinic_orders
import clinic_tables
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
                "clinic.house_call": ("clinic.attending", "clinic.deputy")},
    # #2008: the monthly counting counts regular visits alone — a house call, a phone-only response or
    # a companion never raises the regular count. The on-call duty is a schedule event the member can
    # still leave for a visit from, so it is not in unavailable_events. The check rule labels the
    # cadence-deviation findings; there is no fixed twice-a-month rule and no billing judgment.
    visit_counting={"clinic.monthly": ("clinic.regular",)},
    event_kinds={"clinic.oncall": "オンコール当番"},
    check_rules={"clinic_monthly_visits": "月の診療回数の確認", "clinic_order_expiring": "指示書の期限の確認"},
    outlook_kinds={"clinic.order_expiry": "指示書の期限"},
    # #2009: the house-call request is the module's first table, a mutable root audited per write.
    tables=clinic_tables.TABLES,
    migrations=Path(__file__).resolve().parent / "migrations",
    transitions={"clinic.request": {"matching": frozenset({"triage", "withdrawn"}),
                                    "triage": frozenset({"callback", "phone_done", "dispatch", "withdrawn"}),
                                    "callback": frozenset({"phone_done", "dispatch", "withdrawn"}),
                                    "phone_done": frozenset(), "dispatch": frozenset(), "withdrawn": frozenset()}},
    audit_nouns={"clinic.request": "往診の要請", "clinic.order": "指示書の版", "clinic.notice": "指示の連絡"},
    communication_subjects={"clinic.order": "指示書"},
    errors=frozenset({"state_conflict"}),
    code_labels={"clinic.request.state": {"matching": "照合待ち", "triage": "医師確認待ち", "callback": "折り返し待ち",
                                          "phone_done": "電話完結", "dispatch": "往診へ", "withdrawn": "取下げ"},
                 "clinic.order.kind": clinic_orders.KINDS},
    api=clinic_api)
