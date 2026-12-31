"""The browser in the person's hand (`window/window.py`), for the page that shows it to them.

It has no network but the way out below, that goes wherever they go and writes nothing down. When they are
done, what the sites gave them to be known by is kept with the keys, and the assistant's browser gets it with
fake values.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from contextlib import suppress
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from genius.clock import Clock
from genius.door import DIAL, outside
from genius.http import Refused, answer, read_head
from genius.sites import Sites, site_of
from genius.store import Notice
from genius.wall import copy, opening

LOG = logging.getLogger("window")
WIDE, HIGH = (500, 1920), (400, 1920)  # what a screen may measure
OPENING, CLOSING = 45, 30  # seconds
DONE = (
    "They are done with the browser. This is what {sites} may know them by now: {paths}. Load it in yours "
    "with `playwright-cli state-load`, and look whether you are in."
)
CLOSED = "They closed the browser before they said that they were done."
Pipe = tuple[asyncio.StreamReader, asyncio.StreamWriter]


class Window:
    def __init__(
        self,
        folder: Path,
        page: str,
        sites: Sites,
        clock: Clock,
        say: Callable[[str, str, str], Awaitable[None]],
        told: Callable[[str | Notice], Awaitable[None]],
        label: str,
        language: str = "pt-BR",
    ) -> None:
        self.folder, self.page, self.sites, self.clock = folder, page, sites, clock
        self.say, self.told, self.label = say, told, label
        self.language = language
        self.url, self.state = "", dict[str, Any]()  # where the assistant asked them to go, and from what
        self.reroute: dict[str, str] = {}  # tests only: host -> address
        self._going: set[asyncio.Task[None]] = set()

    async def give(self, url: str, why: str, state: dict[str, Any]) -> str:
        """The assistant needs them there. They get a button in the chat."""
        if not self.page:
            raise ValueError("there is no browser for them here")
        if urlsplit(url).scheme != "https" or not urlsplit(url).hostname:
            raise ValueError("it has to be a page, with https")
        self.url, self.state = url, state
        await self.say(why, self.page, self.label)
        return "They have the button. Go on with something else: you will be told when they are done."

    async def is_open(self) -> bool:
        return (await self._hand({"do": "state"}, 5)).get("state") == "open"

    async def open(self, width: int, height: int) -> bool:
        wide, high = min(max(width, WIDE[0]), WIDE[1]), min(max(height, HIGH[0]), HIGH[1])
        asked: dict[str, object] = {"do": "open", "url": self.url or "about:blank", "size": f"{wide}x{high}"}
        asked |= {"zone": self.clock.zone, "language": self.language, "state": self.sites.open(self.state)}
        return bool((await self._hand(asked, OPENING)).get("ok"))

    async def screen(self) -> Pipe:
        """What is on it, and what they do there. Nothing of it is written down."""
        return await asyncio.open_unix_connection(self.folder / "screen.sock")

    def done(self) -> None:
        self._going.add(task := asyncio.create_task(self._done()))
        task.add_done_callback(self._going.discard)

    async def _done(self) -> None:
        left = (await self._hand({"do": "close"}, CLOSING)).get("left") or {}
        asked, self.url, self.state = self.url, "", {}
        if not asked:
            return  # they opened it by themselves, for themselves
        if not left:
            await self.told(CLOSED)
            return
        hosts = [urlsplit(url).hostname or "" for url in (asked, *left["urls"])]
        sites = list(dict.fromkeys(site_of(host) for host in hosts if "." in host))
        paths = [self.sites.meet(site, left) for site in sites]
        text = DONE.format(sites=" and ".join(sites), paths=", ".join(paths))
        links = {f"session {site}": self.clock.store.fact(f"session {site}") for site in sites}
        await self.told(Notice(text, links))

    async def _hand(self, asked: dict[str, object], wait: float) -> dict[str, Any]:
        """One word to the browser, and what it answers."""
        try:
            async with asyncio.timeout(wait):
                reader, writer = await asyncio.open_unix_connection(self.folder / "hand.sock", limit=1 << 24)
                writer.write(json.dumps(asked).encode() + b"\n")
                await writer.drain()
                said: dict[str, Any] = json.loads(await reader.readline())
                writer.close()
                return said
        except (OSError, ValueError) as error:
            LOG.warning("%s: %s", asked["do"], type(error).__name__)
            return {}

    async def way_out(self) -> asyncio.Server:
        """It takes them wherever they go, but for inside the house."""

        async def go(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            with suppress(OSError, ValueError):
                head = await read_head(reader) or b""
                method, target, _ = head.split(b"\r\n", 1)[0].decode("latin1").split(" ", 2)
                host, _, port = target.rpartition(":")
                if method != "CONNECT" or port != "443":
                    writer.write(answer(405, "https only"))
                    return writer.close()
                try:
                    at = self.reroute.get(host, "").rpartition(":")
                    up, out = await (asyncio.open_connection(at[0], int(at[2])) if at[0] else dial(host))
                except Refused as no:
                    writer.write(answer(no.status, no.text))
                    return writer.close()
                writer.write(b"HTTP/1.1 200 OK\r\n\r\n")
                await writer.drain()
                await either(copy(reader, out), copy(up, writer))
                out.close()
            writer.close()

        return await opening(self.folder / "out.sock", go, 1 << 20)


async def dial(host: str) -> Pipe:
    last: OSError = OSError("nowhere to go")
    for address in await outside(host, 443):
        try:
            async with asyncio.timeout(DIAL):
                return await asyncio.open_connection(address, 443)
        except OSError as error:
            last = error
    raise Refused(502, f"could not reach {host}") from last


async def either(one: Awaitable[None], other: Awaitable[None]) -> None:
    """Both ways of a talk, until one of them ends."""
    tasks = [asyncio.ensure_future(one), asyncio.ensure_future(other)]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
