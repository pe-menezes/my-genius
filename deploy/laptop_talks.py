#!/usr/bin/env python3
"""The conversations on a laptop, kept in the memory as the ones of the chat are.

Claude Code writes each conversation to a file. This reads what is new in the ones that were held in the
folder of the memory, and adds to the note of the day what the person said and how each turn ended. A turn
is taken once, when it is over: what is taken out of a note, to forget it, does not come back.

    laptop_talks.py ~/Genius ENGINE NAMES.json STATE.json [PLACE]
"""

from __future__ import annotations

import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from computer.talks import Talks

QUIET = 60  # seconds with nothing new, and the turn that is there is over
NOISE = re.compile(r"<(system-reminder|local-command-\w+|command-\w+|task-notification)>.*?</\1>", re.S)


def words(line: dict[str, Any]) -> str:
    """What was written to be read, and not what the tools and the hooks put there."""
    content = (line.get("message") or {}).get("content") or ""
    if isinstance(content, list):
        content = "\n".join(block.get("text", "") for block in content if block.get("type") == "text")
    return "" if line.get("isMeta") or line.get("isSidechain") else NOISE.sub("", content).strip()


def turns(lines: list[dict[str, Any]]) -> list[tuple[int, float, str, str]]:
    """Each thing the person said and the last thing it was answered, with the line where it begins."""
    found: list[tuple[int, float, str, str]] = []
    for number, line in enumerate(lines):
        if not (text := words(line)):
            continue
        if line.get("type") == "user":
            at = datetime.fromisoformat(line["timestamp"]).timestamp()
            found.append((number, at, text, ""))
        elif line.get("type") == "assistant" and found:
            found[-1] = (*found[-1][:3], text)
    return found


def main() -> int:
    memory, engine, names, state, place = [*sys.argv[1:], "laptop"][:5]
    talks = Talks(Path(memory), Path(names), Path(engine), place)
    kept = Path(state)
    begins = not kept.exists()
    seen: dict[str, int] = {} if begins else json.loads(kept.read_text())
    past = Path.home() / ".claude/projects" / re.sub(r"[^A-Za-z0-9]", "-", str(Path(memory).resolve()))
    new = 0
    for file in sorted(past.glob("*.jsonl"), key=lambda file: file.stat().st_mtime):
        lines = [json.loads(raw) for raw in file.read_text(encoding="utf-8").splitlines() if raw[:1] == "{"]
        said = turns(lines)
        if said and time.time() - file.stat().st_mtime < QUIET:
            lines = lines[: said[-1][0]]  # the last one may still be going on
            said.pop()
        for number, at, theirs, answer in said:
            if number >= seen.get(file.name, 0) and not begins:  # what was there before this is the past
                talks.add("them", theirs, at)
                talks.add("me", answer, at)
                new += 1
        seen[file.name] = len(lines)
    kept.write_text(json.dumps(seen))
    print(new)
    return 0 if new else 3  # 3: there is nothing to send


if __name__ == "__main__":
    sys.exit(main())
