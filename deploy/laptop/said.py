#!/usr/bin/env python3
"""What is said to the assistant on a laptop goes into its memory when it is said, as it does in the chat.

`deploy/laptop.sh` puts this folder inside the one of the memory, where Claude Code takes it for a plugin and
calls it in the conversations held there: when one begins, when they write and when a turn ends. Nothing here
decides what is to be forgotten. By then it is in the memory, and the assistant takes it out, because it is
the one that knows what they were talking about.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from computer.talks import Talks
else:
    from talks import Talks  # the laptop installer puts computer/talks.py beside this file

NAMES = (
    Path(__file__).resolve().parent / "names.json"
)  # with where the engine is, and what to call this place
OTHERS = re.compile(r"<(system-reminder|task-notification|agent-message)\b.*?</\1>", re.S)  # nobody said it
KNOW = (  # what `computer/HOUSE.md` tells it in the chat
    "What the two of you say here is in the memory too, in `{talks}/`, day by day, with what was said in the "
    "chat. It writes itself. It tells what was said and when, and how things are now is in the other notes. "
    "To forget something is to take it out of there too, and to leave the rest as it is. What they wrote to "
    "ask for it goes out whole, or later it seems to be about what was left: put “{forgot}” in its place. In "
    "the answer, do not repeat what it was."
)


def main() -> None:
    came, given = json.load(sys.stdin), json.loads(NAMES.read_text(encoding="utf-8"))
    talks = Talks(NAMES.parents[3], NAMES, Path(given["engine"]), given["place"])
    if (what := came["hook_event_name"]) == "SessionStart":
        print(KNOW.format(**given))
    elif what == "UserPromptSubmit":
        talks.add("them", OTHERS.sub("", came["prompt"]))
    elif not came.get("stop_hook_active"):  # the next times it only settles things with the memory
        talks.add("me", came.get("last_assistant_message") or "")


if __name__ == "__main__":
    main()
