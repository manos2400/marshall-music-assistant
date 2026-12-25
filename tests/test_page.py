"""Tests of the page to find radio stations, through the page route of a real server."""

from __future__ import annotations

import sys
from collections.abc import AsyncGenerator
from typing import Any

import pytest
from aiohttp import ClientSession
from music_assistant_models.auth import UserRole
from music_assistant_models.errors import InsufficientPermissions

from music_assistant.mass import MusicAssistant
from tests import DOMAIN
from tests.fake_speaker import RADIO_ID, FakeSpeaker
from tests.test_provider import _add_speaker

SPEAKER = f"marshall_{RADIO_ID}"
SEARCH = [{"key": 2}, {"key": 1, "term": "jazz"}]


@pytest.fixture
async def speaker() -> AsyncGenerator[FakeSpeaker]:
    """Start a simulated speaker on internet radio."""
    fake = FakeSpeaker()
    fake.add_radio()
    await fake.server.start_server()
    yield fake
    await fake.server.close()


class Page:
    """A client of the page."""

    def __init__(self, session: ClientSession, address: str) -> None:
        """Initialize the client."""
        self.session = session
        self.address = address

    async def __call__(self, action: str, status: int = 200, **data: Any) -> dict[str, Any]:
        """Send an action for the speaker and return the answer."""
        async with self.session.post(
            f"{self.address}api/{action}", json={"speaker": SPEAKER, **data}
        ) as response:
            assert response.status == status, await response.text()
            answer: dict[str, Any] = await response.json()
            return answer


@pytest.fixture
async def page(
    mass: MusicAssistant, speaker: FakeSpeaker, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[Page]:
    """Open the page as an admin."""
    await _add_speaker(mass, speaker)
    # the simulated radio service needs no rest between loads
    menu = sys.modules[f"music_assistant.providers.{DOMAIN}.menu"]
    monkeypatch.setattr(menu, "LOAD_WINDOW", 0)
    monkeypatch.setattr(menu, "EMPTY_PAUSE", 0)
    user = await mass.webserver.auth.create_user("tester", UserRole.ADMIN)
    provider = mass.get_provider(DOMAIN)
    assert provider is not None
    assert provider.manifest.page is not None
    address = mass.webserver.provider_pages.create_address(
        user.user_id, provider, provider.manifest.page.scope
    )
    async with ClientSession() as session:
        yield Page(session, f"{_base_url(mass)}/{address}")


def _base_url(mass: MusicAssistant) -> str:
    runner = mass.webserver._server._apprunner  # noqa: SLF001
    assert runner is not None
    host, port = runner.addresses[0][:2]
    return f"http://{host}:{port}"


async def test_page_is_served(page: Page) -> None:
    """The page and its list of speakers are served, and nothing else."""
    async with page.session.get(page.address) as response:
        assert response.status == 200
        assert "Marshall radio" in await response.text()
    async with page.session.get(f"{page.address}api/speakers") as response:
        assert await response.json() == {"speakers": [{"id": SPEAKER, "name": "Kitchen & Bar"}]}
    await page("nothing", status=404)
    await page("browse", status=400)
    await page("browse", status=400, path=[{"key": -1}])
    await page("state", status=404, speaker="other")


async def test_browse(page: Page, speaker: FakeSpeaker) -> None:
    """Folders open from wherever the menu was, in parts."""
    root = await page("browse", path=[])
    assert [(x["name"], x["kind"]) for x in root["items"]] == [
        ("Local", "folder"),
        ("My Favourites", "folder"),
        ("Stations", "folder"),
    ]
    assert await page("browse", path=[{"key": 1}]) == {"items": [], "total": 0}
    popular = [{"key": 2}, {"key": 0}]
    first = await page("browse", path=popular)
    assert (first["total"], len(first["items"])) == (60, 50)
    rest = await page("browse", path=popular, offset=50)
    assert [x["key"] for x in rest["items"]] == list(range(50, 60))
    # the Marshall app moves the menu, the folder still opens
    speaker.navigate(4294967295)
    again = await page("browse", path=popular)
    assert again["items"] == first["items"]


async def test_radio_service_fails(page: Page, speaker: FakeSpeaker) -> None:
    """A list that came back empty is loaded once more; a root that stays empty is an error."""
    speaker.navigate(4294967295)
    speaker.menu_reloads = 2
    speaker.show_menu()
    answer = await page("browse", status=502, path=[])
    assert "radio service" in answer["error"]
    assert len((await page("browse", path=[]))["items"]) == 3

    speaker.empty_answers = 1
    assert len((await page("browse", path=[{"key": 2}]))["items"]) == 2
    speaker.empty_answers = 1
    assert (await page("browse", path=SEARCH))["total"] == 2


async def test_loads_are_spared(page: Page, speaker: FakeSpeaker) -> None:
    """The radio service only takes a few loads in a row, so none is wasted."""

    def loads() -> int:
        return sum(1 for node, _ in speaker.sets if node == "netRemote.nav.action.navigate")

    await page("browse", path=[])
    before = loads()
    # straight to the folder with the search, without trying the others
    await page("search", term="jazz")
    assert loads() == before + 2
    # what was read before is not loaded again
    for path in ([], [{"key": 2}], SEARCH):
        await page("browse", path=path)
    assert loads() == before + 2
    # nor is the folder to play from, as the menu is still there
    await page("play", path=SEARCH, key=0, name="jazz 1")
    assert loads() == before + 2


async def test_search_and_play(page: Page, speaker: FakeSpeaker, mass: MusicAssistant) -> None:
    """A search finds stations, and the one that is picked plays."""
    found = await page("search", term="jazz")
    assert [x["name"] for x in found["items"]] == ["jazz 1", "jazz 2"]
    assert [(x["key"], x["term"]) for x in found["path"]] == [(2, ""), (1, "jazz")]
    again = await page("search", term="rock")
    assert [x["name"] for x in again["items"]] == ["rock 1", "rock 2"]

    await page("play", path=SEARCH, key=1, name="jazz 2")
    assert speaker.nodes["netRemote.play.info.name"] == "jazz 2"
    player = next(iter(mass.players.all_players()))
    assert player.current_media is not None
    assert player.current_media.title == "jazz 2"

    # a list that changed plays nothing else instead
    await page("play", status=502, path=SEARCH, key=1, name="jazz 9")
    assert speaker.nodes["netRemote.play.info.name"] == "jazz 2"


async def test_save(page: Page, speaker: FakeSpeaker) -> None:
    """The station that plays is saved to the preset that was picked, and only that one."""
    state = await page("state")
    assert state["can_save"] is True
    assert [x["name"] for x in state["presets"]] == ["Old FM", *[""] * 6]
    state = await page("save", slot=7, name="Local FM")
    assert speaker.sets[-1] == ("netRemote.play.addPreset", 6)
    assert [x["name"] for x in state["presets"]] == ["Old FM", *[""] * 5, "Local FM"]

    sets = len(speaker.sets)
    await page("save", status=502, slot=8, name="Local FM")
    await page("save", status=502, slot=0, name="Local FM")
    # another station plays by now than the user saw
    await page("save", status=502, slot=1, name="Other FM")
    speaker.nodes["netRemote.play.status"] = 0
    await page("save", status=502, slot=1, name="Local FM")
    assert len(speaker.sets) == sets


async def test_other_source(page: Page, speaker: FakeSpeaker) -> None:
    """The menu is only used on internet radio, which the page can switch to."""
    speaker.nodes["netRemote.sys.mode"] = 0
    assert (await page("state"))["radio"] is False
    await page("browse", status=502, path=[])
    assert (await page("radio"))["radio"] is True
    assert ("netRemote.sys.mode", 6) in speaker.sets


async def test_player_access(
    page: Page, mass: MusicAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A user only gets the speakers they may use."""

    def refuse(player_id: str) -> None:
        raise InsufficientPermissions(player_id)

    monkeypatch.setattr(mass.players, "check_player_access", refuse)
    async with page.session.get(f"{page.address}api/speakers") as response:
        assert await response.json() == {"speakers": []}
    await page("state", status=404)
