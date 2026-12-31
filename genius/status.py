"""Read operational metadata from an installed service without starting it or opening the key store."""

import json
import os
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from genius.schema import VERSION


def stamp(path: Path) -> str | None:
    if not path.is_file():
        return None
    return datetime.fromtimestamp(path.stat().st_mtime, UTC).isoformat(timespec="seconds")


def status(data: Path) -> dict[str, object]:
    path = (data / "genius.db").resolve(strict=True)
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version != VERSION:
            raise ValueError(f"database schema {version}, expected {VERSION}. Use the matching release.")
        count = """SELECT
            EXISTS(SELECT 1 FROM facts WHERE name='owner') AS paired,
            (SELECT count(*) FROM inputs WHERE taken=0) AS queued_inputs,
            (SELECT count(*) FROM inputs WHERE taken=1 AND origin IN ('person','answer')) AS open_requests,
            (SELECT count(*) FROM owed WHERE sending=0) AS queued_deliveries,
            (SELECT count(*) FROM owed WHERE sending=1) AS sending,
            (SELECT count(*) FROM receipts WHERE state='doubt') AS unconfirmed_deliveries,
            (SELECT count(*) FROM receipts WHERE state='failed') AS failed_deliveries,
            (SELECT count(*) FROM asks WHERE state='waiting') AS waiting_for_approval,
            (SELECT count(*) FROM asks WHERE state='yes') AS approved_in_progress,
            (SELECT count(*) FROM asks WHERE state IN ('doubt','part','restored')) AS cards_to_check"""
        db.row_factory = sqlite3.Row
        counts = dict(db.execute(count).fetchone())
        down = """SELECT substr(name,6) FROM facts
                  WHERE name GLOB 'down *' AND cast(value AS REAL)>0 ORDER BY name"""
        return {
            "schema": version,
            **counts,
            "accounts_down": [row[0] for row in db.execute(down)],
            "last_backup": stamp(data / "copied"),
            "last_restore": stamp(data / "restored"),
        }


if __name__ == "__main__":
    try:
        print(json.dumps(status(Path(os.getenv("GENIUS_DATA", "/data"))), indent=2))
    except ValueError as error:
        raise SystemExit(str(error)) from None
    except (OSError, sqlite3.Error) as error:
        raise SystemExit(
            f"Service state unavailable ({type(error).__name__}). Check the data mount."
        ) from None
