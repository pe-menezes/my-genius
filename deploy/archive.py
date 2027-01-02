"""Offline recovery and the nightly age archive. Needs Python 3.12+, git and age."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tomllib
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from genius.restore import prepare

FORMAT = 1
VOICE = re.compile(r"^\(voice: ([\w.-]+)\)$", re.M)
RESERVED = {"my-genius", "voice", "sites", "memory.bundle", "manifest.json", "run", "ca", "accounts"}


def folder(name: str) -> str:
    if not name or Path(name).name != name or name in RESERVED or name in ("..", "shared"):
        raise ValueError("invalid shared folder name")
    return name


def git(hub: Path, *words: str) -> str:
    command = ["git", "-c", f"safe.directory={hub}", "-c", "core.hooksPath=/dev/null", "-C", str(hub)]
    return subprocess.check_output([*command, *words], text=True).strip()


def references(hub: Path) -> list[str]:
    return git(hub, "for-each-ref", "--format=%(refname) %(objectname)").splitlines()


def memory(hub: Path, stage: Path) -> dict[str, Any]:
    """Record every ref, including the memory engine's private refs and an unborn HEAD."""
    if git(hub, "rev-parse", "--is-bare-repository") != "true":
        raise ValueError("expected a bare memory hub")
    head = git(hub, "symbolic-ref", "HEAD")
    refs = references(hub)
    if refs:
        git(hub, "bundle", "create", "-q", str(stage / "memory.bundle"), "--all")
    return {"head": head, "refs": refs}


def rebuild(stage: Path, manifest: dict[str, Any]) -> None:
    hub, bundle = stage / "my-genius/memory.git", stage / "memory.bundle"
    if bundle.is_file():
        git(stage, "clone", "-q", "--mirror", str(bundle), str(hub))
        git(hub, "config", "--remove-section", "remote.origin")
        bundle.unlink()
    elif manifest.get("refs") == []:
        git(stage, "init", "-q", "--bare", str(hub))
    elif not hub.is_dir():
        raise ValueError("missing memory")
    if manifest:
        git(hub, "symbolic-ref", "HEAD", manifest["head"])
        if references(hub) != manifest["refs"]:
            raise ValueError("the restored memory does not match the original refs")
    git(hub, "fsck", "--full", "--no-dangling")


def snapshot(source: str, target: str) -> None:
    original, copied = Path(source), Path(target)
    if original.suffix != ".db":
        shutil.copy2(original, copied)
        return
    with (
        closing(sqlite3.connect(f"{original.as_uri()}?mode=ro", uri=True)) as live,
        closing(sqlite3.connect(copied)) as staged,
    ):
        live.backup(staged)


def files_only(directory: str, names: list[str]) -> set[str]:
    skip = set()
    for name in names:
        item = Path(directory) / name
        if item.is_symlink():
            raise ValueError("the archive requires regular files, not symlinks")
        if item.is_socket() or name.endswith((".db-wal", ".db-shm", ".db-journal")):
            skip.add(name)
    return skip


def inputs(data: Path, files: str) -> set[Path]:
    """Read only the staged queue. Voice recordings that have been heard must stay out."""
    waiting: set[Path] = set()
    database = (data / "genius.db").resolve(strict=True)
    with closing(sqlite3.connect(database)) as db, db:
        prepare(db)
        documents = re.compile(rf"^\(file: ~/{re.escape(files)}/(.+)\)$", re.M)
        for (text,) in db.execute("SELECT text FROM inputs WHERE origin='person' AND taken=0"):
            waiting.update(Path("voice", name) for name in VOICE.findall(text))
            for name in documents.findall(text):
                if Path(name).is_absolute() or ".." in Path(name).parts:
                    raise ValueError("invalid pending file name")
                waiting.add(Path(files, name))
    return waiting


def pack(data: Path, shared: Path, work: Path) -> None:
    stage = work / "in"
    staged = stage / "my-genius"
    config = tomllib.loads((data / "person.toml").read_text())
    hub = Path(config.get("hub", data / "memory.git")).resolve(strict=True)

    def ignore(directory: str, names: list[str]) -> set[str]:
        skip = files_only(directory, names)
        return skip | {name for name in names if Path(directory, name) == hub}

    shutil.copytree(data, staged, copy_function=snapshot, ignore=ignore)
    if env := os.environ.get("GENIUS_ENV"):
        if (staged / "env").exists():
            raise ValueError("two environment files supplied")
        shutil.copyfile(env, staged / "env")
    files = folder(json.loads((shared / "names.json").read_text())["files"])
    if config.get("files", files) != files:
        raise ValueError("shared folder does not match the configuration")
    (stage / "voice").mkdir()
    for path in inputs(staged, files):
        if path.parts[0] == "voice":
            if (shared / path).is_symlink():
                raise ValueError("invalid voice file")
            shutil.copy2(shared / path, stage / path)
    layout = {"format": FORMAT, "files": files} | memory(hub, stage)
    for item in ("keys.json", "person.toml"):
        if (staged / item).read_bytes() != (data / item).read_bytes():
            raise ValueError("account settings changed during backup, retry")
    computer = os.getenv("GENIUS_COMPUTER_HOME")
    if computer:
        if files == ".computer":
            raise ValueError("the shared folder conflicts with local notes")
        layout["local_notes"] = True
    (stage / "manifest.json").write_text(json.dumps(layout))
    with tarfile.open(work / "copy.tar", "w") as archive:
        archive.add(stage, arcname=".")
        if computer:
            home = Path(computer)
            archive.add(home / "Genius", arcname=".computer/Genius", filter=note)
            state = home / ".genius"
            if state.is_symlink():
                raise ValueError("unexpected link to computer state")
            if (state / "waiting").exists():
                archive.add(state / "waiting", arcname=".computer/waiting", filter=shared_file)
        for name in [files, "sites"]:
            archive.add(shared / name, arcname=name, filter=shared_file)


def note(member: tarfile.TarInfo) -> tarfile.TarInfo | None:
    """Keep the working notes separate from the hub. Never activate a saved plugin or Git checkout."""
    parts = Path(member.name).parts
    if len(parts) > 2 and parts[2] in {".git", ".claude"}:
        return None
    return shared_file(member)


def shared_file(member: tarfile.TarInfo) -> tarfile.TarInfo | None:
    if member.isfile() or member.isdir():
        return member
    raise ValueError("the shared folders must contain regular files or directories")


def local_hub(config: Path) -> None:
    """An old absolute path must never send a restored service back to the live memory."""
    text = config.read_text()
    before = tomllib.loads(text)
    if "hub" in before:
        del before["hub"]
        changed = re.sub(r"(?m)^[ \t]*hub[ \t]*=.*$", "", text, count=1)
        if tomllib.loads(changed) != before:
            raise ValueError("could not relocate the Git hub")
        config.write_text(changed)


def shared_name(stage: Path, named: dict[str, Any]) -> str:
    """An installation may leave this name to its language, and an earlier archive has no manifest to say it.
    The folder is there all the same."""
    if "files" in named:
        return str(named["files"])
    found = [item.name for item in stage.iterdir() if item.is_dir() and item.name not in RESERVED]
    if len(found) != 1:
        raise ValueError("could not tell which one is the shared folder")
    return found[0]


def unpack(work: Path) -> Path:
    """The same checks run before encryption and on a real restore."""
    stage = work / "out"
    stage.mkdir(mode=0o700)
    with tarfile.open(work / "copy.tar") as archive:
        for member in archive:
            if not (member.isfile() or member.isdir()):
                raise ValueError("unexpected link or special file in the archive")
            archive.extract(member, stage, filter="data")
    stage.chmod(0o700)
    data = stage / "my-genius"
    config = data / "person.toml"
    local_hub(config)
    layout = stage / "manifest.json"
    manifest = json.loads(layout.read_text()) if layout.exists() else {}
    if manifest and manifest["format"] != FORMAT:
        raise ValueError("unknown backup format")
    files = folder(shared_name(stage, manifest or tomllib.loads(config.read_text())))
    if manifest.get("local_notes") and not (stage / ".computer/Genius").is_dir():
        raise ValueError("missing working notes")
    if not json.loads((data / "keys.json").read_text()):
        raise ValueError("the copy has no keys")
    for base in data.rglob("*.db"):
        with closing(sqlite3.connect(base)) as db:
            if db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                raise ValueError(f"invalid database: {base.name}")
    for path in inputs(data, files):
        if not (stage / path).is_file():
            raise ValueError("missing file for a pending message")
    rebuild(stage, manifest)
    shared = stage / "shared"
    shared.mkdir()
    (stage / "voice").mkdir(exist_ok=True)
    for name in (files, "voice", "sites"):
        if not (stage / name).is_dir():
            raise ValueError("missing shared folder")
        (stage / name).rename(shared / name)
    return stage


def backup(person: str, recipient: str, folder: Path) -> None:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", person):
        raise ValueError("provide an installation name")
    data = Path(os.environ.get("KEYS", f"/home/{person}-keys/my-genius")).resolve(strict=True)
    shared = Path(os.environ.get("SHARED", f"/srv/my-genius/{person}/shared")).resolve(strict=True)
    name = f"{person}-{datetime.now(UTC):%Y%m%dT%H%M%SZ}.tar.age"
    target = folder / name
    with TemporaryDirectory() as tmp, TemporaryDirectory(dir=folder) as private:
        work, part = Path(tmp), Path(private) / name
        pack(data, shared, work)
        unpack(work)
        subprocess.run(["age", "-r", recipient, "-o", part, work / "copy.tar"], check=True)
        if os.getuid() == 0 and os.getenv("GENIUS_COMPUTER_HOME"):
            # Keep a Docker bind mount readable by the operator who owns the private directory.
            owner = folder.stat()
            os.chown(part, owner.st_uid, owner.st_gid)
        os.link(part, target)  # publish only the complete ciphertext, never overwrite an earlier copy
    pattern = re.compile(rf"{person}-[0-9]{{8}}T[0-9]{{6}}Z\.tar\.age")
    copies = sorted(item for item in folder.iterdir() if pattern.fullmatch(item.name) and item.is_file())
    for old in [path for path in copies if path != target][:-6]:
        old.unlink()
    (data / "copied").touch()
    print(name, target.stat().st_size)


def restore(source: Path, identity: Path, target: Path) -> None:
    if target.exists() or target.is_symlink():
        raise FileExistsError("restore into a new directory")
    with TemporaryDirectory(dir=target.parent) as tmp:
        work = Path(tmp)
        subprocess.run(["age", "-d", "-i", identity, "-o", work / "copy.tar", source], check=True)
        staged = unpack(work)
        (staged / "my-genius" / "restored").touch()
        staged.rename(target)
    print("Restored to", target, "with a local memory hub. No services were started.")


def main() -> None:
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    keep = commands.add_parser("backup")
    keep.add_argument("person")
    keep.add_argument("recipient")
    keep.add_argument("folder", type=Path)
    recover = commands.add_parser("restore")
    recover.add_argument("archive", type=Path)
    recover.add_argument("--identity", type=Path, required=True)
    recover.add_argument("destination", type=Path)
    args = parser.parse_args()
    if args.command == "backup":
        backup(args.person, args.recipient, args.folder)
    else:
        restore(args.archive, args.identity, args.destination)


if __name__ == "__main__":
    main()
