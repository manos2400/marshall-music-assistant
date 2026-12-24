"""
Enable the server's test fixture.

`mass` gives a started server in dev mode with this repository as its local provider folder.
"""

from __future__ import annotations

from collections.abc import Iterator
from unittest.mock import AsyncMock, patch

import pytest

pytest_plugins = ["music_assistant.testing"]


@pytest.fixture(autouse=True)
def no_ssdp_search() -> Iterator[None]:
    """Keep the SSDP search of the provider off the network."""
    with patch(
        "music_assistant.controllers.discovery.controller.async_upnp_search", new=AsyncMock()
    ):
        yield
