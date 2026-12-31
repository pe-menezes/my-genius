"""What there is to read in WhatsApp, for the assistant's computer: a small base with a search, and never what
opens the account. And what is new there, when it is theirs."""

from __future__ import annotations

import asyncio
import json
import shutil
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import mkdtemp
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
  coalesce(nullif(m.text, ''), nullif(m.media_caption, ''), nullif(m.reaction_emoji, ''),
    CASE WHEN m.media_type IS NULL THEN m.display_text END, ''),
  m.media_type, m.filename, m.msg_id, coalesce(nullif(m.reaction_to_id, ''), nullif(m.quoted_msg_id, ''))
FROM messages m LEFT JOIN chats c ON c.jid = m.chat_jid LEFT JOIN contacts p ON p.jid = m.sender_jid
WHERE m.deleted_at IS NULL AND m.revoked = 0
  AND (coalesce(m.reaction_to_id, '') = '' OR m.reaction_emoji <> '')
  AND coalesce(c.kind, 'dm') IN ('dm', 'group') AND (m.rowid > ? OR m.ts > ?)
ORDER BY m.rowid
"""
CHATS = """
SELECT jid, name, kind, last_message_ts, muted_until <> 0, archived FROM chats WHERE kind IN ('dm', 'group')
"""
READS = True  # what came is for the assistant to go and read, and here it is only told since when
PAUSE, LONG = 180, 600  # seconds with nobody writing, and the most that it waits while they write
FRESH = 2 * 24 * 3600  # seconds in which a message may still be changed or taken back
KEPT = 24 * 3600  # and in which a file that was brought to be read stays
TOOLS = [
    {
        "name": "whatsapp_file",
        "description": "Bring a photo, a voice note or a file of a WhatsApp message, to read it. It answers "
        "where it is, and it stays there for a day. For a voice note, `hear` it then. One that they want to "
        "keep, copy to the folder that the two of you share.",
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


def left(home: Path) -> bool:
    """They took it off the phone, or no phone took the code. With its files away, nothing can be told."""
    return (home / "session.db").exists() and not linked(home)


async def call(name: str, given: dict[str, Any], run: Any, copy: Path) -> str:
    """Each one in a place of its own, away from the files of the person: this is only to read."""
    (copy / "files").mkdir(exist_ok=True)
    apart = Path(mkdtemp(dir=copy / "files"))
    words = ("media", "download", "--chat", given["chat"], "--id", given["id"], "--output", str(apart))
    said = await run("--read-only", *words, wait=120)
    came = [one for one in apart.rglob("*") if one.is_file()]
    if len(came) != 1:
        return f"It did not come, so tell them that. What the program said: {said[-300:] or 'nothing'}"
    there = came[0].replace(apart / came[0].name)
    there.chmod(0o644)
    apart.chmod(0o755)
    return f"/shared/accounts/{copy.name}/{there.relative_to(copy)}"


def share(home: Path, copy: Path, zone: str) -> None:
    """One more copy of what is new. What was changed or taken back in the last days changes here too."""

    def stamp(at: float | None) -> str | None:
        return datetime.fromtimestamp(at, ZoneInfo(zone)).strftime("%Y-%m-%d %H:%M:%S") if at else None

    for old in (copy / "files").glob("*"):
        if time() - old.stat().st_mtime > KEPT:
            shutil.rmtree(old, ignore_errors=True)
    base = copy / "messages.db"
    # Nobody should see the first copy before it has its tables and its first messages.
    writing = base if base.exists() else copy / "messages.part"
    if writing != base:
        writing.unlink(missing_ok=True)
    account = sqlite3.connect(f"file:{home / 'wacli.db'}?mode=ro", uri=True, timeout=5)
    with closing(account) as there, closing(sqlite3.connect(writing)) as here, here:
        here.executescript(SCHEMA)
        last, limit = here.execute("SELECT coalesce(max(n), 0) FROM messages").fetchone()[0], time() - FRESH
        rows = there.execute(TAKE, (last, limit)).fetchall()
        here.execute("DELETE FROM messages WHERE at > ?", (stamp(limit),))
        put = "INSERT OR REPLACE INTO messages VALUES(?,?,?,?,?,?,?,?,?,?,?)"
        here.executemany(put, [(*row[:3], stamp(row[3]), *row[4:]) for row in rows])
        chats = [(*row[:3], stamp(row[3]), *row[4:]) for row in there.execute(CHATS)]
        here.executemany("INSERT OR REPLACE INTO chats VALUES(?,?,?,?,?,?)", chats)
    writing.chmod(0o644)
    if writing != base:
        writing.replace(base)


async def news(read: Read, mark: str, words: dict[str, str]) -> tuple[list[str], str]:
    """Only that something came, once they pause. To read it, to follow its threads and to know what matters
    is for who is told."""
    base = Path(words["copy"]) / "messages.db"
    if not base.exists():
        return [], mark
    return await asyncio.to_thread(came, base, mark, datetime.now(ZoneInfo(words["here"])))


def came(base: Path, mark: str, now: datetime) -> tuple[list[str], str]:
    """When the account is linked, years of old messages come in for a while, with new numbers and their old
    hours. What is from before the link is news to nobody, whenever it gets here."""

    def clock(ago: int) -> str:
        return f"{now - timedelta(seconds=ago):%Y-%m-%d %H:%M:%S}"

    there = base.with_name("linked")
    linked = there.read_text().strip() if there.exists() else clock(0)
    seen, since = json.loads(mark) if mark else (0, linked)
    if there.exists() and linked > since:  # it was linked again, and the numbers began again too
        seen, since = 0, linked
    with closing(sqlite3.connect(f"file:{base}?mode=ro", uri=True)) as here:
        top = here.execute("SELECT coalesce(max(n), 0) FROM messages").fetchone()[0]
        find = "SELECT min(at), max(at) FROM messages WHERE n > ? AND at > ?"
        first, last = here.execute(find, (seen, since)).fetchone()
    if first is None:
        return [], json.dumps([top, since])
    if last > clock(PAUSE) and first > clock(LONG):
        return [], json.dumps([seen, since])
    late = datetime.fromisoformat(min(last, clock(0))) - timedelta(minutes=10)  # some come out of order
    read = f"n {seen}" if seen else f"{since}, when it was linked"
    return [read], json.dumps([top, max(since, f"{late:%Y-%m-%d %H:%M:%S}")])
