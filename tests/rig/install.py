"""Exercise setup from tracked files in a fresh directory. All providers and credentials are fixtures."""

import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
TOKEN = "sk-ant-oat01-none-of-this-is-real"


def install(root: Path) -> None:
    project = f"mg-{uuid4().hex}"
    setup = ["bash", "deploy/setup.sh", project]
    env = root / "deploy" / f"{project}.env"
    compose = [
        "docker",
        "compose",
        "-p",
        project,
        "--env-file",
        str(env),
        "-f",
        "compose.yaml",
        "-f",
        "compose.override.yaml",
    ]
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
        with (root / "tests/rig/first.py").open() as probe:
            subprocess.run(
                [*compose, "exec", "-T", "genius", "python3", "-", code], cwd=cwd, stdin=probe, check=True
            )
        again = subprocess.run(setup, cwd=root, input="", text=True, capture_output=True)
        assert again.returncode and "Settings already exist" in again.stderr and env.read_text() == settings
        env.rename(env.with_suffix(".saved"))
        try:
            again = subprocess.run(setup, cwd=root, input="", text=True, capture_output=True)
            assert again.returncode and "already has volumes" in again.stderr and not env.exists()
        finally:
            env.with_suffix(".saved").rename(env)
        print("ok   existing settings and volumes protected")
    except Exception:
        if env.exists():
            subprocess.run([*compose, "logs", "--tail", "20"], cwd=cwd)
        raise
    finally:
        if env.exists():
            subprocess.run([*compose, "down", "-v", "--rmi", "local"], cwd=cwd, check=True)


def main() -> None:
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        tracked = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT).decode().split("\0")
        for name in filter(None, tracked):
            if name.startswith("deploy/") and name not in {"deploy/setup.sh", "deploy/compose.yaml"}:
                continue
            dest = root / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, dest, follow_symlinks=False)
        shutil.copyfile(root / "tests/rig/compose.override.yaml", root / "deploy/compose.override.yaml")
        install(root)


if __name__ == "__main__":
    main()
