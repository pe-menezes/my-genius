"""A notice belongs to the sign-in that produced it, even while it is on its way."""

import asyncio
import json
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from genius import news
from genius.clock import Clock
from genius.link import Link
from genius.store import Notice, Store
from tests.test_accounts import sign_in, token, write
from tests.test_genius import WORDS, House
from tests.test_page import Desk, at_the_desk
from tests.test_sites import Shop, at_the_shop
from tests.test_whatsapp import TABLES, joined, wrote


def connected(home: House) -> Link:
    link = Link(home.store, WORDS, Clock(home.store, WORDS, home.zone()), home.chat.say)
    home.door.told = lambda text, there: link.tell("answer" if there else "event", text)
    return link


@pytest.mark.parametrize("change", ["renew", "replace", "remove"])
def test_the_queue_uses_the_link_on_disk_at_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    async def life(desk: Desk) -> None:
        link = connected(desk)
        first = await sign_in(desk, monkeypatch, "first")
        await write(desk, first)
        await desk.quiet()
        await desk.door.expire(0)
        await desk.quiet()
        await link.tell("person", "still here", "1")
        queued = desk.store.unheard()[0]
        assert json.loads(queued["links"]) == {"link gmail": desk.keys.link("gmail")}
        before = queued["text"]
        assert "drafts" in before
        # The service falls between the change to keys.json and updating SQLite.
        if change == "remove":
            desk.keys.drop("gmail")
        elif change == "replace":
            desk.keys.put("gmail", desk.accounts.find("gmail").hosts, "second")
        else:
            monkeypatch.setattr("urllib.request.urlopen", lambda *a, **kw: token("renewed"))
            key = desk.keys.named("gmail")
            assert key
            await desk.keys.renew(key)
        desk.store.db.close()

        back = Desk(tmp_path)
        await back.door.approvals.recover()
        socket = back.short / "assistant"
        async with await connected(back).serve(socket):
            reader, writer = await asyncio.open_unix_connection(socket)
            try:
                if change == "renew":
                    notice = json.loads(await reader.readline())
                    assert notice["text"] == before and "links" not in notice
                assert json.loads(await reader.readline())["text"] == "still here"
            finally:
                writer.close()
                await writer.wait_closed()
        assert back.store.ask_row(1)["state"] == "expired"
        if change != "renew":
            assert not back.store.db.execute("SELECT text FROM inputs WHERE id=1").fetchone()[0]

    at_the_desk(tmp_path, life)


def test_a_replacement_during_replay_stops_only_the_old_notice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def life(desk: Desk) -> None:
        link = connected(desk)
        first = await sign_in(desk, monkeypatch, "first")
        await link.tell("person", "one", "1")
        await write(desk, first)
        await desk.quiet()
        await desk.door.expire(0)
        await desk.quiet()
        await link.tell("event", "Alarm: two")
        assert "drafts" in desk.store.unheard()[1]["text"]
        send, paused, resume = link._send, asyncio.Event(), asyncio.Event()

        async def pause(message: dict[str, Any]) -> None:
            if message.get("id") == 2:
                paused.set()
                await resume.wait()
            await send(message)

        monkeypatch.setattr(link, "_send", pause)
        socket = desk.short / "assistant"
        async with await link.serve(socket):
            reader, writer = await asyncio.open_unix_connection(socket)
            try:
                assert json.loads(await reader.readline())["text"] == "one"
                await paused.wait()
                await sign_in(desk, monkeypatch, "second")
                resume.set()
                assert json.loads(await reader.readline())["text"] == "Alarm: two"
            finally:
                writer.close()
                await writer.wait_closed()
        row = desk.store.ask_row(1)
        assert row["state"] == "expired" and row["settled"] and not row["text"]
        assert [row["text"] for row in desk.store.unheard()] == ["one", "Alarm: two"]

    at_the_desk(tmp_path, life)


def test_an_expiry_keeps_the_link_on_the_card_even_if_it_ended_before_the_notice(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def life(desk: Desk) -> None:
        connected(desk)
        await write(desk, await sign_in(desk, monkeypatch, "first"))
        await desk.quiet()
        end = desk.door.approvals._end

        async def delayed(*args: Any) -> None:
            await sign_in(desk, monkeypatch, "second")
            await end(*args)

        monkeypatch.setattr(desk.door.approvals, "_end", delayed)
        await desk.door.expire(0)
        await desk.quiet()
        assert desk.store.ask_row(1)["state"] == "expired"
        assert not desk.store.unheard()

    at_the_desk(tmp_path, life)


def test_a_read_cannot_be_queued_under_the_next_link(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def life(desk: Desk) -> None:
        link = connected(desk)
        await sign_in(desk, monkeypatch, "first")

        async def reading(*_: Any) -> tuple[list[str], str]:
            return ["yesterday"], "17"

        async def wake(text: Notice, facts: dict[str, str]) -> None:
            assert facts["news gmail"] == "17"
            await sign_in(desk, monkeypatch, "second")
            await link.tell("event", text, facts=facts)
            raise Finished

        class Finished(Exception):
            pass

        monkeypatch.setattr(desk.accounts.find("gmail").code, "news", reading)
        with pytest.raises(Finished):
            await news.run(desk.door, desk.accounts.programs, wake)
        assert desk.store.fact("news gmail") is None
        assert desk.store.fact("owed gmail") is None
        assert not desk.store.unheard()

    at_the_desk(tmp_path, life)


@pytest.mark.parametrize("change", ["keep", "pair", "revoked"])
def test_a_phone_notice_belongs_to_one_pairing(tmp_path: Path, change: str) -> None:
    async def life(desk: Desk) -> None:
        link, programs = connected(desk), desk.accounts.programs
        phone = desk.accounts.find("whatsapp")
        home, copy = programs.home(phone), programs.copy(phone)
        joined(home)
        with sqlite3.connect(home / "wacli.db") as db:
            db.executescript(TABLES)
        start = datetime.now(ZoneInfo(desk.zone())) - timedelta(days=1)
        (copy / "linked").write_text(start.strftime("%Y-%m-%d %H:%M:%S"))
        wrote(home, "only on this phone", ts=int(time.time() - 400))
        await programs._share(phone)

        class Finished(Exception):
            pass

        async def wake(notice: Notice, facts: dict[str, str]) -> None:
            await link.tell("event", notice, facts=facts)
            raise Finished

        with pytest.raises(Finished):
            await news.run(desk.door, programs, wake)
        (queued,) = desk.store.unheard()
        assert "caught_up" in queued["text"]
        desk.store.db.close()
        if change == "revoked":
            (home / "SESSION_REVOKED").touch()
        back = Desk(tmp_path)
        programs, link = back.accounts.programs, connected(back)
        await programs.recover(lambda notice: link.tell("event", notice))
        if change == "pair":
            await programs.forget(phone)
            joined(home)
        waiting = [row["text"] for row in back.store.unheard()]
        if change == "keep":
            assert waiting == [queued["text"]]
        elif change == "revoked":
            assert len(waiting) == 1 and "no longer linked" in waiting[0]
        else:
            assert not waiting

    at_the_desk(tmp_path, life)


def test_a_site_notice_and_its_outcome_belong_to_that_session(tmp_path: Path) -> None:
    async def life(shop: Shop) -> None:
        link = connected(shop)
        await shop.reviewer.open()
        shop.reviewer.says = "ask"
        assert "Held" in await shop.go("POST", "/pedidos", "id=100")
        await shop.quiet()
        await shop.tap("no")
        await link.tell("person", "stay")
        assert [row["origin"] for row in shop.store.unheard()] == ["event", "answer", "person"]
        shop.sites.leave("loja.com.br")
        assert [row["text"] for row in shop.store.unheard()] == ["stay"]

    at_the_shop(tmp_path, life)


def test_the_browser_return_depends_on_the_site_it_hands_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def life(desk: Desk) -> None:
        link = connected(desk)
        desk.window.told = link.tell

        async def close(*args: Any) -> dict[str, Any]:
            return {"left": {"cookies": [], "origins": [], "there": True}}

        monkeypatch.setattr(desk.window, "_hand", close)
        for name, value in desk.window.give("https://loja.com.br/", "loja.com.br", {})[1].items():
            desk.store.fact(name, json.dumps(value))
            assert await desk.window.done(value["button"]) == "browsed"
        desk.sites.leave("elsewhere.com")
        (answer,) = desk.store.unheard()
        assert "loja.com.br" in answer["text"]
        desk.sites.leave("loja.com.br")
        assert not desk.store.unheard()

    at_the_desk(tmp_path, life)


def test_a_fall_after_commit_cannot_leave_a_notice_valid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = Store(tmp_path / "db")
    store.bind("mail", "first")
    path = tmp_path / "notices.json"
    store.share_notices(path)
    old = store.hear("event", Notice("old", {"link mail": "first"}))
    assert old and json.loads(path.read_text()) == {"1": old["at"]}

    # The service never gets to publish a new list after committing the change.
    monkeypatch.setattr(store, "share_notices", lambda: None)
    store.bind("mail", "second")
    store.db.close()
    assert not path.exists()
    back = Store(tmp_path / "db")
    assert back.fact("link mail") == "second" and not back.unheard()
    back.share_notices(path)
    assert json.loads(path.read_text()) == {}


def test_a_broken_copy_of_the_pending_ids_cannot_leave_a_notice_valid(tmp_path: Path) -> None:
    store = Store(tmp_path / "db")
    store.bind("mail", "first")
    store.bind("calendar", "other")
    path = tmp_path / "notices.json"
    store.share_notices(path)
    old = store.hear("event", Notice("old", {"link mail": "first"}))
    valid = store.hear("event", Notice("stay", {"link calendar": "other"}))
    assert old and valid
    assert json.loads(path.read_text()) == {"1": old["at"], "2": valid["at"]}
    path.with_suffix(".part").mkdir()  # the next atomic write will fail
    store.bind("mail", "second")
    assert not path.exists()
    assert store.fact("link mail") == "second"
    path.with_suffix(".part").rmdir()
    store.db.close()
    back = Store(tmp_path / "db")
    back.share_notices(path)
    assert json.loads(path.read_text()) == {"2": valid["at"]}
    assert [row["text"] for row in back.unheard()] == ["stay"]
    back.heard(old["id"])
    back.answered([old["id"]])
    assert back.db.execute("SELECT taken FROM inputs WHERE id=1").fetchone()[0] == 3
    back.heard(valid["id"])
    assert json.loads(path.read_text()) == {}


@pytest.mark.parametrize("previous", [None, "same", "other"])
def test_only_a_known_link_can_regenerate_an_old_read_reminder(tmp_path: Path, previous: str | None) -> None:
    store = Store(tmp_path / "db")
    if previous:
        store.bind("mail", previous)
    _, owed = news.unread("{}", "yesterday", 0)
    store.keep({"news mail": "42", "owed mail": owed})
    store.bind("mail", "same", initial=True)
    before = store.fact("owed mail") or "{}"
    lines, _ = news.unread(before, "", news.WAIT)
    assert bool(lines) == (previous == "same")
    assert bool(store.unheard()) == (previous is None)
    assert store.fact("news mail") == (None if previous == "other" else "42")
    _, after = news.unread(before, "today", news.WAIT)
    assert json.loads(after)["n"] == 2


@pytest.mark.parametrize("confirmed", [False, True])
def test_the_first_upgrade_reports_unconfirmed_reads_once_without_an_account_instruction(
    tmp_path: Path, confirmed: bool
) -> None:
    path = tmp_path / "db"
    store = Store(path)
    for name in ("gmail", "whatsapp"):
        lines, owed = news.unread("{}", "private@example.org", 0)
        row = store.hear("event", lines[0], facts={f"owed {name}": owed, f"news {name}": "987"})
        assert row
        store.heard(row["id"])
        if confirmed:
            news.read(store, name, 1)
        store.bind(name, "current", initial=True)
    store.db.close()

    back = Store(path)
    for name in ("gmail", "whatsapp"):
        back.bind(name, "current", initial=True)
        assert back.fact(f"news {name}") == "987"
        assert json.loads(back.fact(f"owed {name}")) == {"n": 1}
    if confirmed:
        assert not back.unheard()
    else:
        (warning,) = back.unheard()
        assert warning["origin"] == "answer" and warning["links"] is None
        assert "read" in warning["text"] and "private@example.org" not in warning["text"]
        assert "caught_up" not in warning["text"]
        back.bind("gmail", "replacement")
        assert back.unheard() == [warning]
        back.heard(warning["id"])
    back.db.close()
    again = Store(path)
    again.bind("gmail", "replacement" if not confirmed else "current", initial=True)
    assert not again.unheard()
    again.db.close()


def test_a_failed_upgrade_warning_keeps_the_read_pending(tmp_path: Path) -> None:
    store = Store(tmp_path / "db")
    _, owed = news.unread("{}", "yesterday", 0)
    store.fact("owed mail", owed)
    store.db.execute("""CREATE TRIGGER no_room BEFORE INSERT ON inputs
                        BEGIN SELECT RAISE(ABORT,'full'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="full"):
        store.bind("mail", "first", initial=True)
    assert store.fact("link mail") is None and store.fact("owed mail") == owed
    store.db.execute("DROP TRIGGER no_room")
    store.bind("mail", "first", initial=True)
    assert len(store.unheard()) == 1
    store.db.close()


def test_the_result_is_in_the_queue_before_the_socket_is_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def life(desk: Desk) -> None:
        link = connected(desk)
        await write(desk, await sign_in(desk, monkeypatch, "first"))
        await desk.quiet()
        row = desk.store.ask_row(1)
        assert desk.store.decide(1, row["mark"], row["card"], True, 86400)
        requests = len(desk.world.got)

        async def cut(*args: Any) -> None:
            raise ConnectionError("service stopped")

        with monkeypatch.context() as closing:
            closing.setattr(desk.door, "told", cut)
            with pytest.raises(ConnectionError):
                await desk.door.approvals._do(1)
        await desk.quiet()
        await desk.door.approvals.recover()
        await desk.door.approvals.recover()
        assert len(desk.world.got) == requests + 1
        result = desk.store.ask_row(1)
        assert result["state"] == "done" and result["request"] == "[]" and result["text"] == ""
        back = Store(tmp_path / "genius.db")
        assert len(back.unheard()) == 1
        notice = back.unheard()[0]
        assert notice["origin"] == "answer" and "it is done" in notice["text"]
        assert json.loads(notice["links"]) == {"link gmail": desk.keys.link("gmail")}
        back.db.close()
        await sign_in(desk, monkeypatch, "second")
        assert not link.store.unheard()

    at_the_desk(tmp_path, life)


@pytest.mark.parametrize("outcome", ["no", "expired", "done"])
def test_recovery_finishes_a_card_left_before_its_notice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    async def life(desk: Desk) -> None:
        connected(desk)
        await write(desk, await sign_in(desk, monkeypatch, "first"))
        await desk.quiet()
        assert desk.store.settle(1, outcome)
        requests = len(desk.world.got)
        for _ in range(2):
            await desk.door.approvals.recover()
        await desk.quiet()
        assert len(desk.world.got) == requests
        assert desk.store.ask_row(1)["state"] == outcome
        assert desk.store.ask_row(1)["request"] == "[]"
        assert len(desk.store.unheard()) == 1
        assert "request 1" in desk.store.unheard()[0]["text"]

    at_the_desk(tmp_path, life)


def test_the_result_cannot_commit_without_its_notice(tmp_path: Path) -> None:
    store = Store(tmp_path / "db")
    ask = store.ask("a change", "details", "before", [{"frozen": True}], "same")
    assert store.finish(ask, "done", "answer", "impossible") == (None, None)
    assert store.settle(ask, "yes")
    store.db.execute("""CREATE TRIGGER no_room BEFORE INSERT ON inputs
                        BEGIN SELECT RAISE(ABORT,'full'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="full"):
        store.finish(ask, "done", "answer", "sent")
    assert store.ask_row(ask)["state"] == "yes" and store.ask_row(ask)["text"] == "before"
    store.db.execute("DROP TRIGGER no_room")
    card, queued = store.finish(ask, "doubt", "event", "confirm first")
    assert card and card["text"] == "before" and queued and queued["text"] == "confirm first"
    assert store.finish(ask, "done", "answer", "replayed") == (None, None)
    assert store.ask_row(ask)["text"] == "" and len(store.unheard()) == 1
