"""Shared public provider icons used only by chat presentation adapters."""
from __future__ import annotations

from typing import NamedTuple

# Names come from processing_route.PROVIDER_NAMES; this table holds only the logo URLs.
PROVIDER_LOGO_URLS = {
    "anthropic": "https://www.anthropic.com/images/icons/apple-touch-icon.png",
    "openai": "https://avatars.githubusercontent.com/u/14957082?v=4",
    "jev": "https://framerusercontent.com/images/aNFzSFxM4fjICmnibw7npfZjcQ.png",
}


class ProviderLogoDisplay(NamedTuple):
    """Transport-neutral provider display facts plus its public logo URL."""
    key: str
    name: str
    state: str
    label: str
    mark: str | None
    image_url: str | None


def provider_logo_url(key):
    """The catalogued public logo URL for a provider, or None for the local mark."""
    return PROVIDER_LOGO_URLS.get(key)


def with_provider_logos(entries):
    """Attach the catalogued logo URL to each shared provider display entry."""
    return tuple(ProviderLogoDisplay(entry.key, entry.name, entry.state, entry.label,
                                     entry.mark, provider_logo_url(entry.key))
                 for entry in entries)
