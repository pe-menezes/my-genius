"""WhatsApp: how a phone is joined, what gets to the assistant's computer, what is news, and that nothing
there opens the account. The messages are made up, in the tables that wacli keeps. The program here does what
wacli 0.31.0 was seen to do on a server: its files come before the phone, it says the code where errors go, it
lets in only one of itself, and it stays until all the old messages came."""

import asyncio
import sqlite3
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, cast

import pytest

from genius import news
from genius.accounts import Accounts
from genius.programs import Programs
from genius.rules import Rules
from tests.test_connectors import Home, at_home

ROOT = Path(__file__).parent.parent
TABLES = """
CREATE TABLE chats(jid, kind, name, last_message_ts, archived DEFAULT 0, muted_until DEFAULT 0);
CREATE TABLE contacts(jid, phone, push_name, full_name);
CREATE TABLE messages(rowid INTEGER PRIMARY KEY AUTOINCREMENT, chat_jid, chat_name, msg_id, sender_jid,
  sender_name, ts INTEGER, from_me, text, display_text, quoted_msg_id, reaction_to_id, media_type,
  media_caption, filename, media_key, deleted_at, revoked DEFAULT 0);
INSERT INTO chats(jid, kind, name, last_message_ts, muted_until) VALUES
  ('5521@s.whatsapp.net','dm','Clínica Vida',1,0), ('9@g.us','group','Futebol',1,0),
  ('5522@s.whatsapp.net','dm','Promo',1,-1);
INSERT INTO contacts VALUES('5521@s.whatsapp.net','5521','Clinica','Clínica Vida');
"""
WACLI = """#!/usr/bin/env python3
import fcntl, signal, sqlite3, sys, time
from pathlib import Path
home, words = Path(sys.argv[2]), sys.argv[3:]
said = lambda text: (home / "calls").open("a").write(text + "\\n")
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
    number = (home / "calls").read_text().count("auth --phone 5")
    print(f"\\nPairing code for +{words[-1]}: ABCD-000{number}", file=sys.stderr, flush=True)
    while not (home / "typed").exists():
        time.sleep(0.02)
    session.execute("INSERT INTO whatsmeow_device VALUES('5521')")
    base = sqlite3.connect(home / "wacli.db", isolation_level=None)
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


def wrote(home: Path, text: str, chat: str = "5521@s.whatsapp.net", **more: Any) -> None:
    row = {"chat_jid": chat, "msg_id": f"M{time.time_ns()}", "sender_jid": chat, "ts": int(time.time())}
    row |= {"from_me": 0, "text": text, "media_key": "SECRET"} | more
    with sqlite3.connect(home / "wacli.db") as base:
        base.execute(
            f"INSERT INTO messages({','.join(row)}) VALUES({','.join('?' * len(row))})", tuple(row.values())
        )


def programs(tmp_path: Path) -> Programs:
    rules = Rules.load(ROOT / "connectors")
    for place in ("shared", "files"):
        (tmp_path / place).mkdir(exist_ok=True)
    return Programs(
        rules.connectors,
        tmp_path / "data",
        tmp_path / "shared",
        tmp_path / "files",
        lambda: "America/Sao_Paulo",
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
        keeping = asyncio.create_task(ours.run(moved))
        await asyncio.sleep(0.2)
        assert changed == [] and not (account / "calls").exists()
        joined(account)
        wrote(account, "Seu exame está pronto")
        wrote(account, "", media_type="document", filename="exame.pdf", msg_id="F1")
        keeping.cancel()
        keeping = asyncio.create_task(ours.run(moved))
        for _ in range(100):
            if (account / "calls").exists() and (ours.copy(whatsapp) / "messages.db").exists():
                break
            await asyncio.sleep(0.05)
        keeping.cancel()

    asyncio.run(go())
    assert "sync --follow --presence-mode quiet" in (account / "calls").read_text()
    with sqlite3.connect(ours.copy(whatsapp) / "messages.db") as base:
        find = "SELECT m.who, m.text FROM search s JOIN messages m ON m.n = s.rowid "
        find += "WHERE search MATCH 'esta clinica'"
        assert base.execute(find).fetchall() == [("Clínica Vida", "Seu exame está pronto")]
    everything = b"".join(path.read_bytes() for path in (tmp_path / "shared").rglob("*") if path.is_file())
    assert b"SECRET" not in everything and b"KEYS" not in everything
    assert [tool["name"] for tool in ours.tools()] == ["whatsapp_file"]
    given = {"chat": "5521@s.whatsapp.net", "id": "F1"}
    for name, at in (
        ("F1", "exame.pdf"),
        ("F2", "exame (2).pdf"),
        ("F1", "exame.pdf"),
    ):  # one name, two files
        assert asyncio.run(ours.call("whatsapp_file", given | {"id": name})) == f"~/files/WhatsApp/{at}"
        assert (tmp_path / "files/WhatsApp" / at).read_text() == name
    assert "It did not come" in str(asyncio.run(ours.call("whatsapp_file", given | {"id": "GONE"})))
    assert "--read-only media download" in (account / "calls").read_text()
    assert asyncio.run(ours.call("another", {})) is None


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


def test_a_talk_is_told_when_it_pauses_and_the_groups_too(
    tmp_path: Path, account: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ours = programs(tmp_path)
    whatsapp = ours.connectors[0]

    async def life(home: Home) -> None:
        async def looked() -> str:
            whatsapp.code.share(account, ours.copy(whatsapp), "America/Sao_Paulo")
            return "\n".join(await news.look(whatsapp, home.door, str(ours.copy(whatsapp))))

        def ago(seconds: float, text: str, chat: str = "5521@s.whatsapp.net", **more: Any) -> None:
            wrote(account, text, chat=chat, ts=int(time.time() - seconds), **more)

        ago(9e6, "antiga")
        assert await looked() == ""
        ago(290, "oi, tudo bem?")
        ago(280, "podemos passar pra sexta?")
        ago(270, "pode ser", from_me=1)  # they were there, and it still teaches something
        ago(260, "", media_type="audio", msg_id="V1")
        ago(200, "a pelada virou 20h", chat="9@g.us")
        ago(250, "vai ter bolo?", chat="5522@s.whatsapp.net")
        ago(2, "e vela", chat="5522@s.whatsapp.net")
        said = await looked()
        first, group = said.index("Clínica Vida [chat 5521@"), said.index("Futebol, a group [chat 9@g.us]")
        lines = said[first:group].splitlines()[1:]
        assert [line.split(" ", 2)[2] for line in lines] == [
            "Clínica Vida: oi, tudo bem?",
            "Clínica Vida: podemos passar pra sexta?",
            "me: pode ser",
            "Clínica Vida: [áudio, id V1]",
        ]
        assert "a pelada virou 20h" in said[group:] and "bolo" not in said  # that one is still going
        assert await looked() == ""  # each one only once
        monkeypatch.setattr(whatsapp.code, "PAUSE", 1)
        said = await looked()
        assert "vai ter bolo?" in said and "e vela" in said and "pelada" not in said  # whole, and alone
        monkeypatch.setattr(whatsapp.code, "PAUSE", 180)
        monkeypatch.setattr(whatsapp.code, "LONG", 100)
        monkeypatch.setattr(whatsapp.code, "LINES", 2)
        for seconds, text in ((120, "gol"), (60, "x" * 2000), (1, "outro gol")):
            ago(seconds, text, chat="9@g.us")
        said = (
            await looked()
        )  # one that does not pause comes in pieces, and what does not fit is there to read
        assert (
            "(1 more before these, from n " in said and "outro gol" in said and "there is more of it" in said
        )

    (tmp_path / "home").mkdir()
    at_home(tmp_path / "home", life)


def test_the_months_that_come_when_it_is_linked_are_news_to_nobody(tmp_path: Path, account: Path) -> None:
    ours = programs(tmp_path)
    whatsapp = ours.connectors[0]

    async def life(home: Home) -> None:
        async def looked() -> str:
            whatsapp.code.share(account, ours.copy(whatsapp), "America/Sao_Paulo")
            return "\n".join(await news.look(whatsapp, home.door, str(ours.copy(whatsapp))))

        assert await looked() == ""  # nothing came yet
        for month in (5, 1, 3):  # in the order that the phone wants
            wrote(account, "do ano passado", ts=int(time.time()) - month * 30 * 24 * 3600)
            assert await looked() == ""
        wrote(account, "e hoje?", ts=int(time.time()) - 200)
        said = await looked()
        assert "e hoje?" in said and "do ano passado" not in said

    (tmp_path / "home").mkdir()
    at_home(tmp_path / "home", life)


class Linking:
    """The page of the accounts and what keeps the program open, with a phone in the hand of the test."""

    def __init__(self, tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("genius.programs.AGAIN", 0.05)
        self.home, self.ours, self.changes = home, programs(tmp_path), 0
        self.whatsapp = next(c for c in self.ours.connectors if c.name == "whatsapp")
        rules, nobody = Rules.load(ROOT / "connectors"), cast(Any, None)
        folder = tmp_path / "shared"
        self.accounts = Accounts(rules, nobody, self.ours, nobody, tmp_path, folder, "", self.changed)

    async def changed(self) -> None:
        self.changes += 1

    def calls(self) -> str:
        return (self.home / "calls").read_text() if (self.home / "calls").exists() else ""

    async def until(self, what: Callable[[], bool]) -> None:
        async with asyncio.timeout(8):
            while not what():
                await asyncio.sleep(0.02)

    def code(self) -> str:
        return self.accounts.pairing.get("whatsapp", ("",))[0]

    def run(self, life: Callable[[], Awaitable[None]]) -> None:
        async def go() -> None:
            keeping = asyncio.create_task(self.ours.run(self.changed))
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


def test_taken_off_the_phone_it_is_not_linked_and_can_be_again(linking: Linking) -> None:
    joined(linking.home)
    (linking.home / "SESSION_REVOKED").write_text("reason=logged out\n")

    async def life() -> None:
        assert not linking.ours.linked(linking.whatsapp)
        (linking.home / "typed").touch()
        linking.accounts.pair("whatsapp", "5521999999999")
        await linking.until(lambda: linking.ours.linked(linking.whatsapp))

    linking.run(life)
    assert "revoked" not in linking.calls()
