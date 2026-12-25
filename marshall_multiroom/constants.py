"""Constants for the Marshall Multi-Room provider."""

from typing import Final

CONF_PIN: Final = "pin"
DEFAULT_PIN: Final = "1234"
PROTOCOL_ID_PREFIX: Final = "marshall_"

POLL_INTERVAL_ACTIVE: Final = 5
POLL_INTERVAL_IDLE: Final = 15
# seconds a source gets to play again after a play command; radio takes three to four
RESUME_TIMEOUT: Final = 10
# seconds between two reads of the saved stations, which change in the Marshall app
PRESETS_INTERVAL: Final = 60
# the presets on the knob; the speaker lists more slots, which nothing on it can reach
PRESET_SLOTS: Final = 7
RADIO_MODE_NAME: Final = "Internet Radio"

# used when the speaker does not report its number of volume steps
DEFAULT_VOLUME_MAX: Final = 32

# used when the speaker does not list its modes or equalizer presets
DEFAULT_MODES: Final[dict[int, str]] = {
    0: "AUX",
    1: "AirPlay",
    4: "Chromecast",
    5: "Bluetooth",
    6: "Internet Radio",
    7: "RCA",
    8: "Spotify",
    9: "Inactive",
}
# readable names for the labels the speakers give their modes
MODE_NAMES: Final[dict[str, str]] = {
    "auxin": "AUX",
    "airplay": "AirPlay",
    "audsync": "Multi-Room",
    "audsyncmc": "Multi-Room",
    "ir": "Internet Radio",
}
DEFAULT_EQ_PRESETS: Final[dict[int, str]] = {
    0: "My EQ",
    1: "Normal",
    2: "Flat",
    3: "Jazz",
    4: "Rock",
    5: "Movie",
    6: "Classic",
    7: "Pop",
    8: "News",
}
EQ_BAND_MIN: Final = 0
EQ_BAND_MAX: Final = 10

NODE_POWER: Final = "netRemote.sys.power"
NODE_VOLUME: Final = "netRemote.sys.audio.volume"
NODE_MUTE: Final = "netRemote.sys.audio.mute"
NODE_MODE: Final = "netRemote.sys.mode"
NODE_EQ_PRESET: Final = "netRemote.sys.audio.eqPreset"
NODE_EQ_BASS: Final = "netRemote.sys.audio.eqCustom.param0"
NODE_EQ_TREBLE: Final = "netRemote.sys.audio.eqCustom.param1"
NODE_FRIENDLY_NAME: Final = "netRemote.sys.info.friendlyName"
NODE_MODEL: Final = "netRemote.sys.info.modelName"
NODE_VERSION: Final = "netRemote.sys.info.version"
NODE_RADIO_ID: Final = "netRemote.sys.info.radioId"
NODE_VOLUME_STEPS: Final = "netRemote.sys.caps.volumeSteps"
NODE_VALID_MODES: Final = "netRemote.sys.caps.validModes"
NODE_EQ_PRESETS: Final = "netRemote.sys.caps.eqPresets"
NODE_NAV_STATE: Final = "netRemote.nav.state"
NODE_ADD_PRESET: Final = "netRemote.play.addPreset"
NODE_PRESETS: Final = "netRemote.nav.presets"
NODE_SELECT_PRESET: Final = "netRemote.nav.action.selectPreset"
NODE_PLAY_STATUS: Final = "netRemote.play.status"
NODE_PLAY_CONTROL: Final = "netRemote.play.control"
NODE_PLAY_CAPS: Final = "netRemote.play.caps"
NODE_PLAY_NAME: Final = "netRemote.play.info.name"
NODE_PLAY_TEXT: Final = "netRemote.play.info.text"
NODE_PLAY_ARTIST: Final = "netRemote.play.info.artist"
NODE_PLAY_ALBUM: Final = "netRemote.play.info.album"
NODE_PLAY_IMAGE: Final = "netRemote.play.info.graphicUri"
NODE_PLAY_DURATION: Final = "netRemote.play.info.duration"
NODE_PLAY_POSITION: Final = "netRemote.play.position"

STATE_NODES: Final = (
    NODE_POWER,
    NODE_VOLUME,
    NODE_MUTE,
    NODE_MODE,
    NODE_EQ_PRESET,
    NODE_EQ_BASS,
    NODE_EQ_TREBLE,
    NODE_FRIENDLY_NAME,
    NODE_PLAY_STATUS,
)
# only read while the speaker plays something Music Assistant does not know about
MEDIA_NODES: Final = (
    NODE_PLAY_NAME,
    NODE_PLAY_TEXT,
    NODE_PLAY_ARTIST,
    NODE_PLAY_ALBUM,
    NODE_PLAY_IMAGE,
    NODE_PLAY_DURATION,
    NODE_PLAY_POSITION,
)

# bits of netRemote.play.caps
PLAY_CAP_PAUSE: Final = 1
PLAY_CAP_STOP: Final = 2
PLAY_CAP_ADD_PRESET: Final = 2048

PLAY_CONTROL_STOP: Final = 0
PLAY_CONTROL_PLAY: Final = 1
PLAY_CONTROL_PAUSE: Final = 2
PLAY_CONTROL_NEXT: Final = 3
PLAY_CONTROL_PREVIOUS: Final = 4
