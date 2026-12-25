"""The page of the provider: find radio stations on a speaker, play them and save them."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from aiohttp import web
from music_assistant_models.errors import InsufficientPermissions, MusicAssistantError

from .fsapi import FsApiError
from .menu import MAX_DEPTH, Step

if TYPE_CHECKING:
    from .player import MarshallPlayer
    from .provider import MarshallProvider

PAGE_FILE: Final = Path(__file__).with_name("page.html")
PAGE_SIZE: Final = 50
MAX_TEXT: Final = 200

type Action = Callable[[MarshallPlayer, dict[str, Any]], Awaitable[dict[str, Any]]]


class RadioPage:
    """Answers the requests of the page; the server has checked the user and the scope."""

    def __init__(self, provider: MarshallProvider, html: str) -> None:
        """
        Initialize the page.

        :param provider: The provider.
        :param html: The content of the page.
        """
        self._provider = provider
        self._html = html
        self._actions: dict[str, Action] = {
            "state": self._state,
            "browse": self._browse,
            "search": self._search,
            "play": self._play,
            "save": self._save,
            "radio": self._radio,
        }

    async def handle(self, request: web.Request, path: str) -> web.Response:
        """
        Answer a request.

        :param request: The request.
        :param path: The path below the root of the page.
        """
        if path == "" and request.method == "GET":
            return web.Response(text=self._html, content_type="text/html")
        if path == "api/speakers" and request.method == "GET":
            return web.json_response(
                {"speakers": [{"id": x.protocol_id, "name": x.name} for x in self._speakers()]}
            )
        action = self._actions.get(path.removeprefix("api/")) if path.startswith("api/") else None
        if action is None or request.method != "POST":
            return _error(404, "Not found")
        try:
            return await self._run(action, await request.json())
        except json.JSONDecodeError, KeyError, TypeError, ValueError:
            return _error(400, "Invalid request")
        except (FsApiError, MusicAssistantError) as err:
            return _error(502, str(err))

    async def _run(self, action: Action, data: dict[str, Any]) -> web.Response:
        """Run an action on the speaker a request names."""
        speaker = next((x for x in self._speakers() if x.protocol_id == data["speaker"]), None)
        if speaker is None:
            return _error(404, "This speaker is not available")
        return web.json_response(await action(speaker, data))

    def _speakers(self) -> list[MarshallPlayer]:
        """Return the speakers that are there and that the user may use."""
        speakers = []
        for speaker in self._provider.speakers:
            if speaker.player is None or not speaker.available:
                continue
            try:
                self._provider.mass.players.check_player_access(speaker.player.player_id)
            except InsufficientPermissions:
                continue
            speakers.append(speaker)
        return speakers

    async def _state(self, speaker: MarshallPlayer, _data: dict[str, Any]) -> dict[str, Any]:
        return await speaker.get_radio_state()

    async def _radio(self, speaker: MarshallPlayer, _data: dict[str, Any]) -> dict[str, Any]:
        if speaker.player is not None and (source := speaker.radio_source_id):
            # through the controller, which stops what Music Assistant plays
            await self._provider.mass.players.select_source(speaker.player.player_id, source)
        return await speaker.get_radio_state()

    async def _browse(self, speaker: MarshallPlayer, data: dict[str, Any]) -> dict[str, Any]:
        offset = max(0, int(data.get("offset", 0)))
        items, total = await speaker.browse_radio(_path(data), offset, PAGE_SIZE)
        return {
            "items": [{"key": x.key, "name": x.name, "kind": x.kind} for x in items],
            "total": total,
        }

    async def _search(self, speaker: MarshallPlayer, data: dict[str, Any]) -> dict[str, Any]:
        term = str(data["term"]).strip()[:MAX_TEXT]
        path, items, total = await speaker.search_radio(term, PAGE_SIZE)
        return {
            "path": [{"key": x.key, "name": name, "term": x.term} for x, name in path],
            "items": [{"key": x.key, "name": x.name, "kind": x.kind} for x in items],
            "total": total,
        }

    async def _play(self, speaker: MarshallPlayer, data: dict[str, Any]) -> dict[str, Any]:
        await speaker.play_station(_path(data), int(data["key"]), str(data["name"]))
        return {}

    async def _save(self, speaker: MarshallPlayer, data: dict[str, Any]) -> dict[str, Any]:
        await speaker.save_preset(int(data["slot"]), str(data["name"]))
        return await speaker.get_radio_state()


def _path(data: dict[str, Any]) -> list[Step]:
    """Return the steps of a request."""
    steps = [Step(int(x["key"]), str(x.get("term") or "")[:MAX_TEXT]) for x in data["path"]]
    if len(steps) > MAX_DEPTH or any(step.key < 0 for step in steps):
        msg = "invalid path"
        raise ValueError(msg)
    return steps


def _error(status: int, message: str) -> web.Response:
    return web.json_response({"error": message}, status=status)
