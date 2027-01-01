"""Wire the shipped occupations' local-chat handlers at the HTTP boundary, outside the ledger."""
import local_chat_pharmacy_read as pharmacy

# Binary posts bypass JSON parsing. Every handler must check the session and its own CSRF content type.
_RAW_POSTS = {pharmacy.ROUTE: pharmacy.scan}
_SIGNED_OUT = (pharmacy.signed_out,)


def raw_post(route):
    """Return the handler only for an exact binary upload route."""
    return _RAW_POSTS.get(route)


def signed_out(staff_id):
    """Discard any staff-bound state held by the HTTP adapters."""
    for discard in _SIGNED_OUT:
        discard(staff_id)


def evidence(registry):
    """The public patient-evidence search has one owner. Check it is enabled before any read."""
    registry.module(pharmacy.MODULE)
    return pharmacy.EVIDENCE
