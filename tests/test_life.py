"""It lives by itself: the clock, what is new in the accounts, the rounds and the night."""

import asyncio
import json
import os
import sqlite3
import time
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock
from zoneinfo import ZoneInfo

import pytest

from genius import __main__, news
from genius.clock import Clock, spoken, told
from genius.link import Link
from genius.rules import pages
from genius.store import Notice, Store
from tests.test_connectors import MINE, Home, agenda, at_home, event
from tests.test_genius import WORDS, http, rpc

HOME = "America/Sao_Paulo"


SHIFT = [0.0]


@pytest.fixture
def clock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Clock:
    SHIFT[0] = 0.0
    monkeypatch.setattr("genius.clock.time", SimpleNamespace(time=now))
    return Clock(Store(tmp_path / "db"), WORDS, HOME)


def now() -> float:
    return datetime(2025, 10, 2, 12, 30, tzinfo=UTC).timestamp() + SHIFT[0]


def rings(clock: Clock, *, down: bool = False) -> list[str]:
    """Run one tick, optionally stopping after the commit but before the chat connects."""
    clock.tick()
    if down:
        return []
    said: list[str] = []

    async def say(text: str) -> None:
        said.append(text)

    asyncio.run(Link(clock.store, WORDS, clock, say).settle())
    for row in clock.store.unheard():
        if row["origin"] == "event":
            said.append(f"wakes: {row['text'].removeprefix('Alarm: ')}")
        clock.store.heard(row["id"])
    return said


def later(seconds: float) -> None:
    SHIFT[0] += seconds


def soon(seconds: float = 60) -> str:
    return told(now() + seconds, HOME, "%Y-%m-%dT%H:%M:%S")


def test_reminders_survive_a_fall_and_the_missed_ones_come_together(clock: Clock, tmp_path: Path) -> None:
    clock.set("say", soon(), "Sair. Leva o pudim.")
    clock.set("say", soon(90), "Regar", "FREQ=HOURLY")
    clock.set("wake", soon(100), "olhar o preço")
    assert rings(clock) == []
    later(10 * 3600)
    assert rings(clock, down=True) == []
    clock.store.db.close()
    clock.store = Store(tmp_path / "db")
    one, two = rings(clock)
    assert (
        "Sair. Leva o pudim. (era" in one and one.count("Regar") == 1 and "wakes: olhar o preço (era" in two
    )
    assert rings(clock) == [] and [row["text"] for row in clock.store.alarms()] == ["Regar"]


def test_what_repeats_keeps_its_hour_where_they_are(clock: Clock) -> None:
    clock.set("say", "2020-01-06T08:30", "Remédio", "FREQ=WEEKLY;BYDAY=MO,WE")
    one = clock.set("say", soon(3600), "Ligar pro banco")
    assert "at home" not in one
    moved = clock.move("Europe/Lisbon")
    due = {
        row["text"]: datetime.fromtimestamp(row["due"], ZoneInfo("Europe/Lisbon"))
        for row in clock.store.alarms()
    }
    assert due["Remédio"].strftime("%H:%M") == "08:30" and due["Remédio"].weekday() in (0, 2)
    assert "Ligar pro banco" in moved and "Remédio" not in moved and "in America/Sao_Paulo" in moved
    assert "at home (America/Sao_Paulo)" in clock.set(
        "say", told(now() + 99, clock.zone, "%Y-%m-%dT%H:%M"), "x"
    )
    with pytest.raises(ValueError, match="is not a zone"):
        clock.move("Lisboa")


def test_it_insists_until_they_say_that_it_is_done(clock: Clock) -> None:
    clock.set("say", soon(), "Tomar o remédio", "FREQ=DAILY", insist=15)
    later(61)
    assert rings(clock) == ["Tomar o remédio"]
    later(15 * 60)
    assert rings(clock) == [WORDS["nag"].format(text="Tomar o remédio")]
    assert "It comes back at" in clock.done(1)
    later(15 * 60)
    assert rings(clock) == []
    later(23.6 * 3600)
    assert rings(clock)[0].startswith("Tomar o remédio")  # the day after
    row = clock.store.find_alarm(1)
    assert row is not None and row["nag"] < row["stop"]  # and it gives up after a day


def test_the_number_of_one_that_left_is_not_given_to_another(clock: Clock) -> None:
    """The conversation may still hold the old number, and take the wrong one off the clock by it."""
    clock.set("say", soon(3600), "Devolver o livro")
    clock.done(1)
    assert clock.set("say", soon(7200), "Buscar os óculos").startswith("Set as 2,")
    assert clock.done(1) == "There is no such alarm."
    assert [row["text"] for row in clock.store.alarms()] == ["Buscar os óculos"]


def test_a_clock_from_before_keeps_what_was_set(tmp_path: Path) -> None:
    before = sqlite3.connect(tmp_path / "db", isolation_level=None)
    before.execute(
        "CREATE TABLE clock(id INTEGER PRIMARY KEY, due REAL, mode TEXT NOT NULL, text TEXT NOT NULL, "
        "rule TEXT NOT NULL, start TEXT NOT NULL, insist REAL NOT NULL, nag REAL, stop REAL, "
        "rung INTEGER NOT NULL DEFAULT 0)"
    )
    kept = [(3, 9e9, "say", "Regar", "FREQ=DAILY", "2027-01-01T08:00:00", 0, None, None, 4)]
    kept += [(7, None, "say", "Remédio", "", "", 900, 8e9, 8.1e9, 1)]
    before.executemany("INSERT INTO clock VALUES(?,?,?,?,?,?,?,?,?,?)", kept)
    before.close()
    for _ in range(2):  # and it opens again
        store = Store(tmp_path / "db")
        assert sorted(tuple(row) for row in store.alarms()) == kept
    store.cancel_alarm(7)
    assert store.alarm(9e9, "say", "Buscar os óculos", "", "", 0) == 8


def test_a_reminder_does_not_go_on_forever(clock: Clock) -> None:
    clock.set("say", soon(), "Regar", "FREQ=HOURLY;COUNT=2")
    clock.set("say", soon(), "Beber água", "FREQ=HOURLY")
    said = []
    for _ in range(10):
        later(3600)
        said += rings(clock)
    text = "\n".join(said)
    assert text.count("Regar") == 2 and text.count(WORDS["ended"]) == 1
    assert text.count("já veio 10 vezes") == 1 and [row["text"] for row in clock.store.alarms()] == [
        "Beber água"
    ]
    with pytest.raises(ValueError, match="too often"):
        clock.set("wake", soon(), "x", "FREQ=MINUTELY")


# What is new in the accounts
async def looked(home: Home, name: str) -> list[str]:
    lines, facts = await news.look(next(c for c in home.door.rules.connectors if c.name == name), home.door)
    home.store.keep(facts)
    return lines


def ago(hours: float) -> str:
    return (datetime.now(UTC) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


HISTORY = "GET /gmail/v1/users/me/history"


def inbox(*came: tuple[int, str], now: int = 100, many: int = 50) -> dict[str, Any]:
    """The history of a made-up Gmail: when each one came, and its labels. It tells them a page at a time."""

    def told(asked: dict[str, str]) -> Any:
        assert asked["labelId"] == "INBOX" and asked["historyTypes"] == "messageAdded"
        if int(asked["startHistoryId"]) < 10:
            return b"HTTP/1.1 404 Not Found\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}"
        new = [(at, labels) for at, labels in came if at > int(asked["startHistoryId"])]
        at = int(asked.get("pageToken") or 0)
        page: dict[str, Any] = {"historyId": str(now)}
        if new:
            shown = [
                {"message": {"id": "m", "labelIds": labels.split()}} for _, labels in new[at : at + many]
            ]
            page["history"] = [{"id": "1", "messagesAdded": shown}]
        return page | ({"nextPageToken": str(at + many)} if at + many < len(new) else {})

    return {"GET /gmail/v1/users/me/profile": {"historyId": str(now)}, HISTORY: told}


def paged(name: str, all_of_them: list[dict[str, Any]], many: int) -> Any:
    """An account that gives them a page at a time."""

    def answer(given: dict[str, Any]) -> dict[str, Any]:
        at = int(given.get("pageToken") or 0)
        more = {"nextPageToken": str(at + many)} if at + many < len(all_of_them) else {}
        return {name: all_of_them[at : at + many], "timeZone": "America/Sao_Paulo"} | more

    return answer


def test_only_what_is_new_wakes_it(tmp_path: Path) -> None:
    async def life(home: Home) -> None:
        home.world.has = inbox((90, "INBOX"))
        assert await looked(home, "gmail") == []  # the first time it only finds out where it begins
        home.world.has = inbox((90, "INBOX"), (110, "INBOX UNREAD CATEGORY_UPDATES"), now=110)
        (line,) = await looked(home, "gmail")
        assert "Bring yourself up to date" in line  # and not what it is: it goes and reads
        assert await looked(home, "gmail") == []

    at_home(tmp_path, life)


def test_what_it_could_not_read_is_told_again_from_the_first_hour(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [0.0]
    monkeypatch.setattr(news, "time", SimpleNamespace(time=lambda: now[0]))

    async def at(home: Home, hour: str) -> str:
        now[0] = datetime.fromisoformat(f"2026-12-31T{hour}").replace(tzinfo=ZoneInfo(HOME)).timestamp()
        return " ".join(await looked(home, "gmail"))

    async def life(home: Home) -> None:
        home.world.has = inbox()
        assert await at(home, "01:30") == ""
        home.world.has = inbox((110, "INBOX"), now=110)  # one that came at two, and nobody looked until four
        assert "since 2026-12-31 01:30." in await at(home, "04:00")
        assert await at(home, "04:10") == ""  # the account did not let it read
        again = await at(home, "04:31")
        assert "since 2026-12-31 01:30." in again and "told of this before" in again
        home.world.has = inbox((110, "INBOX"), (120, "INBOX"), now=120)
        assert "since 2026-12-31 01:30." in await at(home, "04:40")  # nor what came next
        assert await at(home, "06:30") == "" and "01:30." in await at(home, "06:45")
        assert news.read(home.store, "gmail", 2) == "Noted."
        assert await at(home, "23:00") == ""
        home.world.has = inbox((130, "INBOX"), now=130)
        said = await at(home, "23:05")
        assert "since 2026-12-31 23:00." in said and "before" not in said

    at_home(tmp_path, life)


@pytest.mark.parametrize("late", [True, False])
def test_to_have_read_one_does_not_close_the_next(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, late: bool
) -> None:
    now = [1e9]
    monkeypatch.setattr(news, "time", SimpleNamespace(time=lambda: now[0]))

    async def life(home: Home) -> None:
        async def after(minutes: float, *came: int) -> str:
            now[0] += minutes * 60
            home.world.has = inbox(*[(at, "INBOX") for at in came], now=max(came, default=100))
            return " ".join(await looked(home, "gmail"))

        assert await after(0) == ""
        assert "number 1." in await after(5, 110)
        if not late:
            news.read(home.store, "gmail", 1)
        assert "number 2." in await after(5, 110, 120)  # it came while the first one was being read
        if late:
            assert "still waits" in news.read(home.store, "gmail", 1)
        assert await after(5, 110, 120) == ""  # and this one could not be read
        assert "number 2." in await after(60, 110, 120)  # nothing else came, and it is told all the same
        assert news.read(home.store, "gmail", 2) == "Noted."
        assert await after(600, 110, 120) == ""

    at_home(tmp_path, life)


def test_what_only_sells_or_they_sent_wakes_nobody(tmp_path: Path) -> None:
    async def life(home: Home) -> None:
        home.world.has = inbox()
        await looked(home, "gmail")
        quiet = [(120, f"INBOX {label}") for label in ("CATEGORY_PROMOTIONS", "CATEGORY_SOCIAL", "SENT")]
        home.world.has = inbox(*quiet * 30, now=120)
        assert await looked(home, "gmail") == []
        home.world.has = inbox(*[(130, "INBOX CATEGORY_SOCIAL")] * 120, (130, "INBOX"), now=130)
        assert len(await looked(home, "gmail")) == 1  # the one that matters is on the last page

    at_home(tmp_path, life)


def test_away_for_longer_than_gmail_remembers_it_looks_for_itself(tmp_path: Path) -> None:
    async def life(home: Home) -> None:
        home.world.has = inbox(now=200)
        assert await looked(home, "gmail") == []
        for mark in ("7", '{"ids": {}, "from": "2026"}'):  # too old, and one of the version before
            home.store.fact("news gmail", mark)
            assert "since 20" in " ".join(await looked(home, "gmail"))  # the last time that somebody looked
            assert home.store.fact("news gmail") == "200" and await looked(home, "gmail") == []
            news.read(home.store, "gmail")

    at_home(tmp_path, life)


def test_the_calendar_wakes_it_when_somebody_changes_something(tmp_path: Path) -> None:
    async def life(home: Home) -> None:
        home.world.has = agenda(event(updated=ago(90)))
        assert await looked(home, "calendar") == []
        moved = event(updated=ago(0), organizer={"email": "ana@b.com"})
        home.world.has = agenda(moved, event(id="e2", summary="Reunião", updated=ago(0)))
        lines = await looked(home, "calendar")
        assert len(lines) == 2 and "Dentista" in lines[0] and "Reunião" in lines[1]
        assert await looked(home, "calendar") == [] and MINE

    at_home(tmp_path, life)


def test_an_event_is_gone_only_when_the_calendar_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def life(home: Home) -> None:
        # An event that already ended is rightly silent. Look while January 7 is still ahead.
        calendar = next(c for c in home.door.rules.connectors if c.name == "calendar")
        clock = Mock(wraps=datetime)
        clock.now.return_value = datetime(2027, 1, 4, 12, tzinfo=ZoneInfo(HOME))
        monkeypatch.setattr(calendar.code, "datetime", clock)

        def day(number: int, **more: Any) -> dict[str, Any]:
            return event(id=f"e{number}", summary=f"Dia {number}", updated="2027-01-01T12:00:00Z") | more

        many = [day(number) for number in range(260)]
        home.world.has = {"list_events": paged("events", many, 250)}
        assert await looked(home, "calendar") == []
        old = day(300)  # it was set long ago, and with the days it came into these two weeks
        new = day(301, updated="2027-01-04T15:00:00Z")
        home.world.has = {"list_events": paged("events", [old, new, *many], 250)}
        (line,) = await looked(home, "calendar")
        assert line.startswith("New: Dia 301")  # and the one that went to the second page is still there

        def one(given: dict[str, Any]) -> Any:
            gone = "The requested event could not be found or has been deleted."
            far = {"start": {"dateTime": "2028-03-01T13:00:00Z"}, "end": {"dateTime": "2028-03-01T14:00:00Z"}}
            if given["eventId"] == "e5":
                return rpc({"content": [{"type": "text", "text": gone}], "isError": True})
            return day(6) | far if given["eventId"] == "e6" else http(b"", 503)

        left = [one for one in [old, new, *many] if one["id"] not in ("e5", "e6")]
        home.world.has = {"list_events": paged("events", left, 250), "get_event": one}
        assert sorted(await looked(home, "calendar")) == [
            "Changed: Dia 6, qua 01/03/2028, das 10h00 às 11h00 [eventId e6]",
            "Gone: Dia 5, qui 07/01/2027, das 10h00 às 11h00",
        ]
        home.world.has["list_events"] = paged("events", left[1:], 250)  # and now it cannot tell
        assert "does not answer" in (await looked(home, "calendar"))[0]
        home.world.has["list_events"] = paged("events", left, 250)  # so it did not forget it
        assert await looked(home, "calendar") == []

    at_home(tmp_path, life)


def test_what_is_told_and_where_it_stopped_are_kept_together(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def falls(*_: Any) -> None:
        raise OSError("the power went")

    with monkeypatch.context() as cut:
        cut.setattr(Store, "fact", falls)
        with pytest.raises(OSError, match="power"):
            Store(tmp_path / "db").hear("event", "WhatsApp", facts={"news whatsapp": "2"})
    store = Store(tmp_path / "db")
    assert store.unheard() == [] and store.fact("news whatsapp") is None  # it looks again, and finds it
    store.hear("event", "WhatsApp", facts={"news whatsapp": "2"})
    store = Store(tmp_path / "db")  # it fell right after
    assert [row["text"] for row in store.unheard()] == ["WhatsApp"] and store.fact("news whatsapp") == "2"


def test_an_account_that_breaks_stops_nobody(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(news, "SOON", 0.01)
    monkeypatch.setattr(news, "EVERY", 0.01)
    store, told, marks = Store(tmp_path / "db"), list[str](), list[str]()

    def account(name: str, ways: list[Any]) -> Any:
        async def new(read: Any, mark: str, words: Any) -> Any:
            marks.append(f"{name} {mark}")
            way = ways.pop(0) if len(ways) > 1 else ways[0]
            if isinstance(way, Exception):
                raise way
            return way

        return SimpleNamespace(name=name, title=name, words={}, program=(), code=SimpleNamespace(news=new))

    busy = sqlite3.OperationalError("database is locked")
    rules = SimpleNamespace(
        connectors=[
            account("odd", [RuntimeError("nobody thought of this")]),
            account("base", [([], "7"), busy, busy, (["it came"], "8"), ([], "8")]),
            account("fine", [(["hello"], "1"), ([], "1")]),
        ]
    )
    door = SimpleNamespace(
        store=store, rules=rules, keys=SimpleNamespace(named=bool), ask=lambda c: None, zone=lambda: "UTC"
    )
    programs = SimpleNamespace(data=tmp_path, copy=lambda c: tmp_path)

    async def wake(notice: Notice, facts: dict[str, str]) -> None:
        told.append(notice.text)
        store.keep(facts)

    async def life() -> None:
        with suppress(TimeoutError):
            async with asyncio.timeout(0.5):
                await news.run(door, programs, wake)  # type: ignore[arg-type]

    asyncio.run(life())
    assert told.count("fine\nhello") == 1 and told.count("base\nit came") == 1
    assert sum("does not answer: database is locked" in text for text in told) == 1
    assert [mark for mark in marks if "base" in mark][:5] == ["base ", "base 7", "base 7", "base 7", "base 8"]


def test_a_copy_that_stopped_being_made_is_told_once_a_day(tmp_path: Path) -> None:
    store, copied = Store(tmp_path / "db"), tmp_path / "copied"
    assert news.late(copied, store) == ""  # nobody set one up
    copied.touch()
    assert news.late(copied, store) == ""
    os.utime(copied, (0, time.time() - 50 * 3600))
    warning = news.late(copied, store)
    assert "50 hours old" in warning and news.late(copied, store) == warning  # no handoff yet
    store.hear("event", warning, facts={"late copy": str(time.time())})
    assert news.late(copied, store) == ""
    store.fact("late copy", str(time.time() - 25 * 3600))
    assert news.late(copied, store)


def test_a_mark_that_it_does_not_understand_does_not_stop_it(tmp_path: Path) -> None:
    async def life(home: Home) -> None:
        home.world.has = agenda(event(updated=ago(1)))
        home.store.fact("news calendar", '{"ids": ["m1"], "from": ""}')  # of another time
        assert await looked(home, "calendar") == [] == await looked(home, "calendar")

    at_home(tmp_path, life)


def test_an_account_that_does_not_answer_is_said_once(tmp_path: Path) -> None:
    async def life(home: Home) -> None:
        home.door.reroute = {name: "http://127.0.0.1:9" for name in home.door.reroute}
        (line,) = await looked(home, "gmail")
        assert "The account gmail does not answer" in line and await looked(home, "gmail") == []
        assert json.loads(home.store.fact("news gmail") or "0") == 0

    at_home(tmp_path, life)


@pytest.mark.parametrize(
    "bad",
    [
        KeyError("historyId"),
        OSError("404 unexpected proxy response"),
        {"historyId": None},
        {"historyId": "10"},
    ],
)
def test_a_bad_page_cannot_discard_the_last_history_point(tmp_path: Path, bad: Any) -> None:
    async def life(home: Home) -> None:
        home.store.keep({"news gmail": "100", "looked gmail": "10000"})

        def reader(connector: Any) -> Any:
            async def read(where: str, args: Any) -> Any:
                if "profile" in where:
                    return {"historyId": "900"}
                if isinstance(bad, Exception):
                    raise bad
                return bad

            return read

        home.door.ask = reader
        lines = await looked(home, "gmail")
        assert home.store.fact("news gmail") == "100" and home.store.fact("looked gmail") == "10000"
        assert len(lines) == 1 and "does not answer" in lines[0]
        assert await looked(home, "gmail") == []

    at_home(tmp_path, life)


def test_a_slow_account_does_not_delay_the_next_checks_elsewhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(news, "EVERY", 0.01)
    monkeypatch.setattr(news, "SOON", 0.01)
    store = Store(tmp_path / "db")
    started, ready = asyncio.Event(), asyncio.Event()
    checks = []

    async def slow(*_: Any) -> Any:
        started.set()
        await asyncio.Future[None]()

    async def fast(read: Any, mark: str, words: Any) -> Any:
        await started.wait()
        checks.append(mark)
        if mark == "1":
            ready.set()
        return [], str(len(checks))

    accounts = [
        SimpleNamespace(name=name, title=name, words={}, program=(), code=SimpleNamespace(news=fn))
        for name, fn in [("slow", slow), ("fast", fast)]
    ]
    door = SimpleNamespace(
        store=store,
        rules=SimpleNamespace(connectors=accounts),
        keys=SimpleNamespace(named=bool),
        ask=lambda c: None,
        zone=lambda: "UTC",
    )
    programs = SimpleNamespace(data=tmp_path, copy=lambda c: tmp_path)

    async def wake(*_: Any) -> None:
        raise AssertionError()

    async def life() -> None:
        task = asyncio.create_task(news.run(door, programs, wake))
        try:
            await asyncio.wait_for(ready.wait(), 1)
            assert checks[:2] == ["", "1"]
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        assert not [other for other in asyncio.all_tasks() if other is not asyncio.current_task()]

    asyncio.run(life())


def test_spoken_time_includes_date_for_same_day_in_another_year(clock: Clock) -> None:
    words = {"hour": "%H:%M", "day": "%Y-%m-%d %H:%M"}
    assert spoken(now(), clock.zone, words) == "09:30"
    assert spoken(now() + 365 * 86400, clock.zone, words) == "2026-10-02 09:30"


@pytest.mark.parametrize(
    "broken", [{"events": {}}, {"events": [False]}, {"nextPageToken": 3}, {"nextPageToken": "loop"}]
)
def test_calendar_rejects_incomplete_pagination(broken: dict[str, Any]) -> None:
    calls = []

    async def read(tool, query):
        calls.append(query.copy())
        if len(calls) > 2:
            pytest.fail("the repeated page was fetched again")
        return broken

    with pytest.raises(ValueError, match="page"):
        asyncio.run(pages(read, "list_events", {"pageSize": 250}, "events"))
    assert calls[0] == {"pageSize": 250}


def test_repeated_page_does_not_replace_calendar_position(tmp_path: Path) -> None:
    async def life(home: Home) -> None:
        position = json.dumps({"events": {}, "since": "2025-10-02T02:00:00Z"})
        home.store.keep({"news calendar": position, "looked calendar": "10000"})
        pages_read = []

        async def repeating(_tool, query):
            pages_read.append(query)
            if len(pages_read) > 2:
                pytest.fail("repeated cursor")
            return {"events": [], "nextPageToken": "loop"}

        home.door.ask = lambda connector: repeating
        lines = await looked(home, "calendar")
        assert len(lines) == 1 and "does not answer" in lines[0]
        assert len(pages_read) == 2 and pages_read[1]["pageToken"] == "loop"
        assert home.store.fact("news calendar") == position
        assert home.store.fact("looked calendar") == "10000"

    at_home(tmp_path, life)


def test_interrupted_reminder_never_claims_the_person_saw_it(clock: Clock) -> None:
    clock.set("say", soon(), "Go")
    later(65)
    assert clock.tick() == []
    item = clock.store.next_owed()
    assert item is not None and item["reminder"]
    clock.store.sending(item["id"])
    say = AsyncMock()
    asyncio.run(Link(clock.store, WORDS, clock, say).settle())
    say.assert_awaited_once_with(WORDS["reminder_unknown"])
    assert not clock.store.sent(item["receipt"]) and not clock.store.unheard()
    assert not rings(clock)


def test_sending_a_reminder_leaves_the_context_only_after_success(clock: Clock) -> None:
    clock.set("say", soon(), "Go")
    later(65)
    assert clock.tick() == [] and not clock.store.unheard()
    sent = []

    async def say(text: str) -> None:
        sent.append(text)

    asyncio.run(Link(clock.store, WORDS, clock, say).settle())
    assert sent == ["Go"]
    assert [(row["origin"], row["text"]) for row in clock.store.unheard()] == [("rang", "Go")]


def test_the_clock_cannot_advance_without_both_queues(clock: Clock) -> None:
    clock.set("say", soon(), "go")
    clock.set("wake", soon(), "look")
    later(70)
    db = clock.store.db
    db.execute("CREATE TRIGGER stop BEFORE DELETE ON clock BEGIN SELECT RAISE(ABORT, 'power cut'); END")
    with pytest.raises(sqlite3.IntegrityError, match="power cut"):
        clock.tick()
    assert len(clock.store.due(now())) == 2
    assert not clock.store.unheard() and not clock.store.owed()
    assert not db.execute("SELECT 1 FROM receipts").fetchone()
    db.execute("DROP TRIGGER stop")
    assert rings(clock) == ["go", "wakes: look"]


@pytest.mark.parametrize(("key", "hour"), [("night", 4), ("round", 9)])
def test_a_round_does_not_move_the_cursor_if_it_cannot_wake_the_computer(
    clock: Clock, monkeypatch: pytest.MonkeyPatch, key: str, hour: int
) -> None:
    when = datetime(2026, 1, 1, hour, tzinfo=ZoneInfo(HOME)).timestamp()
    monkeypatch.setattr(__main__, "time", SimpleNamespace(time=lambda: when))
    clock.store.fact(key, "1")
    clock.store.db.execute(
        "CREATE TRIGGER stop BEFORE INSERT ON inputs BEGIN SELECT RAISE(ABORT, 'cut'); END"
    )
    link = Link(clock.store, WORDS, clock, Mock())
    with pytest.raises(sqlite3.IntegrityError, match="cut"):
        asyncio.run(__main__.rounds(link, clock, {}))
    assert clock.store.fact(key) == "1"
