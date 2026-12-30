"""The conversation, kept in the memory: one note a day with what they said and what reached them.

It is what makes the assistant one on every computer of the person. The notes travel, so what was said in
the chat is there when they open the folder on their laptop, and a new conversation here begins knowing
the last one. To forget something said is to take it out of a note, like anything else in the memory.
"""

from __future__ import annotations

import json
import re
import sys
import time
from contextlib import suppress
from pathlib import Path

NAMES = {
    "talks": "Talks",
    "them": "Them",
    "me": "Me",
    "hidden": "(it looked like a password, and was not kept)",
    "forgot": "(they asked to forget something, and it is forgotten)",
}
WORD = r"\b(?:senha|password|passcode|contraseña|pin|cvv)\b[^\n.!?]{0,40}?"
PASSWORD = re.compile(  # `senha: x`, `a senha é x1`, and `a senha é x.`, but not `a senha é um perigo`
    rf"({WORD}[:=]\s*)\S+|({WORD}\b(?:é|is|es)\s+)(?:\S*\d\S*|\S+(?=\s*(?:[.,;!?]|$)))", re.I | re.M
)


class Talks:
    def __init__(self, memory: Path, names: Path, engine: Path, place: str = "") -> None:
        self.memory, self.names, self.engine = memory, names, engine
        self.place = f" {place}" if place else ""  # each computer writes in a note of its own

    def forgot(self, at: float | None = None) -> None:
        """What they said to have something forgotten says what it was."""
        self.add("them", self._words()["forgot"], at)

    def add(self, who: str, text: str, at: float | None = None) -> None:
        """One more thing said, by `them` or by `me`. With no memory there is nowhere to keep it."""
        if not self.memory.is_dir() or not text.strip():
            return
        words, note = self._words(), self._note(at)
        said = self._clean(text.strip(), words["hidden"])
        try:
            note.parent.mkdir(exist_ok=True)
            new = "" if note.exists() else f"# {note.stem}\n"
            with note.open("a", encoding="utf-8") as file:
                file.write(f"{new}\n{time.strftime('%H:%M', time.localtime(at))} {words[who]}: {said}\n")
        except OSError as error:  # a full disk is not a reason to leave them with no answer
            print(f"not kept in the talks: {type(error).__name__}", flush=True)

    def has(self, place: str, at: float) -> bool:
        with suppress(OSError):
            return place in self._note(at).read_text(encoding="utf-8")
        return False

    def fill(self, place: str, text: str, at: float) -> None:
        """What was still to be known when it was said goes after the name of its place. Nothing leaves the
        note: when a word does, the memory stops the assistant to ask if it was to forget something."""
        with suppress(OSError):
            note, said = self._note(at), f"{place}: {self._clean(text, self._words()['hidden'])}"
            now = note.read_text(encoding="utf-8")
            note.write_text(
                re.sub(rf"{re.escape(place)}$", lambda _: said, now, flags=re.M), encoding="utf-8"
            )

    def _note(self, at: float | None) -> Path:
        day = time.strftime("%Y-%m-%d", time.localtime(at)) + self.place
        return self.memory / self._words()["talks"] / f"{day}.md"

    def last(self, size: int = 8000) -> str:
        """The end of what was said, today and in the days before, as far as it fits."""
        text = ""
        notes = (self.memory / self._words()["talks"]).glob("????-??-??*.md")
        for note in sorted(notes, key=lambda note: (note.name[:10], note.stat().st_mtime), reverse=True)[:7]:
            text = note.read_text(encoding="utf-8") + (f"\n{text}" if text else "")
            if len(text) > size:
                break
        return text if len(text) <= size else text[text.find("\n", len(text) - size) + 1 :]

    def _words(self) -> dict[str, str]:
        with suppress(OSError, ValueError):
            given: dict[str, str] = json.loads(self.names.read_text(encoding="utf-8"))
            return NAMES | given
        return NAMES

    def _clean(self, text: str, hidden: str) -> str:
        """No password in the memory. The engine knows how a key, a card and such look, and a note with one
        would not travel."""
        text = PASSWORD.sub(lambda found: (found[1] or found[2]) + hidden, text)
        if not (scripts := self.engine / "scripts").is_dir():
            return text
        if str(scripts) not in sys.path:
            sys.path.insert(0, str(scripts))
        from juntar import linhas_com_segredo  # type: ignore[import-not-found,unused-ignore]

        secret = {line.decode("utf-8", "replace") for line in linhas_com_segredo(text.encode())}
        return "\n".join(hidden if line in secret else line for line in text.splitlines())
