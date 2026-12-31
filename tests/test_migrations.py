"""Opening the same file after an upgrade, including the formats used before schema versions."""

import asyncio
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from genius.approvals import Approvals
from genius.clock import Clock
from genius.store import Store

ALARMS = """
CREATE TABLE alarms(
  id INTEGER PRIMARY KEY, due REAL NOT NULL, every REAL, mode TEXT NOT NULL, text TEXT NOT NULL,
  live INTEGER NOT NULL DEFAULT 1);
INSERT INTO alarms VALUES(2, 1700000100, NULL, 'say', 'call', 1);
INSERT INTO alarms VALUES(3, 1700000200, 3600, 'wake', 'read', 1);
INSERT INTO alarms VALUES(9, 1700000000, NULL, 'say', 'cancelled', 0);
"""


def test_an_existing_installation_keeps_its_work_and_account_positions(tmp_path: Path) -> None:
    path = tmp_path / "db"
    store = Store(path)
    store.owe("the reply")
    store.hear("event", "it arrived", facts={"news whatsapp": "42", "owed whatsapp": '{"n":8}'})
    store.fact("owner", "the same person")
    store.db.execute("PRAGMA user_version = 0")
    store.db.close()
    for _ in range(2):
        store = Store(path)
        assert store.fact("owner") == "the same person"
        assert store.fact("news whatsapp") == "42" and store.fact("owed whatsapp") == '{"n":8}'
        assert [row["text"] for row in store.unheard()] == ["it arrived"]
        assert [row["text"] for row in store.owed()] == ["the reply"]
        assert store.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        store.db.close()


def test_before_the_clock_repeating_alarms_kept_an_elapsed_interval(tmp_path: Path) -> None:
    path = tmp_path / "db"
    with closing(sqlite3.connect(path)) as db:
        db.executescript(ALARMS)
    for _ in range(2):
        store = Store(path)
        assert [(row["id"], row["text"]) for row in store.alarms()] == [(2, "call"), (3, "read")]
        assert store.db.execute("PRAGMA user_version").fetchone()[0] > 0
        store.db.close()
    store = Store(path)
    clock = Clock(store, {}, "America/Sao_Paulo")
    for row in store.alarms():
        clock._rang(row, 1700000200 + 7200)
    assert [row["due"] for row in store.alarms()] == [1700000200 + 3 * 3600]
    assert store.alarm(9e9, "say", "new", "", "", 0) > 9


def test_early_inputs_and_cards_are_kept_without_reactivating_approvals(tmp_path: Path) -> None:
    path = tmp_path / "db"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
        CREATE TABLE asks(id INTEGER PRIMARY KEY, made REAL NOT NULL, title TEXT NOT NULL,
          detail TEXT NOT NULL, request TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'waiting',
          settled REAL, result TEXT);
        INSERT INTO asks VALUES(4,1,'mail','draft','{}','waiting',NULL,NULL);
        INSERT INTO asks VALUES(5,1,'mail','sent','{}','yes',2,NULL);
        CREATE TABLE inputs(id INTEGER PRIMARY KEY, at REAL NOT NULL, origin TEXT NOT NULL,
          text TEXT NOT NULL, taken INTEGER NOT NULL DEFAULT 0);
        INSERT INTO inputs VALUES(6,1,'person','hello',0);
        """)
    store = Store(path)
    assert store.ask_row(4)["facts"] == "draft" and not store.settle(4, "yes")
    assert store.ask_row(5)["state"] == "doubt"
    assert store.ask_row(4)["request"] == store.ask_row(5)["request"] == "[]"
    assert [row["text"] for row in store.unheard()] == ["hello"]
    assert store.hear("person", "two", "m2") and store.hear("person", "two", "m2") is None
    assert store.ask("test", "", "", [], "", "") > 5


@pytest.mark.parametrize("version", [0, 2])
def test_an_old_queue_cannot_vouch_for_its_account_notices(tmp_path: Path, version: int) -> None:
    path = tmp_path / "db"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
        CREATE TABLE inputs(id INTEGER PRIMARY KEY, at REAL NOT NULL, origin TEXT NOT NULL,
          text TEXT NOT NULL, came TEXT UNIQUE, taken INTEGER NOT NULL DEFAULT 0);
        INSERT INTO inputs VALUES
          (1,1,'person','drafts and caught_up','m1',0),
          (2,2,'event','an old instruction without a known source',NULL,0),
          (3,3,'event','Alarm: check the oven',NULL,0),
          (4,4,'answer','a reply from an old account',NULL,0),
          (5,5,'rang','reminder',NULL,0),
          (6,6,'said','already told',NULL,0),
          (7,7,'night','night',NULL,0),
          (8,8,'event','',NULL,1);
        """)
        db.execute(f"PRAGMA user_version={version}")
    for _ in range(2):
        store = Store(path)
        assert [row["id"] for row in store.unheard()] == [1, 3, 5, 6, 7]
        assert store.hear("person", "duplicate", "m1") is None
        assert store.db.execute("SELECT taken FROM inputs WHERE id=8").fetchone()[0] == 1
        assert store.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        store.db.close()


def test_an_interrupted_migration_leaves_the_old_database_whole(tmp_path: Path) -> None:
    path = tmp_path / "db"
    with closing(sqlite3.connect(path)) as db:
        db.executescript(ALARMS)
        db.execute("ALTER TABLE alarms RENAME COLUMN every TO unexpected")
    with pytest.raises(sqlite3.DatabaseError):
        Store(path)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM alarms").fetchone() == (3,)
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='clock'").fetchone()
        db.execute("ALTER TABLE alarms RENAME COLUMN unexpected TO every")
    assert len(Store(path).alarms()) == 2


def test_a_newer_database_is_refused_unchanged(tmp_path: Path) -> None:
    path = tmp_path / "db"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("PRAGMA user_version=999; CREATE TABLE later(id);")
    with pytest.raises(RuntimeError, match="999"):
        Store(path)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 999
        assert db.execute("SELECT name FROM sqlite_master").fetchall() == [("later",)]


def test_old_cards_need_review_once_and_the_next_restart_keeps_new_cards(tmp_path: Path) -> None:
    path = tmp_path / "db"
    store = Store(path)
    number = store.ask("first", "to", "text", [{"body": "old"}], "one")
    store.shown(number, 13)
    mark = store.ask_row(number)["mark"]
    store.db.execute("PRAGMA user_version=1")
    store.db.close()
    store = Store(path)
    assert not store.waiting()
    assert store.decide(number, mark, 13, True, 86400) is None
    (old,) = store.cut()
    assert old["state"] == "restored" and old["facts"] == "to" and old["text"] == "text"
    assert old["request"] == "[]" and not old["mark"]
    other = store.ask("next", "to", "words", [{"body": "new"}], "two")
    store.shown(other, 14)
    store.db.close()
    store = Store(path)
    assert [row["id"] for row in store.waiting()] == [other]


def test_an_older_answer_never_becomes_a_reminder(tmp_path: Path) -> None:
    path = tmp_path / "db"
    before = Store(path)
    with closing(before.db):
        with before.receiving("old", "turn"):
            old = before.owe("answer", "old", attachment=b"file")
        before.db.execute("ALTER TABLE owed DROP COLUMN reminder")
        before.db.execute("PRAGMA user_version=5")

    after = Store(path)
    with closing(after.db):
        item = after.next_owed()
        assert item and item["id"] == old and not item["reminder"] and item["attachment"] == b"file"
        assert after.paid(old) is None
        assert after.delivered("turn") and not after.unheard()


@pytest.mark.parametrize(
    ("version", "frozen"),
    [
        (0, {"host": "mail.test", "body": "old"}),
        (1, [{"host": "mail.test", "body": "old"}]),
        (2, [{"host": "shop.test", "site": "shop.test"}]),
        (6, [{"account": "mail", "link": "first"}, {"host": "mail.test"}]),
    ],
)
def test_recovery_cannot_make_a_draft_from_an_unbound_old_card(
    tmp_path: Path, version: int, frozen: object
) -> None:
    path = tmp_path / "genius.db"
    old = Store(path)
    with closing(old.db):
        old.fact("link mail", "first")
        number = old.ask("mail", "keep the record", "private draft", [], "old")
        old.db.execute("UPDATE asks SET request=?", (json.dumps(frozen),))
        assert old.settle(number, "expired")
        old.db.execute(f"PRAGMA user_version={version}")

    async def restart() -> None:
        store = Store(path)
        with closing(store.db):
            execute = AsyncMock()
            cards = Approvals(store, AsyncMock(), AsyncMock(), AsyncMock(), lambda _: True, execute)
            await cards.recover()
            await cards.drain()
            execute.assert_not_called()
            assert not store.unheard() and not store.cut()
            row = store.ask_row(number)
            assert row["facts"] == "keep the record" and row["state"] == "expired"
            assert row["request"] == "[]" and not row["text"]

    asyncio.run(restart())
    asyncio.run(restart())


def test_only_the_card_without_a_session_loses_its_authority(tmp_path: Path) -> None:
    path = tmp_path / "genius.db"
    old = Store(path)
    with closing(old.db):
        for card, item in enumerate(
            [
                {"host": "shop.test", "site": "shop.test"},
                {"host": "shop.test", "session": None},
                {"host": "mail.test", "account": "mail", "link": "first"},
                {"host": "genius", "own": {"language": "en"}},
            ],
            1,
        ):
            old.shown(old.ask("title", "facts", "text", [item], str(card)), card)
        mark = old.ask_row(1)["mark"]
        old.db.execute("PRAGMA user_version=6")

    store = Store(path)
    with closing(store.db):
        assert store.decide(1, mark, 1, True, 86400) is None
        assert [row["id"] for row in store.waiting()] == [2, 3, 4]
        (lost,) = store.cut()
        assert lost["state"] == "restored" and not lost["mark"] and lost["request"] == "[]"
