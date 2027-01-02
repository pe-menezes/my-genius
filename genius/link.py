"""The line between the Genius and the assistant's computer: one open conversation, both ways."""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from collections.abc import Awaitable, Callable
from contextlib import suppress
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from genius.clock import Clock, spoken
from genius.store import Notice, Store
from genius.telegram import RetryLater, Unconfirmed
from genius.wall import opening

LOG = logging.getLogger("link")
Send = Callable[[str, dict[str, str], bytes | None], Awaitable[None]]
# Their words, their tap on a card, what nobody waits for, and what reached them, for its memory.
# What the clock told them by itself, and the night, when it puts its things in order.
Origin = Literal["person", "answer", "event", "said", "rang", "night"]


class Link:
    """Everything the assistant hears comes through `tell`, and what comes back is for the person: the
    computer keeps to itself what they are not waiting for."""

    def __init__(
        self,
        store: Store,
        words: dict[str, str],
        clock: Clock,
        to_person: Callable[[str], Awaitable[None]],
        send: Send | None = None,
    ) -> None:
        self.store, self.words, self.clock, self.to_person = store, words, clock, to_person
        self._out: asyncio.StreamWriter | None = None
        self.busy = False  # the person is waiting, and it is working on it
        self.send = send
        self._sending = asyncio.Lock()
        self._legacy_turn = uuid4().hex

    async def serve(self, path: Path) -> asyncio.Server:
        self.store.share_notices(path.parent / "notices.json")
        return await opening(path, self._computer, 16 * 1024 * 1024)

    async def tell(
        self,
        origin: Origin,
        text: str | Notice | sqlite3.Row,
        came: str | None = None,
        facts: dict[str, str] | None = None,
    ) -> None:
        # Decisions have already been queued in the same transaction as the action's outcome.
        row = text if isinstance(text, sqlite3.Row) else self.store.hear(origin, text, came, facts)
        if row:
            await self._input(row)

    async def stop(self) -> None:
        """Stop what is running now. The conversation goes on."""
        await self._send({"type": "stop"})

    async def fresh(self) -> None:
        """Open a new conversation, as soon as nothing is running in this one."""
        await self._send({"type": "fresh"})

    async def reopen(self) -> None:
        """Something that the harness only reads when it opens is new, like an account or the zone. The
        conversation is the same."""
        await self._send({"type": "reopen"})

    async def reply(
        self,
        text: str,
        options: dict[str, str] | None = None,
        attachment: bytes | None = None,
        facts: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        """A tool can finish the answer by itself. Keep the bytes the person was meant to receive, and in
        `facts` what they need when they act on it, with its receipt: the chat may still refuse it."""
        receipt = uuid4().hex
        with self.store.receiving(receipt, self.store.fact("active turn") or ""):
            self.store.owe(text, receipt, options, attachment)
            for name, value in (facts or {}).items():
                self.store.fact(name, json.dumps(value | {"receipt": receipt}))
        await self.settle()
        if not self.store.sent(receipt):
            raise OSError("Delivery was not confirmed. Check with the person before sending again.")

    async def settle(self) -> None:
        """One writer, including at startup. Never guess the result of an interrupted send."""
        async with self._sending:
            while row := self.store.next_owed():
                state, warning = "sent", ""
                try:
                    if row["sending"]:
                        raise Unconfirmed()
                    self.store.sending(row["id"])
                    if row["options"]:
                        assert self.send is not None
                        await self.send(row["text"], json.loads(row["options"]), row["attachment"])
                    else:
                        await self.to_person(row["text"])
                except RetryLater:
                    self.store.sending(row["id"], False)
                    raise
                except Unconfirmed:
                    state, warning = "doubt", self.words["delivery_unknown"]
                except OSError as error:
                    state, warning = "failed", self.words["refused"].format(why=error)
                if warning:
                    LOG.warning("chat delivery %s: %s", row["id"], state)
                if warning and row["reminder"]:
                    warning = self.words["reminder_unknown"]
                if notice := self.store.paid(row["id"], state, warning):
                    await self._input(notice)

    async def _input(self, row: sqlite3.Row) -> None:
        message = {name: row[name] for name in ("id", "at", "origin", "text")}
        if row["links"]:
            message["notice"] = True
        await self._send({"type": "input"} | message)

    async def _send(self, message: dict[str, Any]) -> None:
        if self._out is not None:
            # A replacement can happen while an earlier item in the same replay is draining.
            if message.get("notice") and not self.store.notice_pending(message["id"], message["at"]):
                return
            with suppress(ConnectionError):
                self._out.write(json.dumps(message, ensure_ascii=False).encode() + b"\n")
                await self._out.drain()

    async def _computer(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self._out is not None:
            self._out.close()
        self._out = writer
        LOG.info("the computer is on")
        try:
            self.store.share_notices()
            for row in self.store.unheard():
                if self._out is not writer:
                    return
                await self._input(row)
            while line := await reader.readline():
                await self._heard(json.loads(line))
        except (ConnectionError, ValueError) as error:
            LOG.warning("the line dropped: %s", type(error).__name__)
        finally:
            if self._out is writer:
                self._out, self.busy = None, False
                LOG.info("the computer is off")
            writer.close()

    async def _heard(self, message: dict[str, Any]) -> None:
        kind = message.get("type")
        if kind in ("busy", "idle"):
            self.busy = kind == "busy"
            return
        receipt = message.get("receipt") or uuid4().hex
        turn = message.get("turn") or self._legacy_turn
        if kind == "turn":
            await self.settle()  # also after a restart between accepting a text and sending it
        with self.store.receiving(receipt, "" if kind == "trouble" else turn) as new:
            if new:
                self._accept(message, receipt, turn)
        if kind == "turn" and turn == self._legacy_turn:
            self._legacy_turn = uuid4().hex
        if message.get("receipt"):
            await self._send({"type": "ack", "receipt": receipt})
        if kind in ("text", "trouble"):
            await self.settle()

    def _accept(self, message: dict[str, Any], receipt: str, turn: str) -> None:
        """No awaits here. Either the whole handoff commits or the computer still owns it."""
        kind = message["type"]
        if kind == "took":
            self.store.heard(int(message["id"]), message.get("at"), turn, receipt)
        elif kind == "resume":
            self.store.fact("active turn", turn)
        elif kind == "abandon":
            if self.store.fact("active turn") == turn:
                self.store.fact("active turn", "")
        elif kind == "text":
            self.store.owe(str(message["text"]), receipt)
        elif kind == "turn":
            self.store.turn(str(message["origin"]), message.get("waited"), float(message.get("cost") or 0))
            if self.store.delivered(turn):
                self.store.answered([int(one) for one in message.get("answered") or ()], turn)
                self.store.finished_jobs(message.get("resumed", []))
            if self.store.fact("active turn") == turn:
                self.store.fact("active turn", "")
        elif kind == "trouble":
            LOG.warning("harness: %s", message.get("why"))
            if message.get("asked"):
                self.store.owe(self._trouble(message), receipt)

    def _trouble(self, message: dict[str, Any]) -> str:
        """What went wrong, for the person. The harness says why, and the words are ours."""
        why, until = str(message.get("why")), float(message.get("until") or 0)
        if until:
            return self.words["limit"].format(time=spoken(until, self.clock.zone, self.words))
        known = self.words.get(why) if why in ("out", "account", "fell") else None
        return known or f"{self.words['trouble']} {message.get('text', '')}"
