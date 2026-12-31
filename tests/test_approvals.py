"""An approval needs a store and a way to show and execute the request. No socket or bot."""

import asyncio
import sqlite3
from pathlib import Path

import pytest

from genius.approvals import Approvals, Asked
from genius.rules import Verdict
from genius.settings import Settings, saved_settings
from genius.store import Store


@pytest.mark.parametrize("outcome", ["done", "doubt", "changed", "withdrawn", "no"])
def test_frozen_requests_have_one_owner_and_one_outcome(tmp_path: Path, outcome: str) -> None:
    store = Store(tmp_path / "db")
    store.bind("mail", "first")
    shown, marked, notified, executed = [], [], [], []

    async def show(row: sqlite3.Row) -> int:
        shown.append(row["text"])
        return 10

    async def mark(row: sqlite3.Row) -> None:
        marked.append(row["state"])

    async def notify(row: sqlite3.Row) -> None:
        assert store.ask_row(1)["request"] == "[]"
        notified.append(row["text"])

    def current(request: Asked) -> bool:
        return store.fact("link mail") == request["link"]

    async def send(row: sqlite3.Row, request: Asked) -> tuple[str, str]:
        executed.append(request["body"])
        if outcome == "doubt":
            raise TimeoutError("no reply")
        return "done", "sent"

    async def life() -> None:
        cards = Approvals(store, show, mark, notify, current, send)
        verdict = Verdict("ask", title="Send?", facts="to the team", text="draft", same="identical")
        request = {"host": "mail.test", "account": "mail", "link": "first", "tool": "send", "body": "frozen"}
        assert cards.hold(verdict, request) == cards.hold(verdict, request) == 1
        request["body"] = "different"
        await cards.drain()
        assert shown == ["draft"]
        row = store.ask_row(1)
        assert not await cards.decide(1, "wrong", 10, True)
        if outcome == "withdrawn":
            await cards.withdraw(1)
        elif outcome == "changed":
            store.bind("mail", "another")
            cards.retire()
        for _ in range(2):
            assert await cards.decide(1, row["mark"], 10, outcome != "no")
        await cards.drain()
        await cards.recover()
        await cards.drain()
        assert set(marked) == {outcome}
        assert store.ask_row(1)["request"] == "[]"
        assert executed == (["frozen"] if outcome in ("done", "doubt") else [])
        assert len(notified) == int(outcome in ("done", "doubt", "no"))
        assert len(store.unheard()) == len(notified)

    asyncio.run(life())


def test_setting_is_bounded_when_asked_approved_and_loaded(tmp_path: Path) -> None:
    store = Store(tmp_path / "db")
    person = {"models": ["alpha", "beta"], "model": "alpha"}
    words = {"settings": "Settings", "setting_model": "{before} to {after}", "setting_round_hours": "{after}"}
    changes = []

    async def show(_row: sqlite3.Row) -> int:
        return 123

    async def noop(_row: sqlite3.Row) -> None:
        pass

    async def moved() -> None:
        changes.append(person.copy())

    async def no_http(*_args):
        pytest.fail("a local setting tried to leave the service")

    async def life() -> None:
        approvals = Approvals(store, show, noop, noop, lambda item: True, no_http)
        settings = Settings(person, words, store, approvals, moved)
        for value in (True, 1.0, 9, "3", {}):
            with pytest.raises(ValueError):
                settings.ask("round_hours", value)

        pending = settings.ask("model", "beta")
        await approvals.drain()
        person["models"] = ["alpha"]
        assert await approvals.decide(pending, store.ask_row(pending)["mark"], 123, True)
        await approvals.drain()
        assert store.ask_row(pending)["state"] == "failed"
        assert person["model"] == "alpha" and not changes and not store.fact("settings")

        valid = settings.ask("round_hours", 2)
        await approvals.drain()
        assert await approvals.decide(valid, store.ask_row(valid)["mark"], 123, True)
        await approvals.drain()
        assert store.ask_row(valid)["state"] == "done"
        assert len(changes) == 1 and saved_settings(person, store) == {"round_hours": 2}

    asyncio.run(life())
    old = '{"model":"beta","round_hours":2,"unrelated":true}'
    store.fact("settings", old)
    assert saved_settings(person, store) == {"round_hours": 2}
    assert store.fact("settings") == old  # filtering at startup preserves the original preference
    person["models"] = ["alpha", "beta"]
    assert saved_settings(person, store) == {"model": "beta", "round_hours": 2}
