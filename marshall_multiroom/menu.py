"""The internet radio menu of a speaker: its folders, search and stations."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Final

from .fsapi import LIST_START, FsApiClient, FsApiError

NODE_NAV_STATE: Final = "netRemote.nav.state"
NODE_NAV_STATUS: Final = "netRemote.nav.status"
NODE_NAV_DEPTH: Final = "netRemote.nav.depth"
NODE_NAV_COUNT: Final = "netRemote.nav.numItems"
NODE_NAV_LIST: Final = "netRemote.nav.list"
NODE_NAV_SEARCH: Final = "netRemote.nav.searchTerm"
NODE_NAV_OPEN: Final = "netRemote.nav.action.navigate"
NODE_NAV_PLAY: Final = "netRemote.nav.action.selectItem"

NAV_UP: Final = 4294967295
NAV_WAITING: Final = 0
NAV_FAILED: Final = (2, 3)
MENU_TIMEOUT: Final = 15
MAX_DEPTH: Final = 12

TYPE_FOLDER: Final = 0
TYPE_STATION: Final = 1
TYPE_SEARCH: Final = 2
KINDS: Final = {TYPE_FOLDER: "folder", TYPE_STATION: "station", TYPE_SEARCH: "search"}


@dataclass(frozen=True)
class Step:
    """
    One step into the menu.

    :param key: The key of the folder to open.
    :param term: What to search for, when it is a search folder.
    """

    key: int
    term: str = ""


@dataclass(frozen=True)
class MenuItem:
    """An entry of the menu; its kind is folder, station, search or other."""

    key: int
    name: str
    kind: str


class RadioMenu:
    """
    Walks the menu of one speaker.

    The speaker has one menu, that the Marshall app moves around in too. So where it was left is
    only trusted when it still looks the same, and a station is checked by name before it plays.
    """

    def __init__(self, client: FsApiClient) -> None:
        """
        Initialize the menu.

        :param client: The FSAPI client of the speaker.
        """
        self._client = client
        self._lock = asyncio.Lock()
        self._path: list[Step] = []
        # where the search is, once it was found
        self._search_path: list[tuple[Step, str]] | None = None
        # the depth and item count the menu was left with, None when it is not known
        self._left_at: tuple[object, object] | None = None

    async def browse(self, path: list[Step], offset: int, limit: int) -> tuple[list[MenuItem], int]:
        """
        Open a folder and return some of its items, and how many it has.

        :param path: The steps from the root to the folder.
        :param offset: The key of the first item to return.
        :param limit: The most items to return.
        :raises FsApiError: The speaker can not open the folder.
        """
        async with self._lock:
            await self._open(path)
            total = await self._client.get(NODE_NAV_COUNT)
            # the speaker refuses to list a folder without items
            items = [] if total == 0 else await self._read(offset, limit)
        return items, total if isinstance(total, int) else len(items)

    async def search(
        self, term: str, limit: int
    ) -> tuple[list[tuple[Step, str]], list[MenuItem], int]:
        """
        Search stations; the search is a folder at the root or one below it.

        :param term: What to search for.
        :param limit: The most items to return.
        :return: The steps to the results with the names of the folders, the results, their count.
        :raises FsApiError: The speaker has no search, or it failed.
        """
        if self._search_path is None:
            root, _ = await self.browse([], 0, 20)
            folders: list[list[tuple[Step, str]]] = [[]]
            folders += [[(Step(x.key), x.name)] for x in root if x.kind == "folder"]
            for folder in folders:
                items, _ = await self.browse([step for step, _ in folder], 0, 20)
                if found := next((x for x in items if x.kind == "search"), None):
                    self._search_path = [*folder, (Step(found.key), found.name)]
                    break
            else:
                msg = "This speaker has no search"
                raise FsApiError(msg)
        *folder, (search, name) = self._search_path
        path = [*folder, (Step(search.key, term), name)]
        results, total = await self.browse([step for step, _ in path], 0, limit)
        return path, results, total

    async def play(self, path: list[Step], key: int, name: str) -> None:
        """
        Play a station of a folder.

        :param path: The steps from the root to the folder.
        :param key: The key of the station.
        :param name: The name of the station, to be sure the right one plays.
        :raises FsApiError: The speaker does not have the station there, or can not play it.
        """
        async with self._lock:
            await self._open(path)
            if not await self._has_station(key, name):
                # someone else moved the menu: walk to the folder from the start
                self._left_at = None
                await self._open(path)
                if not await self._has_station(key, name):
                    msg = f"{name} is not in this list any more"
                    raise FsApiError(msg)
            await self._client.set(NODE_NAV_PLAY, key)

    async def _has_station(self, key: int, name: str) -> bool:
        return any(
            (item.key, item.name, item.kind) == (key, name, "station")
            for item in await self._read(key, 1)
        )

    async def _open(self, path: list[Step]) -> None:
        """Bring the menu to a folder."""
        if await self._client.get(NODE_NAV_STATE) != 1:
            await self._client.set(NODE_NAV_STATE, 1)
            self._left_at = None
            await self._wait()
        known = self._left_at is not None and self._left_at == await self._position()
        self._left_at = None
        if not known:
            await self._go_to_root()
        shared = 0
        for old, new in zip(self._path, path, strict=False):
            if old != new:
                break
            shared += 1
        while len(self._path) > shared:
            await self._navigate(NAV_UP)
            self._path.pop()
        for step in path[shared:]:
            if step.term:
                await self._client.set(NODE_NAV_SEARCH, step.term)
            await self._navigate(step.key)
            self._path.append(step)
        self._left_at = await self._position()

    async def _go_to_root(self) -> None:
        for _ in range(MAX_DEPTH):
            if not await self._client.get(NODE_NAV_DEPTH):
                break
            await self._navigate(NAV_UP)
        self._path = []

    async def _navigate(self, key: int) -> None:
        await self._client.set(NODE_NAV_OPEN, key)
        await self._wait()

    async def _wait(self) -> None:
        """Wait until the menu is loaded, which the speaker does over the internet."""
        deadline = time.monotonic() + MENU_TIMEOUT
        while (status := await self._client.get(NODE_NAV_STATUS)) == NAV_WAITING:
            if time.monotonic() > deadline:
                msg = "The speaker took too long to open the list"
                raise FsApiError(msg)
            await asyncio.sleep(0.2)
        if status in NAV_FAILED:
            msg = "The speaker could not open the list"
            raise FsApiError(msg)

    async def _position(self) -> tuple[object, object]:
        return await self._client.get(NODE_NAV_DEPTH), await self._client.get(NODE_NAV_COUNT)

    async def _read(self, offset: int, limit: int) -> list[MenuItem]:
        """Return the items from a key on."""
        items = await self._client.get_list(
            NODE_NAV_LIST, limit, after=offset - 1 if offset else LIST_START
        )
        return [
            MenuItem(
                int(item["key"] or 0),
                str(item.get("name") or ""),
                KINDS.get(int(item.get("type") or 0), "other"),
            )
            for item in items
        ]
