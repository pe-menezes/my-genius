"""One SQLite file for what must survive a restart: requests waiting for an ok, alarms, the door's log."""

from __future__ import annotations

import json
import logging
import secrets
import sqlite3
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from genius.schema import migrate

LOG = logging.getLogger("store")


@dataclass(frozen=True)
class Notice:
    """The sign-ins that must still be the same when the assistant hears this."""

    text: str
    links: dict[str, str | None]


class Store:
    def __init__(self, path: Path) -> None:
        self._notices: Path | None = None
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        try:
            migrate(self.db)
            self.db.execute("PRAGMA journal_mode=WAL")
        except Exception:
            self.db.close()
            raise

    # A mark binds a Telegram card to a request, even when a number is reused. Restoring a copy of
    # the very same request is different. The restore step removes its authority in the copy.
    def ask(
        self,
        title: str,
        facts: str,
        text: str,
        request: Sequence[Mapping[str, object]],
        same: str,
        whom: str = "",
    ) -> int:
        given = (time.time(), secrets.token_hex(16), title, facts, text, json.dumps(request), same, whom)
        made = (
            "INSERT INTO asks(made,mark,title,facts,text,request,same,whom,again) VALUES(?,?,?,?,?,?,?,?,0)"
        )
        return int(self.db.execute(made, given).lastrowid or 0)

    def widen(
        self,
        ask_id: int,
        title: str,
        facts: str,
        text: str,
        request: Sequence[Mapping[str, object]],
        same: str,
        whom: str,
    ) -> bool:
        """One more on a card that nobody saw yet."""
        given = (title, facts, text, json.dumps(request), same, whom, ask_id)
        add = """UPDATE asks SET title=?, facts=?, text=?, request=?, same=?, whom=?
                 WHERE id=? AND state='waiting' AND card IS NULL"""
        return self.db.execute(add, given).rowcount == 1

    def followed(self, ask_id: int, before: int, again: bool) -> None:
        """Keep the most recent match. An exact repeat in a group beats a shared recipient."""
        update = "UPDATE asks SET before=?, again=? WHERE id=? AND (before IS NULL OR (? AND NOT again))"
        self.db.execute(update, (before, again, ask_id, again))

    def gone(self) -> list[sqlite3.Row]:
        """What was or may have been done, the latest first."""
        find = "SELECT * FROM asks WHERE state IN ('done','part','doubt','restored') ORDER BY settled DESC"
        return self.db.execute(find).fetchall()

    def let_go(self, ask_id: int) -> None:
        """It ended. What stays is to whom and about what, and never the words nor the request itself."""
        self.db.execute("UPDATE asks SET text='', request='[]' WHERE id=?", (ask_id,))

    def find(self, ask_id: int) -> sqlite3.Row | None:
        row: sqlite3.Row | None = self.db.execute("SELECT * FROM asks WHERE id=?", (ask_id,)).fetchone()
        return row

    def ask_row(self, ask_id: int) -> sqlite3.Row:
        row = self.find(ask_id)
        assert row is not None
        return row

    def waiting(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM asks WHERE state='waiting' ORDER BY id").fetchall()

    def twin(self, same: str) -> int | None:
        """A request that would do the very same thing, and still waits."""
        find = "SELECT id FROM asks WHERE ?<>'' AND instr(same,?)>0 AND state='waiting'"
        row = self.db.execute(find, (same, same)).fetchone()
        return row["id"] if row else None

    def shown(self, ask_id: int, card: int) -> None:
        self.db.execute("UPDATE asks SET card=? WHERE id=? AND card IS NULL", (card, ask_id))

    def decide(self, ask_id: int, mark: str, card: int, yes: bool, lifetime: float) -> sqlite3.Row | None:
        """The tap, the card, the deadline and the claim on the request are one decision."""
        now = time.time()
        claim = """
            UPDATE asks SET state=CASE WHEN made+?<=? THEN 'expired' ELSE ? END, settled=?
            WHERE id=? AND state='waiting' AND mark<>'' AND mark=? AND card=? RETURNING *
        """
        given = (lifetime, now, "yes" if yes else "no", now, ask_id, mark, card)
        row: sqlite3.Row | None = self.db.execute(claim, given).fetchone()
        return row

    def settle(self, ask_id: int, state: str, *, only_from: tuple[str, ...] = ("waiting",)) -> bool:
        """Move a request once. A second tap, or a tap after it expired, changes nothing."""
        done = self.db.execute(
            f"UPDATE asks SET state=?, settled=? WHERE id=? AND state IN ({','.join('?' * len(only_from))})",
            (state, time.time(), ask_id, *only_from),
        )
        return done.rowcount == 1

    def dismiss(self, ask_id: int, state: Literal["changed", "withdrawn"]) -> sqlite3.Row | None:
        """The Telegram edit can use this snapshot. No frozen body survives the dismissal."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if not self.settle(ask_id, state):
                return None
            card = self.ask_row(ask_id)
            self.let_go(ask_id)
            return card

    def expire(self, older_than: float) -> list[sqlite3.Row]:
        now = time.time()
        old = "UPDATE asks SET state='expired', settled=? WHERE state='waiting' AND made+?<=? RETURNING *"
        return self.db.execute(old, (now, older_than, now)).fetchall()

    def cut(self) -> list[sqlite3.Row]:
        """A yes without a result, a card never delivered, or one with no reliable outcome after restore."""
        half = """SELECT * FROM asks WHERE state='yes' OR (state='waiting' AND card IS NULL)
                  OR (state='restored' AND settled IS NULL)
                  OR (state IN ('no','expired','done','failed','part','asked','doubt','unseen')
                      AND request<>'[]') ORDER BY id"""
        return self.db.execute(half).fetchall()

    # Alarms. `say` sends the text as it is, `wake` hands it to the assistant. One that ended leaves nothing,
    # and its number is not given again: a conversation may still hold it.
    def alarm(self, due: float, mode: str, text: str, rule: str, start: str, insist: float) -> int:
        given = (due, mode, text, rule, start, insist)
        row = self.db.execute("INSERT INTO clock(due,mode,text,rule,start,insist) VALUES(?,?,?,?,?,?)", given)
        return int(row.lastrowid or 0)

    def alarms(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM clock ORDER BY coalesce(due, nag)").fetchall()

    def find_alarm(self, alarm_id: int) -> sqlite3.Row | None:
        row: sqlite3.Row | None = self.db.execute("SELECT * FROM clock WHERE id=?", (alarm_id,)).fetchone()
        return row

    def due(self, now: float) -> list[sqlite3.Row]:
        find = "SELECT * FROM clock WHERE due<=? OR nag<=? ORDER BY coalesce(due, nag)"
        return self.db.execute(find, (now, now)).fetchall()

    @contextmanager
    def ringing(self, reminders: list[str], wakes: list[str]) -> Iterator[list[sqlite3.Row]]:
        """Advance the clock and enqueue everything it owes in one transaction."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if reminders:
                receipt = secrets.token_hex(16)
                if not self._receive(receipt, ""):
                    raise RuntimeError("duplicate reminder receipt")
                self.owe("\n\n".join(reminders), receipt, reminder=True)
            events = []
            for text in wakes:
                row = self._enqueue("event", f"Alarm: {text}")
                assert row is not None
                events.append(row)
            yield events

    def ring(
        self, alarm_id: int, due: float | None, nag: float | None, stop: float | None, rung: int
    ) -> None:
        given = (due, nag, stop, rung, alarm_id)
        self.db.execute("UPDATE clock SET due=?, nag=?, stop=?, rung=? WHERE id=?", given)

    def cancel_alarm(self, alarm_id: int) -> bool:
        return self.db.execute("DELETE FROM clock WHERE id=?", (alarm_id,)).rowcount == 1

    # How long they waited for each answer, and what it cost.
    def turn(self, origin: str, waited: float | None, cost: float) -> None:
        self.db.execute("INSERT INTO turns VALUES(?,?,?,?)", (time.time(), origin, waited, cost))

    def turns(self, since: float) -> list[sqlite3.Row]:
        find = (
            "SELECT origin, count(*) AS many, avg(waited) AS waited, sum(cost) AS cost FROM turns WHERE at>? "
        )
        return self.db.execute(find + "GROUP BY origin", (since,)).fetchall()

    # inputs.taken: 0 waits, 1 was heard, 2 was answered, 3 was retired without delivery.
    def _current(self, links: dict[str, str | None]) -> bool:
        return all(self.fact(source) == link for source, link in links.items())

    def notice_pending(self, input_id: int, at: float) -> bool:
        """A snapshot of the queue may outlive a sign-in, or even the input itself."""
        find = "SELECT links FROM inputs WHERE id=? AND at=? AND taken=0 AND links IS NOT NULL"
        row = self.db.execute(find, (input_id, at)).fetchone()
        return row is not None and self._current(json.loads(row["links"]))

    def share_notices(self, path: Path | None = None) -> None:
        """For notices already across the socket. Rebuild this list from SQLite on each connection."""
        if path is not None:
            self._notices = path
        if self._notices:
            pending = self.db.execute("SELECT id, at FROM inputs WHERE taken=0 AND links IS NOT NULL")
            part = self._notices.with_suffix(".part")
            try:
                part.write_text(json.dumps(dict(pending)), encoding="utf-8")
                part.replace(self._notices)
            except OSError as error:
                self._notices.unlink(missing_ok=True)  # the computer must never rely on a stale list
                LOG.warning("could not share pending notices: %s", type(error).__name__)

    def hear(
        self, origin: str, text: str | Notice, came: str | None = None, facts: dict[str, str] | None = None
    ) -> sqlite3.Row | None:
        """Nothing back when it had already come: the chat hands a message over again after a fall. What is in
        `facts` is kept with it, or neither of them is: where a look stopped goes with what it found."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self._enqueue(origin, text, came)
            if row:
                self._keep(facts or {})
        if row and row["links"]:
            self.share_notices()
        return row

    def finish(
        self, ask_id: int, state: str, origin: str, result: str | Notice
    ) -> tuple[sqlite3.Row | None, sqlite3.Row | None]:
        """The result, disposal of the frozen request and notification survive a crash together."""
        end = """UPDATE asks SET state=:state, settled=coalesce(settled,:now) WHERE id=:id AND (
                 (state='waiting' AND :state='unseen') OR
                 (state='yes' AND :state IN ('done','failed','doubt','part','asked')) OR
                 (state=:state AND (request<>'[]' OR (state='restored' AND settled IS NULL))))
                 RETURNING *"""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            card = self.db.execute(end, {"state": state, "now": time.time(), "id": ask_id}).fetchone()
            if card is None:
                return None, None
            self.let_go(ask_id)
            row = self._enqueue(origin, result)
        if row and row["links"]:
            self.share_notices()
        return card, row

    def _enqueue(self, origin: str, text: str | Notice, came: str | None = None) -> sqlite3.Row | None:
        links = None
        if isinstance(text, Notice):
            if not self._current(text.links):
                return None
            links, text = json.dumps(text.links), text.text
        made = "INSERT OR IGNORE INTO inputs(at,origin,text,came,links) VALUES(?,?,?,?,?) RETURNING *"
        row: sqlite3.Row | None = self.db.execute(made, (time.time(), origin, text, came, links)).fetchone()
        return row

    def unheard(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM inputs WHERE taken=0 ORDER BY id").fetchall()

    def heard(self, input_id: int, at: float | None = None, turn: str = "", receipt: str = "") -> None:
        """A delayed receipt must not claim a different message that reused the number."""
        heard = """UPDATE inputs SET taken=1, text='', turn=? WHERE id=? AND taken=0
                   AND (? IS NULL OR at=?) RETURNING links,origin"""
        if row := self.db.execute(heard, (turn, input_id, at, at)).fetchone():
            if row["links"]:
                self.share_notices()
            if turn and row["origin"] not in ("said", "rang"):
                self.fact("active turn", turn)
            if receipt and row["origin"] in ("person", "answer"):
                self.db.execute("UPDATE receipts SET state='request' WHERE id=?", (receipt,))

    def answered(self, inputs: list[int], turn: str = "") -> None:
        """A successful turn answers only what it took in, and only after something reached the chat."""
        done = "UPDATE inputs SET taken=2 WHERE id=? AND taken=1 AND (turn=? OR turn IS NULL)"
        self.db.executemany(done, [(input_id, turn) for input_id in inputs])

    def finished_jobs(self, turns: list[str]) -> None:
        done = "UPDATE inputs SET taken=2 WHERE taken=1 AND turn=?"
        self.db.executemany(done, [(turn,) for turn in turns if turn])

    @contextmanager
    def receiving(self, receipt: str, turn: str) -> Iterator[bool]:
        """Accept the handoff and its effects together. The caller does no network I/O in this block."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            yield self._receive(receipt, turn)

    def _receive(self, receipt: str, turn: str) -> bool:
        put = "INSERT OR IGNORE INTO receipts(id,turn,at,state) VALUES(?,?,?,'accepted')"
        return self.db.execute(put, (receipt, turn, time.time())).rowcount == 1

    def delivered(self, turn: str) -> bool:
        """A progress message cannot cover a later request or a lost final reply.

        Receipts are inserted once in handoff order. Context and control messages stay 'accepted'.
        """
        last = """SELECT state FROM receipts WHERE turn=? AND state<>'accepted'
                  ORDER BY rowid DESC LIMIT 1"""
        row = self.db.execute(last, (turn,)).fetchone()
        return row is not None and row["state"] == "sent"

    def owe(
        self,
        text: str,
        receipt: str | None = None,
        options: dict[str, str] | None = None,
        attachment: bytes | None = None,
        *,
        reminder: bool = False,
    ) -> int:
        add = "INSERT INTO owed(text,receipt,options,attachment,reminder) VALUES(?,?,?,?,?)"
        values = (text, receipt, json.dumps(options) if options else None, attachment, reminder)
        return int(self.db.execute(add, values).lastrowid or 0)

    def owed(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM owed ORDER BY id").fetchall()

    def next_owed(self) -> sqlite3.Row | None:
        row: sqlite3.Row | None = self.db.execute("SELECT * FROM owed ORDER BY id LIMIT 1").fetchone()
        return row

    def sent(self, receipt: str) -> bool:
        find = "SELECT 1 FROM receipts WHERE id=? AND state='sent'"
        return self.db.execute(find, (receipt,)).fetchone() is not None

    def refused(self, receipt: str) -> bool:
        find = "SELECT 1 FROM receipts WHERE id=? AND state='failed'"
        return self.db.execute(find, (receipt,)).fetchone() is not None

    def sending(self, owed_id: int, started: bool = True) -> None:
        self.db.execute("UPDATE owed SET sending=? WHERE id=?", (started, owed_id))

    def paid(self, owed_id: int, state: str = "sent", warning: str = "") -> sqlite3.Row | None:
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            take = "DELETE FROM owed WHERE id=? RETURNING receipt, reminder, text"
            item = self.db.execute(take, (owed_id,)).fetchone()
            if item and item["receipt"]:
                self.db.execute("UPDATE receipts SET state=? WHERE id=?", (state, item["receipt"]))
                if warning:  # no recursive warning if the warning itself cannot be delivered
                    self.owe(warning)
                if item["reminder"] and state == "sent":
                    return self._enqueue("rang", item["text"])
        return None

    # The log never keeps a body, a query string or a key, only where it went and what was decided.
    def log(self, host: str, method: str, path: str, what: str, status: int | None, keys: list[str]) -> int:
        row = self.db.execute(
            "INSERT INTO door(at,host,method,path,what,status,keys) VALUES(?,?,?,?,?,?,?)",
            (time.time(), host, method, path.split("?")[0][:200], what, status, ",".join(keys)),
        )
        assert row.lastrowid is not None
        return row.lastrowid

    def result(self, entry: int, status: int | None, outcome: str) -> None:
        self.db.execute("UPDATE door SET status=?, outcome=? WHERE rowid=?", (status, outcome, entry))

    def record(self, since: float) -> tuple[list[sqlite3.Row], list[sqlite3.Row]]:
        """What was asked of them on a card, and what went out by itself with the key of an account."""
        asked = "SELECT made,title,facts,state,settled FROM asks WHERE made>? ORDER BY made"
        # A legacy HTTP 200 or an attempt interrupted before the answer proves no success.
        went = """SELECT at,host,method,path,status,keys,
                  coalesce(outcome, CASE WHEN status BETWEEN 400 AND 499
                                         THEN 'failed' ELSE 'doubt' END) AS outcome
                  FROM door WHERE at>? AND what='passed' AND keys NOT IN ('','model')
                  AND method NOT IN ('GET','HEAD','OPTIONS') ORDER BY at"""
        return self.db.execute(asked, (since,)).fetchall(), self.db.execute(went, (since,)).fetchall()

    def wrote(self, name: str, since: float) -> bool:
        """Whether something went out with this key: by itself, or after a yes."""
        find = "SELECT 1 FROM door WHERE at>? AND keys=? AND what IN ('passed','sent after the ok') "
        find += "AND outcome='done' AND method NOT IN ('GET','HEAD','OPTIONS') LIMIT 1"
        return self.db.execute(find, (since, name)).fetchone() is not None

    def tidy(self, older_than: float) -> None:
        """The record is for asking what was done, and not a second memory."""
        old = time.time() - older_than
        self.db.execute("DELETE FROM door WHERE at<?", (old,))
        self.db.execute("DELETE FROM asks WHERE settled<?", (old,))
        self.db.execute("DELETE FROM inputs WHERE taken>0 AND at<?", (old,))
        self.db.execute("DELETE FROM turns WHERE at<?", (old,))
        # Keep the body-free receipt IDs. A disconnected computer can come back after log rotation.

    def keep(self, facts: dict[str, str]) -> None:
        if facts:
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                self._keep(facts)

    def _keep(self, facts: dict[str, str]) -> None:
        for name, value in facts.items():
            self.fact(name, value)

    def _replace(self, source: str, link: str) -> bool:
        """In the caller's transaction. Keep the id in case an acknowledgement is still on its way."""
        self.fact(source, link)
        retired = self.db.execute(
            """UPDATE inputs SET taken=3, text='' WHERE taken=0 AND links IS NOT NULL
               AND EXISTS (SELECT 1 FROM json_each(inputs.links) WHERE key=? AND value IS NOT ?)""",
            (source, link),
        )
        if retired.rowcount and self._notices:
            # A fall after commit must leave no permission to deliver the old notices.
            self._notices.unlink(missing_ok=True)
        return retired.rowcount > 0

    def new_session(self, site: str) -> None:
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            retired = self._replace(f"session {site}", secrets.token_hex(16))
        if retired:
            self.share_notices()

    def bind(self, name: str, link: str, *, initial: bool = False) -> None:
        """Keep the position on first upgrade. Only a known sign-in may keep a read instruction."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            before = self.fact(f"link {name}")
            if before == link:
                return
            upgrading = initial and before is None
            retired = self._replace(f"link {name}", link)
            if not (upgrading and link):
                gone = ("news", "looked", "down", "why", "looks")
                self.db.executemany("DELETE FROM facts WHERE name=?", [(f"{part} {name}",) for part in gone])
            if owed := self.fact(f"owed {name}"):  # a late acknowledgement must not match the next one
                previous = json.loads(owed)
                if upgrading and "since" in previous:
                    # One warning for the installation, even if several accounts had unfinished reads.
                    self._enqueue(
                        "answer",
                        "Before the upgrade, some messages may have gone unread. Tell the person to "
                        "check the original account. Do not act on any current account on this basis.",
                        "upgrade:unconfirmed-reads",
                    )
                self.fact(f"owed {name}", json.dumps({"n": previous.get("n", 0)}))
        if retired:
            self.share_notices()

    def fact(self, name: str, value: str | None = None) -> str | None:
        if value is not None:
            self.db.execute("INSERT OR REPLACE INTO facts VALUES(?,?)", (name, value))
            return value
        row = self.db.execute("SELECT value FROM facts WHERE name=?", (name,)).fetchone()
        return row["value"] if row else None
