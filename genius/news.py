"""What happens in the accounts wakes the assistant.

Plain code asks each account now and then, and the model only hears when there is something new. The code of
a connector says what is news there (`news`), and keeps a mark of where it stopped.
"""

from __future__ import annotations

import logging
import time
from asyncio import sleep, timeout
from collections.abc import Awaitable, Callable

from genius.door import Door
from genius.http import Refused
from genius.programs import Programs
from genius.rules import Connector

LOG = logging.getLogger("news")
EVERY, LIMIT = 300, 120  # seconds between two looks, and for one of them
AGAIN = 24 * 3600  # before it says once more that an account does not answer
YOURS = "(You changed something in this account a moment ago, so this may be your own doing.)"
DOWN = "The account {name} does not answer: {why}. What depends on it waits. Tell them once, if they need it."


async def look(connector: Connector, door: Door, copy: str = "") -> list[str]:
    """What is new since the last look, one line each. The first look only finds out where it begins."""
    store, name = door.store, connector.name
    words = connector.words | {"here": door.zone(), "copy": copy}
    try:
        async with timeout(LIMIT):
            lines, mark = await connector.code.news(
                door.ask(connector), store.fact(f"news {name}") or "", words
            )
    except (OSError, Refused, LookupError, TypeError, ValueError, AttributeError) as error:
        LOG.info("%s: %s", name, type(error).__name__)
        if not isinstance(error, OSError | Refused):  # it is not the account, so it may be the mark
            store.fact(f"news {name}", "")
        elif isinstance(error, OSError) and time.time() - float(store.fact(f"down {name}") or 0) > AGAIN:
            store.fact(f"down {name}", str(time.time()))
            store.fact(f"why {name}", str(error)[:200])
            return [DOWN.format(name=name, why=error)]
        return []
    before = float(store.fact(f"looked {name}") or 0)
    store.fact(f"looked {name}", str(time.time()))
    store.fact(f"news {name}", mark)
    store.fact(f"down {name}", "0")
    if lines and store.wrote(name, before):
        lines.append(YOURS)
    return list(lines)


async def run(door: Door, programs: Programs, wake: Callable[[str], Awaitable[None]]) -> None:
    while True:
        for connector in door.rules.connectors:
            key = programs.linked(connector) if connector.program else door.keys.named(connector.name)
            linked = hasattr(connector.code, "news") and key
            if linked and (lines := await look(connector, door, str(programs.copy(connector)))):
                await wake(f"{connector.title}\n" + "\n".join(lines))
        await sleep(EVERY)
