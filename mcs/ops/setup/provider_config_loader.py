"""Resolve authority-verified split provider settings into an execution config view."""
from __future__ import annotations

import os
import time

from mcs_util import payload_hash


class AutomaticCloudView(dict):
    """A selected cloud block with the verified model and profile settings behind it.

    The additional identity stays out of the configuration and its JSON. A caller
    editing the selected fields in memory no longer has the verified projection.
    """

    _projected_keys = ("model", "profiles", "provider_profiles")

    def __init__(self, cloud, contracts, selected_provider):
        super().__init__(cloud)
        self.selected_provider = selected_provider
        self._projection = payload_hash(self._projected())
        self._contracts = payload_hash(contracts)

    def _projected(self):
        return {key: self[key] for key in self._projected_keys if key in self}

    def configured_identity(self) -> tuple[dict, str] | None:
        """Return the common block and the owners' settings digest for an unedited view."""
        if self.get("provider", "auto") != "auto" or payload_hash(self._projected()) != self._projection:
            return None
        return {key: value for key, value in self.items() if key not in self._projected_keys}, self._contracts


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
    view = provider_settings.execution_view(
        state["common"], state["providers"],
        selected_provider=selected["provider"] if provider is None else provider,
        model_owners=owners, jev_model=semantic_jev.default_model())
    cloud = view.get("cloud_llm")
    if provider is None and isinstance(cloud, dict) and cloud.get("provider", "auto") == "auto":
        contracts = {name: {key: value for key, value in state["providers"][name].items()
                            if key in ("model", "profiles")}
                     for name in provider_settings.CLOUD_PROVIDERS}
        if any(contracts.values()):
            view["cloud_llm"] = AutomaticCloudView(cloud, contracts, selected["provider"])
    return view
