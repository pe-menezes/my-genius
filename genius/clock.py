"""The clock. A reminder goes out by itself, and what needs thought wakes the assistant.

What repeats follows a rule of the calendar, at the hour of the clock on their wall: it keeps its hour when
the clocks change, and when they are somewhere else.
"""

from __future__ import annotations

import logging
import re
import sqlite3
import time
from asyncio import sleep
from collections.abc import Awaitable, Callable
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dateutil.rrule import rrulestr

from genius.store import Store

LOG = logging.getLogger("clock")
LATE, DAY = 120, 24 * 3600  # from here on it says what time it was for, and how long it insists
MANY = 10  # times with no end in sight, and it asks whether they still want it
LEAST = {"say": 60, "wake": 300}  # seconds between two times of the same one


class Clock:
    def __init__(self, store: Store, words: dict[str, str], home: str) -> None:
        self.store, self.words, self.home = store, words, home

    @property
    def zone(self) -> str:
        """Where they are now, and home when they did not say."""
        return self.store.fact("zone") or self.home

    def set(self, mode: str, at: str, text: str, rule: str = "", insist: float = 0) -> str:
        first, start = moment(at, self.zone), ""
        if rule:
            start = datetime.fromtimestamp(first, ZoneInfo(self.zone)).replace(tzinfo=None).isoformat()
            rule = re.sub(r"(UNTIL=\d{8}T\d{6})Z", r"\1", rule.removeprefix("RRULE:").strip())
            after = self._next(rule, start, time.time() - 1)
            if after is None:
                raise ValueError("that rule has no time left")
            second = self._next(rule, start, after)
            if second is not None and second - after < LEAST[mode]:
                raise ValueError(f"that is too often: at most once every {LEAST[mode] // 60} min")
            first = after
        elif first < time.time() - 60:
            raise ValueError(f"that time is past, it is {self.told(time.time())} now")
        made = self.store.alarm(first, mode, text, rule, start, insist * 60)
        return f"Set as {made}, for {self.both(first)}." + f" It repeats: {rule}." * bool(rule)

    def _next(self, rule: str, start: str, after: float) -> float | None:
        first = datetime.fromisoformat(start)
        zone = first.tzinfo or ZoneInfo(self.zone)  # only migrated intervals have a fixed zone
        wall = datetime.fromtimestamp(after, zone).replace(tzinfo=first.tzinfo)
        when = rrulestr(rule, dtstart=first).after(wall)
        return when.replace(tzinfo=zone).timestamp() if when else None

    def told(self, at: float, shape: str = "%Y-%m-%d %H:%M") -> str:
        return told(at, self.zone, shape)

    def both(self, at: float) -> str:
        """The hour where they are, and at home too when they are not there."""
        here = f"{self.told(at)} ({self.zone})"
        return (
            here
            if self.zone == self.home
            else f"{here}, which is {told(at, self.home)} at home ({self.home})"
        )

    def list(self) -> str:
        lines = []
        for row in self.store.alarms():
            when = self.told(row["due"] or row["nag"])
            details = [f"{row['id']}: {when}", row["mode"]]
            if row["rule"]:
                details.append(f"repeats {row['rule']}")
            if row["insist"]:
                details.append(f"insists every {row['insist'] / 60:.0f} min")
            if row["nag"]:
                details.append("waiting for them to say it is done")
            lines.append(", ".join([*details, row["text"]]))
        return "\n".join(lines) or "Nothing is set."

    def done(self, alarm_id: int) -> str:
        """They did it. It stops insisting, and what repeats comes back at its next time."""
        row = self.store.find_alarm(alarm_id)
        if row is None:
            return "There is no such alarm."
        if row["due"] is None or not (row["rule"] or row["nag"]):
            self.store.cancel_alarm(alarm_id)
            return "It is off the clock."
        self.store.ring(alarm_id, row["due"], None, None, row["rung"])
        return f"It stopped. It comes back at {self.told(row['due'])}."

    def move(self, zone: str) -> str:
        """They are in another place. What repeats keeps its hour there, and what was set once stays."""
        try:
            ZoneInfo(zone)
        except ZoneInfoNotFoundError, ValueError:
            raise ValueError(f"{zone} is not a zone, like Europe/Lisbon") from None
        old_zone, one_time_alarms = self.zone, []
        self.store.fact("zone", zone)
        for row in self.store.alarms():
            if row["rule"]:
                self.store.ring(
                    row["id"],
                    self._next(row["rule"], row["start"], time.time()),
                    row["nag"],
                    row["stop"],
                    row["rung"],
                )
            else:
                at = row["due"] or row["nag"]
                one_time_alarms.append(
                    f"{row['id']}: {told(at, old_zone)} in {old_zone}, "
                    f"{told(at, zone)} in {zone}, {row['text']}"
                )
        kept = "\nThese were set once, and still ring at that same moment. Ask them whether it is right:\n"
        return (
            f"Their clock is {zone} now. What repeats keeps its hour there."
            + kept * bool(one_time_alarms)
            + "\n".join(one_time_alarms)
        )

    async def run(
        self, say: Callable[[str], Awaitable[None]], wake: Callable[[str], Awaitable[None]]
    ) -> None:
        while True:
            now = time.time()
            due = self.store.due(now)
            told = [self._text(row, now) for row in due if row["mode"] == "say"]
            for text, way in [("\n\n".join(told), say)] * bool(told) + [
                (self._text(row, now), wake) for row in due if row["mode"] == "wake"
            ]:
                try:
                    await way(text)
                except OSError as error:  # it only gives up on what the chat does not want
                    LOG.warning("alarm: %s", error)
            for row in due:  # after it got there, so that a fall in between loses nothing
                self._rang(row, time.time())
            await sleep(1)

    def _text(self, row: sqlite3.Row, now: float) -> str:
        text, regular = str(row["text"]), row["due"] is not None and row["due"] <= now
        at = row["due"] if regular else row["nag"]
        if not regular:
            text = self.words["nag"].format(text=text)
        if now - at > LATE:
            text += f" {self.words['late'].format(time=spoken(at, self.zone, self.words))}"
        if regular and row["rule"] and row["mode"] == "say":
            times = row["rung"] + 1
            if self._next(row["rule"], row["start"], now) is None:
                text += f"\n{self.words['ended']}"
            elif times % MANY == 0 and not re.search("UNTIL|COUNT", row["rule"]):
                text += f"\n{self.words['still'].format(times=times)}"
        return text

    def _rang(self, row: sqlite3.Row, now: float) -> None:
        due, nag, stop, rung = row["due"], row["nag"], row["stop"], row["rung"]
        if due is not None and due <= now:
            due = self._next(row["rule"], row["start"], now) if row["rule"] else None
            nag, stop, rung = None, now + DAY, rung + 1
        if row["insist"]:
            nag = now + row["insist"]
            nag = nag if nag < (stop or 0) else None
        if due is None and nag is None:
            self.store.cancel_alarm(row["id"])
        else:
            self.store.ring(row["id"], due, nag, stop, rung)


def moment(text: str, zone: str) -> float:
    """`2026-12-29T19:40` in the person's own time, unless the text carries its zone."""
    when = datetime.fromisoformat(text)
    if when.tzinfo is None:
        when = when.replace(tzinfo=ZoneInfo(zone))
    return when.timestamp()


def told(at: float, zone: str, shape: str = "%Y-%m-%d %H:%M") -> str:
    return datetime.fromtimestamp(at, ZoneInfo(zone)).strftime(shape)


def spoken(at: float, zone: str, words: dict[str, str]) -> str:
    """The time as the person says it, with the day when it is not today."""
    today = told(at, zone, "%Y-%m-%d") == told(time.time(), zone, "%Y-%m-%d")
    return told(at, zone, words["hour" if today else "day"])
