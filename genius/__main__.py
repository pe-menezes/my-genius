"""Put the pieces together. One process per person."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import time
import tomllib
from pathlib import Path
from typing import Any

from genius import news
from genius.ca import Authority
from genius.clock import Clock
from genius.door import Door
from genius.keys import Keys
from genius.link import Link
from genius.notes import Notes
from genius.programs import Programs
from genius.rules import Rules
from genius.store import Store
from genius.telegram import Telegram
from genius.tools import Tools

HERE = Path(__file__).parent
KEPT = 90 * 24 * 3600  # the record of what went out
NIGHT, AWAKE = 4, range(8, 22)  # hours of their clock
ROUND = (
    "Nobody asked for this. It is your round: look at what is open in their life. Their calendar today and "
    "tomorrow, the mail that came, their money, what they said they would do or are waiting for, and what "
    "you remember of them. Put things together that they could not see at once. If one of them is worth a "
    "word now, say it. Most of the time none is, and then just end the turn."
)
AT_NIGHT = (
    "It is night and nobody is there. Read today's talks and put your memory in order: what you learned of "
    "them today and is not in a note yet, what they said they would do, what stopped being true. Take out "
    "what is there twice. Say nothing to them. This conversation ends after this turn, and the next one "
    "begins from the talks and from your notes."
)


async def rounds(link: Link, clock: Clock, hours: float) -> None:
    """Nobody asked, and now and then it looks at everything. At night it puts its things in order."""
    store = link.store
    while True:
        now, day = clock.told(time.time())[11:13], clock.told(time.time())[:10]
        if int(now) == NIGHT and store.fact("night") != day:
            store.fact("night", day)
            await link.tell("night", AT_NIGHT)
        last = float(store.fact("round") or 0)
        if hours and int(now) in AWAKE and time.time() - last > hours * 3600 and not link.busy:
            store.fact("round", str(time.time()))
            if last:  # the first time it has just begun
                await link.tell("event", ROUND)
        await asyncio.sleep(60)


def lend(rules: Rules, keys: Keys, programs: Programs, shared: Path, zone: str) -> None:
    """What the computer gets of each account that is linked: where it is, a fake key, and how to use it, in
    the shapes that every harness and every program reads."""
    servers: dict[str, Any] = {"genius": {"type": "http", "url": "http://127.0.0.1:7071/mcp"}}
    env, git, skills = {"TZ": zone}, "", shared / "skills"
    shutil.rmtree(skills, ignore_errors=True)
    skills.mkdir()
    for connector in rules.connectors:
        key = keys.named(connector.name)
        if not (programs.linked(connector) if connector.program else key):
            continue
        if connector.skill:
            (skills / connector.name).mkdir()
            shutil.copy(connector.skill, skills / connector.name / "SKILL.md")
        if not key:
            continue
        if connector.mcp:
            headers = {"Authorization": f"Bearer {key.fake}"}
            servers[connector.name] = {"type": "http", "url": connector.mcp, "headers": headers}
        if connector.env:
            env[connector.env] = key.fake
        if "github.com" in connector.hosts:
            git += f"https://x-access-token:{key.fake}@github.com\n"
    (shared / "git-credentials").write_text(git, encoding="utf-8")
    (shared / "env.json").write_text(json.dumps(env), encoding="utf-8")
    (shared / "mcp.json").write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    data, shared = (
        Path(os.environ.get("GENIUS_DATA", "/data")),
        Path(os.environ.get("GENIUS_SHARED", "/shared")),
    )
    person = tomllib.loads((data / "person.toml").read_text(encoding="utf-8"))
    language = person.get("language", "pt-BR")
    words: dict[str, str] = tomllib.loads((HERE / "words" / f"{language}.toml").read_text(encoding="utf-8"))
    files, run = shared / person.get("files", words["files"]), shared / "run"
    for folder in (files, run, shared / "voice", shared / "ca"):
        folder.mkdir(parents=True, exist_ok=True)
    files.chmod(0o777)  # the one place where both write

    keys = Keys(data / "keys.json")
    # The connectors that come with the Genius, and the ones that only this person has.
    ours = Path(os.environ.get("GENIUS_CONNECTORS", "/connectors"))
    rules = Rules.load(ours, data / "connectors", language=language)
    names = {name: words[name] for name in ("talks", "tasks", "them", "me", "hidden", "forgot")}
    names |= {"files": files.name, "language": language} | {"them": person.get("name", words["them"])}
    (shared / "names.json").write_text(json.dumps(names, ensure_ascii=False), encoding="utf-8")

    store = Store(data / "genius.db")
    clock = Clock(store, words, person["zone"])
    programs = Programs(rules.connectors, data, shared, files, lambda: clock.zone)
    lend(rules, keys, programs, shared, clock.zone)
    chat = Telegram(os.environ["TELEGRAM_TOKEN"], person["code"], store, files, shared / "voice", words)
    link = Link(store, words, clock, chat.say)
    chat.told = lambda text: link.tell("said", text)
    door = Door(
        Authority(data, shared / "ca"),
        keys,
        rules,
        store,
        chat.show,
        chat.mark,
        lambda text, there: link.tell("answer" if there else "event", text),
        zone=lambda: clock.zone,
        reroute=json.loads(os.environ.get("GENIUS_REROUTE", "{}")),
    )

    async def moved() -> None:
        lend(rules, keys, programs, shared, clock.zone)
        await link.reopen()

    async def event(text: str) -> None:
        await link.tell("event", text)

    async def ring(text: str) -> None:
        await chat.say(text)
        await link.tell("rang", text)  # or it would not know what they are talking about

    tools = Tools(store, clock, files, chat.say, chat.file, door.withdraw, link.fresh, moved, programs)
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
            store.tidy(KEPT)
            await asyncio.sleep(60)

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
        group.create_task(clock.run(ring, lambda text: event(f"Alarm: {text}")))
        group.create_task(news.run(door, programs, event))
        group.create_task(programs.run(moved))
        group.create_task(rounds(link, clock, float(person.get("round_hours", 3))))


if __name__ == "__main__":
    asyncio.run(main())
