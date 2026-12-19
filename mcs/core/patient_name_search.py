"""Patient directory search and link suggestions, independent of clinical interpretation."""
from mcs_util import search_fold

_KATAKANA = {code: code + 0x60 for code in range(0x3041, 0x3097)}


def patient_name_key(text):
    """Match kana in patient names across directories without folding kana in posts."""
    folded = search_fold(text)
    return None if folded is None else folded.translate(_KATAKANA)


def matches_identity(terms, names, ids, *, partial_id=False):
    """Match all terms against the names and IDs visible in one directory entry."""
    keys = [patient_name_key(name) or "" for name in names]
    numbers = {str(value) for value in ids if value is not None}
    return all(any(term in key for key in keys) or term in numbers
               or (partial_id and any(term in number for number in numbers)) for term in terms)


def matches_patient(row, terms, *, project_id=None, project_ids=(), aliases=(), partial_id=False):
    """Search a care-board entry. Pickers and direct lookups keep exact ID matching."""
    if not terms:
        return True
    name = row["name"] + " " + (row["kana"] or "")
    return matches_identity(terms, (name, *aliases), (row["patient_id"], project_id, *project_ids), partial_id=partial_id)
