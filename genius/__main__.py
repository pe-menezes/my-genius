"""Put the pieces together. One process per person."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import pwd
import re
import shutil
import time
import tomllib
from contextlib import suppress
from pathlib import Path
from typing import Any

from genius import news
from genius.accounts import Accounts
from genius.ca import Authority
from genius.clock import Clock
from genius.door import Door
from genius.keys import Keys
from genius.link import Link
from genius.notes import Notes
from genius.page import Page
from genius.programs import Programs
from genius.rules import Rules
from genius.settings import Settings, saved_settings
from genius.sites import Sites
from genius.store import Notice, Store
from genius.telegram import Telegram
from genius.tools import Tools
from genius.window import Window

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


async def rounds(link: Link, clock: Clock, person: dict[str, Any]) -> None:
    """Nobody asked, and now and then it looks at everything. At night it puts its things in order."""
    store = link.store
    while True:
        hours = float(person.get("round_hours", 3))
        now = time.time()
        local = clock.told(now)
        day, hour = local[:10], int(local[11:13])
        if hour == NIGHT and store.fact("night") != day:
            await link.tell("night", AT_NIGHT, facts={"night": day})
        last = float(store.fact("round") or 0)
        if hours and hour in AWAKE and now - last > hours * 3600 and not link.busy:
            if last:
                await link.tell("event", ROUND, facts={"round": str(now)})
            else:  # the first time it has just begun
                store.fact("round", str(now))
        await asyncio.sleep(60)


async def live(
    data: Path, shared: Path, store: Store, person: dict[str, Any], words: dict[str, Any], rules: Rules
) -> None:
    """Everything that the Genius is, for as long as it is on."""
    files, run = shared / person.get("files", words["files"]), shared / "run"
    for folder in (files, run, shared / "voice", shared / "ca"):
        folder.mkdir(parents=True, exist_ok=True)
    files.chmod(0o777)  # the one place where both write
    language, page = person.get("language", "pt-BR"), person.get("page", "")

    keys = Keys(data / "keys.json")
    names = {name: words[name] for name in ("talks", "tasks", "them", "me", "hidden", "forgot")}
    names |= {"files": files.name, "language": language} | {"them": person.get("name", words["them"])}
    (shared / "names.json").write_text(json.dumps(names, ensure_ascii=False), encoding="utf-8")

    clock = Clock(store, words, person["zone"])
    programs = Programs(rules.connectors, data, shared, lambda: clock.zone, store)
    chat = Telegram(os.environ["TELEGRAM_TOKEN"], person["code"], store, files, shared / "voice", words)
    link = Link(store, words, clock, chat.say, chat.send)
    chat.told = lambda text: link.tell("said", text)
    # The folder of the reviewer has its way to the model, and nothing of this person.
    review = Path(os.environ.get("GENIUS_REVIEW", str(data / "review")))
    sites = Sites(keys, shared, review / "ask.sock", words, person.get("name", ""))
    door = Door(
        Authority(data, shared / "ca"),
        keys,
        rules,
        sites,
        store,
        chat.show,
        chat.mark,
        lambda text, there: link.tell("answer" if there else "event", text),
        zone=lambda: clock.zone,
        reroute=json.loads(os.environ.get("GENIUS_REROUTE", "{}")),
    )

    async def moved() -> None:
        accounts.lend(clock.zone, model=person.get("model", ""))
        await link.reopen()

    async def event(text: str | Notice, facts: dict[str, str] | None = None) -> None:
        await link.tell("event", text, facts=facts)

    async def answered(text: str | Notice) -> None:
        await link.tell("answer", text)

    async def alarms() -> None:
        while True:
            if (events := clock.tick()) is not None:
                for row in events:
                    await link.tell("event", row)
                await link.settle()
            await asyncio.sleep(1)

    accounts = Accounts(rules, keys, programs, door, data, shared, page, moved)
    await programs.recover(event)
    accounts.lend(clock.zone, model=person.get("model", ""))
    # The folder of the browser is of its two sides, and the assistant's computer never sees it.
    hand = Path(os.environ.get("GENIUS_WINDOW", str(data / "window")))
    window = Window(
        hand, page and f"{page}/browser", sites, clock, chat.say, answered, words["window"], language
    )
    window.reroute = json.loads(os.environ.get("GENIUS_REROUTE_WINDOW", "{}"))
    settings = Settings(person, words, store, door.approvals, moved)
    tools = Tools(clock, files, door.approvals, link, moved, programs, window, accounts, settings)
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

    await door.approvals.recover()  # account for interrupted work before any new taps or requests
    doors = [
        await door.serve(run / "door.sock"),
        await link.serve(run / "link.sock"),
        await tools.serve(run / "tools.sock"),
        await notes.serve(run / "notes.sock"),
    ]
    for folder in (review, hand):
        folder.mkdir(exist_ok=True)
        folder.chmod(0o777)
    doors += [await door.serve(review / "door.sock"), await window.way_out()]
    shutil.copy(shared / "ca/ca.pem", review / "ca.pem")
    if page:
        front = os.environ.get("GENIUS_FRONT_USER")  # who the front runs as, when it is not us
        shown = Page(accounts, window, clock, words, language)
        at = Path(os.environ.get("GENIUS_PAGE", str(hand / "page.sock")))
        doors += [await shown.serve(at, pwd.getpwnam(front).pw_uid if front else None)]
    async with asyncio.TaskGroup() as group:
        for server in doors:
            group.create_task(server.serve_forever())
        group.create_task(link.settle())
        group.create_task(chat.listen(heard, door.approvals.decide))
        group.create_task(typing())
        group.create_task(tidy())
        group.create_task(alarms())
        group.create_task(news.run(door, programs, event))
        group.create_task(programs.run(moved, event))
        group.create_task(rounds(link, clock, person))


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    data = Path(os.environ.get("GENIUS_DATA", "/data"))
    shared = Path(os.environ.get("GENIUS_SHARED", "/shared"))
    (shared / "run/notices.json").unlink(missing_ok=True)  # first reconcile the sign-ins on disk
    store, told = Store(data / "genius.db"), False
    while True:
        words = tomllib.loads((HERE / "words/pt-BR.toml").read_text(encoding="utf-8"))
        try:
            person = tomllib.loads((data / "person.toml").read_text(encoding="utf-8"))
            language = person.get("language", "pt-BR")
            if language not in {file.stem for file in (HERE / "words").glob("*.toml")}:
                raise ValueError("unknown language")
            words |= tomllib.loads((HERE / "words" / f"{language}.toml").read_text(encoding="utf-8"))
            person |= saved_settings(person, store)
            ours = Path(os.environ.get("GENIUS_CONNECTORS", "/connectors"))
            rules = Rules.load(ours, data / "connectors", language=language)
            zone, code = person["zone"], person["code"]
            Clock(store, words, zone)
        except (OSError, LookupError, TypeError, ValueError, re.error) as error:
            # It does not work on what it had to guess. What they write waits in the chat, and comes after.
            logging.error("the settings: %s", type(error).__name__)
            if not told:
                chat = Telegram(os.environ["TELEGRAM_TOKEN"], "", store, shared, shared, words)
                with suppress(OSError):
                    await chat.say(words["broken"].format(why=f"{type(error).__name__}: {error}"))
                told = True
            await asyncio.sleep(30)
            continue
        await live(data, shared, store, person | {"code": code}, words, rules)


if __name__ == "__main__":
    asyncio.run(main())
