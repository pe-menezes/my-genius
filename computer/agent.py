"""Runs inside the assistant's computer: keeps one harness open and carries the words both ways.

The harness is free in here. It picks its own tools, splits its own work and keeps its own session.
This file only opens it, hands it what arrives and passes on what it says.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from collections.abc import AsyncIterator
from contextlib import suppress
from pathlib import Path
from typing import Any
from uuid import uuid4

HOME = Path.home()
STATE = HOME / ".genius"
LIMIT = 64 * 1024 * 1024
FELL = (
    "(Your computer went off, and what was running stopped. See what is done and go on from there. What "
    "you had just asked outside may be done, even with no answer here: look before you repeat it, and if "
    "you cannot tell, say so. The person is still waiting, and the last thing you write reaches them.)"
)
OUT = "(The model was out, and your last turn was cut. What you had done is done. Go on from there.)"
ACCOUNT = ("authentication_failed", "oauth_org_not_allowed", "billing_error")  # it does not pass by itself
PASSING = ("overloaded", "server_error", "rate_limit", "unknown", *ACCOUNT)
TRIES, QUIET = 4, 300  # failures before they hear that the model is out, and how often they hear it
PAUSE, LONG = (
    float(os.environ.get("GENIUS_PAUSE", "30")),
    600,
)  # before trying again, the first and the longest


class Claude:
    """Claude Code, open for as long as the computer is on. A new message reaches it mid-work."""

    def __init__(self) -> None:
        self.session = STATE / "claude"
        self.run: asyncio.subprocess.Process | None = None
        self.given: dict[str, str] = {}  # handed over, and not yet taken into the conversation
        self.error, self.until = "", 0.0  # of the model: what it last failed with, and when a limit ends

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

    async def tell(self, mark: str, text: str) -> None:
        self.given[mark] = text
        await self._hand(mark, text)

    async def loosen(self) -> None:
        """What is running goes on in the background, so that it hears them at once. A command that began
        less than three seconds ago cannot be loosened yet, and this has to come again when it can."""
        await self._control("background_tasks")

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
            elif kind == "system" and line.get("subtype") == "api_retry":
                if line["attempt"] >= TRIES:
                    yield self._out(line.get("error"))
            elif kind == "rate_limit_event":
                limit = line.get("rate_limit_info") or {}
                self.until = float(limit.get("resetsAt") or 0) if limit.get("status") == "rejected" else 0.0
            elif kind == "assistant" and line.get("error"):
                self.error = line["error"]
            elif kind == "system" and line.get("subtype") == "task_started":
                yield {"type": "job", "job": line["task_id"]}
            elif kind == "system" and line.get("subtype") == "task_notification":
                yield {"type": "job_ended", "job": line["task_id"]}
            elif kind == "user" and (line.get("origin") or {}).get("kind") == "task-notification":
                for job in re.findall(r"<task-id>([^<]+)</task-id>", str(line["message"]["content"])):
                    yield {"type": "job_told", "job": job}
            elif kind == "user" and self.given.pop(line.get("uuid", ""), None) is not None:
                yield {"type": "took", "mark": line["uuid"]}
            elif kind == "assistant" and not line.get("parent_tool_use_id"):
                for block in line["message"]["content"]:
                    if block["type"] == "text" and block["text"].strip():
                        yield {"type": "text", "text": block["text"]}
                    elif block["type"] == "tool_use":
                        yield {"type": "tool", "name": block["name"]}
            elif kind == "result":
                error, self.error, why = self.error, "", str(line.get("terminal_reason"))
                if why == "api_error" and error in PASSING:
                    yield self._out(error) | {"over": True}
                    continue
                if line.get("is_error") and not why.startswith("aborted"):  # aborted: the person asked it to
                    yield {"type": "trouble", "text": str(line.get("result") or line.get("subtype"))[:500]}
                yield {"type": "idle", "own": bool(line.get("origin"))}
        said = (await errors).decode("utf-8", "replace")[-500:]
        if "No conversation found" in said:  # it was put away for being old, and a new one opens
            self.session.unlink(missing_ok=True)
        yield {"type": "closed", "text": said}

    def _out(self, error: str | None) -> dict[str, Any]:
        until = self.until if self.until > time.time() else 0.0
        return {"type": "out", "why": "account" if error in ACCOUNT else "out", "until": until}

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
        self.falls = int(waiting.read_text() or 0) if self.asked else 0  # in the middle of what they wait for
        self.begun = False  # it has used a tool in this turn
        self.held: list[str] = []
        self.jobs: dict[str, bool] = {}  # what runs in the background, and whether they wait for it
        self.ended: dict[str, bool] = {}  # the same, for what ended and it was not told about yet

    def took(self, origin: str) -> None:
        if origin != "event":
            self.asked, self.falls = True, 0
        self._keep()

    def fell(self) -> bool:
        """Whether to start again what was cut. What falls twice would only fall again."""
        self.falls += 1
        if self.falls > 1:
            self.forget()
            return False
        self._keep()
        return True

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
        elif kind == "out" and event.get("over"):  # the model was cut, and they still wait
            self.held, self.begun = [], False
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
            self.waiting.write_text(str(self.falls))
        else:
            self.waiting.unlink(missing_ok=True)
            self.falls = 0


class Agent:
    def __init__(self) -> None:
        self.harness = HARNESSES[os.environ.get("HARNESS", "claude")]()
        STATE.mkdir(exist_ok=True)
        self.speech = Speech(STATE / "waiting")
        self.out: asyncio.StreamWriter | None = None
        self.unsent: list[dict[str, Any]] = []
        self.sending = asyncio.Lock()
        self.ready = asyncio.Event()
        self.marks: dict[str, dict[str, Any]] = {}  # handed over, and not taken in yet
        self.known: set[str] = set()
        self.busy = False  # what the service last heard
        self.outs, self.wrote, self.noticed = 0, 0.0, 0.0  # the model is out: tries, their words, our word
        self.again: asyncio.Task[None] | None = None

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

    @property
    def unheard(self) -> bool:
        """The person wrote or tapped, and it was not taken in yet."""
        return any(mark["origin"] != "event" for mark in self.marks.values())

    @property
    def waits(self) -> bool:
        return self.speech.asked or self.unheard

    async def show(self) -> None:
        """Let them see that it is working, but for when the model is out and they were told so."""
        if (busy := self.waits and not self.noticed) != self.busy:
            self.busy = busy
            await self.send({"type": "busy" if busy else "idle"})

    async def is_out(self, event: dict[str, Any]) -> None:
        """The model does not answer. They hear it once, and the turn goes on by itself when it is back."""
        if self.waits and (not self.noticed or self.wrote > self.noticed + QUIET):
            self.noticed = time.time()
            trouble = {"type": "trouble", "why": event["why"], "until": event["until"], "asked": True}
            await self.send(trouble)
        if event.get("over"):
            self.outs += 1
            self.again = asyncio.create_task(self._try_again(min(PAUSE * 2 ** (self.outs - 1), LONG)))

    async def _try_again(self, pause: float) -> None:
        await asyncio.sleep(pause)
        await self.harness.tell(str(uuid4()), OUT)

    def is_back(self) -> None:
        self.outs, self.noticed = 0, 0.0
        if self.again:
            self.again.cancel()
            self.again = None

    async def speak(self) -> None:
        """Pass on what the harness says, and open it again if it falls."""
        falls = 0
        while True:
            await self.harness.open()
            if self.speech.asked and not self.harness.given:
                if self.speech.fell():
                    await self.harness.tell(str(uuid4()), FELL)
                else:
                    await self.send({"type": "trouble", "why": "fell", "asked": True})
            self.ready.set()
            async for event in self.harness.events():
                kind = event["type"]
                if kind == "took":
                    message = self.marks.pop(event["mark"], None)
                    if message:
                        self.speech.took(message["origin"])
                        await self.send(message)
                elif kind in ("text", "tool"):
                    self.is_back()
                elif kind == "job" and self.unheard:
                    await self.harness.loosen()
                elif kind == "out":
                    await self.is_out(event)
                elif kind == "trouble":
                    await self.send(event | {"asked": self.speech.asked})
                for text in self.speech.hear(event):
                    await self.send({"type": "text", "text": text})
                await self.show()
                if kind == "closed":
                    self.ready.clear()
                    falls += 1
                    if falls == 2:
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
                mark, theirs = str(uuid4()), message["origin"] == "person"
                self.marks[mark] = {"type": "took", "id": message["id"], "origin": message["origin"]}
                self.wrote = time.time() if theirs else self.wrote
                if message["origin"] != "event":
                    await self.harness.loosen()
                text = message["text"]
                await self.harness.tell(mark, text if theirs else f"<event>{text}</event>")
                await self.show()
            elif message["type"] == "stop":
                await self.harness.stop()
                if self.again:  # nothing is running, and it would start again by itself
                    self.speech.forget()
                    self.is_back()
            elif message["type"] == "fresh":
                self.speech.forget()
                self.is_back()
                await self.harness.close(forget=True)

    async def main(self) -> None:
        speaking = asyncio.create_task(self.speak())
        host, _, port = os.environ.get("GENIUS_LINK", "genius:7070").partition(":")
        while not speaking.done():
            try:
                reader, self.out = await asyncio.open_connection(host, int(port), limit=LIMIT)
                await self.send({"type": "busy" if self.busy else "idle"})
                await self.listen(reader)
            except OSError:
                pass
            self.out = None
            await asyncio.sleep(1)
        speaking.result()


if __name__ == "__main__":
    asyncio.run(Agent().main())
