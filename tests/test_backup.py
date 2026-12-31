"""The nightly copy. Only the round trip with age needs a real key, generated for the test."""

import asyncio
import json
import os
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest

from genius.keys import Keys
from genius.rules import Rules
from genius.store import Store
from tests.test_genius import MAIL, House

ROOT = Path(__file__).parent.parent
AGE = """#!/usr/bin/env python3
import sys
from pathlib import Path
if sys.argv[2] == "broken":
    Path(sys.argv[4]).write_bytes(b"half")
    sys.exit("no room")
Path(sys.argv[4]).write_bytes(Path(sys.argv[5]).read_bytes()[::-1])
"""


@pytest.fixture
def home(tmp_path: Path) -> Path:
    for folder in ("keys", "shared/Sol", "shared/sites", "shared/run", "bin", "copies", "tmp", "notes"):
        (tmp_path / folder).mkdir(parents=True)
    (tmp_path / "bin/age").write_text(AGE)
    (tmp_path / "bin/age").chmod(0o755)
    Keys(tmp_path / "keys/keys.json").put("model", ("model.test",), "made-up")
    (tmp_path / "keys/person.toml").write_text(f'hub = "{tmp_path / "hub.git"}"\n')
    (tmp_path / "shared/names.json").write_text(json.dumps({"files": "Sol"}))
    (tmp_path / "shared/Sol/proposta.txt").write_text("R$ 9.800")
    store = Store(tmp_path / "keys/genius.db")
    store.fact("owner", "42")
    store.db.close()
    (tmp_path / "notes/Sol.md").write_text("Caio does not eat pork.")
    git = ["git", "-c", "user.name=x", "-c", "user.email=x@example.com", "-C", str(tmp_path / "notes")]
    for words in (["init", "-q"], ["add", "."], ["commit", "-qm", "x"]):
        subprocess.run([*git, *words], check=True)
    subprocess.run(["git", "clone", "-q", "--bare", tmp_path / "notes", tmp_path / "hub.git"], check=True)
    return tmp_path


def copied(home: Path, recipient: str = "age1x") -> subprocess.CompletedProcess[str]:
    env = os.environ | {"PATH": f"{home / 'bin'}:{os.environ['PATH']}", "TMPDIR": str(home / "tmp")}
    env |= {"KEYS": str(home / "keys"), "SHARED": str(home / "shared")}
    line = ["bash", ROOT / "deploy/backup.sh", "caio", recipient, home / "copies"]
    return subprocess.run(line, env=env, capture_output=True, text=True)


def test_the_copy_has_everything_and_it_opens(home: Path) -> None:
    for day in range(10, 20):
        (home / f"copies/caio-200012{day}T074000Z.tar.age").write_text("old")
    made = copied(home)
    assert made.returncode == 0, made.stderr
    *old, sealed = sorted((home / "copies").iterdir())
    assert [path.name[5:13] for path in old] == [f"200012{day}" for day in range(14, 20)]  # with it, a week
    assert made.stdout.startswith(sealed.name) and not list((home / "tmp").iterdir())
    assert (home / "keys/copied").exists()
    (home / "back.tar").write_bytes(sealed.read_bytes()[::-1])
    back = home / "back"
    shutil.unpack_archive(home / "back.tar", back, filter="data")
    with sqlite3.connect(back / "my-genius/genius.db") as base:
        assert base.execute("SELECT value FROM facts").fetchone() == ("42",)
    assert "model" in (back / "my-genius/keys.json").read_text()
    assert (back / "Sol/proposta.txt").read_text() == "R$ 9.800"
    subprocess.run(["git", "clone", "-q", back / "memory.bundle", back / "notes"], check=True)
    assert "pork" in (back / "notes/Sol.md").read_text()


def test_a_program_that_is_writing_is_copied_whole(home: Path) -> None:
    there = home / "keys/programs/whatsapp"
    there.mkdir(parents=True)
    (there / "LOCK").write_text("pid=1")
    busy = sqlite3.connect(there / "wacli.db", isolation_level=None)  # and it stays open
    busy.execute("PRAGMA journal_mode=WAL")
    busy.execute("CREATE TABLE messages(text)")
    busy.execute("INSERT INTO messages VALUES('oi')")
    assert copied(home).returncode == 0
    (sealed,) = (home / "copies").iterdir()
    (home / "back.tar").write_bytes(sealed.read_bytes()[::-1])
    shutil.unpack_archive(home / "back.tar", home / "back", filter="data")
    back = home / "back/my-genius/programs/whatsapp"
    assert {path.name for path in back.iterdir()} - {"._LOCK", "._wacli.db"} == {"LOCK", "wacli.db"}
    with sqlite3.connect(back / "wacli.db") as base:
        assert base.execute("SELECT text FROM messages").fetchone() == ("oi",)
    busy.close()


@pytest.mark.parametrize("missing", ["hub.git", "keys/genius.db", "shared/Sol", "shared/names.json", ""])
def test_with_a_part_missing_there_is_no_copy(home: Path, missing: str) -> None:
    if missing:
        (home / missing).rename(home / "away")
    made = copied(home, "age1x" if missing else "broken")
    assert made.returncode != 0 and made.stderr
    assert not list((home / "copies").iterdir()) and not list((home / "tmp").iterdir())
    assert not (home / "keys/copied").exists()


@pytest.mark.parametrize("real", [False, True], ids=["test-envelope", "age"])
def test_a_restored_copy_cannot_approve_again(home: Path, real: bool) -> None:
    recipient = "age1x"
    key = home / "private"
    if real:
        if not shutil.which("age") or not shutil.which("age-keygen"):
            pytest.skip("install age to exercise encryption and decryption")
        (home / "bin/age").unlink()
        subprocess.run(["age-keygen", "-o", key], check=True, capture_output=True)
        recipient = subprocess.check_output(["age-keygen", "-y", key], text=True).strip()
    (home / "mail").mkdir()
    (home / "mail/connector.toml").write_text(MAIL)
    rules = Rules.load(home)

    async def go() -> None:
        live = House(home / "keys", rules)
        await live.open()
        await live.ask()
        await live.ask({"to": "second@example.org"})
        live.store.settle(2, "yes")  # a different request was already under way at backup time
        live.store.fact("news whatsapp", "123")
        made = await asyncio.to_thread(copied, home, recipient)
        assert made.returncode == 0, made.stderr
        assert live.store.ask_row(1)["state"] == "waiting"
        await live.tap("yes", card=0)
        assert len(live.world.got) == 1
        (sealed,) = (home / "copies").iterdir()
        archive = home / "restored.tar"
        if real:
            subprocess.run(["age", "-d", "-i", key, "-o", archive, sealed], check=True)
        else:
            archive.write_bytes(sealed.read_bytes()[::-1])
        shutil.unpack_archive(archive, home / "back", filter="data")

        other = House(home / "back/my-genius", rules)
        other.world, other.chat.sent = live.world, live.chat.sent.copy()
        await other.open()
        assert other.store.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert other.store.fact("news whatsapp") == "123"
        await other.door.recover()
        await other.tap("yes", card=0)
        await other.tap("yes", card=1)
        assert len(other.world.got) == 1
        assert [other.store.ask_row(n)["state"] for n in (1, 2)] == ["restored", "doubt"]
        assert not other.store.waiting() and not other.store.cut()
        await other.door.recover()
        assert len(other.told) == 2 and all("before" in text for text in other.told)
        assert all("example.com" not in text and "example.org" not in text for text in other.told)
        await other.ask({"to": "new@example.org"})
        await other.tap("yes")
        assert len(other.world.got) == 2 and b"new@example.org" in other.world.got[-1]

    asyncio.run(go())


def test_the_explicit_restore_step_for_manual_copies_is_repeatable(home: Path) -> None:
    db = home / "manual.db"
    source = Store(home / "keys/genius.db")
    number = source.ask("title", "facts", "text", [{"body": "payload"}], "id")
    source.shown(number, 10)
    mark = source.ask_row(number)["mark"]
    with sqlite3.connect(db) as target:
        source.db.backup(target)
    for _ in range(2):
        subprocess.run(["python3", "-I", ROOT / "genius/restore.py", db], check=True)
        back = Store(db)
        assert back.decide(number, mark, 10, True, 86400) is None
        assert back.ask_row(number)["state"] == "restored"
        back.db.close()
    assert source.ask_row(number)["mark"] == mark and source.ask_row(number)["state"] == "waiting"
