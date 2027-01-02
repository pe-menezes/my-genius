"""What runs away from the service meets an older Python. The formatter and the linter have to know which."""

import ast
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CAUGHT = "try:\n    print()\nexcept (OSError, ValueError):\n    raise\n"
MATCH = "match 1:\n    case _:\n        pass\n"
EXCEPT = "try:\n    print()\nexcept OSError, ValueError:\n    raise\n"


@pytest.mark.parametrize(
    ("name", "minor"),
    [
        ("computer/talks.py", 9),  # `deploy/laptop.sh` takes it to a Mac, beside the next one
        ("deploy/laptop/said.py", 9),
        ("deploy/archive.py", 12),  # whoever installs or recovers a copy runs these on the host
        ("genius/restore.py", 12),
        ("genius/schema.py", 12),
        ("tests/rig/drive.py", 12),
        ("tests/rig/install.py", 12),
        ("tests/rig/ears.py", 13),  # in the computer
    ],
)
def test_the_tools_keep_to_the_python_of_each_place(name: str, minor: int) -> None:
    def ruff(command: str, text: str) -> str:
        line = [sys.executable, "-m", "ruff", command, "--no-cache", "--stdin-filename", ROOT / name, "-"]
        return subprocess.run(line, cwd=ROOT, input=text, capture_output=True, text=True).stdout

    assert "invalid-syntax" in ruff("check", MATCH if minor < 10 else EXCEPT)
    formatted = ruff("format", f"{(ROOT / name).read_text()}\n\n{CAUGHT}")
    assert formatted.endswith(CAUGHT)
    ast.parse(formatted, feature_version=(3, minor))
