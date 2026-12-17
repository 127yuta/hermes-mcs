"""Patient directory search and link suggestions, independent of clinical interpretation."""
from mcs_util import search_fold

_KATAKANA = {code: code + 0x60 for code in range(0x3041, 0x3097)}


def patient_name_key(text):
    """Match kana in patient names across directories without folding kana in posts."""
    folded = search_fold(text)
    return None if folded is None else folded.translate(_KATAKANA)


def matches_patient(row, terms, *, project_id=None, project_ids=()):
    """Match each term against a name, kana or a complete ID exposed by this view."""
    if not terms:
        return True
    key = patient_name_key(row["name"] + " " + (row["kana"] or ""))
    ids = {str(value) for value in (row["patient_id"], project_id, *project_ids) if value is not None}
    return all(term in key or term in ids for term in terms)
