"""What there is to read in WhatsApp, for the assistant's computer: a small base with a search, and never what
opens the account. And what is new there, when it is theirs."""

from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from typing import Any
from zoneinfo import ZoneInfo

from genius.rules import Read

SCHEMA = """
CREATE TABLE IF NOT EXISTS chats(
  id TEXT PRIMARY KEY, name TEXT, kind TEXT, last TEXT, muted INTEGER, archived INTEGER);
CREATE TABLE IF NOT EXISTS messages(
  n INTEGER PRIMARY KEY, chat TEXT, chat_name TEXT, at TEXT, me INTEGER, who TEXT, text TEXT, media TEXT,
  file TEXT, id TEXT, answers TEXT);
CREATE INDEX IF NOT EXISTS by_chat ON messages(chat, at);
CREATE INDEX IF NOT EXISTS by_time ON messages(at);
CREATE VIRTUAL TABLE IF NOT EXISTS search USING fts5(
  text, chat_name, who, content='messages', content_rowid='n', tokenize="unicode61 remove_diacritics 2");
CREATE TRIGGER IF NOT EXISTS put AFTER INSERT ON messages BEGIN
  INSERT INTO search(rowid, text, chat_name, who) VALUES(new.n, new.text, new.chat_name, new.who);
END;
CREATE TRIGGER IF NOT EXISTS off AFTER DELETE ON messages BEGIN
  INSERT INTO search(search, rowid, text, chat_name, who)
  VALUES('delete', old.n, old.text, old.chat_name, old.who);
END;
"""
TAKE = """
SELECT m.rowid, m.chat_jid, coalesce(c.name, m.chat_name, m.chat_jid), m.ts, m.from_me,
  CASE WHEN m.from_me THEN 'me' ELSE coalesce(p.full_name, m.sender_name, p.push_name, m.sender_jid) END,
  coalesce(nullif(m.text, ''), nullif(m.media_caption, ''),
    CASE WHEN m.media_type IS NULL THEN m.display_text END, ''),
  m.media_type, m.filename, m.msg_id, m.quoted_msg_id
FROM messages m LEFT JOIN chats c ON c.jid = m.chat_jid LEFT JOIN contacts p ON p.jid = m.sender_jid
WHERE m.deleted_at IS NULL AND m.revoked = 0 AND m.reaction_to_id IS NULL
  AND coalesce(c.kind, 'dm') IN ('dm', 'group') AND (m.rowid > ? OR m.ts > ?)
ORDER BY m.rowid
"""
CHATS = """
SELECT jid, name, kind, last_message_ts, muted_until <> 0, archived FROM chats WHERE kind IN ('dm', 'group')
"""
NEW = """
SELECT m.*, c.kind FROM messages m JOIN chats c ON c.id = m.chat
WHERE m.n > ? AND m.at > datetime(?, '-10 minutes') AND c.kind = 'dm' AND NOT c.archived AND NOT c.muted
ORDER BY m.n
"""
FRESH = 2 * 24 * 3600  # seconds in which a message may still be changed or taken back
TOOLS = [
    {
        "name": "whatsapp_file",
        "description": "Bring a photo, a voice note or a file of a WhatsApp message to the folder that the "
        "two of you share. It answers where it is. For a voice note, `hear` it then.",
        "inputSchema": {
            "type": "object",
            "properties": {"chat": {"type": "string"}, "id": {"type": "string"}},
            "required": ["chat", "id"],
        },
    }
]


def linked(home: Path) -> bool:
    """Its files are there from the moment that it asks for a code. It is linked when a phone took it, and
    until they take it off on the phone. The program itself tells it in this way."""
    if not (home / "session.db").exists() or (home / "SESSION_REVOKED").exists():
        return False
    with closing(sqlite3.connect(f"file:{home / 'session.db'}?mode=ro", uri=True, timeout=1)) as there:
        return there.execute("SELECT 1 FROM whatsmeow_device LIMIT 1").fetchone() is not None


async def call(name: str, given: dict[str, Any], run: Any, files: Path) -> str:
    with TemporaryDirectory() as apart:  # what is in it after is of this message, and of no other
        words = ("media", "download", "--chat", given["chat"], "--id", given["id"], "--output", apart)
        said = await run("--read-only", *words, wait=120)
        came = [one for one in Path(apart).rglob("*") if one.is_file()]
        if len(came) != 1:
            return f"It did not come, so tell them that. What the program said: {said[-300:] or 'nothing'}"
        folder, number = files / "WhatsApp", 1
        folder.mkdir(exist_ok=True)
        folder.chmod(0o777)
        path = folder / came[0].name
        while path.exists() and path.read_bytes() != came[0].read_bytes():
            number += 1
            path = folder / f"{came[0].stem} ({number}){came[0].suffix}"
        shutil.copyfile(came[0], path)
        path.chmod(0o666)
        return f"~/{files.name}/WhatsApp/{path.name}"


def share(home: Path, copy: Path, zone: str) -> None:
    """One more copy of what is new. What was changed or taken back in the last days changes here too."""

    def stamp(at: float | None) -> str | None:
        return datetime.fromtimestamp(at, ZoneInfo(zone)).strftime("%Y-%m-%d %H:%M:%S") if at else None

    account = sqlite3.connect(f"file:{home / 'wacli.db'}?mode=ro", uri=True, timeout=5)
    with closing(account) as there, closing(sqlite3.connect(copy / "messages.db")) as here, here:
        here.executescript(SCHEMA)
        last, limit = here.execute("SELECT coalesce(max(n), 0) FROM messages").fetchone()[0], time() - FRESH
        rows = there.execute(TAKE, (last, limit)).fetchall()
        here.execute("DELETE FROM messages WHERE at > ?", (stamp(limit),))
        put = "INSERT OR REPLACE INTO messages VALUES(?,?,?,?,?,?,?,?,?,?,?)"
        here.executemany(put, [(*row[:3], stamp(row[3]), *row[4:]) for row in rows])
        chats = [(*row[:3], stamp(row[3]), *row[4:]) for row in there.execute(CHATS)]
        here.executemany("INSERT OR REPLACE INTO chats VALUES(?,?,?,?,?,?)", chats)
    (copy / "messages.db").chmod(0o644)


async def news(read: Read, mark: str, words: dict[str, str]) -> tuple[list[str], str]:
    """What somebody wrote to them and they did not answer yet. The groups are for the rounds: most of what
    is said there is not to them. When it is linked, months of old messages come in for a while. They get a
    new number and keep their hour, and are news to nobody."""
    base = Path(words["copy"]) / "messages.db"
    if not base.exists():
        return [], mark
    before = json.loads(mark) if mark.startswith("[") else [0, None]
    with closing(sqlite3.connect(f"file:{base}?mode=ro", uri=True)) as here:
        here.row_factory = sqlite3.Row
        now = list(here.execute("SELECT coalesce(max(n), 0), max(at) FROM messages").fetchone())
        new = here.execute(NEW, before).fetchall() if before[1] else []
    lines = []
    for chat in dict.fromkeys(row["chat"] for row in new):
        said = [row for row in new if row["chat"] == chat]
        mine = max((number for number, row in enumerate(said) if row["me"]), default=-1)
        if said := said[mine + 1 :]:  # what they answered, they saw
            what = " / ".join(told(row, words) for row in said[-6:])
            lines.append(f"{said[-1]['chat_name']}, {said[-1]['at'][11:16]}: {what} [chat {chat}]")
    return lines, json.dumps(now)


def told(row: sqlite3.Row, words: dict[str, str]) -> str:
    media = f"[{words.get(row['media'], row['media'])}, id {row['id']}]" if row["media"] else ""
    return " ".join(part for part in (media, " ".join(str(row["text"]).split())[:400]) if part)
