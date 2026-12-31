"""Exercise setup from tracked files in a fresh directory. All providers and credentials are fixtures."""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
TOKEN = "sk-ant-oat01-none-of-this-is-real"


def project_command(name: str) -> list[str]:
    return [
        "docker",
        "compose",
        "-p",
        name,
        "--env-file",
        f"{name}.env",
        "-f",
        "compose.yaml",
        "-f",
        "compose.override.yaml",
    ]


def check_chat(root: Path, project: str, code: str, stage: str) -> None:
    with (root / "tests/rig/first.py").open() as probe:
        subprocess.run(
            [*project_command(project), "exec", "-T", "genius", "python3", "-", code, stage],
            cwd=root / "deploy",
            stdin=probe,
            check=True,
        )


def recover(root: Path, original: str, code: str) -> None:
    project = f"mg-{uuid4().hex}"
    before, after = project_command(original), project_command(project)
    cwd = root / "deploy"

    def run(*args: str) -> None:
        subprocess.run(args, cwd=cwd, check=True)

    seal = root / "sealed"
    seal.mkdir()
    run(
        *before,
        "exec",
        "-T",
        "computer",
        "sh",
        "-ec",
        "echo remembered > Genius/Memory.md; echo document > Files/doc",
    )
    run(*before, "stop", "-t", "2")
    subprocess.run(["age-keygen", "-o", "identity"], cwd=cwd, check=True, capture_output=True)
    recipient = subprocess.check_output(["age-keygen", "-y", "identity"], cwd=cwd, text=True).strip()
    run("bash", "volumes.sh", "backup", original, str(seal), recipient)
    (archive,) = seal.glob("*.age")
    run(sys.executable, "-I", "archive.py", "restore", str(archive), "--identity", "identity", "new")
    try:
        run("bash", "volumes.sh", "load", project, "new")
        assert not subprocess.check_output([*after, "ps", "-q"], cwd=cwd).strip()
        run(*after, "up", "--build", "-d")
        check_chat(root, project, code, "restored")
        run(
            *after,
            "exec",
            "-T",
            "computer",
            "sh",
            "-ec",
            """test "$(cat Genius/Memory.md)" = remembered
            test "$(cat Files/doc)" = document
            echo changed > Genius/Memory.md
            echo edited > Files/doc""",
        )
        print("ok   sealed copy, separate volumes, pairing preserved, local memory and shared file restored")
    finally:
        if (cwd / f"{project}.env").exists():
            run(*after, "down", "-t", "2", "-v", "--rmi", "local")
    run(*before, "start", "--wait")
    check_chat(root, original, code, "original")
    run(
        *before,
        "exec",
        "-T",
        "computer",
        "sh",
        "-ec",
        'test "$(cat Genius/Memory.md)" = remembered && test "$(cat Files/doc)" = document',
    )
    print("ok   original notes and documents were unchanged")


def install(root: Path) -> None:
    project = f"mg-{uuid4().hex}"
    setup = ["bash", "deploy/setup.sh", project]
    env = root / "deploy" / f"{project}.env"
    compose = project_command(project)
    cwd = root / "deploy"
    # An existing shell setting must not silently replace the project's keys or mounts.
    shell = os.environ | {"FILES": "unrelated", "TELEGRAM_TOKEN": "other", "CLAUDE_CODE_OAUTH_TOKEN": "other"}
    for value in ("invalid\n", "en\nBad/Zone\n", "en\nUTC\n../data\n", "pt-BR\nUTC\nGenius\n"):
        invalid = subprocess.run(setup, input=value, cwd=root, text=True, capture_output=True)
        assert invalid.returncode and invalid.stderr.strip() and not env.exists()
    try:
        result = subprocess.run(
            setup,
            input=f"\n\n\n000:fake\n{TOKEN}\n",
            env=shell,
            cwd=root,
            text=True,
            stdout=subprocess.PIPE,
            check=True,
        )
        code = result.stdout.strip().splitlines()[-1]
        assert len(code) == 16 and TOKEN not in result.stdout
        settings = env.read_text()
        assert env.stat().st_mode & 0o077 == 0
        assert TOKEN not in settings and "000:fake" in settings and "genius-model-" in settings
        check_chat(root, project, code, "fresh")
        again = subprocess.run(setup, cwd=root, input="", text=True, capture_output=True)
        assert again.returncode and "Settings already exist" in again.stderr and env.read_text() == settings
        env.rename(env.with_suffix(".saved"))
        try:
            again = subprocess.run(setup, cwd=root, input="", text=True, capture_output=True)
            assert again.returncode and "already has volumes" in again.stderr and not env.exists()
        finally:
            env.with_suffix(".saved").rename(env)
        print("ok   existing settings and volumes protected")
        if "--recover" in sys.argv:
            recover(root, project, code)
    except Exception:
        if env.exists():
            subprocess.run([*compose, "logs", "--tail", "20"], cwd=cwd)
        raise
    finally:
        if env.exists():
            subprocess.run([*compose, "down", "-t", "2", "-v", "--rmi", "local"], cwd=cwd, check=True)


def main() -> None:
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        tracked = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT).decode().split("\0")
        for name in filter(None, tracked):
            dest = root / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, dest, follow_symlinks=False)
        shutil.copyfile(root / "tests/rig/compose.override.yaml", root / "deploy/compose.override.yaml")
        install(root)


if __name__ == "__main__":
    main()
