"""Provider that finds Marshall Multi-Room speakers and registers them."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, cast

from music_assistant_models.config_entries import ConfigEntry
from music_assistant_models.enums import ConfigEntryType
from zeroconf import ServiceStateChange

from music_assistant.constants import CONF_ENTRY_MANUAL_DISCOVERY_IPS
from music_assistant.helpers.util import get_primary_ip_address_from_zeroconf
from music_assistant.models.player_provider import PlayerProvider

from .constants import CONF_PIN, DEFAULT_PIN, NODE_RADIO_ID, PROTOCOL_ID_PREFIX
from .fsapi import FsApiAuthError, FsApiClient, FsApiConnectionError, FsApiError
from .page import PAGE_FILE, RadioPage
from .player import MarshallPlayer

if TYPE_CHECKING:
    from aiohttp import web
    from zeroconf.asyncio import AsyncServiceInfo


class MarshallProvider(PlayerProvider):
    """Player provider for Marshall Multi-Room speakers."""

    async def handle_async_init(self) -> None:
        """Prepare the provider before it is loaded."""
        # serializes setups, as a speaker announces itself more than once
        self._setup_lock = asyncio.Lock()
        self._page = RadioPage(self, await asyncio.to_thread(PAGE_FILE.read_text, "utf-8"))

    @property
    def speakers(self) -> list[MarshallPlayer]:
        """Return the speakers that were found."""
        return [x for x in self.protocols if isinstance(x, MarshallPlayer)]

    async def handle_page_request(self, request: web.Request, path: str) -> web.StreamResponse:
        """Serve the page to find radio stations."""
        return await self._page.handle(request, path)

    async def get_config_entries(self) -> tuple[ConfigEntry, ...]:
        """Return the settings of the provider."""
        return (
            ConfigEntry(
                key=CONF_PIN,
                type=ConfigEntryType.SECURE_STRING,
                label="PIN",
                default_value=DEFAULT_PIN,
                required=False,
                description="The PIN of the speakers. It is 1234 unless you changed it.",
            ),
            CONF_ENTRY_MANUAL_DISCOVERY_IPS,
        )

    async def discover_players(self) -> None:
        """Set up the speakers at the manually configured addresses."""
        hosts = cast("list[str]", self.config.get_value(CONF_ENTRY_MANUAL_DISCOVERY_IPS.key) or [])
        for host in hosts:
            if host.strip():
                await self.setup_speaker(host.strip(), manual=True)

    async def on_mdns_service_state_change(
        self, name: str, state_change: ServiceStateChange, info: AsyncServiceInfo | None
    ) -> None:
        """Set up a speaker that announces itself; one that is gone is noticed by its poll."""
        if info is None or state_change == ServiceStateChange.Removed:
            return
        if host := get_primary_ip_address_from_zeroconf(info):
            await self.setup_speaker(host)

    async def setup_speaker(self, host: str, *, manual: bool = False) -> None:
        """
        Register the speaker at an address, or refresh the address of a known one.

        :param host: Address of the speaker.
        :param manual: Whether the user configured the address, so a failure is worth a warning.
        """
        async with self._setup_lock:
            if any(x.client.host == host and x.available for x in self.speakers):
                return
            pin = str(self.config.get_value(CONF_PIN) or DEFAULT_PIN)
            client = FsApiClient(host, pin, self.mass.http_session)
            try:
                try:
                    radio_id = str(await client.get(NODE_RADIO_ID) or "")
                except FsApiAuthError, FsApiConnectionError:
                    raise
                except FsApiError:
                    radio_id = ""
                protocol_id = PROTOCOL_ID_PREFIX + (radio_id or host.replace(".", "_")).lower()
                if existing := self.get_protocol(protocol_id):
                    await cast("MarshallPlayer", existing).set_host(host)
                    return
                if not self.mass.players.wants_protocol(protocol_id):
                    return
                player = MarshallPlayer(self, protocol_id, client, radio_id)
                await player.setup()
            except FsApiAuthError:
                self.logger.warning("The speaker at %s refused the PIN", host)
                return
            except FsApiError as err:
                self.logger.log(
                    logging.WARNING if manual else logging.DEBUG,
                    "No speaker set up at %s: %s",
                    host,
                    err,
                )
                return
            await self.mass.players.register(player)
            self.logger.info("Found %s at %s", player.name, host)
