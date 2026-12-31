"""One atomic checkpoint for the computer's turn and its unacknowledged messages."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from uuid import uuid4


class Delivery:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.turn = uuid4().hex
        self.pending: list[dict[str, Any]] = []
        self.taken: list[int] = []
        self.background: list[str] = []
        self.falls: int | None = None
        # Earlier computers kept the fall count and the numbers in two files.
        old = path.with_name("taken")
        if path.exists():
            saved = json.loads(path.read_text() or "0")
            if isinstance(saved, dict):
                self.turn, self.falls = saved["turn"], saved["falls"]
                self.pending, self.taken = saved["pending"], saved["taken"]
                self.background = saved.get("background", [])
                old.unlink(missing_ok=True)
                return
            self.falls = int(saved)
        if old.exists():
            if self.falls is not None:
                self.taken = json.loads(old.read_text())
                self.save()
            old.unlink()

    def add(self, message: dict[str, Any]) -> None:
        self.pending.append(message | {"receipt": uuid4().hex, "turn": self.turn})

    def finish(self, event: dict[str, Any], asked: bool, waited: float | None, resumed: set[str]) -> None:
        self.add(
            {
                "type": "turn",
                "origin": "person" if asked else "event",
                "waited": waited,
                "cost": event["cost"],
                "answered": self.taken if event["well"] else [],
                "resumed": sorted(resumed) if event["well"] else [],
            }
        )
        self.turn, self.taken = uuid4().hex, []

    def abandon(self) -> None:
        """An interrupted turn can never be completed by an unrelated answer."""
        if self.taken or self.background:
            self.add({"type": "abandon"})
        self.turn, self.taken, self.background = uuid4().hex, [], []
        self.falls = None

    def acknowledge(self, receipt: str) -> dict[str, Any] | None:
        for index, message in enumerate(self.pending):
            if message["receipt"] == receipt:
                del self.pending[index]
                self.save()
                return message
        return None

    def save(self) -> None:
        if self.falls is None and not self.taken and not self.pending:
            self.path.unlink(missing_ok=True)
            return
        state = {
            "turn": self.turn,
            "falls": self.falls,
            "pending": self.pending,
            "taken": self.taken,
            "background": self.background,
        }
        part = self.path.with_suffix(".part")
        with part.open("w", encoding="utf-8") as file:
            os.fchmod(file.fileno(), 0o600)
            json.dump(state, file, ensure_ascii=False)
            file.flush()
            os.fsync(file.fileno())
        part.replace(self.path)
