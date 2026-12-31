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
from zoneinfo import ZoneInfo

import pytest

from genius import news
from genius.clock import Clock, told
from genius.store import Store
from tests.test_connectors import MINE, Home, agenda, at_home, event, mail
from tests.test_genius import WORDS, http, rpc

HOME = "America/Sao_Paulo"


SHIFT = [0.0]


@pytest.fixture
def clock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Clock:
    SHIFT[0] = 0.0
    monkeypatch.setattr("genius.clock.time", SimpleNamespace(time=now))
    return Clock(Store(tmp_path / "db"), WORDS, HOME)


def now() -> float:
    return time.time() + SHIFT[0]


def rings(clock: Clock, *, down: bool = False) -> list[str]:
    """What goes out in one look at the clock. With the chat down, the service falls while it insists."""
    said: list[str] = []

    async def say(text: str) -> None:
        if down:
            await asyncio.sleep(9)
        said.append(text)

    async def wake(text: str) -> None:
        said.append(f"wakes: {text}")

    async def go() -> None:
        with suppress(TimeoutError):
            async with asyncio.timeout(0.1):
                await clock.run(say, wake)

    asyncio.run(go())
    return said


def later(seconds: float) -> None:
    SHIFT[0] += seconds


def soon(seconds: float = 60) -> str:
    return told(now() + seconds, HOME, "%Y-%m-%dT%H:%M:%S")


def test_reminders_survive_a_fall_and_the_missed_ones_come_together(clock: Clock) -> None:
    clock.set("say", soon(), "Sair. Leva o pudim.")
    clock.set("say", soon(90), "Regar", "FREQ=HOURLY")
    clock.set("wake", soon(100), "olhar o preço")
    assert rings(clock) == []
    later(10 * 3600)
    assert rings(clock, down=True) == []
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


def came(number: str, hours: float, *more: dict[str, Any]) -> dict[str, Any]:
    """A conversation that came to the inbox."""
    return {"id": f"t{number}", "messages": [mail(f"m{number}") | {"date": ago(hours)}, *more]}


def paged(name: str, all_of_them: list[dict[str, Any]], many: int) -> Any:
    """An account that gives them a page at a time."""

    def answer(given: dict[str, Any]) -> dict[str, Any]:
        at = int(given.get("pageToken") or 0)
        more = {"nextPageToken": str(at + many)} if at + many < len(all_of_them) else {}
        return {name: all_of_them[at : at + many], "timeZone": "America/Sao_Paulo"} | more

    return answer


def test_only_what_is_new_wakes_it(tmp_path: Path) -> None:
    async def life(home: Home) -> None:
        old = came("1", 30)
        home.world.has = {"search_threads": {"threads": [old]}}
        assert await looked(home, "gmail") == []  # the first time it only finds out where it begins
        new = {"id": "t2", "messages": [mail("m2", "Proposta") | {"date": ago(1), "snippet": "Topam?"}]}
        home.world.has = {"search_threads": {"threads": [new, old]}}
        (line,) = await looked(home, "gmail")
        assert "Proposta" in line and "Topam?" in line and "m2" in line
        assert await looked(home, "gmail") == []

    at_home(tmp_path, life)


def test_many_at_once_are_all_told_and_each_only_once(tmp_path: Path) -> None:
    async def life(home: Home) -> None:
        home.world.has = {"search_threads": {"threads": []}}
        assert await looked(home, "gmail") == []
        many = [came(str(number), 1) for number in range(120)]
        home.world.has = {"search_threads": paged("threads", many, 50)}
        assert len(await looked(home, "gmail")) == 120 and await looked(home, "gmail") == []
        home.world.has = {"search_threads": paged("threads", many[7:], 50)}  # they put some away
        assert await looked(home, "gmail") == []
        back = came("3", 1, mail("m200", "Re: Oferta") | {"date": ago(0)})  # and somebody answers one
        home.world.has = {"search_threads": paged("threads", [back, *many[7:]], 50)}
        (line,) = await looked(home, "gmail")
        assert "m200" in line
        ages = came("4", 24 * 9, mail("m201") | {"date": ago(0)})  # one from before they were here
        home.world.has = {"search_threads": paged("threads", [ages], 50)}
        (line,) = await looked(home, "gmail")
        assert "m201" in line

    at_home(tmp_path, life)


def test_a_long_conversation_is_read_whole(tmp_path: Path) -> None:
    async def life(home: Home) -> None:
        home.world.has = {"search_threads": {"threads": []}}
        await looked(home, "gmail")
        said = [mail(f"m{number}") | {"date": ago(24 * 7)} for number in range(6)]
        said += [mail("m6", "Re: Oferta") | {"date": ago(0)}]
        found = {"id": "t1", "messageCount": 7, "messages": said[:5]}
        home.world.has = {"search_threads": {"threads": [found]}, "get_thread": {"messages": said}}
        (line,) = await looked(home, "gmail")
        assert "m6" in line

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


def test_an_event_is_gone_only_when_the_calendar_says_so(tmp_path: Path) -> None:
    async def life(home: Home) -> None:
        def day(number: int, **more: Any) -> dict[str, Any]:
            return event(id=f"e{number}", summary=f"Dia {number}", updated=ago(90)) | more

        many = [day(number) for number in range(260)]
        home.world.has = {"list_events": paged("events", many, 250)}
        assert await looked(home, "calendar") == []
        old = day(300)  # it was set long ago, and with the days it came into these two weeks
        new = day(301, updated=ago(0))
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

    async def wake(text: str, facts: dict[str, str]) -> None:
        told.append(text)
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
    assert "50 hours old" in news.late(copied, store) and news.late(copied, store) == ""
    store.fact("late copy", str(time.time() - 25 * 3600))
    assert news.late(copied, store)


def test_a_mark_that_it_does_not_understand_does_not_stop_it(tmp_path: Path) -> None:
    async def life(home: Home) -> None:
        home.world.has = {"search_threads": {"threads": [came("1", 1)]}} | agenda(event(updated=ago(1)))
        for name in ("gmail", "calendar"):
            home.store.fact(f"news {name}", '{"ids": ["m1"], "from": ""}')  # of another time
            assert await looked(home, name) == [] == await looked(home, name)
        home.world.has = {"search_threads": {"threads": [came("1", 1), came("2", 0)]}}
        assert len(await looked(home, "gmail")) == 1

    at_home(tmp_path, life)


def test_an_account_that_does_not_answer_is_said_once(tmp_path: Path) -> None:
    async def life(home: Home) -> None:
        home.door.reroute = {name: "http://127.0.0.1:9" for name in home.door.reroute}
        (line,) = await looked(home, "gmail")
        assert "The account gmail does not answer" in line and await looked(home, "gmail") == []
        assert json.loads(home.store.fact("news gmail") or "0") == 0

    at_home(tmp_path, life)
