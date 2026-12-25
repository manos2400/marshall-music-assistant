# Marshall Multi-Room Speakers for Music Assistant

Marshall Multi-Room speakers provider for [Music Assistant](https://www.music-assistant.io).

## How does it work?

This provider uses FSAPI to control the speaker: power, volume, sources, equalizer, and whatever
the speaker plays by itself (internet radio, Spotify, Bluetooth).

The radio stations you saved as presets in the Marshall app show up in the source list of the
speaker, so you can play them from Music Assistant too.

The **Marshall radio** page in the main menu browses and searches the speaker's own radio stations,
plays them and saves the one that plays to a preset. Saving replaces the station in that preset.

FSAPI can't stream audio, so music from Music Assistant goes over the speaker's AirPlay,
Chromecast or DLNA. **Keep at least one of those providers enabled**; Music Assistant joins them
into a single player.

## Installation

In Music Assistant, enable the community catalog in the Marketplace and install
**Marshall Multi-Room**.

Speakers are found automatically. If yours isn't, enter its IP address in the advanced settings of
the provider.

## FAQ

#### PIN?

You shouldn't worry about it, the default is `1234`.

#### Which speakers work?

Tested on an Acton Multi-Room. Other Marshall Multi-Room speakers with FSAPI should work too.

## Development

Needs [uv](https://docs.astral.sh/uv/) and ffmpeg. `scripts/run.sh` starts a Music Assistant server
with this provider on <http://localhost:8095>, `uv run pytest` runs the tests.

## Thanks

* To [bun1a](https://github.com/bun1a-dev), for discovering the Marshall FSAPI protocol and for the
  original [Home Assistant integration](https://github.com/bun1a-dev/marshall-multiroom) this
  provider is based on.
