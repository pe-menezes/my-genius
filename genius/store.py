"""One SQLite file for what must survive a restart: requests waiting for an ok, alarms, the door's log."""

from __future__ import annotations

import json
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS asks(
  id INTEGER PRIMARY KEY, made REAL NOT NULL, mark TEXT NOT NULL, title TEXT NOT NULL, facts TEXT NOT NULL,
  text TEXT NOT NULL, request TEXT NOT NULL, same TEXT NOT NULL, again INTEGER NOT NULL, card INTEGER,
  state TEXT NOT NULL DEFAULT 'waiting', settled REAL);
CREATE TABLE IF NOT EXISTS alarms(
  id INTEGER PRIMARY KEY, due REAL NOT NULL, every REAL, mode TEXT NOT NULL, text TEXT NOT NULL,
  live INTEGER NOT NULL DEFAULT 1);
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

    # Requests waiting for the person. What goes out is exactly what was frozen here, and the mark ties a
    # card to it: after a copy of this file is put back, an old card says yes to nothing.
    def ask(self, title: str, facts: str, text: str, request: dict[str, Any], same: str) -> int:
        again = self.db.execute("SELECT 1 FROM asks WHERE same=? AND same<>'' AND state='done'", (same,))
        given = (time.time(), secrets.token_hex(4), title, facts, text, json.dumps(request), same)
        row = self.db.execute(
            "INSERT INTO asks(made,mark,title,facts,text,request,same,again) VALUES(?,?,?,?,?,?,?,?)",
            (*given, again.fetchone() is not None),
        )
        return int(row.lastrowid or 0)

    def find(self, ask_id: int) -> sqlite3.Row | None:
        row: sqlite3.Row | None = self.db.execute("SELECT * FROM asks WHERE id=?", (ask_id,)).fetchone()
        return row

    def ask_row(self, ask_id: int) -> sqlite3.Row:
        row = self.find(ask_id)
        assert row is not None
        return row

    def twin(self, same: str) -> int | None:
        """A request that would do the very same thing, and still waits."""
        find = "SELECT id FROM asks WHERE same=? AND same<>'' AND state='waiting'"
        row = self.db.execute(find, (same,)).fetchone()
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

    # Alarms. `say` sends the text as it is, `wake` hands it to the assistant.
    def alarm(self, due: float, text: str, mode: str, every: float | None = None) -> int:
        row = self.db.execute(
            "INSERT INTO alarms(due,every,mode,text) VALUES(?,?,?,?)", (due, every, mode, text)
        )
        return int(row.lastrowid or 0)

    def alarms(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM alarms WHERE live=1 ORDER BY due").fetchall()

    def due(self, now: float) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM alarms WHERE live=1 AND due<=? ORDER BY due", (now,)).fetchall()

    def rang(self, row: sqlite3.Row, now: float) -> None:
        """Move it on only after it got there: a reminder that comes late is better than one that is lost."""
        if row["every"]:
            missed = int((now - row["due"]) // row["every"]) + 1
            self.db.execute("UPDATE alarms SET due=due+? WHERE id=?", (missed * row["every"], row["id"]))
        else:
            self.db.execute("UPDATE alarms SET live=0 WHERE id=?", (row["id"],))

    def cancel_alarm(self, alarm_id: int) -> bool:
        return self.db.execute("UPDATE alarms SET live=0 WHERE id=? AND live=1", (alarm_id,)).rowcount == 1

    # What the assistant still has to hear. It stays here until its computer says it took it.
    def hear(self, origin: str, text: str, came: str | None = None) -> sqlite3.Row | None:
        """Nothing back when it had already come: the chat hands a message over again after a fall."""
        made = "INSERT OR IGNORE INTO inputs(at,origin,text,came) VALUES(?,?,?,?) RETURNING *"
        row: sqlite3.Row | None = self.db.execute(made, (time.time(), origin, text, came)).fetchone()
        return row

    def unheard(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM inputs WHERE taken=0 ORDER BY id").fetchall()

    def heard(self, input_id: int) -> None:
        """Once the harness has it, the text lives in the conversation and in the memory, not here."""
        self.db.execute("UPDATE inputs SET taken=1, text='' WHERE id=?", (input_id,))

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

    def fact(self, name: str, value: str | None = None) -> str | None:
        if value is not None:
            self.db.execute("INSERT OR REPLACE INTO facts VALUES(?,?)", (name, value))
            return value
        row = self.db.execute("SELECT value FROM facts WHERE name=?", (name,)).fetchone()
        return row["value"] if row else None
