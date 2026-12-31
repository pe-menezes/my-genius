"""The line between the Genius and the assistant's computer: one open conversation, both ways."""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from collections.abc import Awaitable, Callable
from contextlib import suppress
from pathlib import Path
from typing import Any, Literal

from genius.clock import Clock, spoken
from genius.store import Notice, Store
from genius.wall import opening

LOG = logging.getLogger("link")
# Their words, their tap on a card, what nobody waits for, and what reached them, for its memory.
# What the clock told them by itself, and the night, when it puts its things in order.
Origin = Literal["person", "answer", "event", "said", "rang", "night"]


class Link:
    """Everything the assistant hears comes through `tell`, and what comes back is for the person: the
    computer keeps to itself what they are not waiting for."""

    def __init__(
        self, store: Store, words: dict[str, str], clock: Clock, to_person: Callable[[str], Awaitable[None]]
    ) -> None:
        self.store, self.words, self.clock, self.to_person = store, words, clock, to_person
        self._out: asyncio.StreamWriter | None = None
        self.busy = False  # the person is waiting, and it is working on it
        self.got = False  # something that it wrote in this turn did reach them

    async def serve(self, path: Path) -> asyncio.Server:
        self.store.share_notices(path.parent / "notices.json")
        return await opening(path, self._computer, 16 * 1024 * 1024)

    async def tell(
        self, origin: Origin, text: str | Notice, came: str | None = None, facts: dict[str, str] | None = None
    ) -> None:
        if row := self.store.hear(origin, text, came, facts):
            await self._input(row)

    async def stop(self) -> None:
        """Stop what is running now. The conversation goes on."""
        await self._send({"type": "stop"})

    async def fresh(self) -> None:
        """Open a new conversation, as soon as nothing is running in this one."""
        await self._send({"type": "fresh"})

    async def reopen(self) -> None:
        """Something that the harness only reads when it opens is new, like an account or the zone. The
        conversation is the same."""
        await self._send({"type": "reopen"})

    async def settle(self) -> None:
        """What was on its way to the person when the service fell."""
        for row in self.store.owed():
            await self._say(row["text"], row["id"])

    async def _input(self, row: sqlite3.Row) -> None:
        message = {name: row[name] for name in ("id", "at", "origin", "text")}
        if row["links"]:
            message["notice"] = True
        await self._send({"type": "input"} | message)

    async def _send(self, message: dict[str, Any]) -> None:
        if self._out is not None:
            # A replacement can happen while an earlier item in the same replay is draining.
            if message.get("notice") and not self.store.notice_pending(message["id"], message["at"]):
                return
            with suppress(ConnectionError):
                self._out.write(json.dumps(message, ensure_ascii=False).encode() + b"\n")
                await self._out.drain()

    async def _computer(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self._out is not None:
            self._out.close()
        self._out = writer
        LOG.info("the computer is on")
        try:
            self.store.share_notices()
            for row in self.store.unheard():
                if self._out is not writer:
                    return
                await self._input(row)
            while line := await reader.readline():
                await self._heard(json.loads(line))
        except (ConnectionError, ValueError) as error:
            LOG.warning("the line dropped: %s", type(error).__name__)
        finally:
            if self._out is writer:
                self._out, self.busy = None, False
                LOG.info("the computer is off")
            writer.close()

    async def _heard(self, message: dict[str, Any]) -> None:
        kind = message.get("type")
        if kind == "took":
            self.store.heard(int(str(message["id"])))
        elif kind in ("busy", "idle"):
            self.busy = kind == "busy"
        elif kind == "text":
            self.got = await self._say(str(message["text"])) or self.got
        elif kind == "turn":
            self.store.turn(str(message["origin"]), message.get("waited"), float(message.get("cost") or 0))
            if self.got:  # a notice of ours or a reminder also reach them, and answer nothing
                self.store.answered([int(one) for one in message.get("answered") or ()])
            self.got = False
        elif kind == "trouble":
            LOG.warning("harness: %s %s", message.get("why"), message.get("text", ""))
            if message.get("asked"):
                await self._say(self._trouble(message))

    async def _say(self, text: str, owed: int = 0) -> bool:
        """Whether the chat took it."""
        owed, took = owed or self.store.owe(text), True
        try:
            await self.to_person(text)
        except OSError as error:  # the chat did not want it, and they have to know that there was something
            LOG.warning("the chat refused an answer: %s", error)
            took = False
            with suppress(OSError):
                await self.to_person(self.words["refused"].format(why=error))
        self.store.paid(owed)
        return took

    def _trouble(self, message: dict[str, Any]) -> str:
        """What went wrong, for the person. The harness says why, and the words are ours."""
        why, until = str(message.get("why")), float(message.get("until") or 0)
        if until:
            return self.words["limit"].format(time=spoken(until, self.clock.zone, self.words))
        known = self.words.get(why) if why in ("out", "account", "fell") else None
        return known or f"{self.words['trouble']} {message.get('text', '')}"
