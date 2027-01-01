"""The rooms a sender may use for one patient, with the reason a room cannot be used (#726).

The v1.6.0 scope is the verification of MCS rooms as send destinations: no new consent text,
no recipient collection, no test transmission. A sender (#674, #677) reads the answer here and
nothing else, binds the generation to the draft it composes, and re-checks the generation just
before sending. An unlink or a re-join bumps the generation, so a stale draft never goes out.
Rooms are per-patient rows: withdrawing one patient's room never confirms nor revokes another's."""
import patient_channels

import homecare_links as links

REASONS = ("unconfirmed", "inactive", "disputed", "unverifiable")


def sendable_rooms(db, patient_id, *, rooms, allowed=None):
    """Per reserved room of the patient: whether it may be sent to now, and why not.

    ``rooms`` is the current MCS witness (the same rows patient_channels reads); a room that
    cannot be observed at answer time is unverifiable rather than absent. The answer binds the
    patient's link generation: the caller stores it with anything it composes and passes it to
    ``require_fresh`` at the moment of sending."""
    generation = links.history_heads(db, patient_id=patient_id).get(patient_id, 0)
    reserved = links.reserved_rows(db, patient_id=patient_id)
    if not reserved:
        return {"generation": generation, "rooms": []}
    confirmed = links.confirmed_sources(db, patient_id=patient_id, rooms=rooms)
    observed = {row["project_id"]: row for row in rooms}
    held, review = links.ledger_holds(db, rooms)
    # 異動や種別の食い違いなど、カルテの対応づけから分かる不可用も同じ決定で覆う
    held = held | review | links.unavailable_sources(db, rooms=rooms, allowed=allowed, decisions=reserved)
    out = []
    for row in reserved:
        project = row["project_id"]
        reasons = []
        witness = observed.get(project)
        if witness is None:
            reasons.append("unverifiable")
        elif patient_channels.inactive(witness):
            reasons.append("inactive")
        if project in held or project in review:
            reasons.append("disputed")
        if (patient_id, project) not in confirmed:
            # No active staff confirmation covers this exact pair: either a sibling inherited
            # through a channel, or the correspondence drifted after the confirmation.
            reasons.append("unconfirmed")
        out.append({"project_id": project, "kind": row["kind"], "sendable": not reasons,
                    "reasons": sorted(reasons, key=REASONS.index)})
    return {"generation": generation, "rooms": out}


def require_fresh(db, patient_id, generation):
    """The re-check just before sending: any link or unlink since the answer fails the draft."""
    links.check_history(db, patient_id, generation)
