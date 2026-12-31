"""The computer's side of the service socket. Only acknowledged messages can be retired."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import suppress
from pathlib import Path
from typing import Any

from computer.delivery import Delivery

LIMIT = 64 * 1024 * 1024


class Service:
    def __init__(self, shared: Path, delivery: Delivery) -> None:
        self.run = shared / "run"
        self.delivery = delivery
        self.out: asyncio.StreamWriter | None = None
        self.in_flight: set[str] = set()
        self.sending = asyncio.Lock()
        self.busy = False
        self.known = {(m["id"], m["at"]) for m in delivery.pending if m["type"] == "took"}

    def release(self, message: dict[str, Any]) -> None:
        self.known.discard((message["id"], message["at"]))

    def reconnect(self) -> None:
        if self.out:
            self.out.close()
            self.out = None

    async def show(self, busy: bool) -> None:
        if self.busy != busy:
            self.busy = busy
            await self.flush(indicate=True)

    async def flush(self, *, indicate: bool = False) -> None:
        async with self.sending:
            writer = self.out
            if not writer:
                return
            try:
                for message in self.delivery.pending:
                    if message["receipt"] not in self.in_flight:
                        writer.write(json.dumps(message, ensure_ascii=False).encode() + b"\n")
                        self.in_flight.add(message["receipt"])
                if indicate:
                    indicator = {"type": "busy" if self.busy else "idle"}
                    writer.write(json.dumps(indicator).encode() + b"\n")
                await writer.drain()
            except ConnectionError:
                if self.out is writer:
                    self.reconnect()

    async def messages(self) -> AsyncIterator[dict[str, Any]]:
        while True:
            try:
                reader, writer = await asyncio.open_unix_connection(self.run / "link.sock", limit=LIMIT)
            except OSError:
                await asyncio.sleep(1)
                continue
            self.out = writer
            self.in_flight.clear()
            try:
                await self.flush(indicate=True)
                while self.out is writer and (line := await reader.readline()):
                    message = json.loads(line)
                    if message["type"] == "ack":
                        receipt = message["receipt"]
                        accepted = self.delivery.acknowledge(receipt)
                        self.in_flight.discard(receipt)
                        if accepted and accepted["type"] == "took":
                            self.release(accepted)
                        continue
                    if message["type"] == "input":
                        key = (message["id"], message["at"])
                        if key in self.known:
                            continue
                        self.known.add(key)
                    yield message
            except ConnectionError:
                pass
            finally:
                self.out = None
                writer.close()
                with suppress(OSError):
                    await writer.wait_closed()
            await asyncio.sleep(1)

    def notice_pending(self, input_id: int, at: float) -> bool | None:
        """Only the service knows which notices still belong to the current sign-ins. None means ask again."""
        try:
            notices = json.loads((self.run / "notices.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return notices.get(str(input_id)) == at if isinstance(notices, dict) else None


Client = Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]


def way(path: Path) -> Client:
    """This computer has no network. What speaks HTTP in it goes through a file, to the service."""

    async def carry(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with suppress(OSError):
            up, out = await asyncio.open_unix_connection(path, limit=LIMIT)
            await asyncio.gather(pour(reader, out), pour(up, writer), return_exceptions=True)
            out.close()
        writer.close()

    return carry


async def pour(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(256 * 1024):
            writer.write(data)
            await writer.drain()
    finally:
        with suppress(OSError):
            writer.write_eof()
