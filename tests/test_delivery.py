"""Stop the two processes at the handoff, with the same files and a fresh connection."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from computer.delivery import Delivery
from computer.service import Service
from genius import telegram
from genius.link import Link
from genius.store import Store
from genius.tools import Tools
from genius.window import Window
from tests.test_one_assistant import WORDS, Chat, Desk, clock


def state(desk: Desk) -> list[int]:
    rows = desk.store.db.execute("SELECT taken FROM inputs WHERE origin='person' ORDER BY id")
    return [row[0] for row in rows]


def test_the_computer_dies_after_answering_offline(short: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    desk = Desk(short, monkeypatch)
    answered = asyncio.Event()
    original = Service.flush

    async def disconnect(agent: Service, *, indicate: bool = False) -> None:
        kinds = {m["type"] for m in agent.delivery.pending}
        if "text" in kinds:
            agent.out = None
        await original(agent, indicate=indicate)
        if "turn" in kinds:
            answered.set()

    async def before() -> None:
        await desk.link.tell("person", "while offline", "1")
        await asyncio.wait_for(answered.wait(), 4)
        await asyncio.sleep(0.1)
        assert state(desk) == [1] and not desk.said

    async def after() -> None:
        await desk.link.tell("person", "still working", "2")
        await desk.until("still working")
        await asyncio.sleep(0.1)
        assert desk.said == ["heard: while offline", "heard: still working"]
        assert state(desk) == [2, 2]
        assert desk.store.turns(0)[0]["many"] == 2

    with monkeypatch.context() as cut:
        cut.setattr(Service, "flush", disconnect)
        desk.run(before)
    desk.run(after)


def test_repeated_handoffs_count_once_and_only_in_their_own_turn(tmp_path: Path) -> None:
    chat = Chat(tmp_path)
    first = chat.db.hear("person", "one", "1")
    second = chat.db.hear("person", "two", "2")
    assert first and second

    async def life() -> None:
        link = Link(chat.db, WORDS, clock(chat.db), chat.say)
        for key, row in (("a", first), ("b", second)):
            await link._heard({"type": "took", "turn": key, "receipt": key, "id": row["id"], "at": row["at"]})
        reply = {"type": "text", "turn": "a", "receipt": "reply", "text": "only one"}
        await link._heard(reply)
        for _ in range(2):
            link = Link(chat.db, WORDS, clock(chat.db), chat.say)
            done = {"type": "turn", "origin": "person", "cost": 0.5}
            await link._heard(done | {"receipt": "end-b", "turn": "b", "answered": [2]})
            await link._heard(reply)
            await link._heard(done | {"receipt": "end-a", "turn": "a", "answered": [1]})
        assert [m["text"] for m in chat.sent] == ["only one"]
        assert [row[0] for row in chat.db.db.execute("SELECT taken FROM inputs ORDER BY id")] == [2, 1]
        assert chat.db.turns(0)[0]["many"] == 2
        assert not chat.db.owed()

    asyncio.run(life())


@pytest.mark.parametrize("ending", ["refused", "unknown", "silent", "delivered"])
@pytest.mark.parametrize("more", [False, True], ids=["one-request", "another-request"])
def test_an_earlier_progress_message_cannot_cover_a_failed_or_missing_reply(
    tmp_path: Path, ending: str, more: bool
) -> None:
    store = Store(tmp_path / "genius.db")
    seen = []

    async def send(text: str) -> None:
        if text == "final":
            if ending == "refused":
                raise OSError("refused")
            if ending == "unknown":
                raise telegram.Unconfirmed()
        seen.append(text)

    async def life() -> None:
        link = Link(store, WORDS, clock(store), send)

        async def take(origin: str, text: str) -> int:
            item = store.hear(origin, text)
            assert item
            event = {"type": "took", "id": item["id"], "at": item["at"]}
            await link._heard(event | {"turn": "work", "receipt": text})
            return item["id"]

        requests = [await take("person", "first")]
        await link._heard({"type": "text", "turn": "work", "receipt": "early", "text": "progress"})
        if more:
            requests.append(await take("answer", "second"))
        if ending != "silent":
            await link._heard({"type": "text", "turn": "work", "receipt": "last", "text": "final"})
        # Context delivered to the model after its answer is not another request.
        await take("said", "context")
        done = {"type": "turn", "origin": "person", "answered": requests, "turn": "work"}
        await link._heard(done | {"receipt": "done"})
        rows = store.db.execute("SELECT taken FROM inputs WHERE origin IN ('person','answer') ORDER BY id")
        complete = ending == "delivered" or (ending == "silent" and not more)
        assert [row[0] for row in rows] == [2 if complete else 1] * len(requests)
        assert seen.count("progress") == 1 and seen.count("final") == (ending == "delivered")

    asyncio.run(life())


def test_receipts_lost_after_commit_survive_both_restarts(
    short: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = Desk(short, monkeypatch)
    send = desk.link._send
    path = short / ".genius/waiting"
    final = asyncio.Event()

    async def no_ack(message: dict[str, Any]) -> None:
        if message["type"] != "ack":
            await send(message)
        elif desk.store.turns(0):
            final.set()

    async def first() -> None:
        await desk.link.tell("person", "only once", "1")
        await asyncio.wait_for(final.wait(), 4)
        assert path.exists() and state(desk) == [2]

    async def next_connection() -> None:
        await desk.link.tell("person", "next message", "2")
        await desk.until("next message")
        for _ in range(100):
            if not path.exists():
                break
            await asyncio.sleep(0.01)
        assert not path.exists()
        assert desk.said == ["heard: only once", "heard: next message"]
        assert desk.store.turns(0)[0]["many"] == 2

    with monkeypatch.context() as cut:
        cut.setattr(desk.link, "_send", no_ack)
        desk.run(first)
    desk.store.db.close()
    desk.link.store = desk.store = Store(short / "db")
    desk.run(next_connection)


@pytest.mark.parametrize("tool", ["say", "send_file", "browser_to_them"])
def test_service_dies_after_accepting_a_tool_reply(tmp_path: Path, tool: str) -> None:
    chat = Chat(tmp_path)
    link = Link(chat.db, WORDS, clock(chat.db), chat.say, chat.send)
    source = chat.files / "slides.pdf"
    source.write_bytes(b"reviewed")
    sites = SimpleNamespace(open=dict)
    window = Window(tmp_path, "https://example.org", sites, link.clock, link.tell, "there")  # type: ignore[arg-type]
    tools = Tools(link.clock, chat.files, None, link, None, None, window, None, None)  # type: ignore[arg-type]

    async def life() -> None:
        # The first sender has not even finished. No network call for this item yet.
        async with link._sending:
            args = {"path": source.name, "text": "open", "link": "https://example.org/", "label": "there"}
            args |= {"why": "pay", "url": "https://shop.example.org/cart", "site": "example.org"}
            task = asyncio.create_task(tools._call(tool, args))
            await asyncio.sleep(0)
            assert chat.db.owed()[0]["sending"] == 0
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        source.write_bytes(b"modified")
        chat.db.db.close()
        store = Store(tmp_path / "db")
        back = Link(store, WORDS, clock(store), chat.say, chat.send)
        await asyncio.gather(back.settle(), back.settle())
        assert not store.owed() and len(chat.sent) == 1
        if tool == "browser_to_them":  # the button that came late still leads there
            kept = json.loads(store.fact("window") or "{}")
            assert kept["url"] == args["url"]
            args["link"] += kept["button"]
        if tool == "send_file":
            assert b"reviewed" in chat.sent[0]["raw"] and b"modified" not in chat.sent[0]["raw"]
        else:
            assert chat.sent[0]["reply_markup"]["inline_keyboard"] == [
                [{"url": args["link"], "text": "there"}]
            ]

    asyncio.run(life())


def test_interrupted_send_is_reported_once_without_resending(tmp_path: Path) -> None:
    chat, reached = Chat(tmp_path), asyncio.Event()

    async def unconfirmed(text: str) -> None:
        await chat.say(text)
        reached.set()
        await asyncio.Future[None]()

    async def life() -> None:
        link = Link(chat.db, WORDS, clock(chat.db), unconfirmed)
        answer = {"type": "text", "receipt": "unique", "turn": "turn", "text": "first copy"}
        task = asyncio.create_task(link._heard(answer))
        await asyncio.wait_for(reached.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert chat.db.owed()[0]["sending"] == 1
        chat.db.db.close()
        store = Store(tmp_path / "db")
        for _ in range(2):
            link = Link(store, WORDS, clock(store), chat.say)
            await link.settle()
            await link._heard(answer)
            store.tidy(-1)  # an old receipt still protects a computer that stayed offline
        assert [m["text"] for m in chat.sent] == ["first copy", WORDS["delivery_unknown"]]
        assert not store.delivered("turn") and not store.owed()

    asyncio.run(life())


def test_no_plain_fallback_or_retry_after_a_lost_reply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat = Chat(tmp_path)
    calls = []

    def lost(*args: Any, **kwargs: Any) -> None:
        calls.append(1)
        raise TimeoutError()

    monkeypatch.setattr(telegram, "OPEN", lost)
    monkeypatch.setattr(chat, "_post", telegram.Telegram._post.__get__(chat))

    async def life() -> None:
        with pytest.raises(telegram.Unconfirmed):
            await asyncio.wait_for(chat.say("a reply"), 1)

    asyncio.run(life())
    assert len(calls) == 1


def test_a_failed_transaction_never_issues_an_ack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    chat = Chat(tmp_path)
    link = Link(chat.db, WORDS, clock(chat.db), chat.say)
    receipts: list[str] = []

    async def ack(message: dict[str, Any]) -> None:
        receipts.append(message["receipt"])

    def broken(*args: Any) -> None:
        raise OSError("disk full")

    async def life() -> None:
        event = {"type": "text", "receipt": "first", "turn": "t", "text": "here"}
        monkeypatch.setattr(link, "_send", ack)
        with monkeypatch.context() as cut:
            cut.setattr(chat.db, "owe", broken)
            with pytest.raises(OSError):
                await link._heard(event)
        assert not receipts and not chat.sent
        await link._heard(event)
        assert receipts == ["first"] and len(chat.sent) == 1

    asyncio.run(life())


def test_an_old_turn_is_adopted_once_and_preserves_background_work(tmp_path: Path) -> None:
    path = tmp_path / "waiting"
    path.write_text("1")
    (tmp_path / "taken").write_text("[3,4]")
    previous = Delivery(path)
    assert previous.taken == [3, 4] and previous.falls == 1
    assert not (tmp_path / "taken").exists()
    previous.add({"type": "text", "text": "progress"})
    previous.finish({"cost": 1, "well": True}, True, 0.3, set())
    previous.save()
    after = Delivery(path)
    assert after.pending == previous.pending and not after.taken
    assert after.pending[0]["turn"] == after.pending[1]["turn"] != after.turn
    assert after.pending[1]["answered"] == [3, 4]
    assert path.stat().st_mode & 0o777 == 0o600


def test_a_later_job_can_answer_the_request_that_started_it(
    short: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = Desk(short, monkeypatch)

    async def life() -> None:
        await desk.link.tell("person", "work later", "1")
        await desk.until("work ready")
        await asyncio.sleep(0.1)
        assert desk.said == ["work ready"] and state(desk) == [2]

    desk.run(life)


def test_only_unconfirmed_inputs_remain_in_the_computers_replay_set(short: Path) -> None:
    path = short / "run"
    path.mkdir()
    delivery = Delivery(short / "waiting")
    delivery.add({"type": "took", "id": 7, "at": 80.0})
    delivery.save()
    service = Service(short, Delivery(delivery.path))

    async def replay(_reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        first = {"type": "input", "id": 7, "at": 80.0}
        for msg in [
            first,
            first | {"at": 81.0},
            first | {"at": 81.0},
            {"type": "ack", "receipt": "not a receipt"},
            {"type": "ack", "receipt": delivery.pending[0]["receipt"]},
            {"type": "stop"},
        ]:
            writer.write(json.dumps(msg).encode() + b"\n")
        await writer.drain()
        writer.close()

    async def life() -> None:
        async with await asyncio.start_unix_server(replay, path / "link.sock"):
            messages = service.messages()
            try:
                assert (await anext(messages))["at"] == 81.0
                assert service.known == {(7, 80.0), (7, 81.0)}
                assert (await anext(messages))["type"] == "stop"
                assert service.known == {(7, 81.0)} and not service.in_flight
                assert not Delivery(delivery.path).pending
            finally:
                await messages.aclose()

    asyncio.run(life())
