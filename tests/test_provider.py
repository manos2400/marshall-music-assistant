"""Tests of the provider on a real server, against a simulated speaker."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import cast
from unittest.mock import AsyncMock, patch

import pytest
from music_assistant_models.enums import (
    IdentifierType,
    PlaybackState,
    PlayerFeature,
    ProtocolRole,
    ProviderTier,
)
from music_assistant_models.errors import PlayerCommandFailed
from music_assistant_models.player import DeviceInfo, PlayerMedia
from zeroconf import ServiceStateChange
from zeroconf.asyncio import AsyncServiceInfo

from music_assistant.mass import MusicAssistant
from music_assistant.models.player import Player
from music_assistant.models.player_protocol import PlayerProtocol
from music_assistant.models.player_provider import PlayerProvider
from tests import DOMAIN
from tests.fake_speaker import MAC_ADDRESS, RADIO_ID, FakeSpeaker

ZOUND = "_zound._tcp.local."
PROTOCOL_ID = f"marshall_{RADIO_ID.lower()}"


class FakeAirPlay(PlayerProtocol):
    """The AirPlay receiver of the speaker: an audio protocol of the same device."""

    _attr_role = ProtocolRole.AUDIO

    def __init__(self, provider: PlayerProvider) -> None:
        """Initialize the receiver with the MAC address of the speaker."""
        super().__init__(provider, "airplay_test")
        self._attr_name = "Kitchen AirPlay"
        self._attr_supported_features = {
            PlayerFeature.PLAY_MEDIA,
            PlayerFeature.PAUSE,
            PlayerFeature.VOLUME_SET,
        }
        self._attr_device_info = DeviceInfo(model="Test", manufacturer="Test")
        self._attr_device_info.add_identifier(IdentifierType.MAC_ADDRESS, MAC_ADDRESS)
        self._attr_volume_level = 99
        self.played: list[PlayerMedia] = []

    async def play_media(self, media: PlayerMedia) -> None:
        """Play media."""
        self.played.append(media)
        self._attr_playback_state = PlaybackState.PLAYING
        self.update_state()

    async def stop(self) -> None:
        """Stop."""
        self._attr_playback_state = PlaybackState.IDLE
        self.update_state()


@pytest.fixture
async def speaker() -> AsyncGenerator[FakeSpeaker]:
    """Start a simulated speaker."""
    fake = FakeSpeaker()
    await fake.server.start_server()
    yield fake
    await fake.server.close()


async def _add_provider(mass: MusicAssistant, speaker: FakeSpeaker) -> PlayerProvider:
    """Add the provider, and offer it the speaker."""
    step = await mass.config.setup_provider(DOMAIN)
    assert step.result is not None
    provider = mass.get_provider(step.result["instance_id"])
    assert isinstance(provider, PlayerProvider)
    await provider.setup_speaker(speaker.host, manual=True)  # type: ignore[attr-defined]
    return provider


async def _add_speaker(
    mass: MusicAssistant, speaker: FakeSpeaker
) -> tuple[PlayerProtocol, FakeAirPlay, Player]:
    """Return the control protocol, the AirPlay receiver and the player they share."""
    provider = await _add_provider(mass, speaker)
    control = provider.get_protocol(PROTOCOL_ID)
    assert control is not None
    airplay = FakeAirPlay(provider)
    # as if the AirPlay provider registered it: a player holds one protocol per domain
    other = _OtherProvider(provider)
    airplay._provider = cast(  # noqa: SLF001
        "PlayerProvider", other
    )
    await mass.players.register(airplay)
    assert control.player is not None
    assert airplay.player is control.player
    return control, airplay, control.player


class _OtherProvider:
    """The provider under test, seen under the domain of the AirPlay provider."""

    domain = "airplay"
    instance_id = "airplay"
    protocol_priority = 10

    def __init__(self, provider: PlayerProvider) -> None:
        self._provider = provider

    def __getattr__(self, name: str) -> object:
        return getattr(self._provider, name)


def _source(protocol: PlayerProtocol) -> str | None:
    """Return the active source, read anew (a type checker takes it to be constant)."""
    return protocol.active_source


def _state(player: Player) -> PlaybackState:
    """Return the playback state, read anew."""
    return player.playback_state


async def test_provider_loads(mass: MusicAssistant) -> None:
    """The server loads the provider from this repository as a community provider."""
    assert mass.get_provider_manifest(DOMAIN).tier == ProviderTier.COMMUNITY


async def test_speaker_state(mass: MusicAssistant, speaker: FakeSpeaker) -> None:
    """The state of the speaker is read, with the fallbacks for the lists it does not have."""
    provider = await _add_provider(mass, speaker)
    control = provider.get_protocol(PROTOCOL_ID)
    assert control is not None
    assert control.name == "Kitchen & Bar"
    assert control.powered is True
    assert control.volume_level == 25
    assert control.active_sound_mode == "eq_1"
    assert [(x.key, x.value) for x in control.options] == [("bass", 5), ("treble", 6)]
    assert "Inactive" not in [x.name for x in control.source_list]
    assert control.device_info.identifiers[IdentifierType.MAC_ADDRESS] == MAC_ADDRESS


async def test_speaker_lists(mass: MusicAssistant, speaker: FakeSpeaker) -> None:
    """The volume range, modes and presets of the speaker win over the defaults."""
    speaker.nodes["netRemote.sys.caps.volumeSteps"] = 17
    speaker.lists["netRemote.sys.caps.validModes"] = [
        {"id": "LINE", "selectable": 1, "label": "Line in"},
        {"id": "CAST", "selectable": 0, "label": "Google Cast"},
    ]
    speaker.lists["netRemote.sys.caps.eqPresets"] = [{"label": "Loud"}]
    provider = await _add_provider(mass, speaker)
    control = provider.get_protocol(PROTOCOL_ID)
    assert control is not None
    assert control.volume_level == 50
    assert [(x.name, x.passive) for x in control.source_list] == [
        ("Line in", False),
        ("Google Cast", True),
    ]
    assert [x.name for x in control.sound_mode_list] == ["Loud"]


async def test_wrong_pin(mass: MusicAssistant, speaker: FakeSpeaker) -> None:
    """A speaker that refuses the PIN is not registered."""
    speaker.pin = "0000"
    provider = await _add_provider(mass, speaker)
    assert provider.get_protocol(PROTOCOL_ID) is None


async def test_one_player_with_airplay(mass: MusicAssistant, speaker: FakeSpeaker) -> None:
    """FSAPI and AirPlay are one player, with the volume of the speaker itself."""
    control, airplay, player = await _add_speaker(mass, speaker)
    assert player.get_role(control.protocol_id) == ProtocolRole.CONTROL
    assert player.available
    assert player.volume_level == 25

    await mass.players.cmd_volume_set(player.player_id, 51)
    assert speaker.sets[-1] == ("netRemote.sys.audio.volume", 16)
    assert airplay.volume_level == 99
    # the speaker reads 50, the level that was asked for stays
    await control.poll()
    assert player.volume_level == 51
    # a turn of the knob on the speaker is followed
    speaker.nodes["netRemote.sys.audio.volume"] = 32
    await control.poll()
    assert player.volume_level == 100


async def test_media_goes_to_airplay(mass: MusicAssistant, speaker: FakeSpeaker) -> None:
    """Music Assistant's audio goes out over AirPlay, and a stale mode is no takeover."""
    control, airplay, player = await _add_speaker(mass, speaker)
    speaker.nodes["netRemote.sys.mode"] = 8
    speaker.nodes["netRemote.play.status"] = 2
    await control.poll()
    assert _source(control) == "mode_8"

    await mass.players.play_media(player.player_id, PlayerMedia(uri="http://127.0.0.1/a.mp3"))
    assert airplay.played
    assert player.active_output_protocol == airplay.protocol_id
    await control.poll()
    assert _source(control) is None

    speaker.nodes["netRemote.sys.mode"] = 1
    await control.poll()
    assert _source(control) is None

    # someone picks Bluetooth on the speaker
    speaker.nodes["netRemote.sys.mode"] = 5
    await control.poll()
    assert _source(control) == "mode_5"


async def test_native_playback(mass: MusicAssistant, speaker: FakeSpeaker) -> None:
    """What the speaker plays by itself is shown and controlled."""
    control, _, player = await _add_speaker(mass, speaker)
    speaker.nodes |= {
        "netRemote.sys.mode": 8,
        "netRemote.play.status": 2,
        "netRemote.play.info.name": "Song",
        "netRemote.play.info.artist": "Band",
        "netRemote.play.info.duration": 180000,
        "netRemote.play.position": 30000,
    }
    # the media nodes were not asked for while nothing played
    await control.poll()
    assert _state(player) == PlaybackState.PLAYING
    assert player.active_source == "mode_8"
    assert player.current_media is not None
    assert (player.current_media.title, player.current_media.artist) == ("Song", "Band")
    assert player.current_media.duration == 180

    await mass.players.cmd_pause(player.player_id)
    assert speaker.sets[-1] == ("netRemote.play.control", 2)
    assert _state(player) == PlaybackState.PAUSED

    await mass.players.cmd_next_track(player.player_id)
    assert speaker.sets[-1] == ("netRemote.play.control", 3)


async def test_other_commands(mass: MusicAssistant, speaker: FakeSpeaker) -> None:
    """Source, equalizer, mute and power reach the speaker."""
    _, _, player = await _add_speaker(mass, speaker)
    player_id = player.player_id
    await mass.players.select_source(player_id, "mode_5")
    assert ("netRemote.sys.mode", 5) in speaker.sets
    await mass.players.select_sound_mode(player_id, "eq_4")
    assert speaker.sets[-1] == ("netRemote.sys.audio.eqPreset", 4)
    await mass.players.set_option(player_id, "bass", 9)
    assert speaker.sets[-1] == ("netRemote.sys.audio.eqCustom.param0", 9)
    await mass.players.cmd_volume_mute(player_id, muted=True)
    assert speaker.sets[-1] == ("netRemote.sys.audio.mute", 1)
    await mass.players.cmd_power(player_id, powered=False)
    assert speaker.sets[-1] == ("netRemote.sys.power", 0)
    assert player.powered is False


async def test_speaker_goes_away_and_returns(mass: MusicAssistant, speaker: FakeSpeaker) -> None:
    """An unreachable speaker is unavailable until it answers again."""
    control, _, _ = await _add_speaker(mass, speaker)
    host = control.client.host  # type: ignore[attr-defined]
    control.client.host = "127.0.0.1:1"  # type: ignore[attr-defined]
    await control.poll()
    assert control.available is False
    with pytest.raises(PlayerCommandFailed):
        await control.volume_set(10)
    await control.set_host(host)  # type: ignore[attr-defined]
    assert control.available is True


async def test_mdns_discovery(mass: MusicAssistant, speaker: FakeSpeaker) -> None:
    """A speaker that announces itself is set up at its address, once."""
    provider = await _add_provider(mass, speaker)
    control = provider.get_protocol(PROTOCOL_ID)
    assert control is not None
    assert mass.get_provider_manifest(DOMAIN).mdns_discovery == [ZOUND]
    info = AsyncServiceInfo(ZOUND, f"Kitchen.{ZOUND}", addresses=[bytes([192, 168, 1, 20])])
    with patch.object(type(provider), "setup_speaker", new=AsyncMock()) as setup_speaker:
        for change, found in (
            (ServiceStateChange.Added, info),
            (ServiceStateChange.Removed, info),
            (ServiceStateChange.Updated, None),
        ):
            await provider.on_mdns_service_state_change(info.name, change, found)
    setup_speaker.assert_awaited_once_with("192.168.1.20")

    await provider.setup_speaker(speaker.host)  # type: ignore[attr-defined]
    assert provider.protocols == [control]


async def test_acton_radio(mass: MusicAssistant, speaker: FakeSpeaker) -> None:
    """The modes an Acton reports get readable names, and its radio is stopped, not paused."""
    labels = "AUXIN Airplay Audsync AudsyncMC Google_Cast Bluetooth IR Spotify Standby"
    speaker.lists["netRemote.sys.caps.validModes"] = [
        {"label": label.replace("_", " "), "selectable": int(label in "AUXIN Bluetooth IR Spotify")}
        for label in [*labels.split(), "castsetup-default"]
    ]
    speaker.nodes |= {
        "netRemote.sys.info.modelName": "ActonWiFi",
        "netRemote.sys.mode": 6,
        "netRemote.play.status": 2,
        "netRemote.play.caps": 2050,
        "netRemote.play.info.name": "Jazz FM",
    }
    control, _, player = await _add_speaker(mass, speaker)
    assert control.device_info.model == "ActonWiFi"
    assert [x.name for x in control.source_list if not x.passive] == [
        "AUX",
        "Bluetooth",
        "Internet Radio",
        "Spotify",
    ]
    assert not {"Standby", "castsetup-default"} & {x.name for x in control.source_list}
    assert player.active_source == "mode_6"

    await mass.players.cmd_stop(player.player_id)
    assert speaker.sets[-1] == ("netRemote.play.control", 0)


async def test_radio_resumes(mass: MusicAssistant, speaker: FakeSpeaker) -> None:
    """Paused radio reads as idle on the speaker, is shown as paused, and plays again."""
    speaker.nodes |= {
        "netRemote.sys.mode": 6,
        "netRemote.play.status": 2,
        "netRemote.play.caps": 2050,
        "netRemote.play.info.name": "Jazz FM",
    }
    control, _, player = await _add_speaker(mass, speaker)
    await mass.players.cmd_play_pause(player.player_id)
    assert speaker.sets[-1] == ("netRemote.play.control", 0)
    speaker.nodes["netRemote.play.status"] = 0
    await control.poll()
    assert _state(player) == PlaybackState.PAUSED
    assert player.active_source == "mode_6"
    assert player.current_media is not None
    assert player.current_media.title == "Jazz FM"

    await mass.players.cmd_play_pause(player.player_id)
    assert speaker.sets[-1] == ("netRemote.play.control", 1)
    # the speaker reads as idle until the station plays
    speaker.nodes["netRemote.play.status"] = 0
    await control.poll()
    assert _state(player) == PlaybackState.PLAYING
    speaker.nodes["netRemote.play.status"] = 2
    await control.poll()
    assert _state(player) == PlaybackState.PLAYING


async def test_paused_radio_is_let_go(mass: MusicAssistant, speaker: FakeSpeaker) -> None:
    """Radio stopped on the speaker, or left for another source, is not shown as paused."""
    speaker.nodes |= {
        "netRemote.sys.mode": 6,
        "netRemote.play.status": 2,
        "netRemote.play.caps": 2050,
    }
    control, _, player = await _add_speaker(mass, speaker)
    speaker.nodes["netRemote.play.status"] = 0
    await control.poll()
    assert _state(player) == PlaybackState.IDLE

    speaker.nodes["netRemote.play.status"] = 2
    await control.poll()
    await mass.players.cmd_pause(player.player_id)
    speaker.nodes |= {"netRemote.play.status": 0, "netRemote.sys.mode": 0}
    await control.poll()
    assert _state(player) == PlaybackState.IDLE


async def test_presets(mass: MusicAssistant, speaker: FakeSpeaker) -> None:
    """The stations saved on the speaker are sources, and follow the Marshall app and the knob."""
    speaker.nodes |= {
        "netRemote.nav.state": 0,
        "netRemote.nav.action.selectPreset": 0,
        "netRemote.play.caps": 2050,
        "netRemote.play.info.name": "Old FM",
    }
    speaker.lists["netRemote.nav.presets"] = [
        {"name": "Jazz & Blues", "type": "IR"},
        {"name": "Rock FM", "type": "IR"},
        {"name": "", "type": ""},
    ]
    control, _, player = await _add_speaker(mass, speaker)
    presets = {x.id: x.name for x in player.source_list if x.id.startswith("preset_")}
    assert presets == {"preset_0": "1. Jazz & Blues", "preset_1": "2. Rock FM"}

    await mass.players.select_source(player.player_id, "preset_1")
    assert speaker.sets[-2:] == [
        ("netRemote.nav.state", 1),
        ("netRemote.nav.action.selectPreset", 1),
    ]
    # the speaker switches over, but still names the old station and reads as idle
    speaker.nodes["netRemote.sys.mode"] = 6
    await control.poll()
    assert _state(player) == PlaybackState.PLAYING
    assert player.active_source == "preset_1"
    assert player.current_media is not None
    assert player.current_media.title == "Rock FM"

    # the knob is turned to the other preset
    speaker.nodes |= {"netRemote.play.status": 2, "netRemote.play.info.name": "Jazz & Blues"}
    await control.poll()
    assert _source(control) == "preset_0"

    # paused, a preset stays the source and plays again
    await mass.players.cmd_play_pause(player.player_id)
    speaker.nodes["netRemote.play.status"] = 0
    await control.poll()
    assert _state(player) == PlaybackState.PAUSED
    assert _source(control) == "preset_0"
    await mass.players.cmd_play_pause(player.player_id)
    assert speaker.sets[-1] == ("netRemote.play.control", 1)

    # a station that is no preset is plain internet radio
    speaker.nodes |= {"netRemote.play.status": 2, "netRemote.play.info.name": "Other FM"}
    await control.poll()
    assert _source(control) == "mode_6"
