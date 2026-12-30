"""The folder on their Mac: nothing is left of a try that failed, and the notes are not touched by it."""

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
WAY = "Host notes\n  HostName example.com\n  User ana-notes\n"
FAKE = {
    "ssh": 'echo "ssh $*" >> "$CALLS"; [ -z "$SHUT" ] || { echo "only the notes" >&2; exit 1; }',
    "launchctl": 'echo "launchctl $1" >> "$CALLS"',
    "rclone": 'echo "by $RCLONE_SFTP_SSH" >> "$CALLS"; [ -z "$STOPS" ] || { echo "no way"; exit 7; }',
}
pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="it is for a Mac")


class Mac:
    def __init__(self, home: Path) -> None:
        self.home, self.calls = home / "home", home / "calls"
        self.way, self.folder = self.home / ".way/ssh/config", self.home / "Files"
        self.agent = self.home / "Library/LaunchAgents/my-genius.files.Files.plist"
        for made in (".way/ssh", ".way/bin", "Library/LaunchAgents", "Notes", "../bin"):
            (self.home / made).mkdir(parents=True)
        self.way.write_text(WAY)
        (self.home / ".way/bin/gate.conf").write_text("engine=/engine\n")
        (self.home / "names.json").write_text("{}")
        for name, body in FAKE.items():
            (home / "bin" / name).write_text(f"#!/bin/bash\n{body}\n")
            (home / "bin" / name).chmod(0o755)
        self.env = {"HOME": str(self.home), "CALLS": str(self.calls), "PATH": f"{home}/bin:/usr/bin:/bin"}
        self.env["PYTHONDONTWRITEBYTECODE"] = "1"

    def run(self, what: str, **given: str) -> subprocess.CompletedProcess[str]:
        self.calls.write_text("")
        line = ["bash", str(ROOT / "deploy/laptop.sh"), what, str(self.folder), str(self.way)]
        return subprocess.run(line, env=self.env | given, capture_output=True, text=True, check=False)

    def there(self) -> dict[str, bytes]:
        """All but the log, that says what went wrong."""
        files = [p for p in self.home.rglob("*") if p.is_file() and p.name != "log"]
        return {str(p.relative_to(self.home)): p.read_bytes() for p in files}

    def with_memory(self) -> dict[str, str]:
        home = self.home
        return {"MEMORY": f"{home}/Notes", "WAY": f"{home}/.way", "NAMES": f"{home}/names.json"}


@pytest.fixture
def mac(tmp_path: Path) -> Mac:
    return Mac(tmp_path)


@pytest.mark.parametrize("memory", [False, True])
@pytest.mark.parametrize("fails", [{"SHUT": "yes"}, {"STOPS": "yes"}])
def test_a_first_try_that_fails_leaves_nothing(mac: Mac, fails: dict[str, str], memory: bool) -> None:
    before = mac.there()
    done = mac.run("on", **fails, **(mac.with_memory() if memory else {}))
    assert done.returncode == 1 and mac.there() == before and not mac.folder.exists()
    assert not (mac.home / ".local/state/my-genius/Files").exists()
    assert "bootstrap" not in mac.calls.read_text()
    assert ("only the notes" if "SHUT" in fails else "no way") in done.stdout + done.stderr


def test_it_takes_no_file_of_theirs_when_it_undoes(mac: Mac) -> None:
    mac.folder.mkdir()
    (mac.folder / "cake.pdf").write_text("cake")
    gone = mac.home / ".local/state/my-genius/Files/gone/then/old.pdf"  # from another time that it was on
    gone.parent.mkdir(parents=True)
    gone.write_text("old")
    before = mac.there()
    done = mac.run("on", STOPS="yes")
    assert mac.there() == before and done.returncode == 1


def test_the_folder_alone_does_not_touch_the_way_of_the_notes(mac: Mac) -> None:
    assert mac.run("on").returncode == 0 and mac.agent.exists() and mac.way.read_text() == WAY
    assert "ControlMaster=auto" in mac.calls.read_text() and not (mac.home / "Notes/.claude").exists()
    assert mac.run("off").returncode == 0 and not mac.agent.exists() and mac.folder.is_dir()


def test_with_the_memory_the_notes_go_by_the_same_way(mac: Mac) -> None:
    for _ in range(2):
        assert mac.run("on", **mac.with_memory()).returncode == 0
    asked = [line.strip() for line in mac.way.read_text().removeprefix(WAY).splitlines()[1:-1]]
    assert asked[0] == "ControlMaster=auto" and f"-o {' -o '.join(asked)} notes" in mac.calls.read_text()
    assert (mac.home / "Notes/.claude/skills/my-genius/names.json").exists()
    assert mac.run("off").returncode == 0 and mac.way.read_text() == WAY
    assert not (mac.home / "Notes/.claude/skills/my-genius").exists()


def test_one_that_was_on_stays_on(mac: Mac) -> None:
    assert mac.run("on", **mac.with_memory()).returncode == 0
    before = mac.there()
    for fails in ({"SHUT": "yes"}, {"STOPS": "yes"}):
        assert mac.run("on", **fails, **mac.with_memory()).returncode == 1
        assert mac.there() == before
        calls = mac.calls.read_text()
        assert "bootout" not in calls or calls.rindex("bootstrap") > calls.rindex("bootout")
