"""Lightweight unanswered-detection declarations owned by home-care occupations (#1974).

One occupation's declaration names the two independent judgment shapes — requests
addressed TO the own office without a recorded response, and inquiries the own office
posted TO another profession without a recorded reply — with every display and matching
value the detection, the re-evaluation and the notification surfaces compare against.
Detection, resolution and display must all read the same declaration; nothing in the
detectors, the signal store or the notification text may carry its own copy.

The declaration values are deliberately inert data plus at most one inquiry predicate
function owned by the detector module: importing a declaration never imports the
occupation's API, routes, screens or ledger code.  The occupation module points at the
same value in its own declaration.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class UnansweredRequestSpec:
    """Detection of requests addressed to this occupation of the own office.

    ``signal_type`` is the stored signal type key — it never changes once rows exist,
    because re-evaluation and the external output key on it. ``occupation`` is the role
    display inside the detection note. ``label`` is the staff-facing signal display of
    every surface. The target words that count as 'addressed to us' are NOT fixed here:
    they follow the office's own resolved professions through addressee.own_target_words,
    so a clinic composition never inherits a pharmacy's words.
    """
    signal_type: str
    occupation: str
    label: str

    def __post_init__(self):
        if (not isinstance(self.signal_type, str) or not self.signal_type.strip()
                or not isinstance(self.occupation, str) or not self.occupation.strip()
                or not isinstance(self.label, str) or not self.label.strip()):
            raise ValueError("malformed unanswered request spec")


@dataclass(frozen=True)
class UnansweredInquirySpec:
    """Detection of inquiries the own office posted to another profession.

    ``sender`` names the own office in the note; ``addressee`` is the single profession
    element whose later post counts as a reply; ``targets`` is the whole-target value set
    a request's ``to`` must equal exactly — substring or content-word guessing is not a
    target. ``inquiry`` names how one request is judged this occupation's inquiry kind: either
    a key of the detector module's shared INQUIRY_KINDS registry (the normal form, keeping
    the declaration behavior-free data) or — for composition-time injection — the predicate
    itself, called with the action, evidence quote and medicine names.
    """
    signal_type: str
    sender: str
    addressee: str
    targets: frozenset
    label: str
    inquiry: object = None

    def __post_init__(self):
        if (not isinstance(self.signal_type, str) or not self.signal_type.strip()
                or not isinstance(self.sender, str) or not self.sender.strip()
                or not isinstance(self.addressee, str) or not self.addressee.strip()
                or not isinstance(self.targets, frozenset) or not self.targets
                or any(not isinstance(t, str) or not t.strip() for t in self.targets)
                or not isinstance(self.label, str) or not self.label.strip()
                or self.inquiry is not None and not callable(self.inquiry)
                and not (isinstance(self.inquiry, str) and self.inquiry.strip())):
            raise ValueError("malformed unanswered inquiry spec")


@dataclass(frozen=True)
class UnansweredModule:
    """One occupation's unanswered detection declarations.

    ``request`` and ``inquiry`` are independent: an occupation may listen for requests
    addressed to it without posting inquiries of its own, or the reverse. Signal types
    must not repeat inside one module.
    """
    owner: str
    request: UnansweredRequestSpec | None = None
    inquiry: UnansweredInquirySpec | None = None

    def __post_init__(self):
        if (not isinstance(self.owner, str) or not self.owner.strip()
                or self.request is not None and not isinstance(self.request, UnansweredRequestSpec)
                or self.inquiry is not None and not isinstance(self.inquiry, UnansweredInquirySpec)
                or self.request is None and self.inquiry is None):
            raise ValueError("malformed unanswered module")
        types = [spec.signal_type for spec in (self.request, self.inquiry) if spec is not None]
        if len(set(types)) != len(types):
            raise ValueError("malformed unanswered module")


def validate_modules(modules):
    """Return ``modules`` as a tuple after shape validation, raising ValueError otherwise."""
    if not isinstance(modules, (tuple, list)):
        raise ValueError("malformed unanswered modules")
    modules = tuple(modules)
    seen = set()
    for module in modules:
        if not isinstance(module, UnansweredModule):
            raise ValueError("malformed unanswered modules")
        for spec in (module.request, module.inquiry):
            if spec is None:
                continue
            if spec.signal_type in seen:
                raise ValueError("unanswered_signal_type_duplicate")
            seen.add(spec.signal_type)
    return modules


def by_signal_type(modules):
    """Map every declared signal type to its (module, spec, kind) for re-evaluation and display."""
    out = {}
    for module in validate_modules(modules):
        for kind, spec in (("request", module.request), ("inquiry", module.inquiry)):
            if spec is not None:
                out[spec.signal_type] = (module, spec, kind)
    return out
