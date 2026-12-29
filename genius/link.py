"""The line between the Genius and the assistant's computer: one open conversation, both ways."""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Any, Literal

from genius.clock import spoken
from genius.store import Store

LOG = logging.getLogger("link")
Origin = Literal["person", "answer", "event"]  # their words, their tap on a card, and what nobody waits for


class Link:
    """Everything the assistant hears comes through `tell`, and what comes back is for the person: the
    computer keeps to itself what they are not waiting for."""

    def __init__(
        self, store: Store, words: dict[str, str], zone: str, to_person: Callable[[str], Awaitable[None]]
    ) -> None:
        self.store, self.words, self.zone, self.to_person = store, words, zone, to_person
        self._out: asyncio.StreamWriter | None = None
        self.busy = False  # the person is waiting, and it is working on it

    async def serve(self, host: str, port: int) -> asyncio.Server:
        return await asyncio.start_server(self._computer, host, port, limit=16 * 1024 * 1024)

    async def tell(self, origin: Origin, text: str, came: str | None = None) -> None:
        if row := self.store.hear(origin, text, came):
            await self._input(row)

    async def stop(self) -> None:
        """Stop what is running now. The conversation goes on."""
        await self._send({"type": "stop"})

    async def fresh(self) -> None:
        """Open a new conversation. What matters is already in the memory."""
        await self._send({"type": "fresh"})

    async def _input(self, row: sqlite3.Row) -> None:
        await self._send({"type": "input"} | {name: row[name] for name in ("id", "at", "origin", "text")})

    async def _send(self, message: dict[str, object]) -> None:
        if self._out is not None:
            with suppress(ConnectionError):
                self._out.write(json.dumps(message, ensure_ascii=False).encode() + b"\n")
                await self._out.drain()

    async def _computer(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self._out is not None:
            self._out.close()
        self._out = writer
        LOG.info("the computer is on")
        for row in self.store.unheard():
            await self._input(row)
        try:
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
            await self.to_person(str(message["text"]))
        elif kind == "trouble":
            LOG.warning("harness: %s %s", message.get("why"), message.get("text", ""))
            if message.get("asked"):
                await self.to_person(self._trouble(message))

    def _trouble(self, message: dict[str, Any]) -> str:
        """What went wrong, for the person. The harness says why, and the words are ours."""
        why, until = str(message.get("why")), float(message.get("until") or 0)
        if until:
            return self.words["limit"].format(time=spoken(until, self.zone, self.words))
        known = self.words.get(why) if why in ("out", "account", "fell") else None
        return known or f"{self.words['trouble']} {message.get('text', '')}"
