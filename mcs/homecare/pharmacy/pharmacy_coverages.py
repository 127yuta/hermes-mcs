"""薬局の経路と文書が使う、患者の保険の別の入口。本体と保存先は core の homecare_coverages（#1186）。"""
from __future__ import annotations

import homecare_coverages
from homecare_coverages import CARE_LEVELS, KINDS, METHODS, coverage, for_patient, on_day, on_day_of

__all__ = ["CARE_LEVELS", "KINDS", "METHODS", "coverage", "create", "for_patient", "on_day", "on_day_of", "update"]

_AUDIT_KIND = "pharmacy.coverage"


def create(db, values, *, actor):
    """Register one coverage period, audited as the pharmacy's."""
    return homecare_coverages.create(db, values, actor=actor, audit_kind=_AUDIT_KIND)


def update(db, coverage_id, values, *, expected_version, actor):
    """Correct one coverage period, audited as the pharmacy's."""
    return homecare_coverages.update(db, coverage_id, values, expected_version=expected_version, actor=actor,
                                     audit_kind=_AUDIT_KIND)
