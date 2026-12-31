"""Disarm the service database in a copy, before sealing it or putting an older copy back.

Run as a standalone script on the staged genius.db. It needs only the system Python.
"""

import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path


def invalidate(db: sqlite3.Connection) -> None:
    """Keep enough of the card to check what happened. Never replay it on the strength of this copy."""
    db.execute("UPDATE asks SET state='restored', settled=NULL WHERE state='waiting'")
    if "mark" in {row[1] for row in db.execute("PRAGMA table_info(asks)")}:
        db.execute("UPDATE asks SET mark='', request='[]' WHERE state IN ('restored','yes')")


def prepare(db: sqlite3.Connection) -> None:
    """A snapshot cannot vouch for what happened on the live system after it was made."""
    invalidate(db)
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    legacy = 0
    if "owed" in tables:
        if "sending" not in {row[1] for row in db.execute("PRAGMA table_info(owed)")}:
            db.execute("ALTER TABLE owed ADD COLUMN sending INTEGER NOT NULL DEFAULT 0")
        # Even an item still queued in the copy may have been sent later. Preserve the bytes
        # in the sealed copy, but let Link report uncertainty instead of sending a second copy.
        db.execute("UPDATE owed SET sending=1")
        columns = {row[1] for row in db.execute("PRAGMA table_info(owed)")}
        pending = "SELECT count(*) FROM owed" + (" WHERE receipt IS NULL" if "receipt" in columns else "")
        legacy = db.execute(pending).fetchone()[0]
    if "facts" in tables:
        db.execute("DELETE FROM facts WHERE name='active turn'")
    if "inputs" not in tables:
        return
    missing = "SELECT count(*) FROM inputs WHERE taken=1 AND origin IN ('person','answer')"
    count = db.execute(missing).fetchone()[0]
    if count or legacy:
        notice = (
            f"After a restore, this copy has {count} requests without a confirmed response "
            f"and {legacy} old deliveries with no receipt. "
            "Tell the person to check what reached them. Do not repeat any action on this basis."
        )
        add = """INSERT INTO inputs(at,origin,text) SELECT ?, 'answer', ?
                 WHERE NOT EXISTS (SELECT 1 FROM inputs WHERE taken=0 AND text=?)"""
        db.execute(add, (time.time(), notice, notice))


if __name__ == "__main__":
    path = Path(sys.argv[1]).resolve(strict=True)
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=rw", uri=True)) as db, db:
        prepare(db)
