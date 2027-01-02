"""Disarm the service database in a copy, before sealing it or putting an older copy back.

Run from the matching checkout on the staged genius.db. Only the standard library is needed.
"""

import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

if __name__ == "__main__":  # python3 -I omits the checkout from the module path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from genius.schema import invalidate_cards, migrate


def prepare(db: sqlite3.Connection) -> None:
    """A snapshot cannot vouch for what happened on the live system after it was made."""
    # Retire unbound legacy answers before writing our own warning, on both restore paths.
    migrate(db)
    invalidate_cards(db)
    # Nor for a browser button. They may have signed in or paid after the copy was made.
    db.execute("DELETE FROM facts WHERE name IN ('active turn', 'window', 'window opened')")
    # Even an item still queued in the copy may have been sent later. Preserve its bytes
    # but let Link report uncertainty instead of sending a second copy.
    db.execute("UPDATE owed SET sending=1")
    legacy = db.execute("SELECT count(*) FROM owed WHERE receipt IS NULL").fetchone()[0]
    missing = "SELECT count(*) FROM inputs WHERE taken=1 AND origin IN ('person','answer')"
    count = db.execute(missing).fetchone()[0]
    if count or legacy:
        notice = (
            f"After a restore, this copy has {count} requests without a confirmed response "
            f"and {legacy} old deliveries with no receipt. "
            "Tell the person to check what reached them. Do not repeat any action on this basis."
        )
        # Repeated preparation updates one pending warning. A past restore cannot silence a new one.
        db.execute("UPDATE inputs SET came=NULL WHERE came='restore:delivery' AND taken<>0")
        add = """INSERT INTO inputs(at,origin,text,came) VALUES(?, 'answer', ?, 'restore:delivery')
                 ON CONFLICT(came) DO UPDATE SET text=excluded.text"""
        db.execute(add, (time.time(), notice))


if __name__ == "__main__":
    path = Path(sys.argv[1]).resolve(strict=True)
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=rw", uri=True)) as db, db:
        prepare(db)
