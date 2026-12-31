"""Runs inside the assistant's computer: keeps one harness open and carries the words both ways.

The harness is free in here. It picks its own tools, splits its own work and keeps its own session.
This file only opens it, hands it what arrives and passes on what it says.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import suppress
from pathlib import Path
from typing import Any
from uuid import uuid4

HERE, HOME = Path(__file__).resolve().parent, Path.home()
sys.path.insert(0, str(HERE.parent))
from computer.delivery import Delivery  # noqa: E402
from computer.talks import Talks  # noqa: E402

STATE, SHARED = HOME / ".genius", Path(os.environ.get("GENIUS_SHARED", "/shared"))
FOLDER = Path(os.environ.get("GENIUS_FOLDER", str(HOME / "Genius")))  # the memory
ENGINE = Path(os.environ.get("GENIUS_MEMORY", "/opt/memory"))  # what keeps it, when it is there
BROWSER = Path("/usr/local/lib/node_modules/playwright-core/lib/tools/skills")  # it comes with its own
FILES = Path(os.environ.get("GENIUS_FILES", str(HOME / "Files")))  # the folder that the two share
WAYS = {8080: "door.sock", 7071: "tools.sock"}  # what speaks HTTP finds the service here
LIMIT = 64 * 1024 * 1024
VOICE = re.compile(r"\(voice: ([\w.-]+)\)$")
# Each step reads the whole conversation again, and it goes on all day. The harness sums it up by itself when
# it gets to this many tokens. By its own count it would wait for more than twice as many.
ROOM = "150000"
FELL = (
    "(Your computer went off, and what was running stopped. See what is done and go on from there. What "
    "you had just asked outside may be done, even with no answer here: look before you repeat it, and if "
    "you cannot tell, say so. The person is still waiting, and the last thing you write reaches them.)"
)
OUT = "(The model was out, and your last turn was cut. What you had done is done. Go on from there.)"
AHEAD = (
    "(before this they sent {voices}, by voice, still being heard and coming next. If this may be about it, "
    "end the turn with NOTHING, and answer the two together when it comes)"
)
BEFORE = (
    "This conversation begins here, but the two of you go on from before. This is the end of what was said, "
    "as it is in your memory. It is there for you to know, and it was already answered.\n\n{last}"
)
ASKED = "They asked for a new conversation. The ones before are in your memory, if they ask about them."
RANG = "(since the two of you last spoke, the clock told them this by itself: {texts})"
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
        self.session, self.seed = STATE / "claude", STATE / "seed"  # which it is, and how the next begins
        self.run: asyncio.subprocess.Process | None = None
        self.given: dict[str, str] = {}  # handed over, and not yet taken into the conversation
        self.front: set[str] = set()  # the calls it is standing in front of, and that ran for a while
        self.error, self.until = "", 0.0  # of the model: what it last failed with, and when a limit ends
        self.closing = False  # this conversation is over, and the next one will take what comes
        self.spent = 0.0  # what this process of it says that it cost so far

    def _command(self) -> list[str]:
        command = ["claude", "--print", "--verbose"]
        command += ["--input-format", "stream-json", "--output-format", "stream-json"]
        command += ["--replay-user-messages"]  # it says when it takes each message in
        command += ["--mcp-config", str(SHARED / "mcp.json")]
        if ENGINE.is_dir():
            command += ["--plugin-dir", str(ENGINE)]
        if self.seed.exists():  # it is not something they said, so it does not go with their words
            command += ["--append-system-prompt-file", str(self.seed)]
        command += os.environ.get("CLAUDE_FLAGS", "--permission-mode bypassPermissions").split()
        if model := lent().get("GENIUS_MODEL"):  # they chose it, and the last one is the one that counts
            command += ["--model", model]
        if self.session.exists():
            command += ["--resume", self.session.read_text().strip()]
        return command

    async def open(self) -> None:
        self.closing, self.spent = False, 0.0
        learn()
        os.environ["TZ"] = (more := lent()).get("TZ") or os.environ.get(
            "TZ", "UTC"
        )  # the clock on their wall
        time.tzset()
        self.run = await asyncio.create_subprocess_exec(
            *self._command(),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=FOLDER,
            env={"CLAUDE_CODE_AUTO_COMPACT_WINDOW": ROOM} | os.environ | more,
            limit=LIMIT,
        )

    async def tell(self, mark: str, text: str) -> None:
        self.given[mark] = text
        content = [{"type": "text", "text": text}]
        await self._write({"type": "user", "uuid": mark, "message": {"role": "user", "content": content}})

    async def loosen(self) -> None:
        """What is running goes on in the background, so that it hears them at once. A command that began
        less than three seconds ago cannot be loosened yet, and this has to come again when it can."""
        await self._control("background_tasks")

    async def stop(self) -> None:
        await self._control("interrupt")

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
            if self.closing:  # it may even say that it took a message in, and nobody would answer that one
                continue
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
                self.front.add(line.get("tool_use_id", ""))
                yield {"type": "job", "job": line["task_id"]}
            elif kind == "system" and line.get("subtype") == "task_notification":
                # What ran in front of it ends in its own result, and nobody comes back to tell.
                yield {
                    "type": "job_ended",
                    "job": line["task_id"],
                    "front": line.get("tool_use_id", "") in self.front,
                }
            elif kind == "user" and (line.get("origin") or {}).get("kind") == "task-notification":
                for job in re.findall(r"<task-id>([^<]+)</task-id>", str(line["message"]["content"])):
                    yield {"type": "job_told", "job": job}
            elif kind == "user" and (done := results(line)):
                self.front -= done
            elif kind == "user" and self.given.pop(line.get("uuid", ""), None) is not None:
                yield {"type": "took", "mark": line["uuid"]}
            elif kind == "user" and line.get("isSynthetic") and "hook feedback" in str(line["message"])[:120]:
                yield {"type": "chores"}
            elif kind == "assistant" and not line.get("parent_tool_use_id"):
                for block in line["message"]["content"]:
                    if block["type"] == "text" and block["text"].strip():
                        yield {"type": "text", "text": block["text"]}
                    elif block["type"] == "tool_use":
                        yield {"type": "tool", "name": block["name"]}
            elif kind == "result":
                error, self.error, why = self.error, "", str(line.get("terminal_reason"))
                if not line.get("num_turns") and "blocked by hook" in str(line.get("result")):
                    yield {"type": "stale"}  # the memory does not let this conversation go on
                    continue
                if why == "api_error" and error in PASSING:
                    yield self._out(error) | {"over": True}
                    continue
                if line.get("is_error") and not why.startswith("aborted"):  # aborted: the person asked it to
                    yield {"type": "trouble", "text": str(line.get("result") or line.get("subtype"))[:500]}
                total = float(line.get("total_cost_usd") or 0)
                cost, self.spent = max(total - self.spent, 0.0), total
                well = not line.get("is_error")
                yield {"type": "idle", "own": bool(line.get("origin")), "cost": cost, "well": well}
        said = (await errors).decode("utf-8", "replace")[-500:]
        if "No conversation found" in said:  # it was put away for being old, and a new one opens
            self.session.unlink(missing_ok=True)
        yield {"type": "closed", "text": said}

    def _out(self, error: str | None) -> dict[str, Any]:
        until = self.until if self.until > time.time() else 0.0
        return {"type": "out", "why": "account" if error in ACCOUNT else "out", "until": until}

    async def close(self) -> None:
        """What it only reads when it opens is new. The conversation goes on in the next process."""
        self.closing = True
        if self.run and self.run.returncode is None:
            self.run.terminate()
            await self.run.wait()

    async def renew(self, seed: str, *, burn: bool) -> None:
        """Close this conversation, and begin the next one with these words. Burned, nothing stays of the
        ones before: what they asked to forget may be in the middle of any of them."""
        self.session.unlink(missing_ok=True)
        self.seed.write_text(seed, encoding="utf-8")
        await self.close()
        self.session.unlink(missing_ok=True)
        for kept in ("projects", "file-history") if burn else ():
            shutil.rmtree(HOME / ".claude" / kept, ignore_errors=True)


def lent() -> dict[str, str]:
    """The fake keys of the accounts that programs find by themselves, like `GH_TOKEN`."""
    try:
        found: dict[str, str] = json.loads((SHARED / "env.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found


def learn() -> None:
    """How to use each account, and the browser, where the harness looks for what it can do."""
    skills = HOME / ".claude" / "skills"
    if skills.is_symlink():
        skills.unlink()
    shutil.rmtree(skills, ignore_errors=True)
    skills.mkdir(parents=True)
    ours = [*SHARED.glob("skills/*"), *BROWSER.glob("playwright-cli")]
    for skill in ours:
        (skills / skill.name).symlink_to(skill)


def results(line: dict[str, Any]) -> set[str]:
    """The calls that this line answers."""
    content = line["message"]["content"]
    return {
        block["tool_use_id"]
        for block in (content if isinstance(content, list) else [])
        if block.get("type") == "tool_result"
    }


HARNESSES = {"claude": Claude}


class Speech:
    """What of its writing reaches the person: what it says before it touches anything, and the last
    of the turn. What it writes between two tools is a note to itself. A turn they are not waiting
    for is silent, and there it speaks with the `say` tool."""

    def __init__(self, falls: int | None = None) -> None:
        self.asked = falls is not None
        self.falls = falls or 0
        self.begun = False  # it has used a tool in this turn
        self.held: list[str] = []
        # The turn each job started in. An empty string means no person was waiting.
        self.jobs: dict[str, str] = {}
        self.ended: dict[str, str] = {}
        self.resumed: set[str] = set()

    @property
    def background(self) -> set[str]:
        return (self.resumed | set(self.jobs.values()) | set(self.ended.values())) - {""}

    def took(self, origin: str) -> None:
        if origin != "event":
            self.asked, self.falls = True, 0

    def fell(self) -> bool:
        """Whether to start again what was cut. What falls twice would only fall again."""
        self.falls += 1
        if self.falls > 1:
            self.forget()
            return False
        return True

    def hear(self, event: dict[str, Any], turn: str = "current") -> list[str]:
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
        elif kind == "chores":  # it had answered, and what comes now is between it and its memory
            out, self.held = (self.held if self.asked else []), []
            self.asked, self.begun = False, True
        elif kind == "job":
            self.jobs[event["job"]] = turn if self.asked else ""
        elif kind == "job_ended":
            waits = self.jobs.pop(event["job"], turn)
            if not event.get("front"):
                self.ended[event["job"]] = waits
        elif kind == "job_told":
            if parent := self.ended.pop(event["job"], turn):
                self.resumed.add(parent)
                self.asked = True
        elif kind == "idle":
            if event["own"]:  # nobody wrote: work that ended opened this turn, and who asked for it waits
                self.asked = not self.ended or any(self.ended.values()) or self.asked
                self.resumed.update(parent for parent in self.ended.values() if parent)
                self.ended.clear()
            out = self.held if self.asked else []
            self.held, self.begun, self.asked = [], False, False
        elif kind == "out" and event.get("over"):  # the model was cut, and they still wait
            self.held, self.begun = [], False
        elif kind == "closed":  # what ran in the background fell with it
            self.resumed = self.background
            self.asked = self.asked or bool(self.resumed)
            self.held, self.begun = [], False
            self.jobs.clear()
            self.ended.clear()
        return out

    def forget(self) -> None:
        self.resumed.clear()
        self.asked = False
        self.jobs.clear()
        self.ended.clear()

    @property
    def waiting(self) -> int | None:
        """A restart owes them a continuation for foreground and background work."""
        if self.asked or any(self.jobs.values()) or any(self.ended.values()):
            return self.falls
        return None


class Ears:
    """The program that hears, at hand only while they use it: it takes seconds to open and two gigabytes
    to keep."""

    def __init__(self) -> None:
        own = f"{sys.executable} {HERE / 'hear.py'} --serve"
        self.command = os.environ.get("GENIUS_HEAR", own).split()
        self.run: asyncio.subprocess.Process | None = None
        self.turn = asyncio.Lock()
        self.used = 0.0

    async def hear(self, name: str) -> tuple[str, str]:
        """The words of a voice note, and what the assistant should know about them."""
        try:
            async with self.turn:
                said = await self._ask(SHARED / "voice" / Path(name).name)
        except (OSError, ValueError) as error:
            said = {"error": type(error).__name__}
        if why := said.get("error"):
            return "", f"a voice note that could not be heard: {why}"
        if not (words := str(said.get("text", ""))):
            return "", "a voice note where nobody speaks"
        return words, f"by voice{', and hard to hear, so some of it may be wrong' * bool(said.get('doubt'))}"

    async def _ask(self, path: Path) -> dict[str, Any]:
        if self.run is None or self.run.returncode is not None:
            pipe, nowhere = asyncio.subprocess.PIPE, asyncio.subprocess.DEVNULL
            self.run = await asyncio.create_subprocess_exec(
                *self.command, stdin=pipe, stdout=pipe, stderr=nowhere, limit=LIMIT
            )
        assert self.run.stdin and self.run.stdout
        self.run.stdin.write(f"{path}\n".encode())
        await self.run.stdin.drain()
        said: dict[str, Any] = json.loads(await self.run.stdout.readline())
        print(f"heard in {said.get('took')} s, and sure {said.get('sure')} of it", flush=True)
        self.used = time.time()
        return said

    async def rest(self, after: float = 3600) -> None:
        while True:
            await asyncio.sleep(60)
            idle = not self.turn.locked() and time.time() - self.used > after
            if idle and self.run and self.run.returncode is None:
                self.run.terminate()


class Agent:
    def __init__(self) -> None:
        self.harness = HARNESSES[os.environ.get("HARNESS", "claude")]()
        STATE.mkdir(exist_ok=True)
        self.delivery = Delivery(STATE / "waiting")
        self.speech, self.ears = Speech(self.delivery.falls), Ears()
        self.speech.resumed.update(self.delivery.background)
        self.talks = Talks(FOLDER, SHARED / "names.json", ENGINE)
        self.hearing: set[asyncio.Task[None]] = set()
        self.late: dict[str, list[str]] = {}  # each voice note being heard, and what went ahead of it
        self.next = ""  # why it closes as soon as this turn is over: asked, forgot, night, or only to reopen
        self.rang: list[dict[str, Any]] = []  # what the clock told them, that the harness does not know
        self.since: float | None = None  # when they wrote what they still wait for
        self.waited: float | None = None
        self.turning = self.renewing = False  # a turn is going on, or this conversation is being closed
        self.stale = 0  # how many times in a row the memory did not let a conversation go on
        self.out: asyncio.StreamWriter | None = None
        self.in_flight: set[str] = set()
        self.sending = asyncio.Lock()
        self.ready = asyncio.Event()
        self.marks: dict[str, dict[str, Any]] = {}  # handed over, and not taken in yet
        self.known = {f"{m['id']} {m['at']}" for m in self.delivery.pending if m["type"] == "took"}
        self.busy = False  # what the service last heard
        self.outs, self.wrote, self.noticed = 0, 0.0, 0.0  # the model is out: tries, their words, our word
        self.again: asyncio.Task[None] | None = None

    def checkpoint(self) -> None:
        self.delivery.falls = self.speech.waiting
        self.delivery.background = sorted(self.speech.background) if self.delivery.falls is not None else []
        self.delivery.save()

    async def send(self, message: dict[str, Any]) -> None:
        """Only the typing indicator is transient. A socket write is not an acknowledgement."""
        if message["type"] in ("busy", "idle"):
            await self.flush(message)
        else:
            self.delivery.add(message)
            self.checkpoint()
            await self.flush()

    async def flush(self, indicator: dict[str, Any] | None = None) -> None:
        async with self.sending:
            if not self.out:
                return
            try:
                for message in self.delivery.pending:
                    if message["receipt"] not in self.in_flight:
                        self.out.write(json.dumps(message, ensure_ascii=False).encode() + b"\n")
                        self.in_flight.add(message["receipt"])
                if indicator:
                    self.out.write(json.dumps(indicator).encode() + b"\n")
                await self.out.drain()
            except ConnectionError:
                self.out = None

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

    async def begin_again(self) -> None:
        """A new conversation. It goes on from where they left off, unless they asked for a clean one."""
        why, self.next, self.renewing = self.next, "", True
        self.ready.clear()
        if why == "reopen":
            await self.harness.close()
            return
        self.speech.forget()  # nothing is cut in the middle: that turn was over
        self.delivery.taken = []
        self.checkpoint()
        if why == "forgot":  # what the clock said may be about that
            rang, self.rang = self.rang, []
            await self._heard_clock(rang)
        seed = ASKED if why == "asked" else BEFORE.format(last=self.talks.last())
        await self.harness.renew(seed, burn=why == "forgot")

    async def _heard_clock(self, rang: list[dict[str, Any]]) -> None:
        for message in rang:
            await self.send({"type": "took", "id": message["id"], "at": message["at"]})

    async def _offer(self, mark: str, text: str) -> None:
        """The account may have left while the harness was opening or before it took this in."""
        if receipt := self.marks.get(mark):
            valid = notice_pending(receipt["id"], receipt["at"]) if receipt.get("notice") else True
            if not valid:
                self.rang[:0] = receipt.get("rang", [])
                del self.marks[mark]
                self.harness.given.pop(mark, None)
                self.known.discard(f"{receipt['id']} {receipt['at']}")
                if valid is None and self.out:
                    self.out.close()  # reconnect for a fresh list and a replay from the service
                await self.show()
                return
            if self.rang and mark not in self.harness.given:
                receipt["rang"], self.rang = self.rang, []
                rang = RANG.format(texts="; ".join(item["text"] for item in receipt["rang"]))
                text = f"{rang}\n{text}"
        await self.harness.tell(mark, text)

    async def speak(self) -> None:
        """Pass on what the harness says, and open it again if it falls."""
        falls = 0
        while True:
            begins = not self.harness.session.exists() and not self.harness.seed.exists()
            if begins and (last := self.talks.last()):  # it lost the conversation, and the memory did not
                self.harness.seed.write_text(BEFORE.format(last=last), encoding="utf-8")
            await self.harness.open()
            for mark, text in list(self.harness.given.items()):  # it fell before taking these in
                await self._offer(mark, text)
            self.renewing = self.turning = False
            if self.speech.asked and not self.harness.given:
                if self.speech.fell():
                    self.checkpoint()
                    await self.harness.tell(str(uuid4()), FELL)
                else:
                    await self.send({"type": "trouble", "why": "fell", "asked": True})
            self.ready.set()
            async for event in self.harness.events():
                kind = event["type"]
                if kind in ("took", "text", "tool", "job_told", "idle", "stale"):
                    self.turning = kind not in ("idle", "stale")
                if kind == "idle" or (kind == "tool" and event["name"].endswith("send_file")):
                    lend(FILES)
                if kind == "tool" and event["name"].endswith("memory_forget"):
                    self.next = "forgot"
                elif kind == "stale":
                    self.next, self.stale = "forgot", self.stale + 1
                elif kind == "idle":
                    self.stale = 0
                if kind == "took":
                    message = self.marks.pop(event["mark"], None)
                    if message:
                        for bell in message.get("rang", []):
                            self.delivery.add({"type": "took", "id": bell["id"], "at": bell["at"]})
                        self.speech.took(message["origin"])
                        self.next = self.next or ("night" if message["night"] else "")
                        self.delivery.taken.append(message["id"])
                        await self.send({"type": "took", "id": message["id"], "at": message["at"]})
                elif kind in ("text", "tool"):
                    self.is_back()
                elif kind == "job" and self.unheard:
                    await self.harness.loosen()
                elif kind == "out":
                    await self.is_out(event)
                elif kind == "trouble":
                    await self.send(event | {"asked": self.speech.asked})
                asked = self.speech.asked
                if kind == "job_told":
                    self.delivery.add({"type": "resume"})
                for text in self.speech.hear(event, self.delivery.turn):
                    if self.since and asked:
                        self.waited, self.since = time.time() - self.since, None
                    self.delivery.add({"type": "text", "text": text})
                if kind == "idle":
                    self.delivery.finish(event, asked, self.waited, self.speech.resumed)
                    self.speech.resumed.clear()
                    self.waited = None
                # The final text and the end of the turn replace the obligation to resume together.
                if kind in ("text", "chores", "idle", "closed", "job", "job_told", "job_ended"):
                    self.checkpoint()
                    await self.flush()
                await self.show()
                quiet = kind == "stale" or (kind == "idle" and not self.speech.jobs)
                if quiet and self.next and self.stale < 3:
                    await self.begin_again()
                if kind == "closed":
                    self.ready.clear()
                    if self.renewing:
                        break
                    falls += 1
                    if falls == 2:
                        await self.send(
                            {"type": "trouble", "text": f"closed: {event['text']}", "asked": True}
                        )
                    break
                falls = 0
            if not self.renewing:
                await asyncio.sleep(min(2**falls, 60))

    async def hand(self, message: dict[str, Any]) -> None:
        """Something for the harness: their words, their tap on a card, or an event of the service."""
        mark, theirs, text = str(uuid4()), message["origin"] == "person", str(message["text"])
        night = message["origin"] == "night"
        origin = "event" if night else message["origin"]
        self.marks[mark] = {
            "id": message["id"],
            "origin": origin,
            "night": night,
            "at": message["at"],
            "notice": message.get("notice", False),
        }
        if theirs:
            self.wrote = time.time()
            self.since = self.since or float(message["at"])
            if voice := VOICE.search(text):
                await self.show()
                text = await self._heard(text[: voice.start()], voice[1], message["at"])
            else:
                self.talks.add("them", text, message["at"])
                if self.late:
                    text = f"{AHEAD.format(voices=', '.join(f'🎤 {name}' for name in self.late))}\n{text}"
                    self.ahead("what they wrote meanwhile")
                await self.show()
        await self.ready.wait()
        if origin != "event":
            await self.harness.loosen()
        text = text if theirs else f"<event>{text}</event>"
        await self._offer(mark, text.strip())
        await self.show()

    def hold(self, before: str, name: str, at: float) -> None:
        """A voice note takes its place when it comes, and what they write while it is heard goes after it."""
        self.late[name] = []
        if not self.talks.has(f"🎤 {name}", at):  # cut in the middle, it is there already
            self.talks.add("them", f"{before}🎤 {name}", at)

    def ahead(self, what: str) -> None:
        """Something goes ahead of the voice notes being heard. Each will say so by its name, that is also its
        place in the talks, and never with the words: by then they may have asked to forget them."""
        for passed in self.late.values():
            if what not in passed:
                passed.append(what)

    async def _heard(self, before: str, name: str, at: float) -> str:
        """The words of a voice note, where they belong."""
        words, how = await self.ears.hear(name)
        self.talks.fill(f"🎤 {name}", words or how, at)
        passed = " and ".join(self.late.pop(name))
        sent = f", and sent before {passed}" if passed else ""
        return f"{before}(🎤 {name}, {how}{sent}) {words}".strip()

    async def listen(self, reader: asyncio.StreamReader) -> None:
        while line := await reader.readline():
            message = json.loads(line)
            if message["type"] == "ack":
                self.delivery.acknowledge(message["receipt"])
                self.in_flight.discard(message["receipt"])
            elif message["type"] == "input":
                came = f"{message['id']} {message['at']}"
                if came in self.known:
                    continue  # the line dropped and it came again, but the harness has it
                self.known.add(came)
                if message["origin"] == "said":  # it did reach them, and this is how the memory knows
                    self.talks.add("me", message["text"], message["at"])
                    await self.send({"type": "took", "id": message["id"], "at": message["at"]})
                elif message["origin"] == "rang":
                    self.rang.append(message)
                elif message["origin"] == "person" and (voice := VOICE.search(message["text"])):
                    self.hold(message["text"][: voice.start()], voice[1], message["at"])
                    self.hearing.add(hearing := asyncio.create_task(self.hand(message)))
                    hearing.add_done_callback(self.hearing.discard)
                else:
                    await self.hand(message)
            elif message["type"] == "stop":
                self.ahead("/stop")
                await self.harness.stop()
                if self.again:  # nothing is running, and it would start again by itself
                    self.speech.forget()
                    self.checkpoint()
                    self.is_back()
            elif message["type"] in ("fresh", "reopen"):
                why = "asked" if message["type"] == "fresh" else "reopen"
                self.next = why if self.next in ("", "reopen") else self.next
                if self.again:  # the model is out, and that turn has no end to wait for
                    self.turning = False
                if not self.turning and not self.renewing:
                    self.is_back()
                    await self.begin_again()

    async def main(self) -> None:
        for port, name in WAYS.items():
            await asyncio.start_server(way(SHARED / "run" / name), "127.0.0.1", port, limit=LIMIT)
        speaking, resting = asyncio.create_task(self.speak()), asyncio.create_task(self.ears.rest())
        while not speaking.done() and not resting.done():
            try:
                reader, self.out = await asyncio.open_unix_connection(SHARED / "run/link.sock", limit=LIMIT)
                self.in_flight.clear()
                await self.send({"type": "busy" if self.busy else "idle"})
                await self.listen(reader)
            except OSError:
                pass
            self.out = None
            await asyncio.sleep(1)
        speaking.result()


def notice_pending(input_id: int, at: float) -> bool | None:
    """Only the service knows which notices still belong to the current sign-ins. None means ask again."""
    try:
        notices = json.loads((SHARED / "run/notices.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return notices.get(str(input_id)) == at if isinstance(notices, dict) else None


def lend(folder: Path) -> None:
    """Many programs save a file that only its owner can read, and this folder has two owners."""
    for path in folder.rglob("*"):
        with suppress(OSError):
            mode, both = path.stat().st_mode, 0o777 if path.is_dir() else 0o666
            if mode & both != both:
                path.chmod(mode | both)


Client = Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]


def way(path: Path) -> Client:
    """This computer has no network. What speaks HTTP in it goes through a file, to the service."""

    async def carry(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with suppress(OSError):
            up, out = await asyncio.open_unix_connection(path, limit=LIMIT)
            await asyncio.gather(pour(reader, out), pour(up, writer), return_exceptions=True)
            out.close()
        writer.close()

    return carry


async def pour(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(256 * 1024):
            writer.write(data)
            await writer.drain()
    finally:
        with suppress(OSError):
            writer.write_eof()


if __name__ == "__main__":
    asyncio.run(Agent().main())
