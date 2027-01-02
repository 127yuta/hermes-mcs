"""クラウド推論の用途別プロファイルと、作業単位が固定する契約を設定から解決する。"""
from __future__ import annotations

from collections.abc import Mapping
import os
from types import MappingProxyType
from typing import NamedTuple

import cloud_policy
import provider_registry
from anthropic_client import AnthropicError
from cloud_usage_accounting import (PROVIDERS, PURPOSE_MAX_TOKENS, _price_definition, price_info,
                                    profile_contract_valid)


def distributed_provider(cfg, key):
    """The provider ``key`` assigns new work to under ``provider: auto``, or None.

    The assignment is a pure function of the validated ``provider_order`` and the key:
    keys, stops, caps and circuits decide only whether the assigned provider can serve,
    never who is assigned, so adding a key or a stop never reassigns anyone."""
    if key is None:
        return None
    configured = cloud_policy.cloud_config(cfg)[0]
    order = configured["provider_order"]
    if configured["provider"] != "auto" or len(order) < 2:
        return None
    from mcs_util import payload_hash
    digest = payload_hash(["cloud-provider-distribution/1", key])
    return order[int(digest[:16], 16) % len(order)]


def resolve_profile(cfg, *, route, purpose, root=None, ledger=None, ordered=False, distribution_key=None):
    """Resolve one explicit use to a bounded, immutable provider selection.

    Ordered selection keeps an unpinned request on its selected provider.
    Its selection remains available for history matching while sends are
    blocked. Already pinned QC requests use resolve_contract independently.
    Under ``provider: auto`` a provider stopped for its account or key
    (:data:`cloud_circuit.ACCOUNT_STOPS`), cooling down its own circuit
    (:data:`cloud_policy.PROVIDER_CIRCUIT_STOPS`) or over its own spending cap
    (:data:`cloud_policy.PROVIDER_CAP_STOPS`) yields to the next provider in
    ``provider_order`` whose own contract is usable now; that selection is
    sent under its provider's pinned contract (:func:`route_contract`).
    With ``distribution_key`` the assigned provider (:func:`distributed_provider`)
    leads the same scan, so different keys spread new work across the providers."""
    # A plain contract lookup also serves historical reads. Only the ordered
    # choice filters by dispatch grant. A plain fallback cannot authorize a send.
    settings, errors = cloud_policy.resolve_settings(cfg, root, route=route if ordered else None)
    if errors:
        return None, errors
    # The shared split view can project the model of a registered but
    # non-consenting provider. Read the selected sender's own profile.
    view = cfg
    if ordered and cloud_policy.requires_explicit_send(route):
        from provider_config_loader import AutomaticCloudView
        block = cfg.get("cloud_llm") if isinstance(cfg, dict) else None
        if isinstance(block, AutomaticCloudView) and block.selected_provider != settings["provider"]:
            view = _contract_config(cfg, settings["provider"], root)
            if view is None:
                return None, ["config: cloud_profile_unverified"]
    selection, errors = profile_for_settings(view, settings, route=route, purpose=purpose)
    if not ordered or errors or selection is None or ledger is None:
        return selection, errors
    assigned = distributed_provider(cfg, distribution_key)
    if assigned is not None and assigned != settings["provider"]:
        assigned_selection = _usable_selection(cfg, assigned, route=route, purpose=purpose,
                                                root=root, ledger=ledger)
        if assigned_selection is not None:
            return assigned_selection, []
    reason = (cloud_policy.global_block_reason(ledger, model=selection["model"])
              or cloud_policy.budget_block_reason(
                  ledger, settings, max_tokens=cloud_policy.selection_max_tokens(selection),
                  selection=selection))
    if reason in cloud_policy.FAILOVER_STOPS:
        alternate = _failover_selection(cfg, selection["provider"], route=route, purpose=purpose,
                                        root=root, ledger=ledger)
        if alternate is not None:
            return alternate, []
    return selection, [reason] if reason else []


def resolve_runtime_profile(cfg, *, route, purpose, root=None, ledger=None, fallback_on_ordered_block=False,
                            distribution_key=None):
    """Resolve a running unit's profile with the ordered read's plain fallback.

    The ordered read keeps new work on one provider and may fail over an
    account-stopped provider. When it cannot produce a selection — or, with
    ``fallback_on_ordered_block``, produces one already carrying a block
    reason — the plain read decides whether the profile itself is still
    valid without budget state. Returns ``(selection, errors)`` from the
    read the caller must use. Unless fallback is requested, a usable ordered
    selection reports no errors: its block reason is a waiting state the
    existing callers judge in the send path, not a profile failure."""
    selection, errors = resolve_profile(cfg, route=route, purpose=purpose, root=root,
                                        ledger=ledger, ordered=True, distribution_key=distribution_key)
    if selection is not None and not fallback_on_ordered_block:
        return selection, []
    if selection is not None and not errors:
        return selection, errors
    fallback, fallback_errors = resolve_profile(cfg, route=route, purpose=purpose, root=root)
    if fallback is not None:
        return fallback, fallback_errors
    return None, fallback_errors or errors


# Only a provider's own account or key stop (ACCOUNT_STOPS) or its own spending cap
# (PROVIDER_CAP_STOPS) moves new work to another provider: the shared caps, cooldowns, prices and
# the owner's stop switch hold every provider alike.


def failover_available(cfg, stopped, *, route, purpose, root, ledger) -> bool:
    """Whether another provider than ``stopped`` would take a new unit of this route over now."""
    return _failover_selection(cfg, stopped, route=route, purpose=purpose, root=root, ledger=ledger) is not None


cloud_policy.set_failover_judge(failover_available)


def _usable_selection(cfg, provider, *, route, purpose, root, ledger):
    """Distribution and failover must both pass the provider's own send checks."""
    pin = route_contract(cfg, {"provider": provider}, route=route, purpose=purpose, root=root)
    if pin is None:
        return None
    state = resolve_contract(cfg, pin, route=route, purpose=purpose, root=root, ledger=ledger, wait=False)
    return state.selection if state.state == "usable" else None


def _failover_selection(cfg, stopped, *, route, purpose, root, ledger):
    """The first other provider in ``provider_order`` whose contract may send now, or None.

    Only ``provider: auto`` fails over; an explicitly named provider stays pinned. Key,
    facility review, mode, stops and caps are judged by :func:`resolve_contract` alone."""
    configured = cloud_policy.cloud_config(cfg)[0]
    if configured["provider"] != "auto":
        return None
    for name in configured["provider_order"]:
        if name == stopped:
            continue
        selection = _usable_selection(cfg, name, route=route, purpose=purpose, root=root, ledger=ledger)
        if selection is not None:
            return selection
    return None


_ROUTE_PURPOSES = (("reextract", ("backlog", "quality_repair")),
                   ("semantic_backlog", ("backlog", "quality_repair")),
                   ("patient_context", ("patient_context", "quality_repair")))


def route_purposes(route):
    """The ordered purposes that a route's contract must cover together."""
    # Reuse the existing profile without another provider lookup for the profile display.
    if route == "homecare":
        return ("backlog",)
    for name, purposes in _ROUTE_PURPOSES:
        if name == route:
            return purposes
    return ()


def profile_for_settings(cfg, settings, *, route, purpose, provider=None):
    """Resolve a profile from a provider already selected by the caller."""
    if (not isinstance(route, str) or not isinstance(purpose, str)
            or purpose not in route_purposes(route)):
        return None, ["config: cloud_profile_purpose_invalid"]
    provider = provider or settings["provider"]
    block = cfg.get("cloud_llm") if isinstance(cfg, dict) else None
    block = block if isinstance(block, dict) else {}
    by_provider = block.get("provider_profiles", {})
    if not isinstance(by_provider, dict):
        return None, ["config: cloud_llm_profiles_invalid"]
    module = provider_registry.provider_module(provider)
    if module is None:
        return None, ["config: cloud_llm_provider_invalid"]
    # An unset provider or purpose takes the provider's own default.
    chosen = by_provider.get(provider, {})
    if provider == provider_registry.LEGACY_PROFILES_PROVIDER and "profiles" in block:
        if provider in by_provider and by_provider[provider] != block["profiles"]:
            return None, ["config: cloud_llm_profiles_invalid"]
        chosen = block["profiles"]
    selected = module.select_profile(purpose, chosen, block.get("model")) if cloud_policy._profile_map_valid(module, chosen) else None
    if selected is None:
        return None, ["config: cloud_llm_profiles_invalid"]
    profile, model, effort = selected
    limit = PURPOSE_MAX_TOKENS[purpose]
    return MappingProxyType({"provider": provider, "model": model, "effort": effort,
        "max_tokens": limit, "price_version": _price_definition(model)["price_version"],
        "profile": profile}), []


# A selection's fields that decide what its requests send and to whom; the price
# table version is not one of them (a new table re-prices the same request).
CONTRACT_FIELDS = ("provider", "model", "effort", "profile", "max_tokens")


def selection_contract(selection):
    """The contract fields of one selection."""
    return {key: selection[key] for key in CONTRACT_FIELDS}


def _contract_config(cfg, provider, root=None, *, wait=True):
    """``cfg`` as the pinned ``provider`` reads it -> configuration, or None while unverified.

    The runtime view of split provider settings carries only the automatically
    selected provider's model and profiles, so a contract is always judged
    against its own provider's validated settings, read here; sending and
    ending an attempt therefore share one reading. A single config.json
    already holds every provider's settings. The empty fallback of an
    unreadable configuration and a view the loader synthesized after a
    provider read failed (``provider_unavailable``) are never used."""
    if not isinstance(cfg, dict) or not cfg or cfg.get("provider_unavailable"):
        return None   # the unreadable-config fallback ({}) or a synthesized view
    import mcs_util
    path = os.path.join(root if root is not None else mcs_util.HOME, "config.json")
    try:
        if not mcs_util._provider_config_active(path):
            return cfg
    except mcs_util.ProviderSettingsUnreadable:
        return None
    return mcs_util.load_config_checked(path, provider=provider, wait=wait)


def _pinned_view(cfg, view, provider):
    """The split settings ``view`` under the provider of an existing contract.

    A split view carries the pinned provider's own model and profiles beside the provider the
    common settings name. The two contradict each other once that is another one, or
    auto's order no longer includes the provider of the model. The
    contract is read under its own provider; whether the configuration still offers it is
    judged on ``view`` itself. A single config.json (``view is cfg``) keeps the contradiction
    as the error it is."""
    block = view.get("cloud_llm")
    if view is cfg or not isinstance(block, dict) or not block.keys() & {"model", "profiles"}:
        return view
    named = block.get("provider", "auto")
    if named == provider or (named == "auto" and provider in block.get("provider_order", PROVIDERS)):
        return view
    return {**view, "cloud_llm": {**block, "provider": provider}}


def route_contract(cfg, selection, *, route, purpose, root=None, wait=True):
    """The contract a unit pins when it starts on ``selection``'s provider -> {purpose: contract}, or None.

    Every purpose of the route (the selection's and its quality repair) takes
    that provider's own current profile (:func:`_contract_config`), so the
    unit and its repairs resume sending exactly what their paid answers
    belong to; the caller sends under :func:`resolve_contract`'s selection.
    Without ``wait`` a provider-settings update in progress returns None at once."""
    purposes = route_purposes(route)
    provider = selection.get("provider") if isinstance(selection, Mapping) else None
    if purpose not in purposes or not isinstance(provider, str) or provider not in PROVIDERS:
        return None
    view = _contract_config(cfg, provider, root, wait=wait)
    if view is None:
        return None
    cfg = _pinned_view(cfg, view, provider)
    settings, errors, _held = cloud_policy.resolve_selection(cfg, root, pinned=provider)
    if errors:
        return None
    pin = {}
    for name in purposes:
        chosen = profile_for_settings(cfg, settings, route=route, purpose=name, provider=provider)[0]
        if chosen is None:
            return None
        pin[name] = selection_contract(chosen)
    return pin


def contract_selection(contract, provider, purpose):
    """The full selection one valid historical contract still sends under, or None.

    The model must still be priced for this provider and the contract shape must still
    be valid for the purpose. The result carries the current price-table version: the
    price table re-prices the same request shape and is not part of the contract."""
    try:
        definition = _price_definition(contract["model"])
    except (AnthropicError, KeyError, TypeError):
        return None
    if definition["provider"] != provider:
        return None
    try:
        max_tokens = contract["max_tokens"]
    except (KeyError, TypeError):
        return None
    if (max_tokens != PURPOSE_MAX_TOKENS.get(purpose)
            or not profile_contract_valid(
                provider, contract["model"], contract.get("effort"), contract.get("profile"),
                max_tokens)):
        return None
    return MappingProxyType({"provider": provider, "model": contract["model"],
        "effort": contract.get("effort"), "max_tokens": max_tokens,
        "price_version": definition["price_version"], "profile": contract.get("profile")})


def _purpose_contracts(provider, purpose):
    """Every valid contract dict ``provider`` can offer for ``purpose``."""
    module = provider_registry.provider_module(provider)
    max_tokens = PURPOSE_MAX_TOKENS.get(purpose)
    if module is None or max_tokens is None:
        return []
    candidates = [
        {"provider": provider, "model": model, "effort": effort, "profile": profile, "max_tokens": max_tokens}
        for profile, (model, effort) in module.PROFILE_DEFINITIONS.items()
    ]
    orig_model, orig_effort = module.ORIGINAL_CONTRACT
    candidates.append({"provider": provider, "model": orig_model, "effort": orig_effort,
                       "profile": None, "max_tokens": max_tokens})
    return [selection_contract(selected) for candidate in candidates
            if (selected := contract_selection(candidate, provider, purpose)) is not None]


def repair_pin(pin, producer):
    """``pin`` with the ``quality_repair`` contract that made ``producer`` (:func:`request_contract`).

    A repair saved part way continues under the model and effort that answered its first parts,
    also once the provider's current repair profile is another one. A shape no longer offered
    leaves ``pin`` as it is, and the caller's own comparison then holds the repair."""
    if not isinstance(pin, Mapping) or "quality_repair" not in pin:
        return pin
    current = pin["quality_repair"]
    for contract in (current, *_purpose_contracts(current["provider"], "quality_repair")):
        if request_contract(contract["provider"], contract["model"], contract["effort"]) == producer:
            return {**pin, "quality_repair": contract}
    return pin


def legacy_route_contracts(provider, *, route, purpose, model, effort, profile, max_tokens):
    """Candidate route pins for a pre-pin reservation whose own contract is known.

    Callers accept a candidate only when its derived scope reproduces the stored
    ``input_binding`` digest exactly."""
    purposes = route_purposes(route)
    if purpose not in purposes or not isinstance(provider, str) or provider not in PROVIDERS:
        return []
    recorded = {"provider": provider, "model": model, "effort": effort, "profile": profile,
                "max_tokens": max_tokens}
    own = contract_selection(recorded, provider, purpose)
    if own is None:
        return []
    own_contract = selection_contract(own)
    others = [name for name in purposes if name != purpose]
    if not others:
        return [{purpose: own_contract}]
    pins = [{purpose: own_contract}]
    for name in others:
        choices = _purpose_contracts(provider, name)
        if not choices:
            return []
        pins = [{**pin, name: choice} for pin in pins for choice in choices]
    return pins


class ContractState(NamedTuple):
    """One pinned contract judged against the live configuration (:func:`resolve_contract`)."""
    state: str                  # "usable", "waiting" or "gone"
    reason: str | None
    selection: Mapping | None   # the pinned provider's live profile for the purpose
    settings: dict | None       # the pinned provider's settings
    key: str | None             # the pinned provider's key


def contract_provider(pin, *, route, purpose):
    """One known provider shared by all the purposes in an exact route pin."""
    purposes = route_purposes(route)
    if purpose not in purposes or not isinstance(pin, Mapping) or set(pin) != set(purposes):
        return None
    provider = None
    for name in purposes:
        contract = pin[name]
        if not isinstance(contract, Mapping) or set(contract) != set(CONTRACT_FIELDS):
            return None
        # Malformed provider values can be lists or objects. Check before lookup.
        current = contract["provider"]
        if not isinstance(current, str) or current not in PROVIDERS or provider not in (None, current):
            return None
        provider = current
    return provider


def _pinned_selection(cfg, settings, pin, *, route, purpose, provider):
    """Check every purpose, including repairs, before returning the one in use."""
    selected = None
    for name in route_purposes(route):
        chosen, problems = profile_for_settings(cfg, settings, route=route, purpose=name, provider=provider)
        if problems or chosen is None:
            return None
        if selection_contract(chosen) != dict(pin[name]):
            # Only patient context may keep a historical, still valid shape.
            if route != "patient_context":
                return None
            chosen = contract_selection(pin[name], provider, name)
            if chosen is None:
                return None
        if name == purpose:
            selected = chosen
    return selected


def resolve_contract(cfg, pin, *, route, purpose, root=None, ledger=None, wait=True):
    """Whether a pinned contract may send now under ``cfg``, the facility review and the stop state.

    ``pin`` comes from :func:`route_contract`. ``usable``: send under the
    returned selection (the pinned provider's live profile, equal in every
    contract field), that provider's settings and its key. ``waiting``: the
    contract is still offered but nothing may send now -- the configuration,
    the review record or the key file is unverified (unreadable, a synthesized
    fallback view, or a review still pending), the mode is not ``on``, or
    (with ``ledger``) the run window, a stop, an open circuit, an unverified
    price or a spending cap holds it. ``gone``: a readable configuration,
    review or key file no longer offers it (another provider is named, it
    left ``provider_order``, the recorded review leaves it out, its key is
    absent, or one of its profiles changed). A patient-context contract is the
    exception to provider and profile preference changes: while every recorded
    field is still an offerable request shape, neither the preferred provider or
    order nor a profile preference withdraws it, and it continues under its own
    shape (:func:`contract_selection`).
    Profiles are always the pinned provider's own (:func:`_contract_config`).
    Which provider is preferred decides nothing here: a contract never moves
    to another provider or model.
    Without ``wait`` a provider-settings update in progress reads as
    unverified (``waiting``) at once instead of being waited out."""
    provider = contract_provider(pin, route=route, purpose=purpose)
    if provider is None:
        return ContractState("gone", "contract_invalid", None, None, None)
    view = _contract_config(cfg, provider, root, wait=wait)
    offered = cfg if view is None else view
    cfg = offered if view is None else _pinned_view(cfg, view, provider)
    # The configuration's own errors, without choosing an unpinned provider: which
    # provider ``auto`` would prefer now is not this contract's.
    configured, errors = cloud_policy.cloud_config(cfg)
    settings, pinned_errors, _held = cloud_policy.resolve_selection(cfg, root, pinned=provider)
    key = cloud_policy.provider_key(provider, root)

    def judged(state, reason, selection=None):
        return ContractState(state, reason, selection, settings, key)
    if view is None:
        return judged("waiting", "config_unavailable")
    if errors:
        return judged("waiting", "config_unverified")
    if (route != "patient_context"
            and (cfg is not offered   # the common settings name another provider
                 or configured["provider"] not in ("auto", provider)
                 or configured["provider"] == "auto" and provider not in configured["provider_order"])):
        return judged("gone", "provider_not_offered")
    # A missing cap only holds sending; every withdrawal below still ends the contract first.
    cap_missing = bool(pinned_errors) and all(error == cloud_policy.COST_LIMIT_REQUIRED for error in pinned_errors)
    if pinned_errors and not cap_missing:
        return judged("gone", "contract_invalid")
    if not key:
        import cloud_request_guard
        problem = cloud_policy.private_env_problem(provider_registry.PROVIDER_MODULES[provider].KEY_ENV, root)
        absent = problem in cloud_request_guard.TERMINAL_KEY_LOSS_CODES
        return judged("gone" if absent else "waiting", problem if absent else "key_unverified")
    import external_transfer
    review = external_transfer.status(root)
    if not external_transfer.service_allowed(review, provider):
        # Only a recorded review that leaves the provider out withdraws it.
        withdrawn = review.get("state") == "acknowledged"
        return judged("gone" if withdrawn else "waiting",
                      "provider_not_approved" if withdrawn else "provider_review_unverified")
    selection = _pinned_selection(cfg, settings, pin, route=route,
                                  purpose=purpose, provider=provider)
    if selection is None:
        return judged("gone", "contract_changed")
    if cap_missing:
        return judged("waiting", "cost_limit_required", selection)
    if settings["mode"] != "on":
        return judged("waiting", "mode_off", selection)
    # A registered credential can still verify an earlier receipt. Only its
    # explicit grant may make the contract usable for a new part or failover.
    if cloud_policy.requires_explicit_send(route) and cloud_policy.provider_key(provider, root, route) != key:
        return judged("waiting", "key_unverified", selection)
    if ledger is not None:
        reason = (cloud_policy.setting_block_reason(settings)
                  or cloud_policy.global_block_reason(ledger, model=selection["model"])
                  or cloud_policy.budget_block_reason(
                      ledger, settings, max_tokens=cloud_policy.selection_max_tokens(selection),
                      selection=selection))
        if reason:
            return judged("waiting", reason, selection)
    return judged("usable", None, selection)


def selection_settings(cfg, settings, selection, *, route, purpose, root=None):
    """The settings ``selection`` is judged and sent under: ``settings`` for the configured
    provider, else the stand-in provider's own while its contract is usable
    (:func:`resolve_contract`, as the send checks it), or None."""
    if selection is None or selection["provider"] == settings["provider"]:
        return settings
    pin = route_contract(cfg, selection, route=route, purpose=purpose, root=root)
    if pin is None:
        return None
    state = resolve_contract(cfg, pin, route=route, purpose=purpose, root=root, wait=False)
    return state.settings if state.state == "usable" else None


def request_contract(provider, model, effort):
    """The reuse key ({backend, model, prompt}) of one request shape, or None for an unknown shape."""
    module = provider_registry.provider_module(provider)
    if module is None or (model, effort) not in module.VALID_MODEL_EFFORTS:
        return None
    return module.provider_contract(model, effort)


def answer_current(cfg, contract, *, route, purpose, root=None):
    """Whether a paid answer bought under ``contract`` (:func:`request_contract`) is current:
    the configuration still gives its provider that model and effort for this use.

    -> True, False, or None while the configuration is unverified (unreadable, a synthesized
    fallback view, a provider-settings update in progress, or invalid). Which provider takes
    new work, the order, a stop and whether the provider is still offered decide nothing: an
    answer is bought again only after its own provider's profile changed."""
    provider = contract.get("backend") if isinstance(contract, Mapping) else None
    if provider not in PROVIDERS:
        return None
    view = _contract_config(cfg, provider, root, wait=False)
    if view is None:
        return None
    view = _pinned_view(cfg, view, provider)
    configured, errors = cloud_policy.cloud_config(view)
    if errors:
        return None
    chosen, errors = profile_for_settings(view, configured, route=route, purpose=purpose, provider=provider)
    if errors or chosen is None:
        return None
    return request_contract(provider, chosen["model"], chosen["effort"]) == dict(contract)


def serving_provider(cfg, ledger, root=None):
    """The provider new work goes to while the configured one is stopped (:func:`resolve_profile`), or None."""
    settings, errors = cloud_policy.resolve_settings(cfg, root)
    if errors:
        return None
    selection, errors = resolve_profile(cfg, route="reextract", purpose="backlog", root=root,
                                        ledger=ledger, ordered=True)
    if errors or selection is None or selection["provider"] == settings["provider"]:
        return None
    return selection["provider"]


def offered_profiles(cfg, root=None):
    """{provider: {purpose: contract}} for every provider new work may go to now
    (:func:`cloud_policy.offered_providers`), each read from its own settings. For display:
    a provider whose settings are unverified or being updated is left out, never waited for."""
    import external_transfer
    offered = cloud_policy.offered_providers(cfg, lambda name: bool(cloud_policy.provider_key(name, root)),
                                             lambda: external_transfer.status(root))
    out = {}
    for name in offered:
        pins = [route_contract(cfg, {"provider": name}, route=route, purpose=purposes[0], root=root, wait=False)
                for route, purposes in _ROUTE_PURPOSES]
        if None not in pins:
            out[name] = {purpose: contract for pin in pins for purpose, contract in pin.items()}
    return out


def configured_models(cfg, settings):
    """Every model the selected provider can be sent: its default and each route purpose's profile."""
    models = {settings["model"]}
    for route, purposes in _ROUTE_PURPOSES:
        for purpose in purposes:
            selection, errors = profile_for_settings(cfg, settings, route=route, purpose=purpose)
            if selection is not None and not errors:
                models.add(selection["model"])
    return sorted(models)


def earliest_price_info(cfg, settings, root=None, now=None):
    """price_info of the model whose table runs out first (an expired one first), over the
    selected provider and every other one new work may go to."""
    models = {*configured_models(cfg, settings),
              *(contract["model"] for profiles in offered_profiles(cfg, root).values()
                for contract in profiles.values())}
    infos = [{**price_info(model, now), "price_model": model} for model in models]
    return min(infos, key=lambda info: (info["price_valid"], info["price_valid_until"], info["price_model"]))
