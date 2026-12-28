"""Resolve authority-verified split provider settings into an execution config view."""
from __future__ import annotations

import os
import time


def load_provider_config(
    path: str,
    *,
    allow_provider_unavailable: bool = False,
    provider: str | None = None,
    wait: bool = True,
    transient_errors: frozenset[str],
    paid_routes_closed,
    sleep=time.sleep,
) -> dict:
    """Read and validate split provider settings for ``path`` with bounded transient retry."""
    import cloud_policy
    import provider_settings
    import semantic_jev

    owners = {model: name for name, model in cloud_policy.PROVIDERS.items()}
    root = os.path.dirname(os.path.abspath(path))
    reader = (provider_settings.read_with_verified_common if allow_provider_unavailable
              else provider_settings.read)
    for attempt in range(3):
        try:
            state = reader(root, model_owners=owners, jev_model=semantic_jev.default_model())
            break
        except ValueError as error:
            if str(error) not in transient_errors or attempt == 2 or not wait:
                raise
            # A commit keeps readers closed for its whole write window:
            # wait briefly and re-verify rather than fail on the blip.
            sleep(0.15)
    if state["mode"] == "provider_unavailable":
        return paid_routes_closed(state["common"])
    if state["mode"] != "split":
        raise ValueError("provider_settings_unverified")
    selected, errors = cloud_policy.resolve_settings(state["common"], root)
    if cloud_policy.blocking_errors(errors):
        if allow_provider_unavailable:
            # Verified common settings whose only fault is inside cloud_llm: local work goes on.
            return paid_routes_closed(state["common"])
        raise ValueError("provider_settings_invalid")
    return provider_settings.execution_view(
        state["common"], state["providers"],
        selected_provider=selected["provider"] if provider is None else provider,
        model_owners=owners, jev_model=semantic_jev.default_model())
