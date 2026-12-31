"""The service database. Upgrading and recording its version are one SQLite transaction."""

import sqlite3
from datetime import UTC, datetime

from genius.restore import invalidate

VERSION = 6

CLOCK = """CREATE TABLE IF NOT EXISTS clock(
  id INTEGER PRIMARY KEY AUTOINCREMENT, due REAL, mode TEXT NOT NULL, text TEXT NOT NULL,
  rule TEXT NOT NULL, start TEXT NOT NULL, insist REAL NOT NULL, nag REAL, stop REAL,
  rung INTEGER NOT NULL DEFAULT 0)"""

TABLES = (
    CLOCK,
    """CREATE TABLE IF NOT EXISTS asks(
      id INTEGER PRIMARY KEY, made REAL NOT NULL, mark TEXT NOT NULL, title TEXT NOT NULL,
      facts TEXT NOT NULL, text TEXT NOT NULL, request TEXT NOT NULL, same TEXT NOT NULL,
      again INTEGER NOT NULL, card INTEGER,
      state TEXT NOT NULL DEFAULT 'waiting', settled REAL, before INTEGER, whom TEXT NOT NULL DEFAULT '')""",
    """CREATE TABLE IF NOT EXISTS inputs(
      id INTEGER PRIMARY KEY, at REAL NOT NULL, origin TEXT NOT NULL, text TEXT NOT NULL, came TEXT UNIQUE,
      taken INTEGER NOT NULL DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS door(
      at REAL NOT NULL, host TEXT NOT NULL, method TEXT NOT NULL, path TEXT NOT NULL, what TEXT NOT NULL,
      status INTEGER, keys TEXT NOT NULL DEFAULT '')""",
    "CREATE TABLE IF NOT EXISTS turns(at REAL NOT NULL, origin TEXT NOT NULL, waited REAL, cost REAL)",
    "CREATE TABLE IF NOT EXISTS owed(id INTEGER PRIMARY KEY, text TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS facts(name TEXT PRIMARY KEY, value TEXT NOT NULL)",
)


def migrate(db: sqlite3.Connection) -> None:
    with db:
        db.execute("BEGIN IMMEDIATE")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version > VERSION:
            raise RuntimeError(f"Database version {version} is newer than this service ({VERSION})")
        if version == 0:
            _unversioned(db)
            db.execute("PRAGMA user_version = 1")
        if version < 2:
            # Earlier installations and their backups have no proof of which link a card belonged to.
            invalidate(db)
            db.execute("PRAGMA user_version = 2")
        if version < 3:
            _notices(db)
            db.execute("PRAGMA user_version = 3")
        if version < 4:
            columns = {row[1] for row in db.execute("PRAGMA table_info(door)")}
            if columns and "outcome" not in columns:
                db.execute("ALTER TABLE door ADD COLUMN outcome TEXT")
            db.execute("PRAGMA user_version = 4")
        if version < 5:
            _delivery(db)
            db.execute("PRAGMA user_version = 5")
        if version < 6:
            if "reminder" not in {row[1] for row in db.execute("PRAGMA table_info(owed)")}:
                db.execute("ALTER TABLE owed ADD COLUMN reminder INTEGER NOT NULL DEFAULT 0")
            db.execute("PRAGMA user_version = 6")


def _delivery(db: sqlite3.Connection) -> None:
    db.execute("""CREATE TABLE IF NOT EXISTS receipts(
        id TEXT PRIMARY KEY, turn TEXT NOT NULL, at REAL NOT NULL, state TEXT NOT NULL)""")
    db.execute("CREATE INDEX IF NOT EXISTS by_turn ON receipts(turn)")
    db.execute("CREATE TABLE IF NOT EXISTS owed(id INTEGER PRIMARY KEY, text TEXT NOT NULL)")
    for table, columns in (
        ("inputs", ("turn TEXT",)),
        ("owed", ("receipt TEXT", "options TEXT", "attachment BLOB", "sending INTEGER NOT NULL DEFAULT 0")),
    ):
        existing = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
        for column in columns:
            if column.split()[0] not in existing:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {column}")


def _notices(db: sqlite3.Connection) -> None:
    if "links" in {row[1] for row in db.execute("PRAGMA table_info(inputs)")}:
        return
    db.execute("ALTER TABLE inputs ADD COLUMN links TEXT")
    db.execute("CREATE INDEX pending_inputs ON inputs(id) WHERE taken=0")
    # Older services mixed account instructions with other events and taps. Set them aside for
    # review until normal retention runs out. The clock alone used this fixed envelope for a wake.
    db.execute("""UPDATE inputs SET taken=3 WHERE taken=0 AND
                  (origin='answer' OR (origin='event' AND text NOT GLOB 'Alarm: *'))""")


def _unversioned(db: sqlite3.Connection) -> None:
    for statement in TABLES:
        db.execute(statement)

    columns = {row[1] for row in db.execute("PRAGMA table_info(asks)")}
    if "detail" in columns:  # the first cards had no mark or evidence of a successful send
        db.execute("ALTER TABLE asks RENAME COLUMN detail TO facts")
        for column in ("mark", "text", "same"):
            db.execute(f"ALTER TABLE asks ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
        db.execute("ALTER TABLE asks ADD COLUMN again INTEGER NOT NULL DEFAULT 0")
        db.execute("ALTER TABLE asks ADD COLUMN card INTEGER")
        db.execute("UPDATE asks SET state='unknown', settled=unixepoch() WHERE state='waiting'")
        db.execute("UPDATE asks SET state='doubt' WHERE state='yes'")
    if "before" not in columns:
        db.execute("ALTER TABLE asks ADD COLUMN before INTEGER")
    if "whom" not in columns:
        db.execute("ALTER TABLE asks ADD COLUMN whom TEXT NOT NULL DEFAULT ''")
    if "came" not in {row[1] for row in db.execute("PRAGMA table_info(inputs)")}:
        db.execute("ALTER TABLE inputs ADD COLUMN came TEXT")
        db.execute("CREATE UNIQUE INDEX input_came ON inputs(came)")

    tables = dict(db.execute("SELECT name, sql FROM sqlite_master WHERE type='table'"))
    if "AUTOINCREMENT" not in tables["clock"].upper():
        db.execute("ALTER TABLE clock RENAME TO old_clock")
        db.execute(CLOCK)
        db.execute("INSERT INTO clock SELECT * FROM old_clock")
        db.execute("DROP TABLE old_clock")
    if "alarms" in tables:
        _alarms(db)


def _alarms(db: sqlite3.Connection) -> None:
    # Copy even the retired numbers before removing them. A conversation may still refer to one.
    db.execute(
        "INSERT INTO clock(id,due,mode,text,rule,start,insist) SELECT id,due,mode,text,'','',0 FROM alarms"
    )
    db.execute("DELETE FROM clock WHERE id IN (SELECT id FROM alarms WHERE live=0)")
    for alarm, due, every in db.execute("SELECT id,due,every FROM alarms WHERE live=1 AND every>0"):
        # The old clock measured elapsed seconds, even when the person changed time zone.
        start = datetime.fromtimestamp(due, UTC).isoformat()
        rule = f"FREQ=SECONDLY;INTERVAL={max(1, round(every))}"
        db.execute("UPDATE clock SET rule=?,start=? WHERE id=?", (rule, start, alarm))
    db.execute("DROP TABLE alarms")
