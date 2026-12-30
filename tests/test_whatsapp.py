"""WhatsApp: what gets to the assistant's computer, what is news, and that nothing there opens the account.
The messages are made up, in the tables that wacli keeps."""

import asyncio
import json
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest

from genius import news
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
import sys, time
from pathlib import Path
home = Path(sys.argv[2])
(home / "calls").open("a").write(" ".join(sys.argv[3:]) + "\\n")
if "download" in sys.argv and "GONE" not in sys.argv:
    (Path(sys.argv[-1]) / "exame.pdf").write_text(sys.argv[sys.argv.index("--id") + 1])
if "sync" in sys.argv:
    time.sleep(5)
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
        (account / "session.db").write_text("KEYS")  # they paired the phone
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


def test_it_wakes_only_for_what_is_to_them_and_they_did_not_see(tmp_path: Path, account: Path) -> None:
    ours = programs(tmp_path)
    whatsapp = ours.connectors[0]

    async def life(home: Home) -> None:
        async def looked() -> list[str]:
            whatsapp.code.share(account, ours.copy(whatsapp), "America/Sao_Paulo")
            return await news.look(whatsapp, home.door, str(ours.copy(whatsapp)))

        wrote(account, "antiga")
        assert await looked() == []
        wrote(account, "oi, tudo bem?")
        wrote(account, "podemos passar pra sexta?")
        wrote(account, "GOOOL", chat="9@g.us")
        wrote(account, "50% off", chat="5522@s.whatsapp.net")
        (line,) = await looked()
        assert (
            "Clínica Vida" in line and "oi, tudo bem? / podemos passar pra sexta?" in line and "5521@" in line
        )
        wrote(account, "e aí?")
        wrote(account, "pode ser", from_me=1)
        assert await looked() == []  # they answered, so they saw it
        assert json.loads(home.store.fact("news whatsapp") or "0") == 7

    (tmp_path / "home").mkdir()
    at_home(tmp_path / "home", life)
