"""A Jev model pin an earlier release fixed keeps naming the current fixed model."""
import pytest

import provider_settings
import semantic_candidate as candidate
import semantic_jev as jev
from semantic_policy import semantic_config

OWNERS = {"synthetic-anthropic": "anthropic", "synthetic-openai": "openai"}


def test_current_model_is_not_retired():
    assert jev.default_model() not in provider_settings.JEV_RETIRED_PINS


@pytest.mark.parametrize("pin", sorted(provider_settings.JEV_RETIRED_PINS) + [jev.default_model()])
def test_retired_or_current_pin_is_accepted(pin):
    common, providers = provider_settings.split_legacy(
        {"semantic": {"model": pin, "until": None}}, OWNERS, jev_model=jev.default_model())
    assert providers["jev"]["model"] == pin
    out, errors = semantic_config({"semantic": {"model": pin}})
    assert "config: semantic_model_invalid" not in errors
    assert out["model"] == jev.default_model()


@pytest.mark.parametrize("pin", ["synthetic-other", [], {}, None, 1])
def test_other_pin_is_rejected(pin):
    with pytest.raises(ValueError, match="provider_model_invalid"):
        provider_settings.split_legacy({"semantic": {"model": pin}}, OWNERS,
                                       jev_model=jev.default_model())
    out, errors = semantic_config({"semantic": {"model": pin}})
    assert "config: semantic_model_invalid" in errors and out["mode"] == "off"


def test_model_pin_does_not_change_candidate_identity():
    base = candidate.candidate_fingerprint({})
    for pin in sorted(provider_settings.JEV_RETIRED_PINS) + [jev.default_model()]:
        assert candidate.candidate_fingerprint({"semantic": {"model": pin}}) == base


def test_previous_default_stays_a_choosable_pin():
    """jev-1.14.0 was a default only after models became choosable, so no code wrote it as a pin:
    a stored one is an explicit choice, kept as written and offered again as a way back."""
    import jev_model_setup
    previous = "jev-1.14.0"
    assert previous != jev.default_model() and previous not in provider_settings.JEV_RETIRED_PINS
    assert jev.resolve_model(previous) == previous
    assert jev_model_setup._target(previous) == previous
    out, errors = semantic_config({"semantic": {"model": previous}})
    assert errors == [] and out["model"] == previous
    assert candidate.candidate_fingerprint({"semantic": {"model": previous}}) != candidate.candidate_fingerprint({})
