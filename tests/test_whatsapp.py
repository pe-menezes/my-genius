"""WhatsApp: how a phone is joined, what gets to the assistant's computer, what is news, and that nothing
there opens the account. The messages are made up, in the tables that wacli keeps. The program here does what
wacli 0.31.0 was seen to do on a server: its files come before the phone, it says the code where errors go, it
lets in only one of itself, and it stays until all the old messages came."""

import asyncio
import json
import os
import shutil
import sqlite3
import time
from collections.abc import Awaitable, Callable
from contextlib import closing
from datetime import datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any, cast
from zoneinfo import ZoneInfo

import pytest

from genius import news
from genius.accounts import Accounts
from genius.keys import Keys
from genius.programs import Programs
from genius.rules import Rules
from genius.store import Notice, Store
from tests.test_connectors import Home, at_home

ROOT = Path(__file__).parent.parent
TABLES = """
CREATE TABLE chats(jid, kind, name, last_message_ts, archived DEFAULT 0, muted_until DEFAULT 0);
CREATE TABLE contacts(jid, phone, push_name, full_name);
CREATE TABLE messages(rowid INTEGER PRIMARY KEY AUTOINCREMENT, chat_jid, chat_name, msg_id, sender_jid,
  sender_name, ts INTEGER, from_me, text, display_text, quoted_msg_id, reaction_to_id, reaction_emoji,
  media_type, media_caption, filename, media_key, deleted_at, revoked DEFAULT 0);
INSERT INTO chats(jid, kind, name, last_message_ts, muted_until) VALUES
  ('5521@s.whatsapp.net','dm','Clínica Vida',1,0), ('9@g.us','group','Futebol',1,0),
  ('5522@s.whatsapp.net','dm','Promo',1,-1);
INSERT INTO contacts VALUES('5521@s.whatsapp.net','5521','Clinica','Clínica Vida');
"""
WACLI = (
    """#!/usr/bin/env python3
import fcntl, signal, sqlite3, sys, time
from pathlib import Path
home, words, TABLES = Path(sys.argv[2]), sys.argv[3:], """
    + repr(TABLES)
    + """
said = lambda text: home.with_name("calls").open("a").write(text + "\\n")
def leave(text):
    said(f"{words[0]} {words[1]}: {text}"), sys.exit(text)
if "download" in words:
    said(" ".join(words))
    if "GONE" not in words:
        (Path(words[-1]) / "exame.pdf").write_text(words[words.index("--id") + 1])
    sys.exit()
lock = (home / "LOCK").open("w")
try:
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
except OSError:
    leave("store is locked (another wacli is running?)")
said(" ".join(words))
signal.signal(signal.SIGTERM, lambda *_: leave("asked to leave"))
session = sqlite3.connect(home / "session.db", isolation_level=None)
session.execute("CREATE TABLE IF NOT EXISTS whatsmeow_device(jid)")
device = lambda: session.execute("SELECT jid FROM whatsmeow_device").fetchone()
revoked = home / "SESSION_REVOKED"
if words[:2] == ["auth", "logout"]:
    if not device() and not revoked.exists():
        leave("not authenticated; run `wacli auth`")
    session.execute("DELETE FROM whatsmeow_device")
    revoked.unlink(missing_ok=True)
    leave("Logged out.") if (home / "offline").exists() else said("Logged out.")
elif words[0] == "auth":
    if revoked.exists():
        leave("WhatsApp session was revoked; run `wacli auth logout`")
    print("Starting authentication…", "warning: sync storage is uncapped", sep="\\n", file=sys.stderr)
    number = home.with_name("calls").read_text().count("auth --phone 5")
    print(f"\\nPairing code for +{words[-1]}: ABCD-000{number}", file=sys.stderr, flush=True)
    while not (home / "typed").exists():
        time.sleep(0.02)
    session.execute("INSERT INTO whatsmeow_device VALUES('5521')")
    base = sqlite3.connect(home / "wacli.db", isolation_level=None)
    if not base.execute("SELECT 1 FROM sqlite_master WHERE name='messages'").fetchone():
        base.executescript(TABLES)
    for number in range(3):
        time.sleep(0.4)
        old = ("5521@s.whatsapp.net", f"OLD{number}", "5521@s.whatsapp.net", time.time() - 9e6, 0, "antiga")
        into = "messages(chat_jid, msg_id, sender_jid, ts, from_me, text)"
        base.execute(f"INSERT INTO {into} VALUES(?,?,?,?,?,?)", old)
    said("all came")
elif not device():
    leave("not authenticated; run `wacli auth`")
else:
    time.sleep(60)
"""
)


@pytest.fixture
def account(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin/wacli").write_text(WACLI)
    (tmp_path / "bin/wacli").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:/usr/bin:/bin:/opt/homebrew/bin")
    home = tmp_path / "data/programs/whatsapp"
    home.mkdir(parents=True)
    with sqlite3.connect(home / "wacli.db") as base:
        base.executescript(TABLES)
    return home


def joined(home: Path) -> None:
    with sqlite3.connect(home / "session.db") as base:
        base.execute("CREATE TABLE IF NOT EXISTS whatsmeow_device(jid)")
        base.execute("INSERT INTO whatsmeow_device VALUES('KEYS')")


def said(copy: Path) -> list[str]:
    with closing(sqlite3.connect(copy / "messages.db")) as base:
        return [text for (text,) in base.execute("SELECT text FROM messages ORDER BY n")]


def wrote(home: Path, text: str, chat: str = "5521@s.whatsapp.net", **more: Any) -> None:
    row = {"chat_jid": chat, "msg_id": f"M{time.time_ns()}", "sender_jid": chat, "ts": int(time.time())}
    row |= {"from_me": 0, "text": text, "media_key": "SECRET"} | more
    with sqlite3.connect(home / "wacli.db") as base:
        base.execute(
            f"INSERT INTO messages({','.join(row)}) VALUES({','.join('?' * len(row))})", tuple(row.values())
        )


async def nobody(text: str) -> None:
    raise AssertionError(text)


def programs(tmp_path: Path) -> Programs:
    (tmp_path / "shared").mkdir(exist_ok=True)
    rules = Rules.load(ROOT / "connectors")
    store = Store(tmp_path / "db")
    return Programs(
        rules.connectors, tmp_path / "data", tmp_path / "shared", lambda: "America/Sao_Paulo", store
    )


def test_the_computer_reads_the_messages_and_not_what_opens_the_account(
    tmp_path: Path, account: Path
) -> None:
    ours, changed = programs(tmp_path), list[int]()
    whatsapp = next(c for c in ours.connectors if c.name == "whatsapp")
    assert not ours.linked(whatsapp) and ours.tools() == []

    async def moved() -> None:
        changed.append(1)

    async def go() -> None:
        keeping = asyncio.create_task(ours.run(moved, nobody))
        await asyncio.sleep(0.2)
        assert changed == [] and not account.with_name("calls").exists()
        joined(account)
        wrote(account, "Seu exame está pronto")
        wrote(account, "", media_type="document", filename="exame.pdf", msg_id="F1")
        keeping.cancel()
        keeping = asyncio.create_task(ours.run(moved, nobody))
        for _ in range(100):
            if account.with_name("calls").exists() and (ours.copy(whatsapp) / "messages.db").exists():
                break
            await asyncio.sleep(0.05)
        keeping.cancel()

    asyncio.run(go())
    assert "sync --follow --presence-mode quiet" in account.with_name("calls").read_text()
    with sqlite3.connect(ours.copy(whatsapp) / "messages.db") as base:
        find = "SELECT m.who, m.text FROM search s JOIN messages m ON m.n = s.rowid "
        find += "WHERE search MATCH 'esta clinica'"
        assert base.execute(find).fetchall() == [("Clínica Vida", "Seu exame está pronto")]
    everything = b"".join(path.read_bytes() for path in (tmp_path / "shared").rglob("*") if path.is_file())
    assert b"SECRET" not in everything and b"KEYS" not in everything
    assert [tool["name"] for tool in ours.tools()] == ["whatsapp_file"]
    assert asyncio.run(ours.call("another", {})) is None


def test_a_file_is_only_to_read_and_has_nothing_to_do_with_theirs(tmp_path: Path, account: Path) -> None:
    ours = programs(tmp_path)
    whatsapp = next(c for c in ours.connectors if c.name == "whatsapp")
    joined(account)
    theirs = tmp_path / "Files/WhatsApp/exame.pdf"  # they kept this very one before
    theirs.parent.mkdir(parents=True)
    theirs.write_text("F1")

    def bring(name: str) -> str:
        return str(asyncio.run(ours.call("whatsapp_file", {"chat": "5521@s.whatsapp.net", "id": name})))

    first, second = bring("F1"), bring("F1")
    here = [
        Path(one.replace("/shared/accounts/whatsapp", str(ours.copy(whatsapp)))) for one in (first, second)
    ]
    assert first.startswith("/shared/accounts/whatsapp/files/") and first != second
    assert [one.read_text() for one in here] == ["F1", "F1"] and here[0].name == "exame.pdf"
    assert all(one.stat().st_mode & 0o044 for one in here)  # who reads it is another user
    assert (
        "It did not come" in bring("GONE")
        and "--read-only media download" in account.with_name("calls").read_text()
    )
    os.utime(here[0].parent, (0, time.time() - 25 * 3600))  # and it goes by itself, also if nobody read it
    whatsapp.code.share(account, ours.copy(whatsapp), "America/Sao_Paulo")
    assert not here[0].parent.exists() and here[1].exists() and theirs.read_text() == "F1"


def test_what_was_taken_back_leaves_the_copy(tmp_path: Path, account: Path) -> None:
    ours = programs(tmp_path)
    whatsapp = ours.connectors[0]
    copy = ours.copy(whatsapp)
    wrote(account, "mandei errado", msg_id="X")
    whatsapp.code.share(account, copy, "America/Sao_Paulo")
    with sqlite3.connect(account / "wacli.db") as base:
        base.execute("UPDATE messages SET revoked=1 WHERE msg_id='X'")
    wrote(account, "agora sim")
    whatsapp.code.share(account, copy, "America/Sao_Paulo")
    with sqlite3.connect(copy / "messages.db") as base:
        assert [row[0] for row in base.execute("SELECT text FROM messages")] == ["agora sim"]
        assert base.execute("SELECT count(*) FROM search WHERE search MATCH 'errado'").fetchone() == (0,)


def test_what_an_answer_or_a_reaction_is_to_is_there_to_follow(tmp_path: Path, account: Path) -> None:
    whatsapp = programs(tmp_path).connectors[0]
    wrote(account, "dá pra ser quinta?", from_me=1, msg_id="ASKED")
    wrote(account, "uhum", quoted_msg_id="ASKED")
    wrote(account, "", reaction_to_id="ASKED", reaction_emoji="👍")
    wrote(account, "", reaction_to_id="ASKED", reaction_emoji="")  # they took it back
    whatsapp.code.share(account, tmp_path, "America/Sao_Paulo")
    with sqlite3.connect(tmp_path / "messages.db") as base:
        said = base.execute("SELECT text, answers FROM messages ORDER BY n").fetchall()
    assert said == [("dá pra ser quinta?", None), ("uhum", "ASKED"), ("👍", "ASKED")]


def test_it_is_told_that_something_came_once_they_pause(
    tmp_path: Path, account: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ours = programs(tmp_path)
    whatsapp = ours.connectors[0]

    async def life(home: Home) -> None:
        async def told() -> bool:
            whatsapp.code.share(account, ours.copy(whatsapp), "America/Sao_Paulo")
            lines, facts = await news.look(whatsapp, home.door, str(ours.copy(whatsapp)))
            home.store.keep(facts)
            return bool(lines)

        def ago(seconds: float, text: str, **more: Any) -> None:
            wrote(account, text, ts=int(time.time() - seconds), **more)

        begun = datetime.now(ZONE) - timedelta(seconds=300)
        (ours.copy(whatsapp) / "linked").write_text(f"{begun:%Y-%m-%d %H:%M:%S}")
        assert not await told()  # nothing came yet
        for month in (5, 1, 3):  # it was just linked, and the phone sends the old ones in its own order
            ago(month * 30 * 24 * 3600, "do ano passado")
            assert not await told()
        ago(200, "a pelada virou 20h", chat="9@g.us")
        assert await told() and not await told()  # a group too, and only once
        ago(190, "comprei o pão", from_me=1)
        assert await told()  # what they wrote themselves, with nobody answering
        ago(20, "oi")
        ago(5, "tá aí?")
        assert not await told()  # they are still writing
        monkeypatch.setattr(whatsapp.code, "LONG", 10)
        assert await told()  # and it does not wait forever for them to stop

    (tmp_path / "home").mkdir()
    at_home(tmp_path / "home", life)


class Linking:
    """The page of the accounts and what keeps the program open, with a phone in the hand of the test."""

    def __init__(self, tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("genius.programs.AGAIN", 0.05)
        self.home, self.ours, self.changes, self.told = home, programs(tmp_path), 0, list[str]()
        self.whatsapp = next(c for c in self.ours.connectors if c.name == "whatsapp")
        rules, nobody = Rules.load(ROOT / "connectors"), cast(Any, None)
        folder = tmp_path / "shared"
        keys = Keys(tmp_path / "keys.json")
        self.accounts = Accounts(rules, keys, self.ours, nobody, tmp_path, folder, "", self.changed)

    async def changed(self) -> None:
        self.changes += 1

    async def tell(self, notice: Notice) -> None:
        self.ours.store.hear("event", notice)
        self.told.append(notice.text)

    def here(self) -> list[str]:
        """What there is of the account, in the service and at the computer."""
        both = (self.home, self.ours.copy(self.whatsapp))
        return [path.name for folder in both for path in folder.iterdir()]

    def calls(self) -> str:
        return self.home.with_name("calls").read_text() if self.home.with_name("calls").exists() else ""

    async def until(self, what: Callable[[], bool]) -> None:
        async with asyncio.timeout(8):
            while not what():
                await asyncio.sleep(0.02)

    def code(self) -> str:
        return self.accounts.pairing.get("whatsapp", ("",))[0]

    def run(self, life: Callable[[], Awaitable[None]]) -> None:
        async def go() -> None:
            keeping = asyncio.create_task(self.ours.run(self.changed, self.tell))
            await life()
            keeping.cancel()
            async with self.ours.alone(self.whatsapp):  # and what stays open leaves
                pass

        asyncio.run(go())


@pytest.fixture
def linking(tmp_path: Path, account: Path, monkeypatch: pytest.MonkeyPatch) -> Linking:
    return Linking(tmp_path, account, monkeypatch)


def test_the_phone_gets_its_code_and_what_was_there_before_comes_whole(linking: Linking) -> None:
    async def life() -> None:
        linking.accounts.pair("whatsapp", "+55 21 99999-9999")
        await linking.until(lambda: linking.code() == "ABCD-0001")
        await asyncio.sleep(0.2)  # its files are there, and it is not linked yet
        assert (linking.home / "session.db").exists() and not linking.ours.linked(linking.whatsapp)
        assert linking.changes == 0 and "sync" not in linking.calls()
        (linking.home / "typed").touch()
        await linking.until(lambda: linking.ours.linked(linking.whatsapp) and not linking.accounts.pairing)
        await linking.until(lambda: "sync --follow" in linking.calls())
        said = linking.calls()
        assert "all came" in said and "locked" not in said and linking.changes == 1

    linking.run(life)
    assert "--phone 5521999999999" in linking.calls()


def test_a_second_code_takes_the_place_of_the_first(linking: Linking) -> None:
    async def life() -> None:
        for number in (1, 2):
            linking.accounts.pair("whatsapp", "5521999999999")
            await linking.until(lambda number=number: linking.code() == f"ABCD-000{number}")
        assert "auth --phone: asked to leave" in linking.calls() and "locked" not in linking.calls()
        (linking.home / "typed").touch()
        await linking.until(lambda: "all came" in linking.calls())

    linking.run(life)


def test_nobody_waits_forever_for_a_phone(linking: Linking, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("genius.accounts.PAIRING", 0.5)

    async def life() -> None:
        linking.accounts.pair("whatsapp", "5521999999999")
        await linking.until(lambda: bool(linking.code()))
        await linking.until(lambda: not linking.accounts.pairing)
        assert "auth --phone: asked to leave" in linking.calls() and not linking.ours.linked(linking.whatsapp)

    linking.run(life)


def test_unlinked_here_it_leaves_the_phone_too(linking: Linking) -> None:
    joined(linking.home)
    said = list[str]()

    async def life() -> None:
        await linking.until(lambda: "sync --follow" in linking.calls())
        forget = linking.ours.forget
        linking.ours.forget = lambda one: (said.append(linking.calls()), forget(one))[1]  # type: ignore[method-assign]
        await linking.accounts.unlink("whatsapp")
        await asyncio.sleep(0.2)
        assert not linking.ours.linked(linking.whatsapp) and list(linking.home.iterdir()) == []

    linking.run(life)
    assert "Logged out." in said[0] and "locked" not in said[0]


def test_taken_off_on_the_phone_it_is_over_here_too(linking: Linking) -> None:
    copy = linking.ours.copy(linking.whatsapp)

    async def life() -> None:
        linking.accounts.pair("whatsapp", "5521999999999")
        await linking.until(lambda: bool(linking.code()))
        (linking.home / "typed").touch()
        await linking.until(lambda: "sync --follow" in linking.calls())
        wrote(linking.home, "só para esta conta")
        await asyncio.sleep(0.2)
        assert "só para esta conta" in said(copy) and linking.told == []
        await linking.ours.call("whatsapp_file", {"chat": "5521@s.whatsapp.net", "id": "F1"})
        (linking.home / "SESSION_REVOKED").write_text("reason=logged out\n")
        await linking.until(lambda: linking.here() == [])
        await asyncio.sleep(0.2)
        (told,) = linking.told  # once, and they know what became of it
        assert told.startswith("WhatsApp is no longer linked") and linking.changes == 2
        assert [row["text"] for row in linking.ours.store.unheard()] == [told]
        linking.accounts.pair("whatsapp", "5511888888888")  # and the next phone begins with its own
        await linking.until(lambda: bool(linking.code()))
        (linking.home / "typed").touch()
        await linking.until(lambda: linking.ours.linked(linking.whatsapp) and "messages.db" in linking.here())
        await linking.until(lambda: len(said(copy)) == 3)
        assert set(said(copy)) == {"antiga"} and len(linking.told) == 1
        assert not linking.ours.store.unheard()  # the phone in use now did not leave

    linking.run(life)


def test_taken_off_while_it_was_away_it_is_over_as_soon_as_it_is_back(linking: Linking) -> None:
    joined(linking.home)
    (linking.home / "SESSION_REVOKED").write_text("reason=logged out\n")
    for name in ("linked", "messages.db"):
        (linking.ours.copy(linking.whatsapp) / name).write_text("2026-12-31 02:00:00")

    async def life() -> None:
        await linking.until(lambda: linking.here() == [])
        assert len(linking.told) == 1

    linking.run(life)


def test_another_phone_right_after_begins_with_nothing_of_the_one_before(linking: Linking) -> None:
    copy = linking.ours.copy(linking.whatsapp)
    store = linking.ours.store
    store.keep({"news whatsapp": "24", "owed whatsapp": '{"n":5, "since":"yesterday"}'})
    joined(linking.home)
    wrote(linking.home, "da conta de antes")
    linking.whatsapp.code.share(linking.home, copy, "America/Sao_Paulo")
    (copy / "files/one").mkdir(parents=True)
    (linking.home / "SESSION_REVOKED").write_text("reason=logged out\n")

    async def life() -> None:  # and nobody looked at it in between
        linking.accounts.pair("whatsapp", "5511888888888")
        await linking.until(lambda: bool(linking.code()))
        (linking.home / "typed").touch()
        await linking.until(lambda: "all came" in linking.calls())

    asyncio.run(life())
    linking.whatsapp.code.share(linking.home, copy, "America/Sao_Paulo")
    assert said(copy) == ["antiga"] * 3 and not (copy / "files").exists()
    assert not store.fact("news whatsapp")
    assert json.loads(store.fact("owed whatsapp") or "{}") == {"n": 5}


def test_a_fall_in_the_middle_of_it_is_finished_after(
    linking: Linking, monkeypatch: pytest.MonkeyPatch
) -> None:
    joined(linking.home)
    (linking.home / "SESSION_REVOKED").write_text("reason=logged out\n")
    (linking.ours.copy(linking.whatsapp) / "messages.db").write_text("")
    take, taken = shutil.rmtree, list[Path]()

    def falls(folder: Path, **how: Any) -> None:
        if taken:
            raise RuntimeError("the power went")
        taken.append(folder)
        take(folder, **how)

    with monkeypatch.context() as cut:
        cut.setattr("genius.programs.shutil.rmtree", falls)
        with pytest.raises(RuntimeError, match="power"):
            asyncio.run(linking.ours.forget(linking.whatsapp))

    async def life() -> None:
        await linking.until(lambda: linking.here() == [])

    linking.run(life)


@pytest.mark.parametrize("why", ["it is busy", "its file is not there", "it waits for the phone"])
def test_what_cannot_be_told_now_is_not_over(
    linking: Linking, why: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("genius.accounts.PAIRING", 1.0)
    base = linking.home / "session.db"
    if why == "it is busy":
        joined(linking.home)
    kept = linking.ours.copy(linking.whatsapp) / "messages.db"
    kept.write_text("")
    if why == "it waits for the phone":  # what it brought to wait with
        kept = base

    async def life() -> None:
        if why == "it waits for the phone":
            linking.accounts.pair("whatsapp", "5521999999999")
            await linking.until(lambda: bool(linking.code()))
        await asyncio.sleep(0.4)
        assert kept.exists() and linking.told == []
        await linking.until(lambda: not linking.accounts.pairing)

    with closing(sqlite3.connect(base if why == "it is busy" else ":memory:", isolation_level=None)) as other:
        other.execute("BEGIN EXCLUSIVE")
        linking.run(life)


ZONE = ZoneInfo("America/Sao_Paulo")


class Since:
    """An account that was just linked, seen every half minute from then on."""

    def __init__(self, linking: Linking) -> None:
        self.home, self.copy = linking.home, linking.ours.copy(linking.whatsapp)
        self.code, self.mark, self.clock = linking.whatsapp.code, "", 0

        async def life() -> None:
            linking.accounts.pair("whatsapp", "5521999999999")
            await linking.until(lambda: bool(linking.code()))
            (linking.home / "typed").touch()
            await linking.until(lambda: "sync --follow" in linking.calls())

        linking.run(life)
        self.begun = datetime.fromisoformat((self.copy / "linked").read_text().strip()).replace(tzinfo=ZONE)

    def wrote(self, text: str, seconds: float) -> None:
        wrote(self.home, text, ts=int(self.begun.timestamp() + seconds))

    def years(self, many: int) -> None:
        old = [
            ("5521@s.whatsapp.net", f"H{n}", self.begun.timestamp() - 9e6 + n, "antiga") for n in range(many)
        ]
        with sqlite3.connect(self.home / "wacli.db") as base:
            into = "INSERT INTO messages(chat_jid, msg_id, ts, from_me, text) VALUES(?,?,?,0,?)"
            base.executemany(into, old)

    def told(self, until: int) -> int:
        said = 0
        while self.clock < until:
            self.clock += 30
            self.code.share(self.home, self.copy, str(ZONE))
            now = self.begun + timedelta(seconds=self.clock)
            lines, self.mark = self.code.came(self.copy / "messages.db", self.mark, now)
            said += len(lines)
        return said


@pytest.mark.parametrize("when", ["with the years before it", "after them", "in the middle of them"])
def test_the_first_message_after_the_link_is_told_and_the_years_before_are_not(
    linking: Linking, when: str
) -> None:
    here = Since(linking)
    here.years(2500)
    if when == "with the years before it":
        here.wrote("posso ligar?", 5)
    assert here.told(until=30) == 0
    if when != "with the years before it":
        here.wrote("posso ligar?", 5)
    here.years(2500 if when == "in the middle of them" else 0)
    assert here.told(until=660) == 1


def test_only_the_years_before_the_link_say_nothing(linking: Linking) -> None:
    here = Since(linking)
    here.years(5000)
    assert here.told(until=660) == 0


def test_linked_again_the_numbers_begin_again_and_it_hears_all_the_same(linking: Linking) -> None:
    here = Since(linking)
    here.mark = json.dumps(
        [90000, f"{here.begun - timedelta(days=3):%Y-%m-%d %H:%M:%S}"]
    )  # of the time before
    here.years(100)
    here.wrote("voltei", 5)
    assert here.told(until=660) == 1


def test_a_base_that_is_busy_stops_nothing_else(tmp_path: Path, account: Path) -> None:
    ours, beats = programs(tmp_path), [time.time()]
    whatsapp = ours.connectors[0]
    base = ours.copy(whatsapp) / "messages.db"
    wrote(account, "oi", ts=int(time.time()) - 200)
    whatsapp.code.share(account, base.parent, "America/Sao_Paulo")
    (base.parent / "linked").write_text("2020-01-01 00:00:00")

    async def life(home: Home) -> None:
        async def beat() -> None:
            while True:
                await asyncio.sleep(0.02)
                beats.append(time.time())

        beating = asyncio.create_task(beat())
        with closing(sqlite3.connect(base, isolation_level=None)) as other:
            other.execute("BEGIN EXCLUSIVE")
            looking = asyncio.create_task(news.look(whatsapp, home.door, str(base.parent)))
            await asyncio.sleep(0.6)
            assert not looking.done()
            other.execute("COMMIT")
        lines, _ = await looking
        beating.cancel()
        assert lines and max(b - a for a, b in pairwise(beats)) < 0.4  # everything else went on

    (tmp_path / "home").mkdir()
    at_home(tmp_path / "home", life)


def test_pairing_cannot_erase_a_session_that_is_busy(linking: Linking) -> None:
    joined(linking.home)
    base = linking.home / "session.db"

    async def life() -> None:
        linking.accounts.pair("whatsapp", "5511888888888")
        await linking.until(lambda: not linking.accounts.pairing)
        assert not linking.calls()

    with closing(sqlite3.connect(base, isolation_level=None)) as other:
        other.execute("BEGIN EXCLUSIVE")
        asyncio.run(life())
    assert linking.ours.linked(linking.whatsapp)


def test_a_failed_first_copy_is_not_offered_to_readers(tmp_path: Path, account: Path) -> None:
    ours = programs(tmp_path)
    whatsapp = ours.connectors[0]
    copy = ours.copy(whatsapp)
    with sqlite3.connect(account / "wacli.db") as db:
        db.execute("ALTER TABLE chats RENAME TO unavailable")
        with pytest.raises(sqlite3.OperationalError):
            whatsapp.code.share(account, copy, "UTC")
        assert not (copy / "messages.db").exists()
        db.execute("ALTER TABLE unavailable RENAME TO chats")
    wrote(account, "ready")
    whatsapp.code.share(account, copy, "UTC")
    assert said(copy) == ["ready"]


def test_new_rows_can_be_hours_late_and_cross_a_zone_change(linking: Linking) -> None:
    here = Since(linking)
    here.wrote("first", 7200)
    here.clock = 7440
    assert here.told(until=7500) == 1
    here.wrote("delayed", 1800)
    assert here.told(until=7530) == 1
    here.wrote("before linking", -1)
    assert here.told(until=7560) == 0
    here.wrote("on a trip", 3600)
    zone = ZoneInfo("Pacific/Honolulu")
    here.code.share(here.home, here.copy, str(zone))
    now = (here.begun + timedelta(seconds=7800)).astimezone(zone)
    lines, mark = here.code.came(here.copy / "messages.db", here.mark, now)
    assert len(lines) == 1
    assert here.code.came(here.copy / "messages.db", mark, now)[0] == []


def test_upgrading_an_old_copy_keeps_its_position_and_recovers_actual_times(
    tmp_path: Path, account: Path
) -> None:
    wa = programs(tmp_path).connectors[0].code
    base = tmp_path / "messages.db"
    now = datetime.now(ZONE)
    stamp = (now - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
    (tmp_path / "linked").write_text(stamp)
    wrote(account, "already read", ts=int(now.timestamp()) - 600)
    with sqlite3.connect(base) as old:
        old.executescript(wa.SCHEMA.replace(", ts INTEGER", ""))
        old.execute("INSERT INTO messages(n,text,at) VALUES(1,'already read',?)", (stamp,))
    mark = json.dumps([1, stamp])
    assert wa.came(base, mark, now) == ([], mark)
    wa.share(account, tmp_path, str(ZONE))
    lines, mark = wa.came(base, mark, now)
    assert not lines
    wrote(account, "delayed", ts=int(now.timestamp()) - 5000)
    wa.share(account, tmp_path, "Asia/Tokyo")
    lines, mark = wa.came(base, mark, now.astimezone(ZoneInfo("Asia/Tokyo")))
    assert lines == ["n 1"]
    with sqlite3.connect(base) as check:
        assert check.execute("SELECT ts FROM messages ORDER BY n").fetchall() == [
            (int(now.timestamp()) - 600,),
            (int(now.timestamp()) - 5000,),
        ]
        assert check.execute("SELECT count(*) FROM search WHERE search MATCH 'read'").fetchone() == (1,)
