"""The clock. A reminder goes out by itself, and what needs thought wakes the assistant."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from zoneinfo import ZoneInfo

from genius.store import Store

LOG = logging.getLogger("clock")
LATE = 120  # from here on, it says what time it was for


async def run(
    store: Store,
    say: Callable[[str], Awaitable[None]],
    wake: Callable[[str], Awaitable[None]],
    late: Callable[[float], str],
) -> None:
    while True:
        for row in store.due(time.time()):
            text = f"{row['text']} {late(row['due'])}" if time.time() - row["due"] > LATE else row["text"]
            try:
                await (say if row["mode"] == "say" else wake)(text)
            except OSError as error:  # it only gives up on what the chat does not want
                LOG.warning("alarm %s: %s", row["id"], error)
            store.rang(row, time.time())  # after it got there, so that a fall in between loses nothing
        await asyncio.sleep(1)


def moment(text: str, zone: str) -> float:
    """`2026-12-29T19:40` in the person's own time, unless the text carries its zone."""
    when = datetime.fromisoformat(text)
    if when.tzinfo is None:
        when = when.replace(tzinfo=ZoneInfo(zone))
    return when.timestamp()


def told(at: float, zone: str, shape: str = "%Y-%m-%d %H:%M") -> str:
    return datetime.fromtimestamp(at, ZoneInfo(zone)).strftime(shape)


def spoken(at: float, zone: str, words: dict[str, str]) -> str:
    """The time as the person says it, with the day when it is not today."""
    today = told(at, zone, "%j") == told(time.time(), zone, "%j")
    return told(at, zone, words["hour" if today else "day"])
