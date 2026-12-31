"""The public record and the assistant report the result of the same attempt."""

import sqlite3
import time
from pathlib import Path

import pytest

from genius.link import Link
from genius.settings import Settings
from genius.tools import Tools
from tests.test_connectors import GMAIL
from tests.test_genius import ASKED, OTHER, REFUSED, SENT, WORDS, call, http, rpc
from tests.test_page import Desk, at_the_desk


def tools(desk: Desk) -> Tools:
    clock = desk.page.clock
    link = Link(desk.store, WORDS, clock, desk.chat.say)
    settings = Settings({}, WORDS, desk.store, desk.door.approvals, desk.changed)
    return Tools(
        clock,
        desk.chat.files,
        desk.door.approvals,
        link,
        desk.changed,
        desk.accounts.programs,
        desk.window,
        desk.accounts,
        settings,
    )


def gmail(desk: Desk) -> None:
    desk.door.reroute[GMAIL] = desk.door.reroute["mail.test"]
    desk.fake = desk.keys.put("gmail", (GMAIL,), "draft-key")
    desk.door.changed("gmail", set())


@pytest.mark.parametrize(
    ("answers", "expected"),
    [
        ([rpc(SENT)], "done"),
        ([http(b"no", 403)], "failed"),
        ([rpc(REFUSED)], "failed"),
        ([rpc({"isError": True})], "failed"),
        ([rpc(SENT, call=9)], "doubt"),
        ([rpc(SENT, 502)], "doubt"),
        ([rpc({})], "doubt"),
        ([rpc({"structuredContent": None})], "doubt"),
        ([rpc({"content": []})], "doubt"),
        ([rpc(SENT, 202)], "doubt"),
        ([rpc({"content": [{"text": "partial"}], "isError": True})], "failed"),
        ([b""], "doubt"),
        ([rpc(OTHER)], "asked"),
        ([rpc(ASKED), rpc(REFUSED)], "failed"),
        ([rpc(ASKED), b""], "doubt"),
        ([b"HTTP/1.1 103 Early Hints\r\n\r\n" + rpc(SENT)], "done"),
        ([rpc(SENT)[:-1]], "doubt"),
    ],
)
def test_a_free_action_needs_confirmation_from_the_account(
    tmp_path: Path, answers: list[bytes], expected: str
) -> None:
    async def life(desk: Desk) -> None:
        gmail(desk)
        desk.world.answers = answers.copy()
        await desk.post(GMAIL, call("create_draft", {"body": "private draft"}), "/mcp/v1")
        assert len(desk.world.got) == len(answers)
        page = await desk.see("/me/record")
        assert ("Feito sem perguntar" in page) == (expected == "done")
        assert WORDS["pages"][f"automatic_{expected}"] in page
        ((_, line),) = tools(desk).record(1)
        assert f"by itself, {expected}" in line and "create_draft" in line
        assert "private draft" not in page + line and "draft-key" not in page + line
        assert desk.store.wrote("gmail", 0) == (expected == "done")

    at_the_desk(tmp_path, life)


def test_an_old_success_status_does_not_prove_that_a_tool_succeeded(tmp_path: Path) -> None:
    with sqlite3.connect(tmp_path / "genius.db") as db:
        db.execute(
            "CREATE TABLE door(at REAL,host TEXT,method TEXT,path TEXT,what TEXT,status INTEGER,keys TEXT)"
        )
        db.execute("INSERT INTO door VALUES(?, 'a', 'call', 'write', 'passed', 200, 'mail')", (time.time(),))

    async def life(desk: Desk) -> None:
        assert "Feito sem perguntar" not in await desk.see("/me/record")
        assert "doubt" in tools(desk).record(1)[0][1]
        assert not desk.store.wrote("mail", 0)

    at_the_desk(tmp_path, life)
