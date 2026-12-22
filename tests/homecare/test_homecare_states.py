"""Every pair of states of the registered records: only the listed changes are allowed (#934)."""
import itertools

import pytest

import homecare_states as states
import homecare_suggestions as suggestions

ALLOWED = {("suggestion", "pending", "adopted"), ("suggestion", "pending", "rejected"),
           ("prescription", "effective", "voided"), ("prescription", "voided", "effective")}


@pytest.mark.parametrize("entity", sorted(states.TRANSITIONS))
def test_only_the_listed_changes_are_allowed(entity):
    names = (*states.TRANSITIONS[entity], "unknown")
    for current, target in itertools.product(names, names):
        assert states.allows(entity, current, target) is ((entity, current, target) in ALLOWED), (current, target)


def test_the_registry_names_the_suggestion_states_the_screen_shows():
    assert set(states.TRANSITIONS["suggestion"]) == set(suggestions.STATUSES)
