"""What reaches the person, who still waits, and when the conversation may change."""

from __future__ import annotations

from enum import Enum, IntEnum, auto
from typing import Any


class Phase(Enum):
    IDLE = auto()
    WORKING = auto()
    PAUSED = auto()  # no more events until a retry or a new input
    CLOSING = auto()


class Renewal(IntEnum):
    """A new sign-in must not override a request to forget, even during the same turn."""

    NONE = 0
    REOPEN = 1
    NIGHT = 2
    ASKED = 3
    FORGOT = 4


class Conversation:
    """What of its writing reaches the person: what it says before it touches anything, and the last
    of the turn. What it writes between two tools is a note to itself. A turn they are not waiting
    for is silent, and there it speaks with the `say` tool."""

    def __init__(self, falls: int | None = None) -> None:
        self.phase = Phase.IDLE
        self.renewal = Renewal.NONE
        self.stale = 0
        self.asked = falls is not None
        self.falls = falls or 0
        self.begun = False  # it has used a tool in this turn
        self.held: list[str] = []
        # The turn each job started in. An empty string means no person was waiting.
        self.jobs: dict[str, str] = {}
        self.ended: dict[str, str] = {}
        self.resumed: set[str] = set()

    def request(self, change: Renewal) -> None:
        if change == Renewal.ASKED:
            self.stale = 0  # allow a deliberate retry after repeated hook refusals
        self.renewal = max(change, self.renewal)

    def closing(self) -> Renewal:
        """Take the pending change once, when the current turn can release the session."""
        if self.phase in (Phase.CLOSING, Phase.WORKING) or self.stale >= 3:
            return Renewal.NONE
        # A deliberate change must not hang on a notification the CLI may never send.
        awaiting_notice = bool(self.ended) and self.renewal == Renewal.NIGHT
        if self.phase != Phase.PAUSED and (self.jobs or awaiting_notice):
            return Renewal.NONE
        change = self.renewal
        if change:
            self.phase, self.renewal = Phase.CLOSING, Renewal.NONE
        return change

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
        if kind in ("took", "text", "tool", "job_told"):
            self.phase = Phase.WORKING
        if kind == "text":
            if event["text"].strip().strip(".") == "NOTHING":
                pass
            elif self.asked and not self.begun:
                out = [event["text"]]
            else:
                self.held.append(event["text"])
        elif kind == "tool":
            if event.get("name", "").endswith("memory_forget"):
                self.request(Renewal.FORGOT)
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
        elif kind == "stale":
            self.phase = Phase.IDLE
            self.stale += 1
            self.request(Renewal.FORGOT)
        elif kind == "idle":
            self.phase, self.stale = Phase.IDLE, 0
            if event["own"]:  # nobody wrote: work that ended opened this turn, and who asked for it waits
                self.asked = not self.ended or any(self.ended.values()) or self.asked
                self.resumed.update(parent for parent in self.ended.values() if parent)
                self.ended.clear()
            out = self.held if self.asked else []
            self.held, self.begun, self.asked = [], False, False
        elif kind == "out" and event.get("over"):  # the model was cut, and they still wait
            self.phase = Phase.PAUSED
            self.held, self.begun = [], False
        elif kind == "closed":  # what ran in the background fell with it
            self.resumed = self.background
            self.asked = self.asked or bool(self.resumed)
            self.held, self.begun = [], False
            self.jobs.clear()
            self.ended.clear()
        return out

    def forget(self) -> None:
        self.held, self.begun = [], False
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
