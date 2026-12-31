"""What happens in the accounts wakes the assistant.

Plain code asks each account now and then, and the model only hears when there is something new. The code of
a connector says what is news there (`news`), and keeps a mark of where it stopped.
"""

from __future__ import annotations

import logging
import sqlite3
import time
from asyncio import sleep, timeout
from collections.abc import Awaitable, Callable
from itertools import count
from pathlib import Path

from genius.door import Door
from genius.http import Refused
from genius.programs import Programs
from genius.rules import Connector
from genius.store import Store

LOG = logging.getLogger("news")
SOON, EVERY = 30, 300  # seconds between two looks at what is already here, and at what is asked outside
LIMIT = 120  # and for one of them
AGAIN = 24 * 3600  # before it says once more that an account does not answer
YOURS = "(You changed something in this account a moment ago, so this may be your own doing.)"
DOWN = "The account {name} does not answer: {why}. What depends on it waits. Tell them once, if they need it."
OLD = 36 * 3600  # seconds since the copy that is made every night
LATE = (
    "The copy of every night, the one that would bring all of this back, is {hours} hours old. Tell them, so "
    "that whoever keeps the server looks at it."
)


async def look(connector: Connector, door: Door, copy: str = "") -> tuple[list[str], dict[str, str]]:
    """What is new since the last look, one line each, and what to keep of this one, together with them. The
    first look only finds out where it begins. What fails in one account stays in it."""
    store, name, now = door.store, connector.name, time.time()
    words = connector.words | {"here": door.zone(), "copy": copy}
    try:
        async with timeout(LIMIT):
            lines, mark = await connector.code.news(
                door.ask(connector), store.fact(f"news {name}") or "", words
            )
    except Exception as error:
        LOG.warning("%s: %s", name, type(error).__name__)
        if isinstance(error, OSError | sqlite3.Error):  # where it stopped stays, and it looks again
            if now - float(store.fact(f"down {name}") or 0) <= AGAIN:
                return [], {}
            facts = {f"down {name}": str(now), f"why {name}": str(error)[:200]}
            return [DOWN.format(name=name, why=error)], facts
        return [], {} if isinstance(error, Refused) else {f"news {name}": ""}  # it may be the mark
    lines = list(lines)
    if lines and store.wrote(name, float(store.fact(f"looked {name}") or 0)):
        lines.append(YOURS)
    return lines, {f"looked {name}": str(now), f"news {name}": mark, f"down {name}": "0"}


def late(copied: Path, store: Store) -> str:
    """Nobody would notice a copy that stopped being made, until the day that it is needed. Where nobody set
    one up there is no mark of it, and nothing to say."""
    age = time.time() - copied.stat().st_mtime if copied.exists() else 0
    if age < OLD or time.time() - float(store.fact("late copy") or 0) < AGAIN:
        return ""
    store.fact("late copy", str(time.time()))
    return LATE.format(hours=round(age / 3600))


async def run(door: Door, programs: Programs, wake: Callable[..., Awaitable[None]]) -> None:
    for turn in count():
        outside = turn % (EVERY // SOON) == 0
        if outside and (old := late(programs.data / "copied", door.store)):
            await wake(old)
        for connector in door.rules.connectors:
            if not (outside or connector.program):
                continue
            key = programs.linked(connector) if connector.program else door.keys.named(connector.name)
            if not (hasattr(connector.code, "news") and key):
                continue
            lines, facts = await look(connector, door, str(programs.copy(connector)))
            if lines:
                await wake("\n".join([connector.title, *lines]), facts)
            else:
                door.store.keep(facts)
        await sleep(SOON)
