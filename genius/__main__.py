"""Put the pieces together. One process per person."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import tomllib
from pathlib import Path

from genius import clock
from genius.ca import Authority
from genius.door import Door
from genius.keys import Keys
from genius.link import Link
from genius.rules import Rules
from genius.store import Store
from genius.telegram import Telegram
from genius.tools import Tools

HERE = Path(__file__).parent


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    data, shared = (
        Path(os.environ.get("GENIUS_DATA", "/data")),
        Path(os.environ.get("GENIUS_SHARED", "/shared")),
    )
    person = tomllib.loads((data / "person.toml").read_text(encoding="utf-8"))
    zone, language = person["zone"], person.get("language", "pt-BR")
    words = tomllib.loads((HERE / "words" / f"{language}.toml").read_text(encoding="utf-8"))
    for folder in ("inbox", "outbox", "ca"):
        (shared / folder).mkdir(parents=True, exist_ok=True)
    (shared / "outbox").chmod(0o777)  # the one place where the computer writes for us

    store = Store(data / "genius.db")
    chat = Telegram(os.environ["TELEGRAM_TOKEN"], int(person["telegram"]), store, shared / "inbox", words)
    link = Link(store, chat.say)
    door = Door(
        Authority(data, shared / "ca"),
        Keys(data / "keys.json"),
        Rules.load(Path(os.environ.get("GENIUS_CONNECTORS", "/connectors"))),
        store,
        chat.card,
        lambda text: link.tell("event", text),
        patience=float(os.environ.get("GENIUS_PATIENCE", "25")),
        reroute=json.loads(os.environ.get("GENIUS_REROUTE", "{}")),
    )
    tools = Tools(store, zone, shared / "outbox", chat.say, chat.file)

    async def heard(text: str) -> None:
        if text == "/stop":
            await link.stop()
        elif text == "/new":
            await link.fresh()
        else:
            await link.tell("person", text)

    async def expired(ask_id: int, title: str) -> None:
        await link.tell("event", f"Nobody answered request {ask_id} ({title}) in a day. It did not go out.")

    servers = [
        await door.serve("0.0.0.0", 8080),
        await link.serve("0.0.0.0", 7070),
        await tools.serve("0.0.0.0", 7071),
    ]
    async with asyncio.TaskGroup() as group:
        for server in servers:
            group.create_task(server.serve_forever())
        group.create_task(chat.listen(heard, door.decide))
        group.create_task(
            clock.run(store, chat.say, lambda text: link.tell("event", f"Alarm: {text}"), expired)
        )


if __name__ == "__main__":
    asyncio.run(main())
