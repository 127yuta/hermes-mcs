"""同日の別受付の確認。表示した候補の上限とは独立に、同一取引で全競合を再照合する。"""
from __future__ import annotations

from dataclasses import dataclass
import re

from homecare_fields import InvalidFields
from mcs_values import payload_hash

OMITTED = object()
_REASONS = ("additional", "other_department", "distinct")


@dataclass(frozen=True)
class Choice:
    """One explicit decision for the entire registration, never a choice for an individual medicine."""

    reason: str
    review: str

    def __post_init__(self):
        if (self.reason not in _REASONS or not isinstance(self.review, str)
                or not re.fullmatch("[0-9a-f]{64}", self.review)):
            raise InvalidFields(["registration_choice"])


def choice(value) -> Choice | None:
    """Reject explicit nulls, extra fields and actions that do not register a prescription."""
    if value is OMITTED:
        return None
    if (not isinstance(value, dict) or set(value) != {"action", "reason", "review"}
            or value["action"] != "separate"):
        raise InvalidFields(["registration_choice"])
    return Choice(reason=value["reason"], review=value["review"])


def options(digest, result, *, patient, method, copy_version, previous_key):
    """Bind each alternative to all the evidence behind a single confirmation dialog."""
    conflicts = sorted(result["conflicts"], key=lambda item: item["id"])
    review = payload_hash({"operation": "prescription.create", "input": digest, "method": method,
                           "patient": patient, "copy_version": copy_version, "previous_key": previous_key,
                           "source_key": result["source_key"], "conflicts": conflicts})
    digests = {reason: payload_hash({"action": "separate", "reason": reason, "review": review})
               for reason in _REASONS}
    return {"count": len(conflicts), "review": review, "digests": digests}


def selected_digest(base, alternatives, selected: Choice | None):
    """Returning to an earlier draft cannot carry a decision over to a different candidate set."""
    if selected is None:
        return base
    if not alternatives or selected.review != alternatives["review"]:
        raise InvalidFields(["expected_digest"])
    return alternatives["digests"][selected.reason]
