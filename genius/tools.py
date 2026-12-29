"""The few tools no harness has: speak first, send a file to the chat, and set the clock (MCP over HTTP)."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from genius.clock import moment, told
from genius.door import answer, fields, read_body, read_head
from genius.store import Store

LOG = logging.getLogger("tools")
TEXT = {"type": "string"}


def tool(name: str, about: str, need: dict[str, Any], may: dict[str, Any] | None = None) -> dict[str, Any]:
    schema = {"type": "object", "properties": need | (may or {}), "required": list(need)}
    at_hand = {"anthropic/alwaysLoad": True}  # no harness has to look these up before using them
    return {"name": name, "description": about, "inputSchema": schema, "_meta": at_hand}


AT = TEXT | {"description": "Local time of the person, like 2026-12-29T19:40"}
EVERY = {"type": "number", "description": "Repeat every this many hours"}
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
        "Send the person a file from ~/outbox. Copy it there first.",
        {"name": TEXT},
        {"caption": TEXT},
    ),
    tool(
        "remind",
        "Send this very text to the person at that time, day or night, without waking you.",
        {"at": AT, "text": TEXT},
        {"every_hours": EVERY},
    ),
    tool(
        "wake_me",
        "Wake you at that time with this note, to look at something and decide whether to speak.",
        {"at": AT, "why": TEXT},
        {"every_hours": EVERY},
    ),
    tool(
        "withdraw",
        "Take back a request that waits for the person's yes: they gave up on it, or it needs a change "
        "and you will ask again. Until you do, a yes on that card still sends the old one.",
        {"request": {"type": "integer"}},
    ),
    tool("alarms", "What is set on the clock.", {}),
    tool("cancel_alarm", "Take one off the clock.", {"id": {"type": "integer"}}),
]


class Tools:
    def __init__(
        self,
        store: Store,
        zone: str,
        outbox: Path,
        say: Callable[[str, str, str], Awaitable[None]],
        send_file: Callable[[Path, str], Awaitable[None]],
        withdraw: Callable[[int], Awaitable[str]],
    ) -> None:
        self.store, self.zone, self.outbox = store, zone, outbox.resolve()
        self.say, self.send_file, self.withdraw = say, send_file, withdraw

    async def serve(self, host: str, port: int) -> asyncio.Server:
        return await asyncio.start_server(self._client, host, port, limit=256 * 1024)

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
            return {"result": {"tools": TOOLS}}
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
            path = (self.outbox / given["name"]).resolve()
            if not path.is_relative_to(self.outbox) or not path.is_file():
                raise ValueError("not a file of ~/outbox")
            await self.send_file(path, given.get("caption", ""))
            return "Sent."
        if name in ("remind", "wake_me"):
            due = moment(given["at"], self.zone)
            every = given.get("every_hours")
            if due < time.time() - 60 and not every:
                raise ValueError(f"that time is past, it is {told(time.time(), self.zone)} now")
            mode, text = ("say", given["text"]) if name == "remind" else ("wake", given["why"])
            made = self.store.alarm(due, text, mode, every * 3600 if every else None)
            return f"Set as {made}, for {told(due, self.zone)} ({self.zone})."
        if name == "withdraw":
            return await self.withdraw(int(given["request"]))
        if name == "alarms":
            rows = self.store.alarms()
            lines = [f"{r['id']}: {told(r['due'], self.zone)}, {r['mode']}, {r['text']}" for r in rows]
            return "\n".join(lines) or "Nothing is set."
        if name == "cancel_alarm":
            return "Off." if self.store.cancel_alarm(int(given["id"])) else "There is no such alarm."
        raise ValueError(f"no tool {name}")
