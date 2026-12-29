"""The line between the Genius and the assistant's computer: one open conversation, both ways."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Literal

from genius.store import Store

LOG = logging.getLogger("link")
Origin = Literal["person", "event"]


class Link:
    """Everything the assistant hears comes through `tell`. What it writes back goes to the person,
    unless nobody asked: a turn an event opened is silent, and it speaks with its `say` tool."""

    def __init__(self, store: Store, to_person: Callable[[str], Awaitable[None]]) -> None:
        self.store, self.to_person = store, to_person
        self._out: asyncio.StreamWriter | None = None
        self._answering = False  # the person is waiting for the turn that is open

    async def serve(self, host: str, port: int) -> asyncio.Server:
        return await asyncio.start_server(self._computer, host, port, limit=16 * 1024 * 1024)

    async def tell(self, origin: Origin, text: str) -> None:
        input_id = self.store.hear(origin, text)
        await self._send({"type": "input", "id": input_id, "origin": origin, "text": text})

    async def stop(self) -> None:
        """Stop what is running now. The conversation goes on."""
        await self._send({"type": "stop"})

    async def fresh(self) -> None:
        """Open a new conversation. What matters is already in the memory."""
        await self._send({"type": "fresh"})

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
            await self._send({"type": "input", "id": row["id"], "origin": row["origin"], "text": row["text"]})
        try:
            while line := await reader.readline():
                await self._heard(json.loads(line))
        except (ConnectionError, ValueError) as error:
            LOG.warning("the line dropped: %s", type(error).__name__)
        finally:
            if self._out is writer:
                self._out = None
                LOG.info("the computer is off")
            writer.close()

    async def _heard(self, message: dict[str, object]) -> None:
        kind = message.get("type")
        if kind == "took":
            self.store.heard(int(str(message["id"])))
            self._answering = self._answering or message.get("origin") == "person"
        elif kind == "text" and self._answering:
            await self.to_person(str(message["text"]))
        elif kind == "idle":
            self._answering = False
        elif kind == "trouble":
            LOG.warning("harness: %s", message.get("text"))
            if self._answering:
                self._answering = False
                await self.to_person(str(message.get("told") or message.get("text")))
