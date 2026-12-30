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
from genius.notes import Notes
from genius.rules import Rules
from genius.store import Store
from genius.telegram import Telegram
from genius.tools import Tools

HERE = Path(__file__).parent


def mcp_servers(rules: Rules, keys: Keys) -> dict[str, Any]:
    """Our tools and the linked accounts, in the shape every harness reads. The keys are the fake ones."""
    servers: dict[str, Any] = {"genius": {"type": "http", "url": "http://127.0.0.1:7071/mcp"}}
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
    files, run = shared / person.get("files", words["files"]), shared / "run"
    for folder in (files, run, shared / "voice", shared / "ca"):
        folder.mkdir(parents=True, exist_ok=True)
    files.chmod(0o777)  # the one place where both write

    keys = Keys(data / "keys.json")
    rules = Rules.load(Path(os.environ.get("GENIUS_CONNECTORS", "/connectors")))
    servers = json.dumps(mcp_servers(rules, keys))
    (shared / "mcp.json").write_text(servers, encoding="utf-8")
    names = {name: words[name] for name in ("talks", "them", "me", "hidden", "forgot")}
    names |= {"files": files.name, "language": language} | {"them": person.get("name", words["them"])}
    (shared / "names.json").write_text(json.dumps(names, ensure_ascii=False), encoding="utf-8")

    store = Store(data / "genius.db")
    chat = Telegram(os.environ["TELEGRAM_TOKEN"], person["code"], store, files, shared / "voice", words)
    link = Link(store, words, zone, chat.say)
    chat.told = lambda text: link.tell("said", text)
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
    tools = Tools(store, zone, files, chat.say, chat.file, door.withdraw, link.fresh)
    notes = Notes(Path(person.get("hub", data / "memory.git")))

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
            chat.hush()
            await asyncio.sleep(60)

    def late(due: float) -> str:
        return words["late"].format(time=clock.spoken(due, zone, words))

    doors = [
        await door.serve(run / "door.sock"),
        await link.serve(run / "link.sock"),
        await tools.serve(run / "tools.sock"),
        await notes.serve(run / "notes.sock"),
    ]
    async with asyncio.TaskGroup() as group:
        for server in doors:
            group.create_task(server.serve_forever())
        group.create_task(door.recover())
        group.create_task(link.settle())
        group.create_task(chat.listen(heard, door.decide))
        group.create_task(typing())
        group.create_task(tidy())
        group.create_task(clock.run(store, chat.say, lambda text: link.tell("event", f"Alarm: {text}"), late))


if __name__ == "__main__":
    asyncio.run(main())
