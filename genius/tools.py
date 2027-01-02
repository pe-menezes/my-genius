"""The few tools no harness has: speak first, send a file to the chat, and set the clock (MCP over HTTP)."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from genius import news
from genius.accounts import Accounts
from genius.approvals import Approvals
from genius.clock import Clock
from genius.http import Refused, answer, read_body, read_head
from genius.link import Link
from genius.programs import Programs
from genius.settings import Settings
from genius.wall import opening
from genius.window import Window

LOG = logging.getLogger("tools")
TEXT = {"type": "string"}


def tool(name: str, about: str, need: dict[str, Any], may: dict[str, Any] | None = None) -> dict[str, Any]:
    schema = {"type": "object", "properties": need | (may or {}), "required": list(need)}
    at_hand = {"anthropic/alwaysLoad": True}  # no harness has to look these up before using them
    return {"name": name, "description": about, "inputSchema": schema, "_meta": at_hand}


AT = TEXT | {"description": "Local time of the person, like 2026-12-29T19:40"}
REPEAT = TEXT | {
    "description": "How it repeats, as a calendar rule: FREQ=WEEKLY;BYDAY=MO,TH, or "
    "FREQ=DAILY;UNTIL=20270131T235959. Give it an end when you know how long it is for"
}
INSIST = {
    "type": "number",
    "description": "It comes back every this many minutes, for a day, until you say `done` for them",
}
TOOLS = [
    tool(
        "say",
        "Speak to the person now. Use it when an event or an alarm woke you and it is worth telling, "
        "and in the middle of a work, to answer what they just wrote or to tell something that cannot "
        "wait for the end. Otherwise just answer, without this tool. A link opens as a button.",
        {"text": TEXT},
        {"link": TEXT, "label": TEXT | {"description": "The text of the button"}},
    ),
    tool(
        "send_file",
        "Send the person, in the chat, a file of the folder that the two of you share.",
        {"path": TEXT | {"description": "Where it is inside that folder"}},
        {"caption": TEXT},
    ),
    tool(
        "remind",
        "Send this very text to the person at that time, day or night, without waking you.",
        {"at": AT, "text": TEXT},
        {"repeat": REPEAT, "insist_minutes": INSIST},
    ),
    tool(
        "wake_me",
        "Wake you at that time with this note, to look at something and decide whether to speak.",
        {"at": AT, "why": TEXT},
        {"repeat": REPEAT},
    ),
    tool(
        "caught_up",
        "Say that you read all that was new in an account, from the hour that you were told. Until you do, "
        "you are told again later. If it could not be read, or not all of it, do not say it.",
        {
            "account": TEXT | {"description": "Its name, like gmail"},
            "number": {"type": "integer", "description": "The one that you were told"},
        },
    ),
    tool(
        "withdraw",
        "Take back a request that waits for the person's yes: they gave up on it, or it needs a change "
        "and you will ask again. Until you do, a yes on that card still sends the old one.",
        {"request": {"type": "integer"}},
    ),
    tool(
        "record",
        "What went out in their name, and what they answered on each card. When they ask what you did "
        "outside, or whether something was sent, answer from here and not from what you remember.",
        {},
        {"days": {"type": "integer", "description": "How far back. One, unless they ask for more"}},
    ),
    tool(
        "new_conversation",
        "Begin a new conversation when they ask for one. This one closes at the end of your turn, and what "
        "was said in it stays in your memory.",
        {},
    ),
    tool(
        "browser_to_them",
        "Put a browser in their hand, on their phone, at this page: to sign in, to prove that they are a "
        "person, or to pay. It is not yours, and you see nothing of what they do in it. They get `why` in "
        "the chat with a button, and you are told when they are done. All that you get of it is `site`.",
        {
            "url": TEXT
            | {
                "description": "Where it opens. A page of the site itself works better than the one of who "
                "signs them in there"
            },
            "site": TEXT
            | {
                "description": "The one site that you need to go in as them, like `loja.com.br`. When "
                "somebody else signs them in there, like Google, it is the site and not who signs them in"
            },
            "why": TEXT | {"description": "What to do there, in a few words to them"},
        },
        {
            "state": TEXT
            | {
                "description": "To go on from where you stopped, like a cart that is ready: the file that "
                "`playwright-cli state-save` made, in the folder that you share"
            }
        },
    ),
    tool(
        "how_things_are",
        "How things stand with you, for when they ask, or when an account or a site does not work: the model "
        "that you are, which accounts are linked and which do not answer, the sites where you go in as them, "
        "what waits for their yes, what may be changed, how long they wait for you and what you cost.",
        {},
    ),
    tool(
        "change",
        "Change something of you that they asked to change, as `how_things_are` lists it. They get a card.",
        {"what": TEXT, "to": {"description": "The new value"}},
    ),
    tool("alarms", "What is set on the clock.", {}),
    tool("cancel_alarm", "Take one off the clock, for good.", {"id": {"type": "integer"}}),
    tool(
        "done",
        "They said that they did what a reminder is about. It stops insisting, and one that repeats comes "
        "back at its next time.",
        {"id": {"type": "integer"}},
    ),
    tool(
        "zone",
        "They are in another time zone, or back home. From then on every hour they say is of there.",
        {"name": TEXT | {"description": "Like Europe/Lisbon"}},
    ),
]


class Tools:
    def __init__(
        self,
        clock: Clock,
        files: Path,
        approvals: Approvals,
        link: Link,
        moved: Callable[[], Awaitable[None]],
        programs: Programs,
        window: Window,
        accounts: Accounts,
        settings: Settings,
    ) -> None:
        self.clock, self.store, self.files = clock, clock.store, files.resolve()
        self.approvals, self.link, self.moved, self.programs = approvals, link, moved, programs
        self.window, self.accounts, self.settings = window, accounts, settings

    async def serve(self, path: Path) -> asyncio.Server:
        return await opening(path, self._client, 256 * 1024)

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await read_head(reader)
            if head is None:
                return
            if not head.startswith(b"POST "):
                writer.write(answer(405, "post only"))
                return
            message = json.loads(await read_body(reader, head))
            if "id" not in message:
                writer.write(answer(202, ""))
                return
            reply = {"jsonrpc": "2.0", "id": message["id"]} | await self._reply(message)
            writer.write(answer(200, json.dumps(reply, ensure_ascii=False), "application/json"))
        except Refused as refused:
            writer.write(answer(refused.status, refused.text))
        except (ValueError, ConnectionError, asyncio.IncompleteReadError) as error:
            LOG.info("call dropped: %s", type(error).__name__)
        finally:
            writer.close()

    async def _reply(self, message: dict[str, Any]) -> dict[str, Any]:
        method, params = message.get("method"), message.get("params") or {}
        if method == "initialize":
            version = params.get("protocolVersion", "2025-06-18")
            info = {"name": "genius", "version": "0"}
            return {"result": {"protocolVersion": version, "capabilities": {"tools": {}}, "serverInfo": info}}
        if method == "ping":
            return {"result": {}}
        if method == "tools/list":
            return {"result": {"tools": TOOLS + self.programs.tools()}}
        if method == "tools/call":
            try:
                text, bad = await self._call(params.get("name", ""), params.get("arguments") or {}), False
            except (KeyError, ValueError, OSError) as error:
                text, bad = f"{type(error).__name__}: {error}", True
            return {"result": {"content": [{"type": "text", "text": text}], "isError": bad}}
        return {"error": {"code": -32601, "message": f"no {method}"}}

    async def _call(self, name: str, given: dict[str, Any]) -> str:
        if name == "say":
            options = {name: str(given[name]) for name in ("link", "label") if given.get(name)}
            await self.link.reply(given["text"], options)
            return "Said."
        if name == "send_file":
            path = self._shared(given["path"])
            await self.link.reply(given.get("caption", ""), {"name": path.name}, path.read_bytes())
            return "Sent."
        if name in ("remind", "wake_me"):
            mode, text = ("say", given["text"]) if name == "remind" else ("wake", given["why"])
            insist = float(given.get("insist_minutes") or 0)
            return self.clock.set(mode, given["at"], text, given.get("repeat") or "", insist)
        if name == "caught_up":
            return news.read(self.store, given["account"].strip().lower(), int(given["number"]))
        if name == "done":
            return self.clock.done(int(given["id"]))
        if name == "zone":
            told = self.clock.move(given["name"])
            await self.moved()
            return told
        if name == "withdraw":
            return await self.approvals.withdraw(int(given["request"]))
        if name == "record":
            lines = self.record(int(given.get("days") or 1))
            return "\n".join(f"{at} {text}" for at, text in lines) or "Nothing went out."
        if name == "new_conversation":
            await self.link.fresh()
            return "It begins after this turn. Answer them first."
        if name == "browser_to_them":
            state, kept = {}, self._shared(given["state"]) if given.get("state") else None
            if kept:
                state = json.loads(kept.read_text(encoding="utf-8"))
            before = self.window.site
            button, wanted = self.window.give(given["url"], given["site"], state)
            if kept:
                kept.unlink()  # it was only for this, and that folder is theirs too
            await self.link.reply(given["why"], button, facts=wanted)
            said = "They have the button. Go on with something else: you will be told when they are done."
            last = f" The one for {before} was not over. If you do not hear that it is, ask for it again."
            return said + last * bool(before)
        if name == "how_things_are":
            return self._how()
        if name == "change":
            held = self.settings.ask(given["what"], given["to"])
            return f"Held as request {held}. It changes with their yes on the card, from their next message."
        if name == "alarms":
            return self.clock.schedule()
        if name == "cancel_alarm":
            return "Off." if self.store.cancel_alarm(int(given["id"])) else "There is no such alarm."
        if (text := await self.programs.call(name, given)) is not None:
            return text
        raise ValueError(f"no tool {name}")

    def _shared(self, path: str) -> Path:
        """A file of the folder that the two share, by any of the names that it may have."""
        asked = re.sub(rf"^(~|/home/\w+)/{re.escape(self.files.name)}/", "", path)
        found = (self.files / asked).resolve()
        if not found.is_relative_to(self.files) or not found.is_file():
            raise ValueError(f"there is no {asked} in ~/{self.files.name}. Put it there first")
        return found

    def _how(self) -> str:
        accounts, settings, store = self.accounts, self.settings, self.store
        lines = [f"You: {json.dumps(settings.now())}. They may change it to {json.dumps(settings.may)}"]
        lines += [f"Now: {self.clock.both(time.time())}"]
        for connector in accounts.rules.connectors:
            state = accounts.down(connector) if accounts.linked(connector) else "not linked"
            lines.append(f"Account {connector.title}: {state or 'linked'}")
        for site, how in self.window.sites.ways("signed in", "with a password that they gave"):
            lines.append(f"Site {site}: {how}, in /shared/sites")
        lines += [f"Waiting for their yes: request {row['id']}, {row['title']}" for row in store.waiting()]
        lines += [f"To link an account, or change its key: {accounts.page}"] * bool(accounts.page)
        for row in store.turns(time.time() - 7 * 24 * 3600):
            waited = f", {row['waited']:.0f} s until your first word" if row["waited"] else ""
            cost = f"US$ {row['cost']:.2f} at list price"
            lines.append(f"In 7 days, {row['many']} turns from the {row['origin']}{waited}, {cost}")
        return "\n".join(lines)

    def record(self, days: int) -> list[tuple[str, str]]:
        """What went out in their name, and what they answered, each with its hour."""
        asked, went = self.store.record(time.time() - days * 24 * 3600)
        lines = [
            (
                row["made"],
                f"on a card, {row['state']}: {row['title']} {' / '.join(row['facts'].splitlines())}",
            )
            for row in asked
        ]
        lines += [
            (row["at"], f"by itself, {row['outcome']}: {row['keys']}, {row['method']} {row['path']}")
            for row in went
        ]
        return [(self.clock.told(at), text) for at, text in sorted(lines)]
