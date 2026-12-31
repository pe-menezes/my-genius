"""The life of an approval, from a frozen request to one recorded result.

Only the store can claim a tap or finish a card. Only the door can send a request to an
account. This module can be exercised with neither a network connection nor a bot.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import sqlite3
import time
from collections.abc import Awaitable, Callable, Coroutine
from typing import Any, Required, TypedDict

from genius.rules import Verdict, addresses, fact, plain
from genius.sites import site_of
from genius.store import Notice, Store

LOG = logging.getLogger("approvals")
RELINKED = "the account changed. Check the new account before asking again"
HOUR, DAY, FELL = 3600, 24 * 3600, "this service fell"
GATHER = 1.5  # seconds with no other like it, and a card for many of them is complete
DOUBT = (
    "it may be done or not: {text}\nLook there before you say that it is, and before you try again. Tell "
    "them what you found, and if you cannot tell, say so."
)
SAID = {  # how a request ended, for the assistant
    "done": "The person said yes to {about}, and it is done. The answer was: {text}",
    "failed": "The person said yes to {about}, but it was not done. The answer was: {text}",
    "part": "The person said yes to {about}, and the items had different outcomes. {text}",
    "asked": "The person said yes to {about}, but it was not done, because the account asked back: {text}",
    "doubt": "The person said yes to {about}, and " + DOUBT,
    "no": "The person said no to {about}. Do not try another way.",
    "expired": "Nobody answered {about} in a day, so it was not done. If that account keeps drafts, put it "
    "there as one, and tell them where it is. This is what was on the card:\n{text}",
    "unseen": "The person never saw {about} ({text}), so it was not done.",
    "restored": "The card for {about} from before the restore or upgrade is no longer valid. Its outcome "
    "is unknown. Do not repeat it. Ask the person to check the original account.",
}

Change = dict[str, str | int]


class Asked(TypedDict, total=False):
    """A request as stored in asks.request. Site, connector and settings fields are alternatives."""

    host: Required[str]
    scheme: str
    port: int
    head: str
    body: str
    tool: str
    site: str
    session: str | None
    account: str
    link: str
    own: Change
    facts: str
    seen: dict[str, str]
    names: str
    also: str
    title: str
    text: str


Group = tuple[str, ...]  # account, sign-in, tool, title
Show = Callable[[sqlite3.Row], Awaitable[int]]
Mark = Callable[[sqlite3.Row], Coroutine[Any, Any, None]]
Told = Callable[[sqlite3.Row, bool], Awaitable[None]]  # forward a committed input to the computer


def notice(asked: Asked, text: str) -> str | Notice:
    """Use the link frozen in the request. By the time it ends a different one may be open."""
    if "account" in asked:
        return Notice(text, {f"link {asked['account']}": asked["link"]})
    if "session" in asked:
        return Notice(text, {f"session {site_of(asked['host'])}": asked["session"]})
    return text


def request_name(asked: Asked) -> tuple[str, str]:
    """What it is, for the record: a tool by its name, and anything else by its address."""
    if asked.get("tool"):
        return "call", asked["tool"]
    method, path, _ = asked["head"].split("\r\n", 1)[0].split(" ", 2)
    return method, path


Execute = Callable[[sqlite3.Row, Asked], Awaitable[tuple[str, str]]]


class Approvals:
    def __init__(
        self,
        store: Store,
        show: Show,
        mark: Mark,
        notify: Callable[[sqlite3.Row], Awaitable[None]],
        current: Callable[[Asked], bool],
        execute: Execute,
    ) -> None:
        self.store, self.show, self.mark = store, show, mark
        self.notify, self.current, self.execute = notify, current, execute
        self.own: Callable[[Change], Awaitable[tuple[str, str]]] | None = None
        self._going: set[asyncio.Task[None]] = set()
        self._filling: dict[Group, tuple[int, asyncio.Task[None]]] = {}  # card number and timer only

    def retire(self) -> None:
        for row in self.store.waiting():
            if all(self.current(item) for item in json.loads(row["request"])):
                continue
            if card := self.store.dismiss(row["id"], "changed"):
                self._go(self.mark(card))

    def hold_own(self, verdict: Verdict, change: Change) -> int:
        """Something of ours that also waits for their yes."""
        asked: Asked = {"own": change, "host": "genius", "tool": "settings"}
        return self.hold(verdict, asked)

    def hold(self, verdict: Verdict, asked: Asked, together: bool = False) -> int:
        if existing := self.store.twin(verdict.same):
            return existing
        item = asked.copy()
        item.update(
            {"facts": verdict.facts, "seen": verdict.seen, "names": verdict.names, "also": verdict.also}
        )
        group = (asked["account"], asked["link"], verdict.tool, verdict.title) if together else ()
        whom, ask_id = self._whom(verdict), None
        if group:
            item.update({"title": verdict.title, "text": verdict.text})
            if pending := self._filling.pop(group, None):
                pending_id, timer = pending
                timer.cancel()
                if self._append(pending_id, verdict, item, whom):
                    ask_id = pending_id
        if ask_id is None:
            ask_id = self.store.ask(verdict.title, verdict.facts, verdict.text, [item], verdict.same, whom)
        self._follow(ask_id, verdict)
        showing = self._go(self._show(ask_id, group))
        if group:
            self._filling[group] = (ask_id, showing)
        self.store.log(asked["host"], *request_name(asked), f"waiting for the ok {ask_id}", None, [])
        return ask_id

    def _append(self, ask_id: int, verdict: Verdict, item: Asked, whom: str) -> bool:
        row = self.store.ask_row(ask_id)
        items: list[Asked] = json.loads(row["request"])
        items.append(item)
        title = f"{verdict.title} ({len(items)})"
        facts = "\n".join(f"{n}. {fact('', entry['facts'])}" for n, entry in enumerate(items, 1))
        texts = [f"{n}. {fact('', entry['text'])}" for n, entry in enumerate(items, 1) if entry["text"]]
        same = f"{row['same']} {verdict.same}"
        people = " ".join(sorted(set(row["whom"].split() + whom.split())))
        return self.store.widen(ask_id, title, facts, "\n\n".join(texts), items, same, people)

    @staticmethod
    def _whom(verdict: Verdict) -> str:
        who = verdict.connector.who if verdict.connector else ()
        return " ".join(sorted(addresses("\n".join(plain(verdict.given.get(place, "")) for place in who))))

    def _follow(self, ask_id: int, verdict: Verdict) -> None:
        """Whether the same was already done, or something reached the same people a moment ago: after a fall
        the assistant may write it again in other words."""
        people = set(self._whom(verdict).split())
        for row in self.store.gone():
            if again := bool(verdict.same) and verdict.same in row["same"]:
                return self.store.followed(ask_id, row["id"], again)
            if people & set(row["whom"].split()) and time.time() - row["settled"] < HOUR:
                self.store.followed(ask_id, row["id"], False)
        return None

    async def _show(self, ask_id: int, group: Group) -> None:
        if group:
            await asyncio.sleep(GATHER)
            del self._filling[group]  # frozen before the first part goes out
        if self.store.ask_row(ask_id)["state"] != "waiting":
            return
        try:
            self.store.shown(ask_id, await self.show(self.store.ask_row(ask_id)))
        except (OSError, ValueError) as error:
            await self._end(ask_id, "unseen", str(error))
            return
        if (row := self.store.ask_row(ask_id))["state"] != "waiting":  # they were faster than us
            await self.mark(row)

    async def decide(self, ask_id: int, mark: str, card: int, yes: bool) -> bool:
        """The tap. It is good once, and only for the request that was on that card."""
        row = self.store.decide(ask_id, mark, card, yes, DAY)
        if row is None:
            row = self.store.find(ask_id)
            if (
                row is None
                or row["card"] != card
                or not mark
                or not secrets.compare_digest(row["mark"].encode(), mark.encode())
            ):
                return False
            if row["state"] != "yes":  # otherwise the real outcome is on the way
                self._go(self.mark(row))
        elif row["state"] == "expired":
            self._go(self._end(ask_id, "expired", self._contents(row)))
        elif row["state"] == "yes":
            self._go(self._do(ask_id))
        else:
            self._go(self._end(ask_id, "no"))
        return True

    async def withdraw(self, ask_id: int) -> str:
        """The person gave up, or it will be asked again with a change."""
        row = self.store.find(ask_id)
        if row is None:
            return f"There is no request {ask_id}."
        card = self.store.dismiss(ask_id, "withdrawn")
        if card is None:
            return f"Too late: request {ask_id} had already ended, and it ended as: {row['state']}."
        self._go(self.mark(card))
        return f"Request {ask_id} is withdrawn, and it will not be done."

    @staticmethod
    def _contents(row: sqlite3.Row) -> str:
        return f"{row['facts']}\n\n{row['text']}".strip()

    async def expire(self, older_than: float = DAY) -> None:
        for row in self.store.expire(older_than):
            await self._end(row["id"], "expired", self._contents(row))

    async def recover(self) -> None:
        """What a fall of this process cut in the middle."""
        self.retire()
        for row in self.store.cut():
            state = row["state"]
            if state in ("yes", "waiting"):
                await self._end(row["id"], "doubt" if state == "yes" else "unseen", FELL)
            else:
                # A tap or expiry can be committed before its handler runs. Older services also
                # settled the action before queuing the outcome. Never invoke the action here.
                detail = self._contents(row) if state == "expired" else "the original reply was interrupted"
                await self._end(row["id"], state, detail)

    async def _do(self, ask_id: int) -> None:
        row = self.store.ask_row(ask_id)
        items: list[Asked] = json.loads(row["request"])
        outcomes = [await self._execute_item(row, item) for item in items]
        how, text = outcomes[0]
        if len(outcomes) > 1:
            if any(status != how for status, _ in outcomes):
                how = "part"
            details = [
                f"{item['facts']}: {status}, {reason}"
                for item, (status, reason) in zip(items, outcomes, strict=True)
                if status != "done"
            ]
            text = "\n".join(details) or f"all {len(outcomes)} of them"
        await self._end(ask_id, how, text)

    async def _execute_item(self, row: sqlite3.Row, asked: Asked) -> tuple[str, str]:
        try:
            if not self.current(asked):
                return "failed", RELINKED
            if "own" in asked:
                if self.own is None:
                    return "failed", "settings are not available"
                return await self.own(asked["own"])
            return await self.execute(row, asked)
        except Exception as error:
            # A connector may have acted before failing. Its exception cannot prove rejection.
            LOG.warning("request %s: %s", row["id"], type(error).__name__)
            return "doubt", f"no answer came ({type(error).__name__})"

    async def _end(self, ask_id: int, how: str, text: str = "") -> None:
        """Write down how it ended, mark the card and tell the assistant."""
        row = self.store.ask_row(ask_id)
        respond_to_tap = row["state"] in ("yes", "no") and text != FELL
        if items := json.loads(row["request"]):  # all items on a card have the same link
            if how == "doubt" and text == FELL:
                text += "\n" + self._contents(row)
            said = SAID[how].format(about=f"request {ask_id} ({row['title']})", text=text)
            result = notice(items[0], said)
        else:  # a restored copy has no proof of which account was on the card
            result = SAID["restored"].format(about=f"request {ask_id}")
            respond_to_tap = False
        card, queued = self.store.finish(ask_id, how, "answer" if respond_to_tap else "event", result)
        if card:
            self._go(self.mark(card))
        if queued:
            await self.notify(queued)

    async def drain(self) -> None:
        """Wait for pending cards and edits, including work started by the first tasks."""
        while self._going:
            # gather can return synchronously before callbacks retire already finished tasks.
            finished, _ = await asyncio.wait(self._going.copy())
            self._going.difference_update(finished)

    def _go(self, work: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        task = asyncio.create_task(work)
        self._going.add(task)
        task.add_done_callback(self._gone)
        return task

    def _gone(self, task: asyncio.Task[None]) -> None:
        self._going.discard(task)
        if not task.cancelled() and (error := task.exception()):
            LOG.warning("approval task failed: %s", type(error).__name__)
