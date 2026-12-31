"""Runs inside the assistant's computer: keeps one harness open and carries the words both ways.

The harness is free in here. It picks its own tools, splits its own work and keeps its own session.
This file only opens it, hands it what arrives and passes on what it says.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import time
from contextlib import AsyncExitStack, suppress
from pathlib import Path
from typing import Any
from uuid import uuid4

HERE, HOME = Path(__file__).resolve().parent, Path.home()
sys.path.insert(0, str(HERE.parent))
from computer.children import stop  # noqa: E402
from computer.claude import Claude  # noqa: E402
from computer.conversation import Conversation, Phase, Renewal  # noqa: E402
from computer.delivery import Delivery  # noqa: E402
from computer.service import LIMIT, Service, way  # noqa: E402
from computer.talks import Talks  # noqa: E402

STATE, SHARED = HOME / ".genius", Path(os.environ.get("GENIUS_SHARED", "/shared"))
FOLDER = Path(os.environ.get("GENIUS_FOLDER", str(HOME / "Genius")))  # the memory
ENGINE = Path(os.environ.get("GENIUS_MEMORY", "/opt/memory"))  # what keeps it, when it is there
FILES = Path(os.environ.get("GENIUS_FILES", str(HOME / "Files")))  # the folder that the two share
WAYS = {8080: "door.sock", 7071: "tools.sock"}  # what speaks HTTP finds the service here
VOICE = re.compile(r"\(voice: ([\w.-]+)\)$")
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
QUIET = 300  # how often they hear that the model is out
PAUSE, LONG = (
    float(os.environ.get("GENIUS_PAUSE", "30")),
    600,
)  # before trying again, the first and the longest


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
        """The words of a voice note and any uncertainty that needs to stay with them."""
        try:
            async with self.turn:
                try:
                    async with asyncio.timeout(600):
                        said = await self._ask(SHARED / "voice" / Path(name).name)
                except BaseException:
                    # The next recording must never consume a late answer to this one.
                    await self.close()
                    raise
        except (OSError, ValueError) as error:
            said = {"error": type(error).__name__}
        if why := said.get("error"):
            return "", f"a voice note that could not be heard: {why}"
        if not (words := str(said.get("text", ""))):
            return "", "a voice note where no speech could be recognized"
        return words, "hard to hear, so some of it may be wrong" if said.get("doubt") else ""

    async def _ask(self, path: Path) -> dict[str, Any]:
        if self.run is None or self.run.returncode is not None:
            pipe, nowhere = asyncio.subprocess.PIPE, asyncio.subprocess.DEVNULL
            self.run = await asyncio.create_subprocess_exec(
                *self.command, stdin=pipe, stdout=pipe, stderr=nowhere, limit=LIMIT
            )
        assert self.run.stdin and self.run.stdout
        self.run.stdin.write(f"{path}\n".encode())
        await self.run.stdin.drain()
        said = json.loads(await self.run.stdout.readline())
        if not isinstance(said, dict):
            raise ValueError("invalid transcription")
        print(f"heard in {said.get('took')} s, and sure {said.get('sure')} of it", flush=True)
        self.used = time.monotonic()
        return said

    async def rest(self, after: float = 3600) -> None:
        while True:
            await asyncio.sleep(60)
            idle = not self.turn.locked() and time.monotonic() - self.used > after
            if idle:
                async with self.turn:
                    await self.close()

    async def close(self) -> None:
        await stop(self.run)
        self.run = None


class Agent:
    def __init__(self) -> None:
        self.harness = Claude(STATE, SHARED, FOLDER, ENGINE)
        STATE.mkdir(exist_ok=True)
        self.delivery = Delivery(STATE / "waiting")
        self.conversation, self.ears = Conversation(self.delivery.falls), Ears()
        self.conversation.resumed.update(self.delivery.background)
        self.talks = Talks(FOLDER, SHARED / "names.json", ENGINE)
        self.late: dict[str, list[str]] = {}  # each voice note being heard, and what went ahead of it
        self.rang: list[dict[str, Any]] = []  # what the clock told them, that the harness does not know
        self.since: float | None = None  # when they wrote what they still wait for
        self.waited: float | None = None
        self.service = Service(SHARED, self.delivery)
        self.ready = asyncio.Event()
        self.offered: dict[str, str] = {}  # not yet acknowledged by the harness
        self.marks: dict[str, dict[str, Any]] = {}  # handed over, and not taken in yet
        self.delay, self.wrote, self.noticed = PAUSE, 0.0, 0.0
        self.again: asyncio.Task[None] | None = None

    def checkpoint(self) -> None:
        self.delivery.falls = self.conversation.waiting
        self.delivery.background = (
            sorted(self.conversation.background) if self.delivery.falls is not None else []
        )
        self.delivery.save()

    async def send(self, message: dict[str, Any]) -> None:
        self.delivery.add(message)
        self.checkpoint()
        await self.service.flush()

    @property
    def unheard(self) -> bool:
        """The person wrote or tapped, and it was not taken in yet."""
        return any(mark["origin"] != "event" for mark in self.marks.values())

    @property
    def waits(self) -> bool:
        return self.conversation.asked or self.unheard

    async def show(self) -> None:
        """Let them see that it is working, but for when the model is out and they were told so."""
        await self.service.show(self.waits and not self.noticed)

    async def is_out(self, event: dict[str, Any]) -> None:
        """The model does not answer. They hear it once, and the turn goes on by itself when it is back."""
        if self.waits and (not self.noticed or self.wrote > self.noticed + QUIET):
            self.noticed = time.time()
            trouble = {"type": "trouble", "why": event["why"], "until": event["until"], "asked": True}
            await self.send(trouble)
        if event.get("over") and self.conversation.phase == Phase.PAUSED:
            if self.again:
                self.again.cancel()
            self.again = asyncio.create_task(self._try_again(self.delay))
            self.delay = min(2 * self.delay, LONG)

    async def _try_again(self, pause: float) -> None:
        await asyncio.sleep(pause)
        if self.conversation.phase == Phase.PAUSED:
            self.conversation.phase = Phase.WORKING
            await self.harness.tell(str(uuid4()), OUT)

    def is_back(self) -> None:
        self.delay, self.noticed = PAUSE, 0.0
        if self.again:
            self.again.cancel()
            self.again = None

    def abandon(self) -> None:
        self.is_back()
        self.conversation.forget()
        self.delivery.abandon()
        self.since = self.waited = None
        self.checkpoint()

    async def begin_again(self) -> None:
        """Only one task can claim the change. Reopening keeps the same session and turn."""
        if not self.ready.is_set() or not (why := self.conversation.closing()):
            return
        self.ready.clear()
        if why == Renewal.REOPEN:
            self.is_back()
            await self.harness.close()
            return
        self.abandon()
        if why == Renewal.FORGOT:
            rang, self.rang = self.rang, []
            await self._heard_clock(rang)
        seed = ASKED if why == Renewal.ASKED else BEFORE.format(last=self.talks.last())
        await self.harness.renew(seed, burn=why == Renewal.FORGOT)
        await self.service.flush()

    async def _heard_clock(self, rang: list[dict[str, Any]]) -> None:
        for message in rang:
            await self.send({"type": "took", "id": message["id"], "at": message["at"]})

    async def _offer(self, mark: str, text: str) -> None:
        """The account may have left while the harness was opening or before it took this in."""
        if receipt := self.marks.get(mark):
            valid = (
                self.service.notice_pending(receipt["id"], receipt["at"]) if receipt.get("notice") else True
            )
            if not valid:
                self.rang[:0] = receipt.get("rang", [])
                del self.marks[mark]
                self.offered.pop(mark, None)
                self.service.release(receipt)
                if valid is None:
                    self.service.reconnect()  # reconnect for a fresh list and a replay from the service
                await self.show()
                return
            if self.rang and mark not in self.offered:
                receipt["rang"], self.rang = self.rang, []
                rang = RANG.format(texts="; ".join(item["text"] for item in receipt["rang"]))
                text = f"{rang}\n{text}"
        self.offered[mark] = text
        await self.harness.tell(mark, text)

    async def _open(self) -> None:
        if self.harness.needs_seed and (last := self.talks.last()):
            self.harness.seed_with(BEFORE.format(last=last))
        await self.harness.open()
        self.conversation.phase = Phase.IDLE
        for mark, text in list(self.offered.items()):
            await self._offer(mark, text)
        if self.conversation.asked and not self.offered:
            if self.conversation.fell():
                self.checkpoint()
                await self.harness.tell(str(uuid4()), FELL)
            else:
                self.abandon()
                await self.send({"type": "trouble", "why": "fell", "asked": True})
        self.ready.set()

    def _took(self, mark: str) -> None:
        self.offered.pop(mark, None)
        if message := self.marks.pop(mark, None):
            for bell in message.get("rang", []):
                self.delivery.add({"type": "took", "id": bell["id"], "at": bell["at"]})
            self.conversation.took(message["origin"])
            if message["night"]:
                self.conversation.request(Renewal.NIGHT)
            self.delivery.taken.append(message["id"])
            self.delivery.add({"type": "took", "id": message["id"], "at": message["at"]})

    async def _event(self, event: dict[str, Any]) -> None:
        """Commit a single event, including the last text and the turn it finishes, before sending."""
        kind = event["type"]
        if kind == "took":
            self._took(event["mark"])
        elif kind == "job_told":
            self.delivery.add({"type": "resume"})
        elif kind in ("text", "tool", "idle", "closed"):
            self.is_back()
        if kind == "idle" or (kind == "tool" and event["name"].endswith("send_file")):
            lend(FILES)

        asked = self.conversation.asked
        for text in self.conversation.hear(event, self.delivery.turn):
            if self.since and asked:
                self.waited, self.since = time.time() - self.since, None
            self.delivery.add({"type": "text", "text": text})
        if kind == "idle":
            self.delivery.finish(event, asked, self.waited, self.conversation.resumed)
            self.conversation.resumed.clear()
            self.waited = self.since = None
        if kind in ("took", "text", "chores", "idle", "closed", "job", "job_told", "job_ended"):
            self.checkpoint()
            await self.service.flush()

        if kind == "job" and self.unheard:
            await self.harness.loosen()
        elif kind == "out":
            await self.is_out(event)
        elif kind == "trouble":
            await self.send(event | {"asked": asked})
        elif kind == "stale" and self.conversation.stale == 3:
            await self.send({"type": "trouble", "why": "fell", "asked": self.waits})
        await self.show()
        if kind in ("idle", "stale", "out"):
            await self.begin_again()

    async def speak(self) -> None:
        """Open a new process immediately after a requested change. Back off after a crash."""
        falls = 0
        while True:
            await self._open()
            async for event in self.harness.events():
                if event["type"] != "closed":
                    falls = 0
                    await self._event(event)
                    continue
                self.ready.clear()
                await self._event(event)
                if self.conversation.phase != Phase.CLOSING:
                    falls = min(falls + 1, 6)
                    if falls == 2:
                        await self.send(
                            {"type": "trouble", "text": f"closed: {event['text']}", "asked": True}
                        )
                    await asyncio.sleep(min(2**falls, 60))
                break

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
        words, warning = await self.ears.hear(name)
        kept = f"({warning}) {words}" if words and warning else words or warning
        self.talks.fill(f"🎤 {name}", kept, at)
        how = "by voice" if words else warning
        if words and warning:
            how += f", and {warning}"
        passed = " and ".join(self.late.pop(name))
        sent = f", and sent before {passed}" if passed else ""
        return f"{before}(🎤 {name}, {how}{sent}) {words}".strip()

    async def listen(self, tasks: asyncio.TaskGroup) -> None:
        async for message in self.service.messages():
            if message["type"] == "input":
                if message["origin"] == "said":  # it did reach them, and this is how the memory knows
                    self.talks.add("me", message["text"], message["at"])
                    await self.send({"type": "took", "id": message["id"], "at": message["at"]})
                elif message["origin"] == "rang":
                    self.rang.append(message)
                elif message["origin"] == "person" and (voice := VOICE.search(message["text"])):
                    self.hold(message["text"][: voice.start()], voice[1], message["at"])
                    tasks.create_task(self.hand(message))
                else:
                    await self.hand(message)
            elif message["type"] == "stop":
                self.ahead("/stop")
                if self.conversation.phase == Phase.PAUSED:
                    self.abandon()
                    self.conversation.phase = Phase.IDLE
                    await self.service.flush()
                    await self.show()
                else:
                    await self.harness.stop()
            elif message["type"] in ("fresh", "reopen"):
                self.conversation.request(Renewal.ASKED if message["type"] == "fresh" else Renewal.REOPEN)
                await self.ready.wait()
                await self.begin_again()

    async def main(self) -> None:
        async with AsyncExitStack() as stack:
            for port, name in WAYS.items():
                server = await asyncio.start_server(
                    way(SHARED / "run" / name), "127.0.0.1", port, limit=LIMIT
                )
                await stack.enter_async_context(server)
            stack.push_async_callback(self.ears.close)
            stack.push_async_callback(self.harness.close)
            stack.callback(self.is_back)
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(self.speak())
                tasks.create_task(self.ears.rest())
                await self.listen(tasks)


def lend(folder: Path) -> None:
    """Many programs save a file that only its owner can read, and this folder has two owners."""
    for path in folder.rglob("*"):
        with suppress(OSError):
            mode, both = path.stat().st_mode, 0o777 if path.is_dir() else 0o666
            if mode & both != both:
                path.chmod(mode | both)


if __name__ == "__main__":
    asyncio.run(Agent().main())
