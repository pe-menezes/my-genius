"""A new language changes what people read, without changing the action or its authority."""

import asyncio
import tomllib
from pathlib import Path
from string import Formatter
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from genius.rules import Rules
from genius.store import Store
from genius.window import Window
from tests.test_connectors import CALENDAR, GMAIL, ROOT
from tests.test_genius import call


def fields(path: Path):
    def shape(value):
        if isinstance(value, dict):
            return {name: shape(text) for name, text in value.items()}
        assert value.strip()
        return {name for _, name, _, _ in Formatter().parse(value) if name is not None}

    return shape(tomllib.loads(path.read_text(encoding="utf-8")))


def test_languages_keep_the_same_fields_for_every_card_and_page() -> None:
    for folder in [ROOT / "genius", *(p.parent for p in (ROOT / "connectors").glob("*/connector.toml"))]:
        source = fields(folder / "words/pt-BR.toml")
        assert fields(folder / "words/en.toml") == source, folder


@pytest.mark.parametrize(
    ("host", "method", "path", "body", "expected"),
    [
        (GMAIL, "POST", "/mcp/v1", call("send_message", {"to": ["a@example.test"], "body": "hello"}), "ask"),
        (GMAIL, "POST", "/mcp/v1", call("create_draft"), "pass"),
        (CALENDAR, "POST", "/mcp/v1", call("delete_event", {"eventId": "e"}), "ask"),
        ("api.github.com", "PUT", "/repos/org/repo/pulls/5/merge", b'{"sha":"a"}', "ask"),
    ],
)
def test_words_do_not_choose_policy(host, method, path, body, expected) -> None:
    pt, en = [
        Rules.load(ROOT / "connectors", language=lang).judge(host, method, path, body)
        for lang in ("pt-BR", "en")
    ]
    assert (pt.act, pt.body, pt.given, pt.tool) == (expected, en.body, en.given, en.tool)
    assert en.act == expected
    if expected == "ask":
        assert pt.title != en.title and en.title


def test_browser_receives_the_language_of_this_installation(tmp_path: Path, monkeypatch) -> None:
    sites = SimpleNamespace(open=lambda state: state)
    clock = SimpleNamespace(zone="UTC", store=Store(tmp_path / "db"))
    window = Window(tmp_path, "", sites, clock, AsyncMock(), "Open", "en")
    hand = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(window, "_hand", hand)
    assert asyncio.run(window.open("", 1024, 768)) == ""
    assert hand.await_args.args[0]["language"] == "en"
