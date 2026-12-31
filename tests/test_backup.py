"""The copy of every night: it opens, it has everything, and when it cannot there is none and it says so. What
seals it is a program that only turns the letters around, because the real one may not be here."""

import json
import os
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest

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
    (tmp_path / "keys/keys.json").write_text('[{"name": "model"}]')
    (tmp_path / "keys/person.toml").write_text(f'hub = "{tmp_path / "hub.git"}"\n')
    (tmp_path / "shared/names.json").write_text(json.dumps({"files": "Sol"}))
    (tmp_path / "shared/Sol/proposta.txt").write_text("R$ 9.800")
    with sqlite3.connect(tmp_path / "keys/genius.db") as base:
        base.execute("CREATE TABLE facts(name, value)")
        base.execute("INSERT INTO facts VALUES('owner', '42')")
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
        (home / f"copies/caio-202612{day}T074000Z.tar.age").write_text("old")
    made = copied(home)
    assert made.returncode == 0, made.stderr
    *old, sealed = sorted((home / "copies").iterdir())
    assert [path.name[5:13] for path in old] == [f"202612{day}" for day in range(14, 20)]  # with it, a week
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
