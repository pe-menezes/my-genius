"""What the person may change of the Genius by asking, and how things stand.

It changes only with their yes on a card, holds from the next message, stays after a restart, and never goes
beyond what whoever keeps this server allows.
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from typing import Any, TypeGuard

from genius.approvals import Approvals, Change
from genius.rules import Verdict
from genius.store import Store

MODELS = ["claude-opus-5-6", "claude-sonnet-5-6", "claude-fable-5-2"]


def choices(person: dict[str, Any]) -> dict[str, list[str | int]]:
    models = person.get("models", MODELS)
    if not isinstance(models, list) or not all(isinstance(item, str) and item for item in models):
        raise ValueError("models must be a list of model names")
    return {"model": models, "round_hours": [0, 1, 2, 3, 4, 6, 8, 12]}


def allowed(value: object, person: dict[str, Any], name: str) -> TypeGuard[str | int]:
    # In Python, True and 1.0 also compare equal to the integer 1.
    return type(value) in (str, int) and value in choices(person).get(name, ())


def saved_settings(person: dict[str, Any], store: Store) -> Change:
    """Only apply chat preferences still permitted by the current installation."""
    saved = json.loads(store.fact("settings") or "{}")
    if not isinstance(saved, dict):
        raise ValueError("invalid saved settings")
    return {name: value for name, value in saved.items() if allowed(value, person, name)}


def said(value: object) -> str:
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
    def may(self) -> dict[str, list[str | int]]:
        return choices(self.person)

    def now(self) -> Change:
        return {
            "model": self.person.get("model", MODELS[0]),
            "round_hours": self.person.get("round_hours", 3),
        }

    def ask(self, name: str, value: object) -> int:
        if not allowed(value, self.person, name):
            raise ValueError(f"{name} may only be one of these: {self.may.get(name)}")
        facts = self.words[f"setting_{name}"].format(before=said(self.now()[name]), after=said(value))
        verdict = Verdict("ask", self.words["settings"], facts, same=json.dumps(["settings", name, value]))
        return self.approvals.hold_own(verdict, {name: value})

    async def do(self, change: Change) -> tuple[str, str]:
        if len(change) != 1 or not all(allowed(value, self.person, name) for name, value in change.items()):
            return "failed", "that setting is no longer allowed"
        kept = json.loads(self.store.fact("settings") or "{}") | change
        self.store.fact("settings", json.dumps(kept))
        self.person |= change
        await self.moved()
        return "done", "it holds from their next message"
