"""Runs inside the assistant's computer: keeps one harness open and carries the words both ways.

The harness is free in here. It picks its own tools, splits its own work and keeps its own session.
This file only opens it, hands it what arrives and passes on what it says.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator
from contextlib import suppress
from pathlib import Path
from typing import Any
from uuid import uuid4

HOME = Path.home()
STATE = HOME / ".genius"
LIMIT = 64 * 1024 * 1024


class Claude:
    """Claude Code, open for as long as the computer is on. A new message reaches it mid-work."""

    def __init__(self) -> None:
        self.session = STATE / "claude"
        self.run: asyncio.subprocess.Process | None = None
        self.given: dict[str, str] = {}  # handed over, and not yet taken into the conversation

    def _command(self) -> list[str]:
        command = ["claude", "--print", "--verbose"]
        command += ["--input-format", "stream-json", "--output-format", "stream-json"]
        command += ["--replay-user-messages"]  # it says when it takes each message in
        command += ["--mcp-config", os.environ.get("GENIUS_MCP", "/etc/genius/mcp.json")]
        command += os.environ.get("CLAUDE_FLAGS", "--permission-mode bypassPermissions").split()
        if self.session.exists():
            command += ["--resume", self.session.read_text().strip()]
        return command

    async def open(self) -> None:
        self.run = await asyncio.create_subprocess_exec(
            *self._command(),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=os.environ.get("GENIUS_FOLDER", str(HOME / "Genius")),
            limit=LIMIT,
        )
        for mark, text in list(self.given.items()):  # it fell before taking these in
            await self._write(mark, text)

    async def tell(self, mark: str, text: str) -> None:
        self.given[mark] = text
        await self._write(mark, text)

    async def _write(self, mark: str, text: str) -> None:
        assert self.run and self.run.stdin
        content = [{"type": "text", "text": text}]
        line = {"type": "user", "uuid": mark, "message": {"role": "user", "content": content}}
        with suppress(ConnectionError):  # `open` hands it over again
            self.run.stdin.write(json.dumps(line, ensure_ascii=False).encode() + b"\n")
            await self.run.stdin.drain()

    async def stop(self) -> None:
        assert self.run and self.run.stdin
        line = {"type": "control_request", "request_id": "stop", "request": {"subtype": "interrupt"}}
        self.run.stdin.write(json.dumps(line).encode() + b"\n")
        await self.run.stdin.drain()

    async def events(self) -> AsyncIterator[dict[str, Any]]:
        assert self.run and self.run.stdout and self.run.stderr
        errors = asyncio.create_task(self.run.stderr.read())
        async for raw in self.run.stdout:
            try:
                line = json.loads(raw)
            except ValueError:
                continue
            kind = line.get("type")
            if kind == "system" and line.get("subtype") == "init":
                self.session.write_text(line["session_id"])
            elif kind == "user" and self.given.pop(line.get("uuid", ""), None) is not None:
                yield {"type": "took", "mark": line["uuid"]}
            elif kind == "assistant" and not line.get("parent_tool_use_id"):
                for block in line["message"]["content"]:
                    if block["type"] == "text" and block["text"].strip():
                        yield {"type": "text", "text": block["text"]}
                    elif block["type"] == "tool_use":
                        yield {"type": "tool", "name": block["name"]}
            elif kind == "result":
                if line.get("is_error"):
                    yield {"type": "trouble", "text": str(line.get("result") or line.get("subtype"))[:500]}
                yield {"type": "idle"}
        yield {"type": "closed", "text": (await errors).decode("utf-8", "replace")[-500:]}

    async def close(self, *, forget: bool = False) -> None:
        if self.run and self.run.returncode is None:
            self.run.terminate()
            await self.run.wait()
        if forget:
            self.session.unlink(missing_ok=True)


HARNESSES = {"claude": Claude}


class Agent:
    def __init__(self) -> None:
        self.harness = HARNESSES[os.environ.get("HARNESS", "claude")]()
        self.out: asyncio.StreamWriter | None = None
        self.ready = asyncio.Event()
        self.marks: dict[str, dict[str, Any]] = {}

    async def send(self, message: dict[str, Any]) -> None:
        if self.out:
            self.out.write(json.dumps(message, ensure_ascii=False).encode() + b"\n")
            await self.out.drain()

    async def speak(self) -> None:
        """Pass on what the harness says, and open it again if it falls."""
        falls = 0
        while True:
            await self.harness.open()
            self.ready.set()
            async for event in self.harness.events():
                if event["type"] == "closed":
                    self.ready.clear()
                    falls += 1
                    if falls > 1:
                        await self.send({"type": "trouble", "text": f"closed: {event['text']}"})
                    break
                falls = 0
                await self.send(self.marks.pop(event["mark"], {}) if event["type"] == "took" else event)
            await asyncio.sleep(min(2**falls, 60))

    async def listen(self, reader: asyncio.StreamReader) -> None:
        while line := await reader.readline():
            message = json.loads(line)
            if message["type"] == "input":
                if message["id"] in {m["id"] for m in self.marks.values()}:
                    continue  # the line dropped and it came again, but the harness has it
                await self.ready.wait()
                mark, person = str(uuid4()), message["origin"] == "person"
                self.marks[mark] = {"type": "took", "id": message["id"], "origin": message["origin"]}
                await self.harness.tell(
                    mark, message["text"] if person else f"<event>{message['text']}</event>"
                )
            elif message["type"] == "stop":
                await self.harness.stop()
            elif message["type"] == "fresh":
                await self.harness.close(forget=True)

    async def main(self) -> None:
        STATE.mkdir(exist_ok=True)
        speaking = asyncio.create_task(self.speak())
        host, _, port = os.environ.get("GENIUS_LINK", "genius:7070").partition(":")
        while not speaking.done():
            try:
                reader, self.out = await asyncio.open_connection(host, int(port), limit=LIMIT)
                await self.listen(reader)
            except OSError:
                pass
            self.out = None
            await asyncio.sleep(1)
        speaking.result()


if __name__ == "__main__":
    asyncio.run(Agent().main())
