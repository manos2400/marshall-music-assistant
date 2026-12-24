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
        app = web.Application()
        app.router.add_get("/fsapi/{operation}/{path:.*}", self._handle)
        self.server = TestServer(app)

    @property
    def host(self) -> str:
        """Return the address of the speaker, with its port."""
        return f"{self.server.host}:{self.server.port}"

    async def _handle(self, request: web.Request) -> web.Response:
        if request.query.get("pin") != self.pin:
            return web.Response(status=403)
        operation, path = request.match_info["operation"], request.match_info["path"]
        if operation == "LIST_GET_NEXT":
            node = path.rpartition("/")[0]
            if node not in self.lists:
                return _answer("FS_NODE_DOES_NOT_EXIST")
            items = "".join(
                f'<item key="{key}">'
                + "".join(f'<field name="{k}">{_value(v)}</field>' for k, v in item.items())
                + "</item>"
                for key, item in enumerate(self.lists[node])
            )
            return _answer("FS_OK", items + "<listend/>")
        if path not in self.nodes:
            return _answer("FS_NODE_DOES_NOT_EXIST")
        if operation == "SET":
            value = int(request.query["value"])
            self.sets.append((path, value))
            self.nodes[path] = value
            if path == "netRemote.play.control":
                self.nodes["netRemote.play.status"] = {0: 6, 1: 2, 2: 3}.get(value, 2)
            return _answer("FS_OK")
        return _answer("FS_OK", f"<value>{_value(self.nodes[path])}</value>")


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
