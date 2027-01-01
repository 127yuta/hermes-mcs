"""Own-office request-target words and parameterized SQL fragments."""
from __future__ import annotations

from dataclasses import dataclass

import request_vocabulary
import self_identity
from message_observations import get_message_metadata
from self_identity import self_sets


# Own-office target words live in the shared request-addressee vocabulary (#1193);
# the table reproduces this mapping exactly, including key order.
PROFESSION_TARGET_WORDS = request_vocabulary.target_word_table()
DEFAULT_PROFESSION = "薬剤師"


@dataclass(frozen=True)
class TargetWords:
    """Role/facility substrings and exact configured request-target spellings."""

    role_words: tuple[str, ...]
    exact_targets: tuple[str, ...]


@dataclass(frozen=True)
class TargetSQL:
    """A parenthesized SQL predicate and the parameters in textual order."""

    sql: str
    params: tuple[str, ...]


def own_target_words(sig_cfg, db) -> TargetWords:
    """Resolve target words for the configured/fetched professions.

    ``signals.request_targets`` keeps its existing exact-match meaning;
    profession words keep the existing substring-match meaning. A profession
    selects the words of every table key it contains (管理薬剤師 → 薬剤師).
    Professions outside the table add nothing. When none is in the table the
    pharmacist words stay the default unless the operator configured a non-empty
    ``signals.self_professions`` — so a pharmacy keeps the former PHARM_TARGET_SQL
    whatever specialist names its fetched profile lists or whether the list is empty
    or unset, while an explicit clinic or care-manager composition never inherits them.
    """
    _orgs, professions, exact = self_sets(sig_cfg, db)
    keys = [key for key in PROFESSION_TARGET_WORDS
            if any(key in profession for profession in professions)]
    if not keys:
        # The pharmacist default belongs to a pharmacy that never stated a composition.
        # An operator's explicit NON-EMPTY list unknown to the table is a deliberate
        # composition statement: a clinic or care-manager office must not silently inherit
        # the pharmacist words. An explicit EMPTY list states no self profession, which is
        # indistinguishable from unstated for target matching — the office has no profession
        # whose words could apply — so it keeps the historical substitution exactly like an
        # unset or unfetched one, and existing pharmacy candidates do not change. A fetched
        # profile keeps the substitution for the same reason.
        explicit = (isinstance(sig_cfg, dict) and isinstance(sig_cfg.get("self_professions"), list)
                    and any(isinstance(x, str) and x for x in sig_cfg["self_professions"]))
        if not explicit:
            keys = [DEFAULT_PROFESSION]
    role = []
    for key in keys:
        for word in PROFESSION_TARGET_WORDS[key]:
            if word not in role:
                role.append(word)
    exact_words = []
    for word in exact:
        if word and word not in exact_words:
            exact_words.append(word)
    return TargetWords(tuple(role), tuple(exact_words))


def target_text_matches(text, words: TargetWords) -> bool:
    """Python-side equivalent of ``target_sql`` for already-extracted text."""
    if not isinstance(text, str) or not text:
        return False
    return (any(word in text for word in words.role_words)
            or text in words.exact_targets)


def target_sql(column_sql: str, words: TargetWords) -> TargetSQL:
    """Build a parameterized target predicate; values never enter SQL text."""
    clauses = []
    params = []
    for word in words.role_words:
        # instr() is a literal, case-sensitive substring test like
        # target_text_matches; LIKE would treat %/_ as wildcards.
        clauses.append(f"instr({column_sql}, ?) > 0")
        params.append(word)
    if words.exact_targets:
        marks = ",".join("?" for _ in words.exact_targets)
        clauses.append(f"{column_sql} IN ({marks})")
        params.extend(words.exact_targets)
    if not clauses:
        return TargetSQL("(0)", ())
    return TargetSQL("(" + " OR ".join(clauses) + ")", tuple(params))


_UNSET = object()


def mention_hit(metadata, *, user_ids=None, station_ids=None) -> bool | None:
    """Whether stored MCS mentions name any of the given user or station IDs.

    ``None`` for an ID set means that mention type is not asked; an empty set
    means it is asked but the own IDs are unknown, so such a mention stays
    undecided instead of counting as negative evidence. The result is
    ``None`` when mentions are unfetched/invalid, when no asked set is known,
    or when only undecided mentions remain.
    """
    mentions = metadata["mentions"]
    asked = {kind: ids for kind, ids in (("user", user_ids), ("station", station_ids))
             if ids is not None}
    if mentions is None or not any(asked.values()):
        return None
    undecided = False
    for m in mentions:
        ids = asked.get(m["type"])
        if ids is None:
            continue
        if m["id"] in ids:
            return True
        undecided = undecided or not ids
    return None if undecided else False


def addressed_to_us(db, message_id, *, metadata=None, self_id=_UNSET,
                    own_user_ids=None, station_ids=None) -> bool | None:
    """Whether MCS mentions address a post to the user or their own office.

    The own office is the user, the own-station roster and the own stations.
    ``False`` only when every relevant mention was decidable and none hit;
    ``None`` when mentions or the needed own identities are unknown.
    Keyword-only preloaded values keep callers that scan many rows from
    repeating identity and metadata reads.
    """
    if metadata is None:
        metadata = get_message_metadata(db, message_id)
    if self_id is _UNSET:
        self_id = self_identity.self_sender_id(db)
    if own_user_ids is None:
        own_user_ids = self_identity.own_sender_ids(db)
    if station_ids is None:
        station_ids = self_identity.own_station_ids(db)
    users = set(own_user_ids)
    if self_id is not None:
        users.add(self_id)
    return mention_hit(metadata, user_ids=frozenset(users),
                       station_ids=frozenset(station_ids))
