"""One SQLite file for what must survive a restart: requests waiting for an ok, alarms, the door's log."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS asks(
  id INTEGER PRIMARY KEY, made REAL NOT NULL, title TEXT NOT NULL, detail TEXT NOT NULL,
  request TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'waiting', settled REAL, result TEXT);
CREATE TABLE IF NOT EXISTS alarms(
  id INTEGER PRIMARY KEY, due REAL NOT NULL, every REAL, mode TEXT NOT NULL, text TEXT NOT NULL,
  live INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS door(
  at REAL NOT NULL, host TEXT NOT NULL, method TEXT NOT NULL, path TEXT NOT NULL, what TEXT NOT NULL,
  status INTEGER, keys TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS inputs(
  id INTEGER PRIMARY KEY, at REAL NOT NULL, origin TEXT NOT NULL, text TEXT NOT NULL,
  taken INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS facts(name TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


class Store:
    def __init__(self, path: Path) -> None:
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)

    # Requests waiting for the person. What goes out is exactly what was frozen here.
    def ask(self, title: str, detail: str, request: dict[str, Any]) -> int:
        row = self.db.execute(
            "INSERT INTO asks(made,title,detail,request) VALUES(?,?,?,?)",
            (time.time(), title, detail, json.dumps(request)),
        )
        return int(row.lastrowid or 0)

    def ask_row(self, ask_id: int) -> sqlite3.Row | None:
        row: sqlite3.Row | None = self.db.execute("SELECT * FROM asks WHERE id=?", (ask_id,)).fetchone()
        return row

    def settle(self, ask_id: int, state: str, *, only_from: str = "waiting") -> bool:
        """Move a request once. A second tap, or a tap after it expired, changes nothing."""
        done = self.db.execute(
            "UPDATE asks SET state=?, settled=? WHERE id=? AND state=?",
            (state, time.time(), ask_id, only_from),
        )
        return done.rowcount == 1

    def expire(self, older_than: float) -> list[sqlite3.Row]:
        rows = self.db.execute(
            "SELECT * FROM asks WHERE state='waiting' AND made<?", (time.time() - older_than,)
        ).fetchall()
        return [row for row in rows if self.settle(row["id"], "expired")]

    # Alarms. `say` sends the text as it is, `wake` hands it to the assistant.
    def alarm(self, due: float, text: str, mode: str, every: float | None = None) -> int:
        row = self.db.execute(
            "INSERT INTO alarms(due,every,mode,text) VALUES(?,?,?,?)", (due, every, mode, text)
        )
        return int(row.lastrowid or 0)

    def alarms(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM alarms WHERE live=1 ORDER BY due").fetchall()

    def due(self, now: float) -> list[sqlite3.Row]:
        """Take what is due and move it on first, so a crash never sends the same alarm twice."""
        rows = self.db.execute("SELECT * FROM alarms WHERE live=1 AND due<=?", (now,)).fetchall()
        for row in rows:
            if row["every"]:
                missed = int((now - row["due"]) // row["every"]) + 1
                self.db.execute("UPDATE alarms SET due=due+? WHERE id=?", (missed * row["every"], row["id"]))
            else:
                self.db.execute("UPDATE alarms SET live=0 WHERE id=?", (row["id"],))
        return rows

    def cancel_alarm(self, alarm_id: int) -> bool:
        return self.db.execute("UPDATE alarms SET live=0 WHERE id=? AND live=1", (alarm_id,)).rowcount == 1

    # What the assistant still has to hear. It stays here until its computer says it took it.
    def hear(self, origin: str, text: str) -> sqlite3.Row:
        made = "INSERT INTO inputs(at,origin,text) VALUES(?,?,?) RETURNING *"
        row: sqlite3.Row = self.db.execute(made, (time.time(), origin, text)).fetchone()
        return row

    def unheard(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM inputs WHERE taken=0 ORDER BY id").fetchall()

    def heard(self, input_id: int) -> None:
        """Once the harness has it, the text lives in the conversation and in the memory, not here."""
        self.db.execute("UPDATE inputs SET taken=1, text='' WHERE id=?", (input_id,))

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
