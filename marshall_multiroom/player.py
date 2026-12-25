"""The control protocol of a Marshall Multi-Room speaker."""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from music_assistant_models.enums import (
    IdentifierType,
    PlaybackState,
    PlayerFeature,
    ProtocolRole,
)
from music_assistant_models.errors import PlayerCommandFailed
from music_assistant_models.player import (
    DeviceInfo,
    PlayerMedia,
    PlayerOption,
    PlayerOptionType,
    PlayerOptionValueType,
    PlayerSoundMode,
    PlayerSource,
)

from music_assistant.helpers.util import is_valid_mac_address
from music_assistant.models.player_protocol import PlayerProtocol

from .constants import (
    DEFAULT_EQ_PRESETS,
    DEFAULT_MODES,
    DEFAULT_VOLUME_MAX,
    EQ_BAND_MAX,
    EQ_BAND_MIN,
    MEDIA_NODES,
    MODE_NAMES,
    NODE_ADD_PRESET,
    NODE_EQ_BASS,
    NODE_EQ_PRESET,
    NODE_EQ_PRESETS,
    NODE_EQ_TREBLE,
    NODE_FRIENDLY_NAME,
    NODE_MODE,
    NODE_MODEL,
    NODE_MUTE,
    NODE_NAV_STATE,
    NODE_PLAY_ALBUM,
    NODE_PLAY_ARTIST,
    NODE_PLAY_CAPS,
    NODE_PLAY_CONTROL,
    NODE_PLAY_DURATION,
    NODE_PLAY_IMAGE,
    NODE_PLAY_NAME,
    NODE_PLAY_POSITION,
    NODE_PLAY_STATUS,
    NODE_PLAY_TEXT,
    NODE_POWER,
    NODE_PRESETS,
    NODE_SELECT_PRESET,
    NODE_VALID_MODES,
    NODE_VERSION,
    NODE_VOLUME,
    NODE_VOLUME_STEPS,
    PLAY_CAP_ADD_PRESET,
    PLAY_CAP_PAUSE,
    PLAY_CAP_STOP,
    PLAY_CONTROL_NEXT,
    PLAY_CONTROL_PAUSE,
    PLAY_CONTROL_PLAY,
    PLAY_CONTROL_PREVIOUS,
    PLAY_CONTROL_STOP,
    POLL_INTERVAL_ACTIVE,
    POLL_INTERVAL_IDLE,
    PRESET_SLOTS,
    PRESETS_INTERVAL,
    RADIO_MODE_NAME,
    RESUME_TIMEOUT,
    STATE_NODES,
)
from .fsapi import (
    FsApiAuthError,
    FsApiClient,
    FsApiConnectionError,
    FsApiError,
    FsApiNodeError,
    FsApiValue,
)
from .menu import MenuItem, RadioMenu, Step

if TYPE_CHECKING:
    from .provider import MarshallProvider

# netRemote.play.status: 1 and 4 are (re)buffering, every other value is not playing
PLAYBACK_STATES = {
    1: PlaybackState.PLAYING,
    2: PlaybackState.PLAYING,
    3: PlaybackState.PAUSED,
    4: PlaybackState.PLAYING,
}

EQ_BANDS = {"bass": ("Bass", NODE_EQ_BASS), "treble": ("Treble", NODE_EQ_TREBLE)}


@dataclass(frozen=True)
class Mode:
    """
    A mode of the speaker: one of its inputs or the services it plays.

    :param key: The value of the mode node.
    :param name: The name shown to the user.
    :param selectable: Whether the speaker lets a client switch to it.
    """

    key: int
    name: str
    selectable: bool = True

    @property
    def source_id(self) -> str:
        """Return the id of the source this mode is in Music Assistant."""
        return f"mode_{self.key}"

    @property
    def is_transport(self) -> bool:
        """Return whether Music Assistant's own audio can arrive in this mode."""
        return bool(re.search(r"air ?play|\bcast|chromecast|dlna|upnp|music player", self._name))

    @property
    def is_cast(self) -> bool:
        """Return whether this is the Chromecast mode."""
        return bool(re.search(r"\bcast|chromecast", self._name))

    @property
    def is_input(self) -> bool:
        """Return whether this is a physical input."""
        return bool(re.search(r"\b(aux|rca|line|optical|hdmi|phono)", self._name))

    @property
    def is_inactive(self) -> bool:
        """Return whether nothing plays in this mode, such as in standby or the Cast setup."""
        return self._name in ("inactive", "standby") or self._name.startswith("castsetup")

    @property
    def has_transport_controls(self) -> bool:
        """Return whether what plays in this mode can be paused and skipped."""
        return self.is_transport or bool(re.search(r"spotify|bluetooth", self._name))

    @property
    def _name(self) -> str:
        return self.name.lower()

    def as_source(self) -> PlayerSource:
        """Return the mode as a source of the player."""
        controls = self.has_transport_controls
        return PlayerSource(
            id=self.source_id,
            name=self.name,
            # a client starts AirPlay and Cast, selecting them does nothing by itself
            passive=not self.selectable or self.is_transport,
            is_input=self.is_input,
            can_play_pause=controls or not self.is_input,
            can_next_previous=controls,
        )


@dataclass(frozen=True)
class Preset:
    """
    A station (or playlist) saved on the speaker, as in the Marshall app and on its knob.

    :param key: The number of the preset, from 0.
    :param name: The name of the station.
    :param mode_name: The name of the mode it plays in.
    """

    key: int
    name: str
    mode_name: str

    @property
    def source_id(self) -> str:
        """Return the id of the source this preset is in Music Assistant."""
        return f"preset_{self.key}"

    def as_source(self) -> PlayerSource:
        """Return the preset as a source of the player."""
        return PlayerSource(
            id=self.source_id, name=f"{self.key + 1}. {self.name}", can_play_pause=True
        )


class MarshallPlayer(PlayerProtocol):
    """
    Control of one speaker: its power, volume, sources, equalizer and native playback.

    What Music Assistant plays goes through an audio protocol (AirPlay, Chromecast, DLNA) of
    the same speaker, that the players controller links to the same player.
    """

    _attr_role = ProtocolRole.CONTROL
    _attr_needs_poll = True
    # the speaker names the mode it is in, and active_source leaves out the stale ones
    _attr_trusts_reported_source = True

    def __init__(
        self, provider: MarshallProvider, protocol_id: str, client: FsApiClient, radio_id: str
    ) -> None:
        """
        Initialize the speaker.

        :param provider: The provider.
        :param protocol_id: The id of this protocol.
        :param client: The FSAPI client of the speaker.
        :param radio_id: The id the speaker reports, which is its MAC address.
        """
        super().__init__(provider, protocol_id)
        self.client = client
        self._menu = RadioMenu(client)
        self._modes: dict[int, Mode] = {}
        self._eq_presets: dict[int, str] = {}
        self._presets: list[Preset] = []
        self._presets_read_at = 0.0
        # the preset that plays, None when it is something else
        self._preset: Preset | None = None
        # the station that was told to play and does not yet
        self._starting_station: str | None = None
        self._volume_max = DEFAULT_VOLUME_MAX
        self._raw_volume: int | None = None
        self._mode: Mode | None = None
        # nodes this speaker turned out not to have
        self._missing_nodes: set[str] = set()
        # counts commands, so a poll that overlaps one does not restore what it changed
        self._command_count = 0
        # stopped by a command: the speaker only pauses, which reads as idle until it plays
        self._stopped = False
        # the mode that was paused by a command: radio is stopped for that and reads as idle, but
        # the speaker keeps the station and plays it again, so it is shown as paused
        self._paused_mode: Mode | None = None
        # until when a source that was told to play again may still read as idle
        self._resume_deadline = 0.0
        # Music Assistant's stream has been seen to arrive at the speaker, see active_source
        self._stream_arrived = False

        self._attr_name = client.host
        self._attr_device_info = DeviceInfo(model="Multi-Room", manufacturer="Marshall")
        self._attr_device_info.add_identifier(
            IdentifierType.IP_ADDRESS, client.host.partition(":")[0]
        )
        # some firmware writes it with colons, some without
        digits = re.sub(r"[:-]", "", radio_id)
        if re.fullmatch(r"[0-9a-fA-F]{12}", digits):
            mac_address = ":".join(re.findall("..", digits)).upper()
            if is_valid_mac_address(mac_address):
                self._attr_device_info.add_identifier(IdentifierType.MAC_ADDRESS, mac_address)

    async def setup(self) -> None:
        """
        Read what the speaker can do and its state.

        :raises FsApiError: The speaker is no FSAPI device or can not be reached.
        """
        self._attr_device_info.software_version = str(await self.client.get(NODE_VERSION) or "")
        if model := await self._get_optional(NODE_MODEL):
            self._attr_device_info.model = str(model)
        steps = await self._get_optional(NODE_VOLUME_STEPS)
        if isinstance(steps, int) and steps > 1:
            # the steps include zero
            self._volume_max = steps - 1

        self._modes = {
            key: Mode(key, _mode_name(name), selectable)
            for key, (name, selectable) in (await self._get_labels(NODE_VALID_MODES)).items()
        } or {key: Mode(key, name) for key, name in DEFAULT_MODES.items()}
        await self._read_presets()
        self._eq_presets = {
            key: name for key, (name, _) in (await self._get_labels(NODE_EQ_PRESETS)).items()
        } or DEFAULT_EQ_PRESETS

        state = await self._read_state()
        self._attr_supported_features = {
            PlayerFeature.POWER,
            PlayerFeature.VOLUME_SET,
            PlayerFeature.VOLUME_MUTE,
            PlayerFeature.PAUSE,
            PlayerFeature.NEXT_PREVIOUS,
            PlayerFeature.SELECT_SOURCE,
        }
        if state.get(NODE_EQ_PRESET) is not None:
            self._attr_supported_features.add(PlayerFeature.SELECT_SOUND_MODE)
            self._attr_sound_mode_list = [
                PlayerSoundMode(id=f"eq_{key}", name=name) for key, name in self._eq_presets.items()
            ]
        if any(state.get(node) is not None for _, node in EQ_BANDS.values()):
            self._attr_supported_features.add(PlayerFeature.OPTIONS)
        self._apply_state(state)

    async def set_host(self, host: str) -> None:
        """Follow the speaker to the address it was found at."""
        if host != self.client.host:
            self.logger.info("%s moved to %s", self.name, host)
            self.client.host = host
            self._attr_device_info.add_identifier(IdentifierType.IP_ADDRESS, host.partition(":")[0])
        await self.poll()

    # --- State ---

    @property
    def poll_interval(self) -> int:
        """Return the seconds between two polls."""
        if self._attr_powered and self._attr_playback_state == PlaybackState.PLAYING:
            return POLL_INTERVAL_ACTIVE
        return POLL_INTERVAL_IDLE

    @property
    def playback_state(self) -> PlaybackState:
        """Return the playback state of the speaker itself."""
        # the Chromecast protocol knows more about a cast app, and is only shown when this
        # protocol does not claim to play
        if self._mode and self._mode.is_cast and self._has_cast_protocol:
            return PlaybackState.IDLE
        return self._attr_playback_state

    @property
    def active_source(self) -> str | None:
        """
        Return the source the speaker plays, None for what Music Assistant plays on it.

        The mode is polled, so when Music Assistant starts to play it can still be the one of
        before. While an output plays, another source only counts once the stream was seen to
        arrive, so a stale mode does not read as the user switching the speaker over.
        """
        if self._mode is None or self._mode.is_inactive:
            return None
        if self._output_active and (self._mode.is_transport or not self._stream_arrived):
            return None
        return self._source_id

    async def poll(self) -> None:
        """Read the state of the speaker."""
        command_count = self._command_count
        try:
            state = await self._read_state()
            if time.monotonic() - self._presets_read_at > PRESETS_INTERVAL:
                await self._read_presets()
        except FsApiError as err:
            if self._attr_available:
                self.logger.info("Lost %s: %s", self.name, err)
            self._attr_available = False
            self.update_state()
            return
        self._attr_available = True
        if command_count == self._command_count:
            self._apply_state(state)
        self.update_state()

    async def on_detach(self) -> None:
        """Stop what still runs for the speaker."""
        self.mass.cancel_timer(self._poll_task_id)
        self.mass.cancel_timer(f"{self._poll_task_id}_late")
        await super().on_detach()

    # --- Commands ---

    async def power(self, powered: bool) -> None:  # noqa: FBT001
        """Switch the speaker on, or to standby."""
        await self._set(NODE_POWER, int(powered))
        self._attr_powered = powered
        if not powered:
            self._attr_playback_state = PlaybackState.IDLE
            self._attr_current_media = None
        self._command_done()

    async def volume_set(self, volume_level: int) -> None:
        """Set the volume, from 0 to 100."""
        raw_volume = round(volume_level * self._volume_max / 100)
        if volume_level > 0:
            # the lowest levels are not silence
            raw_volume = max(1, raw_volume)
        await self._set(NODE_VOLUME, raw_volume)
        self._raw_volume = raw_volume
        self._attr_volume_level = volume_level
        self._command_done()

    async def volume_mute(self, muted: bool) -> None:  # noqa: FBT001
        """Mute or unmute the speaker."""
        await self._set(NODE_MUTE, int(muted))
        self._attr_volume_muted = muted
        self._command_done()

    async def play(self) -> None:
        """Resume the source the speaker plays."""
        await self._set(NODE_PLAY_CONTROL, PLAY_CONTROL_PLAY)
        self._stopped = False
        self._resume_deadline = time.monotonic() + RESUME_TIMEOUT
        self._attr_playback_state = PlaybackState.PLAYING
        self._command_done()

    async def pause(self) -> None:
        """Pause the source the speaker plays, or stop one that can not pause, such as radio."""
        await self._halt()
        self._paused_mode = self._mode
        self._resume_deadline = 0.0
        self._attr_playback_state = PlaybackState.PAUSED
        self._command_done()

    async def stop(self) -> None:
        """Stop the source the speaker plays, which for most sources is a pause."""
        if self._attr_playback_state == PlaybackState.PLAYING:
            await self._halt()
        self._stopped = True
        self._paused_mode = None
        self._resume_deadline = 0.0
        self._attr_playback_state = PlaybackState.IDLE
        self._command_done()

    async def next_track(self) -> None:
        """Skip to the next track of the source the speaker plays."""
        await self._set(NODE_PLAY_CONTROL, PLAY_CONTROL_NEXT)
        self._command_done()

    async def previous_track(self) -> None:
        """Skip to the previous track of the source the speaker plays."""
        await self._set(NODE_PLAY_CONTROL, PLAY_CONTROL_PREVIOUS)
        self._command_done()

    async def select_source(self, source: str) -> None:
        """Switch the speaker to one of its sources, or play one of its presets."""
        if preset := next((x for x in self._presets if x.source_id == source), None):
            await self._play_preset(preset)
            return
        mode = next((x for x in self._modes.values() if x.source_id == source), None)
        if mode is None:
            msg = f"{self.name} has no source {source}"
            raise PlayerCommandFailed(msg)
        await self._set(NODE_MODE, mode.key)
        self._mode = mode
        self._preset = None
        self._stopped = False
        self._attr_current_media = None
        self._command_done()

    # --- Internet radio, for the page of the provider ---

    @property
    def radio_source_id(self) -> str | None:
        """Return the id of the internet radio source, None when the speaker has none."""
        return self._radio_mode.source_id if self._radio_mode else None

    async def get_radio_state(self) -> dict[str, Any]:
        """
        Return whether the speaker is on internet radio, its station and its presets.

        :raises FsApiError: The speaker can not be reached.
        """
        state = {
            node: await self._get_optional(node)
            for node in (NODE_POWER, NODE_MODE, NODE_PLAY_STATUS, NODE_PLAY_NAME, NODE_PLAY_CAPS)
        }
        radio = bool(
            state[NODE_POWER] and self._radio_mode and state[NODE_MODE] == self._radio_mode.key
        )
        station = state[NODE_PLAY_NAME] if radio and state[NODE_PLAY_STATUS] else None
        caps = state[NODE_PLAY_CAPS]
        saved = {preset.key: preset.name for preset in self._presets}
        return {
            "radio": radio,
            "station": station,
            "can_save": bool(
                station
                and state[NODE_PLAY_STATUS] in PLAYBACK_STATES
                and isinstance(caps, int)
                and caps & PLAY_CAP_ADD_PRESET
            ),
            "presets": [
                {"slot": key + 1, "name": saved.get(key, "")} for key in range(PRESET_SLOTS)
            ],
        }

    async def browse_radio(
        self, path: list[Step], offset: int, limit: int
    ) -> tuple[list[MenuItem], int]:
        """Return some items of a folder of the radio menu, and how many it has."""
        await self._check_radio()
        return await self._menu.browse(path, offset, limit)

    async def search_radio(
        self, term: str, limit: int
    ) -> tuple[list[tuple[Step, str]], list[MenuItem], int]:
        """Search radio stations, see RadioMenu.search."""
        await self._check_radio()
        return await self._menu.search(term, limit)

    async def play_station(self, path: list[Step], key: int, name: str) -> None:
        """Play a station of the radio menu."""
        await self._check_radio()
        self._command_count += 1
        await self._menu.play(path, key, name)
        self._station_starts(name, self._radio_mode, None)

    async def save_preset(self, slot: int, name: str) -> None:
        """
        Save the station that plays as a preset, in place of the one that was there.

        :param slot: The number of the preset, from 1.
        :param name: The station the user means to save, as another one can play by now.
        """
        state = await self.get_radio_state()
        if not 1 <= slot <= PRESET_SLOTS:
            msg = f"There is no preset {slot}"
            raise PlayerCommandFailed(msg)
        if not state["can_save"] or state["station"] != name:
            msg = f"{name} does not play right now"
            raise PlayerCommandFailed(msg)
        await self._set(NODE_ADD_PRESET, slot - 1)
        # the list of presets follows a little later
        for _ in range(5):
            await asyncio.sleep(0.5)
            await self._read_presets()
            if any((x.key, x.name) == (slot - 1, name) for x in self._presets):
                break
        else:
            msg = f"The speaker did not save {name}"
            raise PlayerCommandFailed(msg)
        self._command_done()

    @property
    def _radio_mode(self) -> Mode | None:
        """Return the internet radio mode."""
        return next((x for x in self._modes.values() if x.name == RADIO_MODE_NAME), None)

    async def _check_radio(self) -> None:
        """Raise when the speaker is not on internet radio, as its menu is that of its mode."""
        if self._radio_mode is None or await self.client.get(NODE_MODE) != self._radio_mode.key:
            msg = f"{self.name} is not on internet radio"
            raise PlayerCommandFailed(msg)

    async def select_sound_mode(self, sound_mode: str) -> None:
        """Select an equalizer preset."""
        key = next((x for x in self._eq_presets if f"eq_{x}" == sound_mode), None)
        if key is None:
            msg = f"{self.name} has no equalizer preset {sound_mode}"
            raise PlayerCommandFailed(msg)
        await self._set(NODE_EQ_PRESET, key)
        self._attr_active_sound_mode = sound_mode
        self._command_done()

    async def set_option(self, option_key: str, option_value: PlayerOptionValueType) -> None:
        """Set the bass or treble."""
        if option_key not in EQ_BANDS:
            msg = f"{self.name} has no option {option_key}"
            raise PlayerCommandFailed(msg)
        value = min(EQ_BAND_MAX, max(EQ_BAND_MIN, int(option_value)))
        await self._set(EQ_BANDS[option_key][1], value)
        for option in self._attr_options:
            if option.key == option_key:
                option.value = value
        self._command_done()

    # --- Internals ---

    @property
    def _poll_task_id(self) -> str:
        return f"poll_{self.protocol_id}"

    @property
    def _output_active(self) -> bool:
        """Return whether Music Assistant plays on the speaker through an audio protocol."""
        return self.player is not None and self.player.resolve_output_protocol() not in (None, self)

    @property
    def _has_cast_protocol(self) -> bool:
        """Return whether the Chromecast provider reaches the speaker too."""
        return self.player is not None and any(
            protocol.provider.domain == "chromecast" and protocol.available
            for protocol in self.player.attached_protocols.values()
        )

    def _command_done(self) -> None:
        """Publish the result of a command, and read soon what else it changed."""
        self._command_count += 1
        self.update_state()
        if self.player is not None:
            self.mass.call_later(1.5, self.poll, task_id=self._poll_task_id)

    @property
    def _source_id(self) -> str | None:
        """Return the source the speaker is on: the preset it plays, else its mode."""
        if self._preset is not None:
            return self._preset.source_id
        return self._mode.source_id if self._mode else None

    async def _play_preset(self, preset: Preset) -> None:
        """Play a preset, which also switches the speaker to the mode of the preset."""
        if await self._get_nav_state() != 1:
            # the speaker only takes a preset while its menu is open to clients
            await self._set(NODE_NAV_STATE, 1)
        await self._set(NODE_SELECT_PRESET, preset.key)
        mode = next((x for x in self._modes.values() if x.name == preset.mode_name), self._mode)
        self._station_starts(preset.name, mode, preset)

    def _station_starts(self, name: str, mode: Mode | None, preset: Preset | None) -> None:
        """Publish that a station was told to play, and read soon whether it does."""
        self._mode = mode
        self._preset = preset
        self._starting_station = name
        self._stopped = False
        # the station takes a few seconds to play, and reads as idle until then
        self._paused_mode = mode
        self._resume_deadline = time.monotonic() + RESUME_TIMEOUT
        self._attr_playback_state = PlaybackState.PLAYING
        self._attr_current_media = PlayerMedia(
            uri=f"{self.protocol_id}/{self._source_id}",
            title=name,
            source_id=self._source_id,
        )
        self._command_done()
        if self.player is not None:
            self.mass.call_later(6, self.poll, task_id=f"{self._poll_task_id}_late")

    async def _get_nav_state(self) -> FsApiValue:
        """Return whether the menu of the speaker is open to clients, None when not known."""
        try:
            return await self._get_optional(NODE_NAV_STATE)
        except FsApiError:
            return None

    async def _read_presets(self) -> None:
        """
        Read the presets saved on the speaker, and list them after its modes.

        :raises FsApiError: The speaker can not be reached or refuses the PIN.
        """
        self._presets_read_at = time.monotonic()
        try:
            items = await self.client.get_list(NODE_PRESETS)
        except FsApiAuthError, FsApiConnectionError:
            raise
        except FsApiError as err:
            # not there, or refused while the speaker is busy: keep what was read before
            self.logger.debug("%s", err)
        else:
            self._presets = [
                Preset(
                    int(item["key"] or 0),
                    str(item["name"]),
                    _mode_name(str(item.get("type") or "")),
                )
                for item in items
                # a slot without a station has no name
                if item.get("name")
            ]
        self._attr_source_list = [
            *(mode.as_source() for mode in self._modes.values() if not mode.is_inactive),
            *(preset.as_source() for preset in self._presets),
        ]

    async def _halt(self) -> None:
        """Pause what plays, or stop it when the speaker says it can only be stopped."""
        caps = await self._get_play_caps()
        only_stops = caps & PLAY_CAP_STOP and not caps & PLAY_CAP_PAUSE
        await self._set(NODE_PLAY_CONTROL, PLAY_CONTROL_STOP if only_stops else PLAY_CONTROL_PAUSE)

    async def _get_play_caps(self) -> int:
        """Return what can be done with what plays, 0 when the speaker does not tell."""
        try:
            caps = await self._get_optional(NODE_PLAY_CAPS)
        except FsApiError:
            return 0
        return caps if isinstance(caps, int) else 0

    async def _set(self, node: str, value: int) -> None:
        """Set a node for a command."""
        # also counted before the request, for a poll that ends while it is under way
        self._command_count += 1
        try:
            await self.client.set(node, value)
        except FsApiError as err:
            msg = f"{self.name} did not accept the command: {err}"
            raise PlayerCommandFailed(msg) from err

    async def _get_optional(self, node: str) -> FsApiValue:
        """Return the value of a node, None when the speaker does not give it."""
        if node in self._missing_nodes:
            return None
        try:
            return await self.client.get(node)
        except FsApiAuthError, FsApiConnectionError:
            raise
        except FsApiNodeError:
            self._missing_nodes.add(node)
        except FsApiError as err:
            # such as the media nodes while nothing plays
            self.logger.debug("%s", err)
        return None

    async def _get_labels(self, node: str) -> dict[int, tuple[str, bool]]:
        """Return the label and selectability of the items of a list node, by key."""
        try:
            items = await self.client.get_list(node)
        except FsApiAuthError, FsApiConnectionError:
            raise
        except FsApiError as err:
            self.logger.debug("%s", err)
            return {}
        return {
            int(item["key"] or 0): (str(item["label"]), item.get("selectable", 1) != 0)
            for item in items
            if item.get("label")
        }

    async def _read_state(self) -> dict[str, FsApiValue]:
        """
        Return the values of the nodes that make up the state.

        :raises FsApiError: The speaker can not be reached or refuses the PIN.
        """
        # one by one: the speaker's small web server does not take parallel requests well
        state = {node: await self._get_optional(node) for node in STATE_NODES}
        playing = state[NODE_POWER] and state[NODE_PLAY_STATUS] in PLAYBACK_STATES
        # what Music Assistant plays is described by its queue
        if (playing or self._paused_mode) and not self._output_active:
            state |= {node: await self._get_optional(node) for node in MEDIA_NODES}
        return state

    def _apply_state(self, state: dict[str, FsApiValue]) -> None:
        """Take over the values read from the speaker."""
        if name := state[NODE_FRIENDLY_NAME]:
            self._attr_name = str(name)
        self._attr_powered = bool(state[NODE_POWER])
        self._attr_volume_muted = bool(state[NODE_MUTE])

        raw_volume = state[NODE_VOLUME]
        # the speaker has fewer steps than Music Assistant, so keep the level that was asked
        # for as long as the speaker is still at the step it was set to
        if isinstance(raw_volume, int) and raw_volume != self._raw_volume:
            self._raw_volume = raw_volume
            self._attr_volume_level = min(100, round(raw_volume * 100 / self._volume_max))

        mode = state[NODE_MODE]
        self._mode = self._modes.get(mode) if isinstance(mode, int) else None
        if not self._output_active:
            self._stream_arrived = False
        elif self._mode and self._mode.is_transport:
            self._stream_arrived = True

        self._apply_playback(state)

        preset = state[NODE_EQ_PRESET]
        self._attr_active_sound_mode = f"eq_{preset}" if preset in self._eq_presets else None
        self._attr_options = [
            PlayerOption(
                key=key,
                name=name,
                type=PlayerOptionType.INTEGER,
                value=value,
                min_value=EQ_BAND_MIN,
                max_value=EQ_BAND_MAX,
                step=1,
            )
            for key, (name, node) in EQ_BANDS.items()
            if isinstance(value := state[node], int)
        ]

    def _match_preset(self, title: str, *, starting: bool) -> str:
        """
        Find the preset that plays by its name, as the speaker does not say which one it is.

        :param title: The name of the station the speaker reports.
        :param starting: Whether the speaker does not play yet, but was told to.
        :return: The name of the station that plays, or is about to.
        """
        if self._starting_station and starting and time.monotonic() < self._resume_deadline:
            # it can still name the station of before
            return self._starting_station
        self._starting_station = None
        self._preset = next(
            (
                preset
                for preset in self._presets
                if self._mode and (preset.name, preset.mode_name) == (title, self._mode.name)
            ),
            None,
        )
        return title

    def _apply_playback(self, state: dict[str, FsApiValue]) -> None:
        """Take over what the speaker plays."""
        status = state[NODE_PLAY_STATUS]
        playback_state = PlaybackState.IDLE
        if self._attr_powered and isinstance(status, int):
            playback_state = PLAYBACK_STATES.get(status, PlaybackState.IDLE)
        if not self._attr_powered or self._mode != self._paused_mode or self._output_active:
            self._paused_mode = None
        if playback_state == PlaybackState.PLAYING:
            self._stopped = False
            self._paused_mode = None
            self._resume_deadline = 0.0
        elif playback_state == PlaybackState.IDLE and self._paused_mode:
            resuming = time.monotonic() < self._resume_deadline
            playback_state = PlaybackState.PLAYING if resuming else PlaybackState.PAUSED
        elif self._stopped:
            playback_state = PlaybackState.IDLE
        self._attr_playback_state = playback_state

        position = state.get(NODE_PLAY_POSITION)
        self._attr_elapsed_time = position / 1000 if isinstance(position, int) else None
        self._attr_elapsed_time_last_updated = time.time() if isinstance(position, int) else None

        title = state.get(NODE_PLAY_NAME) or state.get(NODE_PLAY_TEXT)
        if playback_state == PlaybackState.IDLE:
            self._preset = None
        elif title:
            title = self._match_preset(str(title), starting=status not in PLAYBACK_STATES)
        if playback_state == PlaybackState.IDLE or not title or self._mode is None:
            self._attr_current_media = None
            return
        duration = state.get(NODE_PLAY_DURATION)
        self._attr_current_media = PlayerMedia(
            uri=f"{self.protocol_id}/{self._source_id}",
            title=str(title),
            artist=_text(state.get(NODE_PLAY_ARTIST)),
            album=_text(state.get(NODE_PLAY_ALBUM)),
            image_url=_text(state.get(NODE_PLAY_IMAGE)),
            duration=duration / 1000 if isinstance(duration, int) and duration else None,
            source_id=self._source_id,
            elapsed_time=self._attr_elapsed_time,
            elapsed_time_last_updated=self._attr_elapsed_time_last_updated,
        )


def _mode_name(label: str) -> str:
    """Return the readable name for the label the speaker gives a mode."""
    return MODE_NAMES.get(label.lower(), label)


def _text(value: FsApiValue) -> str | None:
    """Return a value as text, None when it is empty."""
    return str(value) if value else None
