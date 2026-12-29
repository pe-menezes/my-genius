"""Runs inside the assistant's computer: keeps one harness open and carries the words both ways.

The harness is free in here. It picks its own tools, splits its own work and keeps its own session.
This file only opens it, hands it what arrives and passes on what it says.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from collections.abc import AsyncIterator
from contextlib import suppress
from pathlib import Path
from typing import Any
from uuid import uuid4

HOME = Path.home()
STATE = HOME / ".genius"
LIMIT = 64 * 1024 * 1024
FELL = (
    "(Your computer went off, and what was running stopped. See what is done and go on from there. The "
    "person is still waiting, and the last thing you write reaches them.)"
)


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
        command += ["--mcp-config", os.environ.get("GENIUS_MCP", "/shared/mcp.json")]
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
            await self._hand(mark, text)

    async def tell(self, mark: str, text: str, *, now: bool = False) -> None:
        if now:  # what is running goes on in the background, so it hears this at once
            await self._control("background_tasks")
        self.given[mark] = text
        await self._hand(mark, text)

    async def stop(self) -> None:
        await self._control("interrupt")

    async def _hand(self, mark: str, text: str) -> None:
        content = [{"type": "text", "text": text}]
        await self._write({"type": "user", "uuid": mark, "message": {"role": "user", "content": content}})

    async def _control(self, what: str) -> None:
        await self._write({"type": "control_request", "request_id": what, "request": {"subtype": what}})

    async def _write(self, line: dict[str, Any]) -> None:
        assert self.run and self.run.stdin
        with suppress(ConnectionError):  # `open` hands over again what it had not taken
            self.run.stdin.write(json.dumps(line, ensure_ascii=False).encode() + b"\n")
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
            elif kind == "system" and line.get("subtype") == "task_started":
                yield {"type": "job", "job": line["task_id"]}
            elif kind == "system" and line.get("subtype") == "task_notification":
                yield {"type": "job_ended", "job": line["task_id"]}
            elif kind == "user" and (line.get("origin") or {}).get("kind") == "task-notification":
                for job in re.findall(r"<task-id>([^<]+)</task-id>", str(line["message"]["content"])):
                    yield {"type": "job_told", "job": job}
            elif kind == "user" and self.given.pop(line.get("uuid", ""), None) is not None:
                yield {"type": "took", "mark": line["uuid"]}
            elif kind == "assistant" and not line.get("parent_tool_use_id") and not line.get("error"):
                for block in line["message"]["content"]:
                    if block["type"] == "text" and block["text"].strip():
                        yield {"type": "text", "text": block["text"]}
                    elif block["type"] == "tool_use":
                        yield {"type": "tool", "name": block["name"]}
            elif kind == "result":
                stopped = str(line.get("terminal_reason")).startswith("aborted")  # the person asked it to
                if line.get("is_error") and not stopped:
                    yield {"type": "trouble", "text": str(line.get("result") or line.get("subtype"))[:500]}
                yield {"type": "idle", "own": bool(line.get("origin"))}
        yield {"type": "closed", "text": (await errors).decode("utf-8", "replace")[-500:]}

    async def close(self, *, forget: bool = False) -> None:
        if self.run and self.run.returncode is None:
            self.run.terminate()
            await self.run.wait()
        if forget:
            self.session.unlink(missing_ok=True)


HARNESSES = {"claude": Claude}


class Speech:
    """What of its writing reaches the person: what it says before it touches anything, and the last
    of the turn. What it writes between two tools is a note to itself. A turn they are not waiting
    for is silent, and there it speaks with the `say` tool."""

    def __init__(self, waiting: Path) -> None:
        self.waiting = waiting  # a file, so that a restart in the middle does not forget them
        self.asked = waiting.exists()  # the person is waiting for this turn
        self.begun = False  # it has used a tool in this turn
        self.held: list[str] = []
        self.jobs: dict[str, bool] = {}  # what runs in the background, and whether they wait for it
        self.ended: dict[str, bool] = {}  # the same, for what ended and it was not told about yet

    def took(self, origin: str) -> None:
        self.asked = self.asked or origin == "person"
        self._keep()

    def hear(self, event: dict[str, Any]) -> list[str]:
        """Learn from one event of the harness, and answer what goes to the person now."""
        kind, out = event["type"], []
        if kind == "text":
            if event["text"].strip().strip(".") == "NOTHING":
                pass
            elif self.asked and not self.begun:
                out = [event["text"]]
            else:
                self.held.append(event["text"])
        elif kind == "tool":
            self.begun = True
            self.held.clear()
        elif kind == "job":
            self.jobs[event["job"]] = self.asked
        elif kind == "job_ended":
            self.ended[event["job"]] = self.jobs.pop(event["job"], True)
        elif kind == "job_told":
            self.asked = self.ended.pop(event["job"], True) or self.asked
        elif kind == "idle":
            if event["own"]:  # nobody wrote: work that ended opened this turn, and who asked for it waits
                self.asked = any(self.ended.values() or [True]) or self.asked
                self.ended.clear()
            out = self.held if self.asked else []
            self.held, self.begun, self.asked = [], False, False
        elif kind == "closed":  # what ran in the background fell with it
            self.asked = self.asked or any([*self.jobs.values(), *self.ended.values()])
            self.held, self.begun = [], False
            self.jobs.clear()
            self.ended.clear()
        self._keep()
        return out

    def forget(self) -> None:
        self.asked = False
        self.jobs.clear()
        self.ended.clear()
        self._keep()

    def _keep(self) -> None:
        if self.asked or any([*self.jobs.values(), *self.ended.values()]):
            self.waiting.touch()
        else:
            self.waiting.unlink(missing_ok=True)


class Agent:
    def __init__(self) -> None:
        self.harness = HARNESSES[os.environ.get("HARNESS", "claude")]()
        STATE.mkdir(exist_ok=True)
        self.speech = Speech(STATE / "waiting")
        self.out: asyncio.StreamWriter | None = None
        self.unsent: list[dict[str, Any]] = []
        self.sending = asyncio.Lock()
        self.ready = asyncio.Event()
        self.marks: dict[str, dict[str, Any]] = {}
        self.known: set[str] = set()

    async def send(self, message: dict[str, Any]) -> None:
        """Nothing said is lost because the line was down: it waits here and goes when the line is back."""
        self.unsent.append(message)
        async with self.sending:
            while self.unsent and self.out:
                try:
                    self.out.write(json.dumps(self.unsent[0], ensure_ascii=False).encode() + b"\n")
                    await self.out.drain()
                except ConnectionError:
                    self.out = None
                    return
                self.unsent.pop(0)

    async def speak(self) -> None:
        """Pass on what the harness says, and open it again if it falls."""
        falls = 0
        while True:
            await self.harness.open()
            if self.speech.asked and not self.harness.given:
                await self.harness.tell(str(uuid4()), FELL)
            self.ready.set()
            async for event in self.harness.events():
                kind, waiting = event["type"], self.speech.asked
                if kind == "took":
                    message = self.marks.pop(event["mark"], None)
                    if message:
                        self.speech.took(message["origin"])
                        await self.send(message)
                for text in self.speech.hear(event):
                    await self.send({"type": "text", "text": text})
                if kind == "trouble":
                    await self.send(event | {"asked": waiting})
                elif self.speech.asked != waiting:
                    await self.send({"type": "busy" if self.speech.asked else "idle"})
                if kind == "closed":
                    self.ready.clear()
                    falls += 1
                    if falls > 1:
                        await self.send(
                            {"type": "trouble", "text": f"closed: {event['text']}", "asked": True}
                        )
                    break
                falls = 0
            await asyncio.sleep(min(2**falls, 60))

    async def listen(self, reader: asyncio.StreamReader) -> None:
        while line := await reader.readline():
            message = json.loads(line)
            if message["type"] == "input":
                came = f"{message['id']} {message['at']}"
                if came in self.known:
                    continue  # the line dropped and it came again, but the harness has it
                self.known.add(came)
                await self.ready.wait()
                mark, person = str(uuid4()), message["origin"] == "person"
                self.marks[mark] = {"type": "took", "id": message["id"], "origin": message["origin"]}
                text = message["text"] if person else f"<event>{message['text']}</event>"
                await self.harness.tell(mark, text, now=person)
            elif message["type"] == "stop":
                await self.harness.stop()
            elif message["type"] == "fresh":
                self.speech.forget()
                await self.harness.close(forget=True)

    async def main(self) -> None:
        speaking = asyncio.create_task(self.speak())
        host, _, port = os.environ.get("GENIUS_LINK", "genius:7070").partition(":")
        while not speaking.done():
            try:
                reader, self.out = await asyncio.open_connection(host, int(port), limit=LIMIT)
                await self.send({"type": "busy" if self.speech.asked else "idle"})
                await self.listen(reader)
            except OSError:
                pass
            self.out = None
            await asyncio.sleep(1)
        speaking.result()


if __name__ == "__main__":
    asyncio.run(Agent().main())
