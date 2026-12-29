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
from dataclasses import dataclass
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


@dataclass
class Turn:
    """What the person said and the last thing it was answered, with the line where it begins."""

    number: int
    at: float
    theirs: str
    answer: str = ""
    forgot: bool = False


def forgets(line: dict[str, Any]) -> bool:
    content = (line.get("message") or {}).get("content") or ""
    return any(
        block.get("type") == "tool_use" and block["name"].endswith("memory_forget")
        for block in (content if isinstance(content, list) else [])
    )


def turns(lines: list[dict[str, Any]]) -> list[Turn]:
    found: list[Turn] = []
    for number, line in enumerate(lines):
        text = words(line)
        if line.get("type") == "user" and text:
            at = datetime.fromisoformat(line["timestamp"].replace("Z", "+00:00")).timestamp()
            found.append(Turn(number, at, text))
        elif line.get("type") == "assistant" and found:
            found[-1].answer = text or found[-1].answer
            found[-1].forgot = found[-1].forgot or forgets(line)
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
            lines = lines[: said[-1].number]  # the last one may still be going on
            said.pop()
        since = len(lines) if begins else seen.get(file.name, 0)  # what was there before this is the past
        fresh = [turn for turn in said if turn.number >= since]
        for number, turn in enumerate(fresh):
            if turn.forgot:
                talks.forgot(turn.at)
            elif not any(later.forgot for later in fresh[number:]):  # it may be what they had forgotten
                talks.add("them", turn.theirs, turn.at)
                talks.add("me", turn.answer, turn.at)
        new += len(fresh)
        seen[file.name] = len(lines)
    kept.write_text(json.dumps(seen))
    print(new)
    return 0 if new else 3  # 3: there is nothing to send


if __name__ == "__main__":
    sys.exit(main())
