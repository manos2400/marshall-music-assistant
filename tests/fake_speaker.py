"""A simulated speaker: an HTTP server that answers FSAPI requests from a table of nodes."""

from __future__ import annotations

from typing import Any
from xml.sax.saxutils import escape

from aiohttp import web
from aiohttp.test_utils import TestServer

RADIO_ID = "00:22:61:ab:cd:ef"
MAC_ADDRESS = RADIO_ID.upper()


class FakeSpeaker:
    """A speaker with the nodes of a Marshall Multi-Room speaker."""

    def __init__(self) -> None:
        """Initialize a speaker that is on, idle and in AUX mode."""
        self.pin = "1234"
        self.nodes: dict[str, int | str] = {
            "netRemote.sys.power": 1,
            "netRemote.sys.audio.volume": 8,
            "netRemote.sys.audio.mute": 0,
            "netRemote.sys.mode": 0,
            "netRemote.sys.audio.eqPreset": 1,
            "netRemote.sys.audio.eqCustom.param0": 5,
            "netRemote.sys.audio.eqCustom.param1": 6,
            "netRemote.sys.info.friendlyName": "Kitchen & Bar",
            "netRemote.sys.info.version": "1.2.3",
            "netRemote.sys.info.radioId": RADIO_ID,
            "netRemote.play.status": 0,
            "netRemote.play.control": 0,
        }
        self.lists: dict[str, list[dict[str, Any]]] = {}
        self.sets: list[tuple[str, int]] = []
        # the radio menu: a folder is a list of (name, type, content), see _navigate
        self.menu: list[Any] = []
        self.menu_path: list[list[Any]] = []
        app = web.Application()
        app.router.add_get("/fsapi/{operation}/{path:.*}", self._handle)
        self.server = TestServer(app)

    @property
    def host(self) -> str:
        """Return the address of the speaker, with its port."""
        return f"{self.server.host}:{self.server.port}"

    def navigate(self, key: int) -> None:
        """Open a folder of the menu by its key, 4294967295 for the one above."""
        if key == 4294967295:
            self.menu_path.pop()
        else:
            content = (self.menu_path[-1] if self.menu_path else self.menu)[key][2]
            if callable(content):
                content = content(self.nodes["netRemote.nav.searchTerm"])
            self.menu_path.append(content)
        items = self.menu_path[-1] if self.menu_path else self.menu
        self.lists["netRemote.nav.list"] = [{"name": x[0], "type": x[1]} for x in items]
        self.nodes["netRemote.nav.depth"] = len(self.menu_path)
        self.nodes["netRemote.nav.numItems"] = len(items)

    def add_radio(self) -> None:
        """Put the speaker on internet radio, with a menu and presets."""
        many = [(f"Station {i}", 1, None) for i in range(60)]
        self.menu = [
            ("Local", 0, [("Local FM", 1, None)]),
            ("My Favourites", 0, []),
            (
                "Stations",
                0,
                [
                    ("Popular", 0, many),
                    ("Search", 2, lambda term: [(f"{term} 1", 1, None), (f"{term} 2", 1, None)]),
                ],
            ),
        ]
        self.nodes |= {
            "netRemote.sys.mode": 6,
            "netRemote.play.status": 2,
            "netRemote.play.caps": 2050,
            "netRemote.play.info.name": "Local FM",
            "netRemote.play.addPreset": 0,
            "netRemote.nav.state": 1,
            "netRemote.nav.status": 1,
            "netRemote.nav.searchTerm": "",
            "netRemote.nav.action.navigate": 0,
            "netRemote.nav.action.selectItem": 0,
        }
        self.lists["netRemote.nav.presets"] = [{"name": "", "type": ""} for _ in range(15)]
        self.lists["netRemote.nav.presets"][0] = {"name": "Old FM", "type": "IR"}
        # the Marshall app left the menu in a folder
        self.navigate(0)

    async def _handle(self, request: web.Request) -> web.Response:
        if request.query.get("pin") != self.pin:
            return web.Response(status=403)
        operation, path = request.match_info["operation"], request.match_info["path"]
        if operation == "LIST_GET_NEXT":
            node, _, after = path.rpartition("/")
            return self._list(node, int(after), int(request.query["maxItems"]))
        if path not in self.nodes:
            return _answer("FS_NODE_DOES_NOT_EXIST")
        if operation == "SET":
            self._set(path, request.query["value"])
            return _answer("FS_OK")
        return _answer("FS_OK", f"<value>{_value(self.nodes[path])}</value>")

    def _list(self, node: str, after: int, limit: int) -> web.Response:
        if node not in self.lists:
            return _answer("FS_NODE_DOES_NOT_EXIST")
        if node == "netRemote.nav.list" and not self.lists[node]:
            return _answer("FS_FAIL")
        start = 0 if after == 4294967295 else after + 1
        items = "".join(
            f'<item key="{key}">'
            + "".join(f'<field name="{k}">{_value(v)}</field>' for k, v in item.items())
            + "</item>"
            for key, item in list(enumerate(self.lists[node]))[start : start + limit]
        )
        return _answer("FS_OK", items + "<listend/>")

    def _set(self, path: str, raw: str) -> None:
        if path == "netRemote.nav.searchTerm":
            self.nodes[path] = raw
            return
        value = int(raw)
        self.sets.append((path, value))
        self.nodes[path] = value
        if path == "netRemote.play.control":
            self.nodes["netRemote.play.status"] = {0: 6, 1: 2, 2: 3}.get(value, 2)
        elif path == "netRemote.nav.action.navigate":
            self.navigate(value)
        elif path == "netRemote.nav.action.selectItem":
            name = self.lists["netRemote.nav.list"][value]["name"]
            self.nodes |= {"netRemote.play.info.name": name, "netRemote.play.status": 2}
        elif path == "netRemote.play.addPreset":
            name = self.nodes["netRemote.play.info.name"]
            self.lists["netRemote.nav.presets"][value] = {"name": name, "type": "IR"}


def _value(value: int | str) -> str:
    if isinstance(value, int):
        return f"<u32>{value}</u32>"
    return f"<c8_array>{escape(value)}</c8_array>"


def _answer(status: str, content: str = "") -> web.Response:
    return web.Response(
        text=f'<?xml version="1.0" encoding="UTF-8"?>\r\n<fsapiResponse><status>{status}</status>'
        f"{content}</fsapiResponse>",
        content_type="text/xml",
    )
