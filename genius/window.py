"""The browser in the person's hand (`window/window.py`), for the page that shows it to them.

It has no network but the way out below, that goes wherever they go and writes nothing down. When they are
done, what the site that the assistant asked for gave them to be known by is kept with the keys, and the
assistant's browser gets it with fake values.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from contextlib import suppress
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from genius.approvals import DAY
from genius.clock import Clock
from genius.door import DIAL, outside
from genius.http import Refused, answer, read_head
from genius.rules import is_site, site_of
from genius.sites import Sites
from genius.store import Notice
from genius.wall import copy, either, opening

LOG = logging.getLogger("window")
WIDE, HIGH = (500, 1920), (400, 1920)  # what a screen may measure
OPENING, CLOSING = 45, 30  # seconds
DONE = (
    "They are done with the browser. This is what {site} may know them by now: {path}. Load it in yours with "
    "`playwright-cli state-load`, and look whether you are in. Nothing else that was open came with it, nor "
    "what who signed them in knows them by."
)
# What the last button opens, and what they have begun. `genius/restore.py` takes both facts out of a copy.
WANTED, OPENED = "window", "window opened"
Pipe = tuple[asyncio.StreamReader, asyncio.StreamWriter]


class Window:
    def __init__(
        self,
        folder: Path,
        page: str,
        sites: Sites,
        clock: Clock,
        told: Callable[..., Awaitable[None]],
        label: str,
        language: str = "pt-BR",
    ) -> None:
        self.folder, self.page, self.sites, self.clock = folder, page, sites, clock
        self.told, self.label = told, label
        self.language = language
        self.reroute: dict[str, str] = {}  # tests only: host -> address
        self._ending: dict[str, asyncio.Task[str]] = {}  # by the button that opened it
        self.finished: dict[str, str] = {}  # the site of each button, for the page that says so

    def _kept(self, name: str) -> dict[str, Any]:
        """One of the two, while it is good: for a day since it came or was opened, and never when the chat
        refused it."""
        found: dict[str, Any] = json.loads(self.clock.store.fact(name) or "{}")
        good = time.time() - found.get("at", 0) < DAY
        return found if good and not self.clock.store.refused(found.get("receipt", "")) else {}

    def _waiting(self) -> list[dict[str, Any]]:
        """What they have not finished, the last button first."""
        return [one for name in (WANTED, OPENED) if (one := self._kept(name))]

    def asked(self, button: str) -> dict[str, Any]:
        """What this button opens, and no other: nothing once it is done, or a newer one took its place."""
        return next((one for one in self._waiting() if one["button"] == button), {})

    def _now(self, button: str, kept: str) -> dict[str, str]:
        """The fact where what this button opens is, if it still is, with what is kept of it from now on."""
        return {name: kept for name in (WANTED, OPENED) if self._kept(name).get("button") == button}

    @property
    def site(self) -> str:
        """The one that the assistant still waits for, if there is one."""
        return str(next((one["site"] for one in self._waiting()), ""))

    def expire(self) -> None:
        """What nobody finished does not stay, nor the cookies that came with it."""
        for name in (WANTED, OPENED):
            if self.clock.store.fact(name) and not self._kept(name):
                self.clock.store.fact(name, "")

    def give(
        self, url: str, site: str, state: dict[str, Any]
    ) -> tuple[dict[str, str], dict[str, dict[str, Any]]]:
        """The assistant needs them there, to go in one site. What makes the button in the chat, at an address
        of its own, and what is kept with it, because the tap may come after a restart."""
        if not self.page:
            raise ValueError("there is no browser for them here")
        if urlsplit(url).scheme != "https" or not urlsplit(url).hostname:
            raise ValueError("it has to be a page, with https")
        site = site_of(urlsplit(site if "//" in site else f"https://{site}").hostname or "")
        if not is_site(site):
            raise ValueError("`site` has to be the one that you need to go in, like loja.com.br")
        try:
            self.sites.open(state)  # as it will be when they tap
        except AttributeError, LookupError, TypeError, ValueError:
            raise ValueError("the state has to be the file that `playwright-cli state-save` made") from None
        button = uuid4().hex
        kept = {"button": button, "url": url, "site": site, "state": state, "at": time.time()}
        return {"link": f"{self.page}/{button}", "label": self.label}, {WANTED: kept}

    async def shown(self) -> str | None:
        """The button that opened what is there now, or nothing when it is only theirs. The browser says it
        and not this service, that may fall before the browser hears."""
        said = await self._hand({"do": "state"}, 5)
        return str(said.get("for", "")) if said.get("state") == "open" else None

    async def open(self, button: str, width: int, height: int) -> str:
        """What this button asks for, or with none a browser only for them, whatever else waits. If it does
        not open, this is why, as the page says it."""
        wide, high = min(max(width, WIDE[0]), WIDE[1]), min(max(height, HIGH[0]), HIGH[1])
        while self._ending:
            await asyncio.wait(self._ending.values())
        wanted = self.asked(button)
        if button and not wanted:
            return "over"
        if begun := wanted and wanted | {"at": time.time()}:
            self.clock.store.fact(OPENED, json.dumps(begun))  # where a newer button does not take its place
        asked: dict[str, object] = {"do": "open", "for": button, "url": wanted.get("url", "about:blank")}
        asked |= {"size": f"{wide}x{high}", "zone": self.clock.zone, "language": self.language}
        asked["state"] = self.sites.open(begun.pop("state", {}))
        if not (await self._hand(asked, OPENING)).get("ok"):
            return "unopened"
        # Only once it goes on from where the assistant stopped. From here on, from what they did.
        self.clock.store.keep(self._now(button, json.dumps(begun)))
        return ""

    async def screen(self) -> Pipe:
        """What is on it, and what they do there. Nothing of it is written down."""
        return await asyncio.open_unix_connection(self.folder / "screen.sock")

    async def done(self, button: str) -> str:
        """They are done with what this button opened, or with what is only theirs. What the page says of it,
        and that the assistant knows only once it does. A second tap waits for the first one."""
        if button not in self._ending:
            self._ending[button] = asyncio.create_task(self._done(button, self.asked(button)))
            self._ending[button].add_done_callback(lambda _: self._ending.pop(button))
        return await asyncio.shield(self._ending[button])

    async def _done(self, button: str, wanted: dict[str, Any]) -> str:
        site = wanted.get("site", "")
        left = (await self._hand({"do": "close", "for": button, "site": site}, CLOSING)).get("left")
        if not wanted:
            return ""
        if not left:  # it had ended by itself, and they can still open it again
            return "closed"
        # Only a site that they saw: where it opened, or where they are after somebody else signed them in.
        if not left["there"] and site_of(urlsplit(wanted["url"]).hostname or "") != site:
            return "away"
        text = DONE.format(site=site, path=self.sites.meet(site, left))
        links = {f"session {site}": self.clock.store.fact(f"session {site}")}
        await self.told("answer", Notice(text, links), facts=self._now(button, ""))
        self.finished[button] = site
        return "browsed"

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
