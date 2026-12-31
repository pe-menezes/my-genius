"""What the person may change of the Genius by asking, and how things stand.

It changes only with their yes on a card, holds from the next message, stays after a restart, and never goes
beyond what whoever keeps this server allows.
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from typing import Any

from genius.approvals import Approvals
from genius.rules import Verdict
from genius.store import Store

MODELS = ["claude-opus-5-6", "claude-sonnet-5-6", "claude-fable-5-2"]


def said(value: Any) -> str:
    """`Opus 5.6` for `claude-opus-5-6`."""
    model = re.fullmatch(r"claude-([a-z]+)-(\d+)-(\d+)", str(value))
    return f"{model[1].title()} {model[2]}.{model[3]}" if model else str(value)


class Settings:
    def __init__(
        self,
        person: dict[str, Any],
        words: dict[str, Any],
        store: Store,
        approvals: Approvals,
        moved: Callable[[], Awaitable[None]],
    ) -> None:
        self.person, self.words, self.store, self.approvals, self.moved = (
            person,
            words,
            store,
            approvals,
            moved,
        )
        approvals.own = self.do

    @property
    def may(self) -> dict[str, list[Any]]:
        """What may change, and to what."""
        return {"model": self.person.get("models", MODELS), "round_hours": [0, 1, 2, 3, 4, 6, 8, 12]}

    def now(self) -> dict[str, Any]:
        return {
            "model": self.person.get("model", MODELS[0]),
            "round_hours": self.person.get("round_hours", 3),
        }

    def ask(self, name: str, value: Any) -> int:
        if value not in self.may.get(name, ()):
            raise ValueError(f"{name} may only be one of these: {self.may.get(name)}")
        facts = self.words[f"setting_{name}"].format(before=said(self.now()[name]), after=said(value))
        verdict = Verdict("ask", self.words["settings"], facts, same=json.dumps(["settings", name, value]))
        return self.approvals.hold_own(verdict, {name: value})

    async def do(self, change: dict[str, Any]) -> str:
        kept = json.loads(self.store.fact("settings") or "{}") | change
        self.store.fact("settings", json.dumps(kept))
        self.person |= change
        await self.moved()
        return "it holds from their next message"
