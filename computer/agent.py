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
from contextlib import suppress
from pathlib import Path
from typing import Any
from uuid import uuid4

HERE, HOME = Path(__file__).resolve().parent, Path.home()
sys.path.insert(0, str(HERE.parent))
from computer.claude import Claude  # noqa: E402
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
        self.harness = Claude(STATE, SHARED, FOLDER, ENGINE)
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
        self.service = Service(SHARED, self.delivery)
        self.ready = asyncio.Event()
        self.offered: dict[str, str] = {}  # not yet acknowledged by the harness
        self.marks: dict[str, dict[str, Any]] = {}  # handed over, and not taken in yet
        self.outs, self.wrote, self.noticed = 0, 0.0, 0.0  # the model is out: tries, their words, our word
        self.again: asyncio.Task[None] | None = None

    def checkpoint(self) -> None:
        self.delivery.falls = self.speech.waiting
        self.delivery.background = sorted(self.speech.background) if self.delivery.falls is not None else []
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
        return self.speech.asked or self.unheard

    async def show(self) -> None:
        """Let them see that it is working, but for when the model is out and they were told so."""
        await self.service.show(self.waits and not self.noticed)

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

    async def speak(self) -> None:
        """Pass on what the harness says, and open it again if it falls."""
        falls = 0
        while True:
            begins = not self.harness.session.exists() and not self.harness.seed.exists()
            if begins and (last := self.talks.last()):  # it lost the conversation, and the memory did not
                self.harness.seed.write_text(BEFORE.format(last=last), encoding="utf-8")
            await self.harness.open()
            for mark, text in list(self.offered.items()):  # it fell before taking these in
                await self._offer(mark, text)
            self.renewing = self.turning = False
            if self.speech.asked and not self.offered:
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
                    self.offered.pop(event["mark"], None)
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
                    await self.service.flush()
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

    async def listen(self) -> None:
        async for message in self.service.messages():
            if message["type"] == "input":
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
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(self.speak())
            tasks.create_task(self.ears.rest())
            await self.listen()


def lend(folder: Path) -> None:
    """Many programs save a file that only its owner can read, and this folder has two owners."""
    for path in folder.rglob("*"):
        with suppress(OSError):
            mode, both = path.stat().st_mode, 0o777 if path.is_dir() else 0o666
            if mode & both != both:
                path.chmod(mode | both)


if __name__ == "__main__":
    asyncio.run(Agent().main())
