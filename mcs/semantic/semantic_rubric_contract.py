"""Lightweight semantic-rubric declarations owned by home-care occupations (#2002).

The canonical extraction of facts, evidence, negation, conditions, time points and
medication information is common to every occupation and stays in the shared pipeline.
What an occupation owns is its rubric: which categories are mandatory per chunk, how fact
kinds map to them, the claim sections and display labels of its summaries, and the
propositions that ask about requests directed at the occupation (the pharmacy's P08/P09).
The declaration is inert data: importing it never imports the occupation's API, routes,
screens or ledger code, and the occupation module points at the same value. The pharmacy
declaration reproduces the historical pharmacy rubric byte-identically, so stored analyses,
evaluation ids, fingerprints and external outputs never move.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SemanticRubric:
    """One occupation's rubric for the semantic pipeline.

    ``mandatory_categories`` are the categories extraction must close per chunk.
    ``kind_category`` maps every v2 fact kind to its category. ``claim_sections`` is the
    section enum of claim validation and ``section_labels``/``category_labels`` their
    display names. ``jev_propositions`` holds the occupation-directed proposition entries
    (``{pid: {"id", "label_ja", "instructions", "true", "false"}}``) — the questions that
    ask whether a post addresses or awaits this occupation. A proposition about a
    different occupation never enters through another module's declaration.
    """
    owner: str
    mandatory_categories: tuple
    kind_category: dict
    claim_sections: tuple
    section_labels: dict
    category_labels: dict
    jev_propositions: dict

    def __post_init__(self):
        if (not isinstance(self.owner, str) or not self.owner.strip()
                or not isinstance(self.mandatory_categories, tuple) or not self.mandatory_categories
                or any(not isinstance(c, str) or not c for c in self.mandatory_categories)
                or not isinstance(self.kind_category, dict)
                or any(not isinstance(k, str) or v not in self.mandatory_categories
                       for k, v in self.kind_category.items())
                or not isinstance(self.claim_sections, tuple) or not self.claim_sections
                or not isinstance(self.section_labels, dict) or not isinstance(self.category_labels, dict)
                or any(not isinstance(v, str) or not v for v in self.section_labels.values())
                or any(not isinstance(v, str) or not v for v in self.category_labels.values())
                or not isinstance(self.jev_propositions, dict)
                or any(not isinstance(entry, dict)
                       or entry.get("id") != pid
                       or any(not isinstance(entry.get(key), str) or not entry[key]
                              for key in ("label_ja", "instructions", "true", "false"))
                       for pid, entry in self.jev_propositions.items())):
            raise ValueError("malformed_semantic_rubric")


def validate_modules(modules):
    """Return ``modules`` as a tuple after shape validation, raising ValueError otherwise."""
    if not isinstance(modules, (tuple, list)):
        raise ValueError("malformed_semantic_rubric")
    modules = tuple(modules)
    if any(not isinstance(module, SemanticRubric) for module in modules):
        raise ValueError("malformed_semantic_rubric")
    if len({module.owner for module in modules}) != len(modules):
        raise ValueError("malformed_semantic_rubric")
    seen = set()
    for module in modules:
        overlap = seen & set(module.jev_propositions)
        if overlap:
            raise ValueError("semantic_rubric_proposition_duplicate")
        seen |= set(module.jev_propositions)
    return modules
