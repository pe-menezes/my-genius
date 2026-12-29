"""Put the pieces together. One process per person."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import tomllib
from pathlib import Path
from typing import Any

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


def mcp_servers(rules: Rules, keys: Keys) -> dict[str, Any]:
    """Our tools and the linked accounts, in the shape every harness reads. The keys are the fake ones."""
    servers: dict[str, Any] = {"genius": {"type": "http", "url": "http://genius:7071/mcp"}}
    for connector in rules.connectors:
        if connector.mcp and (key := keys.named(connector.name)):
            headers = {"Authorization": f"Bearer {key.fake}"}
            servers[connector.name] = {"type": "http", "url": connector.mcp, "headers": headers}
    return {"mcpServers": servers}


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    data, shared = (
        Path(os.environ.get("GENIUS_DATA", "/data")),
        Path(os.environ.get("GENIUS_SHARED", "/shared")),
    )
    person = tomllib.loads((data / "person.toml").read_text(encoding="utf-8"))
    zone, language = person["zone"], person.get("language", "pt-BR")
    words: dict[str, str] = tomllib.loads((HERE / "words" / f"{language}.toml").read_text(encoding="utf-8"))
    for folder in ("inbox", "outbox", "ca"):
        (shared / folder).mkdir(parents=True, exist_ok=True)
    (shared / "outbox").chmod(0o777)  # the one place where the computer writes for us

    keys = Keys(data / "keys.json")
    rules = Rules.load(Path(os.environ.get("GENIUS_CONNECTORS", "/connectors")))
    servers = json.dumps(mcp_servers(rules, keys))
    (shared / "mcp.json").write_text(servers, encoding="utf-8")

    store = Store(data / "genius.db")
    chat = Telegram(os.environ["TELEGRAM_TOKEN"], person["code"], store, shared / "inbox", words)
    link = Link(store, words, zone, chat.say)
    door = Door(
        Authority(data, shared / "ca"),
        keys,
        rules,
        store,
        chat.show,
        chat.mark,
        lambda text, there: link.tell("answer" if there else "event", text),
        reroute=json.loads(os.environ.get("GENIUS_REROUTE", "{}")),
    )
    tools = Tools(store, zone, shared / "outbox", chat.say, chat.file, door.withdraw)

    async def heard(text: str, came: str) -> None:
        if text == "/stop":
            await link.stop()
        elif text == "/new":
            await link.fresh()
        else:
            await link.tell("person", text, came)

    async def typing() -> None:
        while True:
            if link.busy:
                await chat.typing()
            await asyncio.sleep(4)

    async def tidy() -> None:
        while True:
            await door.expire()
            await asyncio.sleep(60)

    def late(due: float) -> str:
        return words["late"].format(time=clock.spoken(due, zone, words))

    doors = [
        await door.serve("0.0.0.0", 8080),
        await link.serve("0.0.0.0", 7070),
        await tools.serve("0.0.0.0", 7071),
    ]
    async with asyncio.TaskGroup() as group:
        for server in doors:
            group.create_task(server.serve_forever())
        group.create_task(door.recover())
        group.create_task(chat.listen(heard, door.decide))
        group.create_task(typing())
        group.create_task(tidy())
        group.create_task(clock.run(store, chat.say, lambda text: link.tell("event", f"Alarm: {text}"), late))


if __name__ == "__main__":
    asyncio.run(main())
