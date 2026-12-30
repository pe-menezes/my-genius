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

from genius.clock import Clock
from genius.door import answer, fields, read_body, read_head
from genius.programs import Programs
from genius.store import Store
from genius.wall import opening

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
        store: Store,
        clock: Clock,
        files: Path,
        say: Callable[[str, str, str], Awaitable[None]],
        send_file: Callable[[Path, str], Awaitable[None]],
        withdraw: Callable[[int], Awaitable[str]],
        fresh: Callable[[], Awaitable[None]],
        moved: Callable[[], Awaitable[None]],
        programs: Programs,
    ) -> None:
        self.store, self.clock, self.files = store, clock, files.resolve()
        self.say, self.send_file, self.withdraw = say, send_file, withdraw
        self.fresh, self.moved, self.programs = fresh, moved, programs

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
            message = json.loads(await read_body(reader, fields(head)))
            if "id" not in message:
                writer.write(answer(202, ""))
                return
            reply = {"jsonrpc": "2.0", "id": message["id"]} | await self._reply(message)
            writer.write(answer(200, json.dumps(reply, ensure_ascii=False), "application/json"))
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
            await self.say(given["text"], given.get("link", ""), given.get("label", ""))
            return "Said."
        if name == "send_file":
            asked = re.sub(rf"^(~|/home/\w+)/{re.escape(self.files.name)}/", "", given["path"])
            path = (self.files / asked).resolve()
            if not path.is_relative_to(self.files) or not path.is_file():
                raise ValueError(f"there is no {asked} in ~/{self.files.name}. Put it there first")
            await self.send_file(path, given.get("caption", ""))
            return "Sent."
        if name in ("remind", "wake_me"):
            mode, text = ("say", given["text"]) if name == "remind" else ("wake", given["why"])
            insist = float(given.get("insist_minutes") or 0)
            return self.clock.set(mode, given["at"], text, given.get("repeat") or "", insist)
        if name == "done":
            return self.clock.done(int(given["id"]))
        if name == "zone":
            told = self.clock.move(given["name"])
            await self.moved()
            return told
        if name == "withdraw":
            return await self.withdraw(int(given["request"]))
        if name == "record":
            return self._record(int(given.get("days") or 1))
        if name == "new_conversation":
            await self.fresh()
            return "It begins after this turn. Answer them first."
        if name == "alarms":
            return self.clock.list()
        if name == "cancel_alarm":
            return "Off." if self.store.cancel_alarm(int(given["id"])) else "There is no such alarm."
        if (text := await self.programs.call(name, given)) is not None:
            return text
        raise ValueError(f"no tool {name}")

    def _record(self, days: int) -> str:
        asked, went = self.store.record(time.time() - days * 24 * 3600)
        lines = [
            (
                row["made"],
                f"on a card, {row['state']}: {row['title']} {' / '.join(row['facts'].splitlines())}",
            )
            for row in asked
        ]
        lines += [
            (row["at"], f"by itself, answered {row['status']}: {row['keys']}, {row['method']} {row['path']}")
            for row in went
        ]
        return "\n".join(f"{self.clock.told(at)} {text}" for at, text in sorted(lines)) or "Nothing went out."
