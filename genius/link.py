"""The line between the Genius and the assistant's computer: one open conversation, both ways."""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Literal

from genius.store import Store

LOG = logging.getLogger("link")
Origin = Literal["person", "event"]


class Link:
    """Everything the assistant hears comes through `tell`, and what comes back is for the person: the
    computer keeps to itself what they are not waiting for."""

    def __init__(
        self, store: Store, words: dict[str, str], to_person: Callable[[str], Awaitable[None]]
    ) -> None:
        self.store, self.words, self.to_person = store, words, to_person
        self._out: asyncio.StreamWriter | None = None
        self.busy = False  # the person is waiting, and it is working on it

    async def serve(self, host: str, port: int) -> asyncio.Server:
        return await asyncio.start_server(self._computer, host, port, limit=16 * 1024 * 1024)

    async def tell(self, origin: Origin, text: str) -> None:
        await self._input(self.store.hear(origin, text))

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

    async def _heard(self, message: dict[str, object]) -> None:
        kind = message.get("type")
        if kind == "took":
            self.store.heard(int(str(message["id"])))
        elif kind in ("busy", "idle"):
            self.busy = kind == "busy"
        elif kind == "text":
            await self.to_person(str(message["text"]))
        elif kind == "trouble":
            LOG.warning("harness: %s", message.get("text"))
            if message.get("asked"):
                await self.to_person(f"{self.words['trouble']} {message.get('text')}")
