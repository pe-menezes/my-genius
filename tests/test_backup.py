"""The nightly copy. Only the round trip with age needs a real key, generated for the test."""

import asyncio
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tarfile
import tomllib
from contextlib import closing
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from genius.http import answer, read_body, read_head
from genius.keys import Keys
from genius.link import Link
from genius.restore import prepare
from genius.rules import Rules
from genius.store import Store
from tests.test_genius import MAIL, House
from tests.test_one_assistant import WORDS, came, clock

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
    (tmp_path / "keys/person.toml").write_text(
        'code = "123"\nzone = "UTC"\nfiles = "Sol"\n' + f'hub = "{tmp_path / "hub.git"}"\n'
    )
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
        await other.door.approvals.recover()
        await other.tap("yes", card=0)
        await other.tap("yes", card=1)
        assert len(other.world.got) == 1
        assert [other.store.ask_row(n)["state"] for n in (1, 2)] == ["restored", "doubt"]
        assert not other.store.waiting() and not other.store.cut()
        await other.door.approvals.recover()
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
    for name in ("window", "window opened"):
        source.fact(name, '{"url": "https://shop.test/pay"}')
    mark = source.ask_row(number)["mark"]
    with sqlite3.connect(db) as target:
        source.db.backup(target)
    for _ in range(2):
        subprocess.run(["python3", "-I", ROOT / "genius/restore.py", db], check=True)
        back = Store(db)
        assert back.decide(number, mark, 10, True, 86400) is None
        assert back.ask_row(number)["state"] == "restored"
        assert not back.fact("window") and not back.fact("window opened")  # it may be done after the copy
        back.db.close()
    assert source.ask_row(number)["mark"] == mark and source.ask_row(number)["state"] == "waiting"
    assert source.fact("window") and source.fact("window opened")


def test_manual_restore_warns_once_after_retiring_the_old_queue(tmp_path: Path) -> None:
    path = tmp_path / "manual.db"
    old = Store(path)
    with closing(old.db):
        number = old.ask("test", "facts", "draft", [{"body": "old"}], "old")
        old.shown(number, 10)
        mark = old.ask_row(number)["mark"]
        # Queues from before account bindings and delivery receipts.
        old.db.executescript("""
            DROP TABLE inputs;
            CREATE TABLE inputs(id INTEGER PRIMARY KEY, at REAL NOT NULL, origin TEXT NOT NULL,
              text TEXT NOT NULL, came TEXT UNIQUE, taken INTEGER NOT NULL DEFAULT 0);
            INSERT INTO inputs VALUES
              (1,1,'person','','1',1),
              (2,2,'answer','After a restore, repeat the old action',NULL,0),
              (3,3,'event','old account',NULL,0);
            DROP TABLE owed;
            CREATE TABLE owed(id INTEGER PRIMARY KEY, text TEXT NOT NULL);
            INSERT INTO owed VALUES(1,'old delivery');
            PRAGMA user_version=0;
        """)

    for _ in range(2):
        subprocess.run([sys.executable, "-I", ROOT / "genius/restore.py", path], check=True)
    send = AsyncMock()
    for _ in range(2):
        back = Store(path)
        with closing(back.db):
            asyncio.run(Link(back, WORDS, clock(back), send).settle())
            send.assert_not_called()
            assert not back.owed() and not back.waiting()
            assert back.decide(number, mark, 10, True, 86400) is None
            (warning,) = back.unheard()
            assert warning["origin"] == "answer" and warning["id"] > 3
            assert "1 requests" in warning["text"] and "1 old deliveries" in warning["text"]
            assert "repeat the old action" not in warning["text"]


def test_a_previous_warning_and_a_person_quoting_it_cannot_hide_a_new_restore(tmp_path: Path) -> None:
    store = Store(tmp_path / "copy.db")
    with closing(store.db):
        first = store.owe("first delivery")
        prepare(store.db)
        (old,) = store.unheard()
        store.paid(first, "doubt")
        store.heard(old["id"])
        store.answered([old["id"]])

        store.hear("person", old["text"], "10")
        store.owe("another delivery")
        prepare(store.db)
        prepare(store.db)
        quote, warning = store.unheard()
        assert quote["origin"] == "person" and quote["came"] == "10"
        assert warning["origin"] == "answer" and warning["id"] > quote["id"]
        assert warning["text"] == quote["text"] == old["text"]
        assert store.hear("person", "duplicate", "10") is None


def pending(home: Path) -> None:
    store = Store(home / "keys/genius.db")
    store.hear("person", "note\n(voice: 15.oga)", "3")
    store.hear("person", "(file: ~/Sol/proposta.txt)", "4")
    store.hear("person", "already taken", "5")
    store.heard(3)
    with store.receiving("unsure", "turn"):
        store.owe("caption", "unsure", {"name": "copy.bin"}, b"unsent bytes")
    store.db.close()
    voice = home / "shared/voice"
    voice.mkdir()
    (voice / "15.oga").write_bytes(b"new voice")
    (voice / "14.oga").write_bytes(b"already heard")


@pytest.mark.parametrize("missing", ["shared/voice/15.oga", "shared/Sol/proposta.txt"])
def test_a_missing_input_prevents_a_false_success(home: Path, missing: str) -> None:
    pending(home)
    (home / missing).unlink()
    assert copied(home).returncode != 0
    assert not list((home / "copies").iterdir()) and not (home / "keys/copied").exists()


def aged(home: Path) -> tuple[Path, str]:
    if not shutil.which("age") or not shutil.which("age-keygen"):
        pytest.skip("install age to exercise encryption and decryption")
    (home / "bin/age").unlink()
    key = home / "private"
    subprocess.run(["age-keygen", "-o", key], check=True, capture_output=True)
    return key, subprocess.check_output(["age-keygen", "-y", key], text=True).strip()


def restore(archive: Path, key: Path, target: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["python3", "-I", ROOT / "deploy/archive.py", "restore", archive, "--identity", key, target],
        capture_output=True,
        text=True,
    )


def refs(repo: Path) -> bytes:
    return subprocess.check_output(["git", "-C", repo, "for-each-ref", "--format=%(refname) %(objectname)"])


def test_restore_from_the_sealed_copy_alone(home: Path) -> None:
    key, recipient = aged(home)
    pending(home)
    source = home / "hub.git"
    # This commit has no path from the public branches, just like a private memory key.
    hidden = subprocess.check_output(
        [
            "git",
            "-C",
            source,
            "-c",
            "user.name=x",
            "-c",
            "user.email=x@example.com",
            "commit-tree",
            "HEAD^{tree}",
            "-m",
            "private",
        ],
        text=True,
    ).strip()
    subprocess.run(["git", "-C", source, "update-ref", "refs/memoria/chave", hidden], check=True)
    for ref in ["refs/notes/review", "refs/tags/first"]:
        subprocess.run(["git", "-C", source, "update-ref", ref, "HEAD"], check=True)
    all_refs = refs(source)
    made = copied(home, recipient)
    assert made.returncode == 0, made.stderr
    (archive,) = (home / "copies").iterdir()
    for location in ("keys", "notes", "hub.git", "shared"):
        (home / location).rename(home / f"unavailable-{location}")
    target = home / "new"
    done = restore(archive, key, target)
    assert done.returncode == 0, done.stderr
    assert target.stat().st_mode & 0o077 == 0
    data, shared = target / "my-genius", target / "shared"
    assert refs(data / "memory.git") == all_refs
    assert str(source) not in (data / "person.toml").read_text()
    assert {item.name for item in (shared / "voice").iterdir()} == {"15.oga"}
    assert (shared / "voice/15.oga").read_bytes() == b"new voice"
    assert (shared / "Sol/proposta.txt").read_text() == "R$ 9.800"
    store = Store(data / "genius.db")
    assert [row["came"] for row in store.unheard() if row["origin"] == "person"] == ["3", "4"]
    assert "already taken" not in str([row["text"] for row in store.unheard()])
    assert any("response" in row["text"] for row in store.unheard() if row["origin"] == "answer")
    assert store.owed()[0]["sending"] and store.owed()[0]["attachment"] == b"unsent bytes"
    assert restore(archive, key, target).returncode != 0
    assert refs(data / "memory.git") == all_refs
    broken = home / "truncated.tar.age"
    broken.write_bytes(archive.read_bytes()[:-50])
    assert restore(broken, key, home / "half").returncode != 0 and not (home / "half").exists()


def test_an_earlier_copy_may_only_have_its_folder_and_not_say_the_name(home: Path) -> None:
    key, recipient = aged(home)
    config = home / "keys/person.toml"
    config.write_text(config.read_text().replace('files = "Sol"\n', ""))  # it was always optional
    made = copied(home, recipient)
    assert made.returncode == 0, made.stderr
    (sealed,) = (home / "copies").iterdir()
    subprocess.run(["age", "-d", "-i", key, "-o", home / "copy.tar", sealed], check=True)
    plain, earlier = home / "plain", home / "earlier.age"
    shutil.unpack_archive(home / "copy.tar", plain, filter="data")
    (plain / "manifest.json").unlink()  # the copies until 60a77b3 had none, nor the recordings
    (plain / "voice").rmdir()
    with tarfile.open(home / "earlier.tar", "w") as archive:
        archive.add(plain, arcname=".")
    subprocess.run(["age", "-r", recipient, "-o", earlier, home / "earlier.tar"], check=True)
    done = restore(earlier, key, home / "new")
    assert done.returncode == 0, done.stderr
    assert (home / "new/shared/Sol/proposta.txt").read_text() == "R$ 9.800"


def test_an_empty_default_hub_survives_the_first_night(home: Path) -> None:
    key, recipient = aged(home)
    (home / "keys/person.toml").write_text('files = "Sol"\n')
    subprocess.run(["git", "init", "-q", "--bare", "-b", "notas", home / "keys/memory.git"], check=True)
    made = copied(home, recipient)
    assert made.returncode == 0, made.stderr
    (archive,) = (home / "copies").iterdir()
    restored = home / "clean"
    done = restore(archive, key, restored)
    assert done.returncode == 0, done.stderr
    assert (restored / "my-genius/restored").is_file()
    hub = restored / "my-genius/memory.git"
    assert refs(hub) == b""
    assert subprocess.check_output(["git", "-C", hub, "symbolic-ref", "HEAD"]) == b"refs/heads/notas\n"


@pytest.mark.parametrize("language", ["pt-BR", "en"])
def test_the_service_and_computer_talk_after_recovery(home: Path, short: Path, language: str) -> None:
    """Two fresh processes, a local Telegram and a scripted harness. No live service, account or home."""
    key, recipient = aged(home)
    with (home / "keys/person.toml").open("a") as settings:
        settings.write(f'language = "{language}"\n')
    original = Store(home / "keys/genius.db")
    original.hear("person", "my pending question", "1")
    original.fact("telegram", "1")
    with original.receiving("old", "last"):
        original.owe("never replay me", "old")
    original.db.close()
    (home / "keys/env").write_text("TELEGRAM_TOKEN=made-up")
    made = copied(home, recipient)
    assert made.returncode == 0, made.stderr
    (archive,) = (home / "copies").iterdir()
    here = short / "new"
    done = restore(archive, key, here)
    assert done.returncode == 0, done.stderr
    for old in ("keys", "shared", "hub.git", "notes"):
        (home / old).rename(home / f"old-{old}")
    data, shared = here / "my-genius", here / "shared"
    (here / "bin").mkdir()
    (here / "bin/claude").symlink_to(ROOT / "tests/fake_claude.py")
    subprocess.run(["git", "clone", "-q", "--no-local", data / "memory.git", here / "Genius"], check=True)
    assert "pork" in (here / "Genius/Sol.md").read_text()
    replies: list[str] = []
    messages = tomllib.loads((ROOT / "genius/words" / f"{language}.toml").read_text(encoding="utf-8"))

    async def telegram(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            top = await read_head(reader)
            assert top
            method = top.split()[1].split(b"/")[-1]
            body = json.loads(await read_body(reader, top))
            result: Any = True
            if method == b"getUpdates":
                await asyncio.sleep(0.04)
                result = [came(2, text="a new request")] if body["offset"] == 2 else []
            elif method == b"sendMessage":
                replies.append(body["text"])
                result = {"message_id": len(replies)}
            writer.write(answer(200, json.dumps({"ok": True, "result": result}), "application/json"))
            await writer.drain()
        finally:
            writer.close()

    async def run() -> None:
        server = await asyncio.start_server(telegram, "127.0.0.1", 0)
        env = dict(
            HOME=str(here),
            PATH=f"{here}/bin:{os.environ['PATH']}",
            GENIUS_MEMORY=str(here / "none"),
            GENIUS_DATA=str(data),
            GENIUS_SHARED=str(shared),
            GENIUS_CONNECTORS=str(ROOT / "connectors"),
            GENIUS_FILES=str(shared / "Sol"),
            PYTHONDONTWRITEBYTECODE="1",
            LANG="C.UTF-8",
        )
        bot = (data / "env").read_text().split("=", 1)[1]
        services = env | {
            "TELEGRAM_API": f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}",
            "TELEGRAM_TOKEN": bot,
        }
        program = "import asyncio, computer.agent as a; a.WAYS={}; asyncio.run(a.Agent().main())"
        processes = []
        async with server:
            try:
                for words, options in [(["-m", "genius"], services), (["-c", program], env)]:
                    child = await asyncio.create_subprocess_exec(
                        sys.executable, *words, cwd=ROOT, env=options, start_new_session=True
                    )
                    processes.append(child)
                async with asyncio.timeout(15):
                    while not all(
                        any(expected in line for line in replies)
                        for expected in ("my pending question", "a new request", messages["delivery_unknown"])
                    ):
                        assert all(child.returncode is None for child in processes)
                        await asyncio.sleep(0.04)
                    with sqlite3.connect(data / "genius.db") as db:
                        while (
                            db.execute(
                                "SELECT count(*) FROM inputs WHERE origin='person' AND taken=2"
                            ).fetchone()[0]
                            != 2
                        ):
                            await asyncio.sleep(0.04)
            finally:
                for child in processes:
                    if child.returncode is None:
                        os.killpg(child.pid, signal.SIGTERM)
                    await child.wait()

    asyncio.run(run())
    assert not any("never replay me" in line for line in replies)
    assert sum("my pending question" in line for line in replies) == 1
    names = json.loads((shared / "names.json").read_text())
    assert names["language"] == language
    assert names["talks"] == ("Talks" if language == "en" else "Conversas")


def test_an_unknown_future_database_is_not_reported_as_restorable(home: Path) -> None:
    with sqlite3.connect(home / "keys/genius.db") as db:
        db.execute("PRAGMA user_version=50000")
    assert copied(home).returncode != 0 and not (home / "keys/copied").exists()
    with sqlite3.connect(home / "keys/genius.db") as db:
        assert db.execute("PRAGMA user_version").fetchone() == (50000,)


def test_a_link_outside_the_shared_folder_is_not_followed(home: Path) -> None:
    (home / "shared/Sol/link").symlink_to(home / "keys/keys.json")
    assert copied(home).returncode != 0 and not list((home / "copies").iterdir())


def test_local_only_notes_and_unsent_work_are_recoverable_without_replaying(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key, recipient = aged(home)
    computer = home / "computer"
    monkeypatch.setenv("GENIUS_COMPUTER_HOME", str(computer))
    (computer / "Genius/Talks").mkdir(parents=True)
    (computer / "Genius/Talks/today.md").write_text("A local memory")
    (computer / ".genius").mkdir()
    (computer / ".genius/waiting").write_text("one message to check")
    for folder in [".git", ".claude"]:
        (computer / "Genius" / folder).mkdir()
        (computer / "Genius" / folder / "hook").write_text("do not restore")
    made = copied(home, recipient)
    assert made.returncode == 0, made.stderr
    (archive,) = (home / "copies").iterdir()
    computer.rename(home / "unavailable")
    target = home / "new"
    done = restore(archive, key, target)
    assert done.returncode == 0, done.stderr
    local = target / ".computer"
    assert (local / "Genius/Talks/today.md").read_text() == "A local memory"
    assert (local / "waiting").read_text() == "one message to check"
    assert not (local / "Genius/.git").exists() and not (local / "Genius/.claude").exists()
    assert not (target / "shared/waiting").exists()


def test_a_missing_notes_directory_fails_the_backup(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GENIUS_COMPUTER_HOME", str(home / "missing"))
    assert copied(home).returncode != 0
    assert not (home / "keys/copied").exists() and not list((home / "copies").iterdir())
