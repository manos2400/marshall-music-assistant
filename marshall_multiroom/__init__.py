"""
Marshall Multi-Room speakers for Music Assistant.

The speakers are controlled over FSAPI, the local HTTP API of their Frontier Silicon module.
FSAPI has no way to play a URL, so this provider is a control protocol: Music Assistant links
it to the AirPlay, Chromecast or DLNA output of the same speaker, which plays the audio.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .provider import MarshallProvider

if TYPE_CHECKING:
    from music_assistant_models.config_entries import ProviderConfig
    from music_assistant_models.provider import ProviderManifest

    from music_assistant.mass import MusicAssistant
    from music_assistant.models import ProviderInstanceType


async def setup(
    mass: MusicAssistant, manifest: ProviderManifest, config: ProviderConfig
) -> ProviderInstanceType:
    """Initialize the provider with the given configuration."""
    return MarshallProvider(mass, manifest, config, set())
