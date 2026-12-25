"""Minimal async client for FSAPI, the local HTTP API of Frontier Silicon modules."""

from __future__ import annotations

from http import HTTPStatus
from xml.etree import ElementTree as ET

import aiohttp

TIMEOUT = aiohttp.ClientTimeout(total=5)
LIST_START = 4294967295
# the speaker drops a connection that is used again, and a command must not be sent twice
HEADERS = {"Connection": "close"}

type FsApiValue = int | str | None


class FsApiError(Exception):
    """The speaker refused a request."""


class FsApiNodeError(FsApiError):
    """The speaker does not have the requested node."""


class FsApiAuthError(FsApiError):
    """The speaker refused the PIN."""


class FsApiConnectionError(FsApiError):
    """The speaker could not be reached or gave no FSAPI answer."""


class FsApiClient:
    """Thin wrapper around the FSAPI operations of one speaker."""

    def __init__(self, host: str, pin: str, session: aiohttp.ClientSession) -> None:
        """
        Initialize the client.

        :param host: Address of the speaker, with a port when it is not 80.
        :param pin: PIN of the speaker.
        :param session: The HTTP session to use.
        """
        self.host = host
        self._pin = pin
        self._session = session

    async def get(self, node: str) -> FsApiValue:
        """Return the value of a node."""
        root = await self._request("GET", node)
        value = root.find("value")
        return None if value is None else _parse_value(value)

    async def set(self, node: str, value: int | str) -> None:
        """Set the value of a node."""
        await self._request("SET", node, value=str(value))

    async def get_list(
        self, node: str, max_items: int = 100, after: int = LIST_START
    ) -> list[dict[str, FsApiValue]]:
        """
        Return the items of a list node, each with its integer key as ``key``.

        :param node: The list node.
        :param max_items: The most items to return.
        :param after: The key of the item before the first one to return.
        """
        root = await self._request("LIST_GET_NEXT", f"{node}/{after}", maxItems=str(max_items))
        items: list[dict[str, FsApiValue]] = []
        for element in root.findall("item"):
            item: dict[str, FsApiValue] = {"key": int(element.get("key", "0"))}
            for field in element.findall("field"):
                item[field.get("name", "")] = _parse_value(field)
            items.append(item)
        return items

    async def _request(self, operation: str, path: str, **params: str) -> ET.Element:
        """Send a request and return the root of a successful answer."""
        url = f"http://{self.host}/fsapi/{operation}/{path}"
        try:
            async with self._session.get(
                url, params={"pin": self._pin, **params}, timeout=TIMEOUT, headers=HEADERS
            ) as response:
                if response.status == HTTPStatus.FORBIDDEN:
                    msg = f"{self.host} refused the PIN"
                    raise FsApiAuthError(msg)
                if response.status != HTTPStatus.OK:
                    msg = f"{self.host} answered {operation} {path} with HTTP {response.status}"
                    raise FsApiConnectionError(msg)
                # some firmware declares no charset, the content is always UTF-8
                content = (await response.read()).decode("utf-8", errors="replace")
        except (aiohttp.ClientError, TimeoutError, OSError) as err:
            msg = f"Could not reach {self.host}: {err or type(err).__name__}"
            raise FsApiConnectionError(msg) from err
        try:
            root = ET.fromstring(content.strip())  # noqa: S314 - from a device on the local network
        except ET.ParseError as err:
            msg = f"{self.host} gave an invalid answer to {operation} {path}: {err}"
            raise FsApiConnectionError(msg) from err
        status = root.findtext("status")
        if status == "FS_NODE_DOES_NOT_EXIST":
            msg = f"{self.host} has no {path}"
            raise FsApiNodeError(msg)
        # FS_LIST_END: a list without (further) items
        if status not in ("FS_OK", "FS_LIST_END"):
            msg = f"{self.host} refused {operation} {path}: {status}"
            raise FsApiError(msg)
        return root


def _parse_value(parent: ET.Element) -> FsApiValue:
    """Return the typed value held by a value or field element."""
    if (child := next(iter(parent), None)) is None:
        return None
    text = (child.text or "").strip()
    if child.tag in ("u8", "u16", "u32", "s8", "s16", "s32"):
        try:
            return int(text)
        except ValueError:
            return None
    return text
