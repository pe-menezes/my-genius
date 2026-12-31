"""The wall between the service and the assistant's computer.

The computer has no network at all. What it can reach are a few socket files in one folder that both
see, and each of them is a door of this service.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path

Client = Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]


async def opening(path: Path, client: Client, limit: int) -> asyncio.Server:
    path.unlink(missing_ok=True)  # one that a fall left behind
    server = await asyncio.start_unix_server(client, path, limit=limit)
    path.chmod(0o666)  # who gets to this folder was settled where the two were put together
    return server


async def copy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    while data := await reader.read(64 * 1024):
        writer.write(data)
        await writer.drain()


async def either(one: Awaitable[None], other: Awaitable[None]) -> None:
    """Both ways of a talk, until one of them ends."""
    tasks = [asyncio.ensure_future(one), asyncio.ensure_future(other)]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
