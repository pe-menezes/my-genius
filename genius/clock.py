"""The clock. A reminder goes out by itself, and what needs thought wakes the assistant."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from zoneinfo import ZoneInfo

from genius.store import Store

DAY = 24 * 3600


async def run(
    store: Store,
    say: Callable[[str], Awaitable[None]],
    wake: Callable[[str], Awaitable[None]],
    expired: Callable[[int, str], Awaitable[None]],
) -> None:
    while True:
        for row in store.due(time.time()):
            await (say if row["mode"] == "say" else wake)(row["text"])
        for row in store.expire(DAY):
            await expired(row["id"], row["title"])
        await asyncio.sleep(1)


def moment(text: str, zone: str) -> float:
    """`2026-12-29T19:40` in the person's own time, unless the text carries its zone."""
    when = datetime.fromisoformat(text)
    if when.tzinfo is None:
        when = when.replace(tzinfo=ZoneInfo(zone))
    return when.timestamp()


def told(at: float, zone: str) -> str:
    return datetime.fromtimestamp(at, ZoneInfo(zone)).strftime("%Y-%m-%d %H:%M")
