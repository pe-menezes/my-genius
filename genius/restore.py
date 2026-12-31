"""Disarm the service database in a copy, before sealing it or putting an older copy back.

Run as a standalone script on the staged genius.db. It needs only the system Python.
"""

import sqlite3
import sys
from contextlib import closing
from pathlib import Path


def invalidate(db: sqlite3.Connection) -> None:
    """Keep enough of the card to check what happened. Never replay it on the strength of this copy."""
    db.execute("UPDATE asks SET state='restored', settled=NULL WHERE state='waiting'")
    if "mark" in {row[1] for row in db.execute("PRAGMA table_info(asks)")}:
        db.execute("UPDATE asks SET mark='', request='[]' WHERE state IN ('restored','yes')")


if __name__ == "__main__":
    path = Path(sys.argv[1]).resolve(strict=True)
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=rw", uri=True)) as db, db:
        invalidate(db)
