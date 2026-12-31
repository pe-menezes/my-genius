"""One SQLite file for what must survive a restart: requests waiting for an ok, alarms, the door's log."""

from __future__ import annotations

import json
import secrets
import sqlite3
import time
from contextlib import suppress
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS asks(
  id INTEGER PRIMARY KEY, made REAL NOT NULL, mark TEXT NOT NULL, title TEXT NOT NULL, facts TEXT NOT NULL,
  text TEXT NOT NULL, request TEXT NOT NULL, same TEXT NOT NULL, again INTEGER NOT NULL, card INTEGER,
  state TEXT NOT NULL DEFAULT 'waiting', settled REAL, before INTEGER, whom TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS clock(
  id INTEGER PRIMARY KEY AUTOINCREMENT, due REAL, mode TEXT NOT NULL, text TEXT NOT NULL,
  rule TEXT NOT NULL, start TEXT NOT NULL, insist REAL NOT NULL, nag REAL, stop REAL,
  rung INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS turns(at REAL NOT NULL, origin TEXT NOT NULL, waited REAL, cost REAL);
CREATE TABLE IF NOT EXISTS door(
  at REAL NOT NULL, host TEXT NOT NULL, method TEXT NOT NULL, path TEXT NOT NULL, what TEXT NOT NULL,
  status INTEGER, keys TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS inputs(
  id INTEGER PRIMARY KEY, at REAL NOT NULL, origin TEXT NOT NULL, text TEXT NOT NULL, came TEXT UNIQUE,
  taken INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS owed(id INTEGER PRIMARY KEY, text TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS facts(name TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


class Store:
    def __init__(self, path: Path) -> None:
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        for new in ("before INTEGER", "whom TEXT NOT NULL DEFAULT ''"):  # one that was made before these
            with suppress(sqlite3.OperationalError):
                self.db.execute(f"ALTER TABLE asks ADD COLUMN {new}")
        clock = self.db.execute("SELECT sql FROM sqlite_master WHERE name='clock'").fetchone()["sql"]
        if "AUTOINCREMENT" not in clock:  # it gave the number of an alarm that had left to the next one
            again = f"ALTER TABLE clock RENAME TO was; {SCHEMA} INSERT INTO clock SELECT * FROM was; "
            self.db.executescript(f"BEGIN IMMEDIATE; {again} DROP TABLE was; COMMIT;")
        self.db.execute("DROP TABLE IF EXISTS alarms")

    # Requests waiting for the person. What goes out is exactly what was frozen here, and the mark ties a
    # card to it: after a copy of this file is put back, an old card says yes to nothing. One card may hold
    # many requests, and `same` then has a word for each.
    def ask(
        self, title: str, facts: str, text: str, request: list[dict[str, Any]], same: str, whom: str = ""
    ) -> int:
        given = (time.time(), secrets.token_hex(4), title, facts, text, json.dumps(request), same, whom)
        made = (
            "INSERT INTO asks(made,mark,title,facts,text,request,same,whom,again) VALUES(?,?,?,?,?,?,?,?,0)"
        )
        return int(self.db.execute(made, given).lastrowid or 0)

    def widen(self, ask_id: int, title: str, facts: str, request: list[dict[str, Any]], same: str) -> None:
        """One more on a card that nobody saw yet."""
        given = (title, facts, json.dumps(request), same, ask_id)
        self.db.execute("UPDATE asks SET title=?, facts=?, text='', request=?, same=? WHERE id=?", given)

    def followed(self, ask_id: int, before: int, again: bool) -> None:
        """What had gone out before this one: the very same thing, or something else to the same people."""
        self.db.execute("UPDATE asks SET before=?, again=? WHERE id=?", (before, again, ask_id))

    def gone(self) -> list[sqlite3.Row]:
        """What was done with a yes, the latest first."""
        find = "SELECT * FROM asks WHERE state IN ('done','part','doubt') ORDER BY settled DESC"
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
        self.db.execute("UPDATE asks SET card=? WHERE id=?", (card, ask_id))

    def settle(self, ask_id: int, state: str, *, only_from: tuple[str, ...] = ("waiting",)) -> bool:
        """Move a request once. A second tap, or a tap after it expired, changes nothing."""
        done = self.db.execute(
            f"UPDATE asks SET state=?, settled=? WHERE id=? AND state IN ({','.join('?' * len(only_from))})",
            (state, time.time(), ask_id, *only_from),
        )
        return done.rowcount == 1

    def expire(self, older_than: float) -> list[sqlite3.Row]:
        old = "SELECT * FROM asks WHERE state='waiting' AND made<?"
        rows = self.db.execute(old, (time.time() - older_than,)).fetchall()
        return [row for row in rows if self.settle(row["id"], "expired")]

    def cut(self) -> list[sqlite3.Row]:
        """What was in the middle: a yes with no answer yet, or a request whose card never got there."""
        half = "SELECT * FROM asks WHERE state='yes' OR (state='waiting' AND card IS NULL)"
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

    # What the assistant still has to hear. It stays here until its computer says it took it.
    def hear(
        self, origin: str, text: str, came: str | None = None, facts: dict[str, str] | None = None
    ) -> sqlite3.Row | None:
        """Nothing back when it had already come: the chat hands a message over again after a fall. What is in
        `facts` is kept with it, or neither of them is: where a look stopped goes with what it found."""
        made = "INSERT OR IGNORE INTO inputs(at,origin,text,came) VALUES(?,?,?,?) RETURNING *"
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            rows: list[sqlite3.Row] = self.db.execute(made, (time.time(), origin, text, came)).fetchall()
            for name, value in (facts or {}).items():
                self.fact(name, value)
        return rows[0] if rows else None

    def unheard(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM inputs WHERE taken=0 ORDER BY id").fetchall()

    def heard(self, input_id: int) -> None:
        """Once the harness has it, the text lives in the conversation and in the memory, not here."""
        self.db.execute("UPDATE inputs SET taken=1, text='' WHERE id=?", (input_id,))

    def answered(self, inputs: list[int]) -> None:
        """The turn that took these in ended well, and what it wrote got to the person."""
        self.db.executemany("UPDATE inputs SET taken=2 WHERE id=?", [(one,) for one in inputs])

    # What the person still has to hear. It stays here until the chat has it.
    def owe(self, text: str) -> int:
        return int(self.db.execute("INSERT INTO owed(text) VALUES(?)", (text,)).lastrowid or 0)

    def owed(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM owed ORDER BY id").fetchall()

    def paid(self, owed_id: int) -> None:
        self.db.execute("DELETE FROM owed WHERE id=?", (owed_id,))

    # The log never keeps a body, a query string or a key, only where it went and what was decided.
    def log(self, host: str, method: str, path: str, what: str, status: int | None, keys: list[str]) -> None:
        self.db.execute(
            "INSERT INTO door VALUES(?,?,?,?,?,?,?)",
            (time.time(), host, method, path.split("?")[0][:200], what, status, ",".join(keys)),
        )

    def record(self, since: float) -> tuple[list[sqlite3.Row], list[sqlite3.Row]]:
        """What was asked of them on a card, and what went out by itself with the key of an account."""
        asked = "SELECT made,title,facts,state,settled FROM asks WHERE made>? ORDER BY made"
        went = (
            "SELECT at,host,method,path,status,keys FROM door WHERE at>? AND what='passed' AND keys NOT IN "
        )
        went += "('','model') AND method NOT IN ('GET','HEAD','OPTIONS') ORDER BY at"
        return self.db.execute(asked, (since,)).fetchall(), self.db.execute(went, (since,)).fetchall()

    def wrote(self, name: str, since: float) -> bool:
        """Whether something went out with this key: by itself, or after a yes."""
        find = "SELECT 1 FROM door WHERE at>? AND keys=? AND what IN ('passed','sent after the ok') "
        find += "AND method NOT IN ('GET','HEAD','OPTIONS','POST') LIMIT 1"
        return self.db.execute(find, (since, name)).fetchone() is not None

    def tidy(self, older_than: float) -> None:
        """The record is for asking what was done, and not a second memory."""
        old = time.time() - older_than
        self.db.execute("DELETE FROM door WHERE at<?", (old,))
        self.db.execute("DELETE FROM asks WHERE settled<?", (old,))
        self.db.execute("DELETE FROM inputs WHERE taken>0 AND at<?", (old,))
        self.db.execute("DELETE FROM turns WHERE at<?", (old,))

    def keep(self, facts: dict[str, str]) -> None:
        for name, value in facts.items():
            self.fact(name, value)

    def fact(self, name: str, value: str | None = None) -> str | None:
        if value is not None:
            self.db.execute("INSERT OR REPLACE INTO facts VALUES(?,?)", (name, value))
            return value
        row = self.db.execute("SELECT value FROM facts WHERE name=?", (name,)).fetchone()
        return row["value"] if row else None
