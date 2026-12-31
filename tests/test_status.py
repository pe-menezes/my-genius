"""A local operator can check the service without keys, message bodies or an active assistant."""

import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from genius.status import status
from genius.store import Store


def test_counts_exclude_private_content_and_are_read_only(tmp_path: Path) -> None:
    store = Store(tmp_path / "genius.db")
    private = "private-sample-123"
    with closing(store.db):
        store.keep({"owner": "987654321", "down mail": "35", "why mail": private, "down other": "0"})
        store.hear("person", private)
        store.ask(private, private, private, [], private)
        with store.receiving("r", ""):
            pending = store.owe(private, "r", attachment=private.encode())
        store.sending(pending)
        (tmp_path / "copied").touch()
        (tmp_path / "keys.json").write_text("not readable as JSON")
        before = list(store.db.iterdump())
        result = subprocess.check_output(
            [sys.executable, "-m", "genius.status"],
            text=True,
            env=os.environ | {"GENIUS_DATA": str(tmp_path)},
        )
        assert private not in result and "987654321" not in result
        view = json.loads(result)
        assert view["queued_inputs"] == view["waiting_for_approval"] == view["sending"] == 1
        assert view["queued_deliveries"] == 0 and view["accounts_down"] == ["mail"]
        assert view["last_backup"] and view["last_restore"] is None
        assert list(store.db.iterdump()) == before
        store.paid(pending, "doubt")
        assert status(tmp_path)["unconfirmed_deliveries"] == 1


def test_inspection_cannot_create_or_upgrade_a_database(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        status(tmp_path)
    assert not list(tmp_path.iterdir())
    with closing(sqlite3.connect(tmp_path / "genius.db")) as old:
        old.execute("PRAGMA user_version=2")
        with pytest.raises(ValueError, match="schema 2"):
            status(tmp_path)
        assert old.execute("PRAGMA user_version").fetchone() == (2,)
