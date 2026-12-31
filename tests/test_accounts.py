"""A new credential can belong to an old account. A new sign-in may belong to somebody else."""

import asyncio
import json
import threading
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from genius import news
from genius.door import Door
from genius.keys import Keys
from genius.store import Store
from tests.test_connectors import GMAIL
from tests.test_genius import ANA, call, http, rpc
from tests.test_page import Desk, at_the_desk


def begin(desk: Desk) -> str:
    url = desk.accounts.sign_in("gmail")
    return parse_qs(urlsplit(url).query)["state"][0]


def token(value: str) -> BytesIO:
    return BytesIO(json.dumps({"access_token": value, "refresh_token": "next"}).encode())


async def sign_in(desk: Desk, patch: pytest.MonkeyPatch, value: str, *reads: str) -> str:
    desk.door.reroute[GMAIL] = desk.door.reroute["mail.test"]
    patch.setattr("urllib.request.urlopen", lambda *a, **kw: token(value))
    tools = [{"name": name, "annotations": {"readOnlyHint": True}} for name in reads]
    desk.world.answers = [rpc({"tools": tools}, call=1)]
    assert await desk.accounts.back_from(begin(desk), "code") == "gmail"
    assert f"Bearer {value}\r\n".encode() in desk.world.got[-1]
    key = desk.keys.named("gmail")
    assert key
    return key.fake


async def write(desk: Desk, fake: str, tool: str = "send_message") -> None:
    got = await desk.send(GMAIL, "POST", "/mcp/v1", f"Authorization: Bearer {fake}", call(tool, ANA))
    assert b"Held as request" in got


def test_replacing_an_account_ends_its_cards_and_starts_its_own_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def life(desk: Desk) -> None:
        first = await sign_in(desk, monkeypatch, "first", "find")
        await write(desk, first)
        await desk.quiet()
        desk.store.keep({"news gmail": "34", "looked gmail": "1", "down gmail": "2", "why gmail": "old"})
        desk.store.keep({"news calendar": "27", "owed gmail": '{"n":9,"since":"yesterday","next":7}'})
        second = await sign_in(desk, monkeypatch, "second")
        assert first != second
        assert not desk.store.waiting()
        assert desk.door.rules.looks["gmail"] == set()
        assert not json.loads(desk.store.fact("looks gmail") or "[]")
        for name in ("news", "looked", "down", "why"):
            assert not desk.store.fact(f"{name} gmail")
        assert desk.store.fact("news calendar") == "27"
        before = desk.store.fact("owed gmail") or "{}"
        assert json.loads(before) == {"n": 9}
        _, owed = news.unread(before, "today", 10)
        desk.store.fact("owed gmail", owed)
        news.read(desk.store, "gmail", 9)
        assert desk.store.fact("owed gmail") == owed

        await desk.tap("yes")
        assert len(desk.world.got) == 2  # only the two lists of tools
        await write(desk, second)
        await desk.quiet()
        await desk.tap("yes")
        assert len(desk.world.got) == 3 and b"Bearer second\r\n" in desk.world.got[-1]

    at_the_desk(tmp_path, life)


def test_a_failed_sign_in_never_replaces_the_working_key_or_its_permissions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def life(desk: Desk) -> None:
        await sign_in(desk, monkeypatch, "first", "find")
        before = desk.keys.path.read_bytes()
        monkeypatch.setattr("urllib.request.urlopen", lambda *a, **kw: token("second"))
        for response in (
            http(b"{}", 401),
            rpc({"tools": []}, call=99),
            http(b'{"id":1,"error":{}}'),
            rpc({"tools": [], "isError": True}, call=1),
            rpc({"tools": [{"name": ""}]}, call=1),
        ):
            desk.world.answers = [response]
            state = begin(desk)
            assert "said=wrong" in await desk.see(f"/connectors/google/callback?state={state}&code=1")
            assert desk.keys.path.read_bytes() == before and desk.changes == 1
            assert desk.door.rules.looks["gmail"] == {"find"}
            with pytest.raises(ValueError):
                await desk.accounts.back_from(state, "code")

    at_the_desk(tmp_path, life)


def test_a_success_status_alone_is_not_proof_that_a_pasted_key_works(tmp_path: Path) -> None:
    async def life(desk: Desk) -> None:
        desk.world.answers = [http(b'{"login":"first"}')]
        assert not await desk.accounts.key("github", "original")
        before = desk.keys.path.read_bytes()
        for body in (
            b'{"message":"Bad credentials"}',
            b'{"login":""}',
            b'{"login":"x","error":"denied"}',
            b'{"login":"x","isError":true}',
        ):
            desk.world.answers = [http(body)]
            assert await desk.accounts.key("github", "replacement")
            assert desk.keys.path.read_bytes() == before and desk.changes == 1

    at_the_desk(tmp_path, life)


def test_unlink_wins_over_a_pasted_key_still_being_tried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def life(desk: Desk) -> None:
        desk.world.answers = [http(b'{"login":"a"}'), http(b'{"login":"b"}')]
        assert not await desk.accounts.key("github", "first")
        before = desk.keys.path.read_bytes()
        dial = desk.door._dial
        trying, go = asyncio.Event(), asyncio.Event()

        async def wait(*args: Any) -> Any:
            trying.set()
            await go.wait()
            return await dial(*args)

        monkeypatch.setattr(desk.door, "_dial", wait)
        link = asyncio.create_task(desk.accounts.key("github", "second"))
        await trying.wait()
        assert desk.keys.path.read_bytes() == before
        assert desk.keys.named("github") == Keys(desk.keys.path).named("github")
        await desk.accounts.unlink("github")
        go.set()
        assert await link
        assert desk.keys.named("github") is None and Keys(desk.keys.path).named("github") is None

    at_the_desk(tmp_path, life)


def test_an_approval_is_checked_again_just_before_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def life(desk: Desk) -> None:
        first = await sign_in(desk, monkeypatch, "first")
        await write(desk, first)
        await desk.quiet()
        dial = desk.door._dial
        opening, go = asyncio.Event(), asyncio.Event()

        async def wait(*args: Any) -> Any:
            stream = await dial(*args)
            opening.set()
            await go.wait()
            return stream

        monkeypatch.setattr(desk.door, "_dial", wait)
        tap = asyncio.create_task(desk.tap("yes"))
        await opening.wait()
        state = begin(desk)
        await desk.accounts.unlink("gmail")
        go.set()
        await tap
        assert len(desk.world.got) == 1 and desk.store.ask_row(1)["state"] == "failed"
        with pytest.raises(ValueError):
            await desk.accounts.back_from(state, "code")

    at_the_desk(tmp_path, life)


def test_renewal_keeps_a_card_valid_but_cannot_bring_an_account_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def life(desk: Desk) -> None:
        first = await sign_in(desk, monkeypatch, "first")
        await write(desk, first)
        await desk.quiet()
        key = desk.keys.named("gmail")
        assert key
        monkeypatch.setattr("urllib.request.urlopen", lambda *a, **kw: token("renewed"))
        await desk.keys.renew(key)
        await desk.tap("yes")
        assert b"Bearer renewed\r\n" in desk.world.got[-1]
        renewed = desk.keys.named("gmail")
        assert renewed and renewed.fake == first
        loop, started, go = asyncio.get_running_loop(), asyncio.Event(), threading.Event()

        def refreshing(*args: Any, **kwargs: Any) -> BytesIO:
            loop.call_soon_threadsafe(started.set)
            assert go.wait(timeout=5)
            return token("too late")

        monkeypatch.setattr("urllib.request.urlopen", refreshing)
        refresh = asyncio.create_task(desk.keys.renew(renewed))
        await started.wait()
        await desk.accounts.unlink("gmail")
        go.set()
        with pytest.raises(OSError):
            await refresh
        assert Keys(desk.keys.path).named("gmail") is None

    at_the_desk(tmp_path, life)


def test_starting_again_after_the_key_changed_on_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def life(desk: Desk) -> None:
        first = await sign_in(desk, monkeypatch, "first", "find")
        await write(desk, first)
        await desk.quiet()
        desk.store.fact("news gmail", "34")
        # A crash after renaming keys.json, before updating SQLite.
        old = desk.door
        disk = Keys(desk.keys.path)
        disk.put("gmail", desk.accounts.find("gmail").hosts, "other")
        desk.store.db.close()
        desk.store = Store(tmp_path / "genius.db")
        desk.door = Door(
            old.authority,
            disk,
            old.rules,
            old.sites,
            desk.store,
            old.approvals.show,
            old.approvals.mark,
            old.told,
            reroute=old.reroute,
        )
        await desk.door.approvals.recover()
        await desk.tap("yes")
        assert len(desk.world.got) == 1 and desk.store.waiting() == []
        assert not desk.store.fact("news gmail") and not desk.door.rules.looks["gmail"]

    at_the_desk(tmp_path, life)


def test_replacing_an_account_while_its_card_is_being_filled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("genius.approvals.GATHER", 0.05)

    async def life(desk: Desk) -> None:
        first = await sign_in(desk, monkeypatch, "first")
        await write(desk, first, "trash_message")
        second = await sign_in(desk, monkeypatch, "second")
        await write(desk, second, "trash_message")
        await desk.quiet()
        assert len(desk.chat.cards()) == 1
        assert len(json.loads(desk.store.waiting()[0]["request"])) == 1
        await desk.tap("yes")
        assert len(desk.world.got) == 3 and b"Bearer second\r\n" in desk.world.got[-1]

    at_the_desk(tmp_path, life)


@pytest.mark.parametrize("failed", [False, True])
def test_a_late_read_cannot_move_the_new_accounts_cursor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failed: bool
) -> None:
    async def life(desk: Desk) -> None:
        await sign_in(desk, monkeypatch, "first")
        account = desk.accounts.find("gmail")

        async def reading(*_: Any) -> tuple[list[str], str]:
            await sign_in(desk, monkeypatch, "second")
            if failed:
                raise OSError("not available")
            return ["already told"], "34"

        monkeypatch.setattr(account.code, "news", reading)
        assert await news.look(account, desk.door) == ([], {})

    at_the_desk(tmp_path, life)


def test_removing_an_account_does_not_drop_one_with_a_similar_name(tmp_path: Path) -> None:
    keys = Keys(tmp_path / "keys.json")
    keys.put("mail", ("mail.test",), "first")
    keys.put("mailbox", ("mailbox.test",), "second")
    keys.drop("mail")
    assert [key.name for key in Keys(keys.path).all] == ["mailbox"]
