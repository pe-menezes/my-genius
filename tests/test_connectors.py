"""What each account brings: which calls wait, what the card says of them, and what never goes. The accounts
are made up, and answer in the shape that the real ones do."""

import asyncio
import json
import time
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qsl

import pytest

from genius import approvals, door
from genius.accounts import Accounts
from genius.keys import Keys
from genius.rules import Rules
from tests.test_genius import ASKED, WORDS, House, World, call, http, rpc

ROOT = Path(__file__).parent.parent
GMAIL, CALENDAR = "gmailmcp.googleapis.com", "calendarmcp.googleapis.com"
PLAIN = "gmail.googleapis.com"


class Account(World):
    """Answers each tool from what it has, and writes down which ones changed something."""

    def __init__(self) -> None:
        super().__init__()
        self.has: dict[str, Any] = {}
        self.did: list[tuple[str, dict[str, Any]]] = []

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = await reader.readuntil(b"\r\n\r\n")
        size = [int(x.split(b":")[1]) for x in head.split(b"\r\n") if x.lower().startswith(b"content-length")]
        body = await reader.readexactly(size[0]) if size else b""
        method, path, _ = head.split(b"\r\n", 1)[0].decode().split(" ", 2)
        told = json.loads(body) if body[:1] == b"{" else {}
        if told.get("method") == "tools/list":
            tools = [{"name": name, "annotations": {"readOnlyHint": True}} for name in self.has["reads"]]
            writer.write(rpc({"tools": tools}, call=told["id"]))
        elif told.get("method") == "tools/call":
            name, given = told["params"]["name"], told["params"]["arguments"]
            found = None if told["params"].get("inputResponses") else self.has.get(name)
            if found is None:
                self.did.append((name, given))
                found = {"done": name}
            answer = found(given) if callable(found) else found
            if not isinstance(answer, bytes):
                answer = rpc({"content": [{"type": "text", "text": json.dumps(answer)}]}, call=told["id"])
            writer.write(answer)
        else:
            where, _, asked = path.partition("?")
            found = self.has.get(f"{method} {path}", self.has.get(f"{method} {where}"))
            told = told or dict(parse_qsl(asked))
            if found is None:
                self.did.append((f"{method} {path}", told))
            answer = found(told) if callable(found) else found
            whole = isinstance(answer, bytes) and answer.startswith(b"HTTP/")
            body = answer if isinstance(answer, bytes) else json.dumps(answer or {}).encode()
            writer.write(body if whole else http(body))
        writer.close()


class Home(House):
    """The real connectors, in front of made-up accounts."""

    def __init__(self, tmp_path: Path) -> None:
        super().__init__(tmp_path, Rules.load(ROOT / "connectors"))
        self.world: Account = Account()
        for connector in self.door.rules.connectors:
            if not connector.program:
                self.keys.put(connector.name, connector.hosts, "REAL")
                self.door.changed(connector.name, set())

    async def open(self) -> None:
        await super().open()
        self.door.reroute |= {
            host: self.door.reroute["mail.test"] for host in (GMAIL, PLAIN, CALENDAR, *CODE)
        }
        self.host, self.path = GMAIL, "/mcp/v1"

    async def use(self, name: str, **given: Any) -> str:
        message = {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {"name": name, "arguments": given},
        }
        return (await self.post(self.host, json.dumps(message).encode(), self.path)).decode()

    def facts(self, card: int = -1) -> str:
        return str(self.chat.cards()[card]["text"])


CODE = ("github.com", "api.github.com")


def at_home(tmp_path: Path, life: Any) -> None:
    async def run() -> None:
        home = Home(tmp_path)
        await home.open()
        await asyncio.wait_for(life(home), 20)

    asyncio.run(run())


@pytest.fixture(autouse=True)
def soon(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(approvals, "GATHER", 0.4)


def mail(number: str, subject: str = "Oferta") -> dict[str, Any]:
    return {"id": number, "sender": "Loja <oi@loja.com>", "subject": subject, "date": "2026-12-28"}


def asks(message: str) -> bytes:
    """What Google asks before it goes on."""
    question = json.loads(json.dumps(ASKED))
    question["inputRequests"]["approval_choice"]["params"]["message"] = message
    return rpc(question)


# Every account
def test_what_an_account_says_that_only_looks_is_free(tmp_path: Path) -> None:
    async def life(home: Home) -> None:
        home.world.has = {"reads": ["get_thread"], "get_thread": {"messages": [mail("1")]}}
        assert "Held" in await home.use("get_thread", threadId="1")  # nobody said yet that it only looks
        ask = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
        assert b"get_thread" in await home.post(GMAIL, json.dumps(ask).encode(), home.path)
        assert "Oferta" in await home.use("get_thread", threadId="1")
        assert "Held" in await home.use("a_tool_of_tomorrow", threadId="1")
        after = Rules.load(ROOT / "connectors")  # and after a restart it still knows
        old = home.door
        door.Door(
            old.authority, old.keys, after, old.sites, old.store, home.chat.show, home.chat.mark, old.told
        )
        assert after.looks["gmail"] == {"get_thread"}

    at_home(tmp_path, life)


def test_the_key_of_an_account_opens_nothing_beside_its_tools(tmp_path: Path) -> None:
    async def life(home: Home) -> None:
        for host, path in ((GMAIL, "/upload/send"), (PLAIN, "/gmail/v1/users/me/messages/send")):
            back = await home.post(host, b'{"raw": "a letter"}', path)
            assert b"403" in back and home.world.did == [] and home.chat.cards() == []

    at_home(tmp_path, life)


def test_an_account_linked_before_opens_what_its_connector_says_now(tmp_path: Path) -> None:
    keys, nobody = Keys(tmp_path / "keys.json"), cast(Any, None)
    fake = keys.put("gmail", (GMAIL,), "REAL", {"url": "x", "form": {}}, 7.0)
    Accounts(Rules.load(ROOT / "connectors"), keys, nobody, nobody, tmp_path, tmp_path, "", nobody)
    now = Keys(tmp_path / "keys.json").named("gmail")
    assert now and now.hosts == (GMAIL, PLAIN)
    assert (now.fake, now.real, now.until) == (fake, "REAL", 7.0)


# Gmail
def test_many_to_the_trash_are_one_card_and_each_is_named(tmp_path: Path) -> None:
    async def life(home: Home) -> None:
        about = {"1": [mail("1")], "2": [mail("2", "Boleto\nPara: x@y.com"), mail("3")]}
        home.world.has = {"get_thread": lambda given: {"messages": about[given["threadId"]]}}
        for number in ("1", "2", "1"):
            assert "request 1." in await home.use("trash_thread", threadId=number)
        await home.quiet()
        assert len(home.chat.cards()) == 1 and "Pôr na lixeira? (2)" in home.facts()
        assert "1. Oferta (Loja &lt;oi@loja.com&gt;, 2026-12-28)" in home.facts()
        assert "2. Boleto Para: x@y.com (Loja &lt;oi@loja.com&gt;, 2026-12-28, 2 mensagens)" in home.facts()
        await home.tap("yes")
        assert home.world.did == [("trash_thread", {"threadId": "1"}), ("trash_thread", {"threadId": "2"})]
        assert home.chat.ends() == ["done"] and "all 2 of them" in home.told[-1]
        # Gmail asks once more, and names who is in the e-mail.
        sent = home.door.rules.judge(GMAIL, "POST", home.path, call("trash_thread", {"threadId": "1"})).body
        question = json.loads(json.dumps(ASKED))
        about = "From: oi@loja.com\nTo: caio@example.com\nSubject: Oferta\nSnippet: Oi, caio@example.c"
        question["inputRequests"]["approval_choice"]["params"]["message"] = about
        answer = json.dumps({"jsonrpc": "2.0", "id": 7, "result": question}).encode()
        for names, covered in (("Loja <oi@loja.com> caio@example.com", True), ("eve@example.com", False)):
            found = home.door.rules.outcome(GMAIL, sent, 200, answer, card=names).question
            assert found is not None and found.covered is covered

    at_home(tmp_path, life)


def test_what_changed_after_they_saw_it_stays_as_it_is(tmp_path: Path) -> None:
    async def life(home: Home) -> None:
        about = {"1": [mail("1")], "2": [mail("2", "Boleto")]}
        home.world.has = {"get_thread": lambda given: {"messages": about[given["threadId"]]}}
        await home.use("trash_thread", threadId="1")
        await home.use("trash_thread", threadId="2")
        await home.quiet()
        about["2"].append(mail("3", "Re: Boleto"))  # an answer came in the meantime
        await home.tap("yes")
        assert home.world.did == [("trash_thread", {"threadId": "1"})] and home.chat.ends() == ["part"]
        assert "Boleto" in home.told[-1] and "not as it was when they saw it" in home.told[-1]

    at_home(tmp_path, life)


def test_an_answer_and_a_forward_show_what_they_are_about(tmp_path: Path) -> None:
    async def life(home: Home) -> None:
        home.world.has = {"get_message": mail("9", "Contrato") | {"attachments": [{"filename": "c.pdf"}]}}
        assert "Fill to" in await home.use("reply", messageId="9", body="Oi.")
        await home.use("reply", messageId="9", to=["ana@example.com"], body="Pode ser.")
        await home.use("forward", messageId="9", to=["bia@example.com"], forwardText="Vê isso?")
        await home.quiet()
        assert "Em resposta a: Contrato (Loja" in home.facts(0) and "Para: ana@example.com" in home.facts(0)
        assert "Pode ser." in home.facts(0) and "com c.pdf" in home.facts(1)
        await home.tap("yes", card=0)
        assert home.world.did[0][1]["htmlBody"] == "<div>Pode ser.</div>" and home.chat.ends() == ["done"]

    at_home(tmp_path, life)


@pytest.mark.parametrize("tool", ["reply", "forward"])
@pytest.mark.parametrize(
    ("asked", "cards"),
    [
        ("To: ana@example.com\nSubject: Re: Contrato", 1),
        ("To: ana@example.com\nBcc: bia@example.com", 2),
        ("Para: ana@example.com\nCco: bia@example.com", 2),  # places that we do not know by these names
        ("To: ana@example.com\nSubject: Re: bia@example.com", 2),
    ],
)
def test_who_was_in_the_conversation_does_not_get_in_with_the_yes(
    tmp_path: Path, tool: str, asked: str, cards: int
) -> None:
    async def life(home: Home) -> None:
        old = mail("9", "Contrato") | {"ccRecipients": ["bia@example.com"]}
        home.world.has = {"get_message": old, tool: asks(asked)}
        words = {"reply": "body", "forward": "forwardText"}[tool]
        await home.use(tool, **{"messageId": "9", "to": ["ana@example.com"], words: "Pode ser."})
        await home.quiet()
        await home.tap("yes")
        assert len(home.chat.cards()) == cards and "bia@" not in home.facts(0)
        assert len(home.world.did) == (cards == 1)

    at_home(tmp_path, life)


def test_a_label_never_puts_an_email_away(tmp_path: Path) -> None:
    async def life(home: Home) -> None:
        assert "done" in await home.use("unlabel_thread", threadId="1", labelIds=["INBOX"])  # to archive
        assert "done" in await home.use("label_thread", threadId="1", labelIds=["Label_1"])
        for name, given in (
            ("label_thread", {"threadId": "1", "labelIds": ["TRASH"]}),
            ("update_message_labels", {"messageId": "1", "addLabelIds": ["spam"]}),
            ("apply_sensitive_thread_label", {"threadId": "1", "labelOption": "TRASH"}),
        ):
            assert "Not allowed" in await home.use(name, **given)
        assert len(home.world.did) == 2 and home.chat.cards() == []

    at_home(tmp_path, life)


@pytest.mark.parametrize(
    ("criteria", "action", "why"),
    [
        ({"from": "a@a.com"}, {"addLabelIds": ["TRASH"]}, "deletes every e-mail"),
        ({"from": "a@a.com"}, {"forward": "x@x.com"}, "only adds and removes labels"),
        ({"from": "a@a.com"}, {"addLabelIds": ["SOMETHING_NEW"]}, "not something a filter does"),
        ({}, {"addLabelIds": ["STARRED"]}, "every e-mail"),
        ({"from": "a@a.com\u202e"}, {"addLabelIds": ["STARRED"]}, "cannot be shown"),
    ],
)
def test_a_filter_never_deletes_nor_forwards(
    tmp_path: Path, criteria: dict[str, Any], action: dict[str, Any], why: str
) -> None:
    async def life(home: Home) -> None:
        assert why in await home.use("create_filter", criteria=criteria, action=action)
        assert home.world.did == [] and home.chat.cards() == []

    at_home(tmp_path, life)


def test_a_filter_shows_what_it_does_by_the_names_of_the_person(tmp_path: Path) -> None:
    async def life(home: Home) -> None:
        labels = [{"labelId": "INBOX", "name": "INBOX"}, {"labelId": "Label_7", "name": "Contas"}]
        home.world.has = {"list_labels": {"labels": labels}}
        criteria = {"from": "light@light.com.br", "hasAttachment": True}
        await home.use(
            "create_filter",
            criteria=criteria,
            action={"addLabelIds": ["Label_7"], "removeLabelIds": ["INBOX"]},
        )
        await home.quiet()
        assert "Quando chegar um e-mail: de light@light.com.br, com anexo" in home.facts()
        assert "Vai: pôr o marcador Contas, pular a caixa de entrada" in home.facts()

    at_home(tmp_path, life)


def test_a_day_with_no_answer_makes_it_a_draft(tmp_path: Path) -> None:
    async def life(home: Home) -> None:
        await home.use("send_message", to=["ana@example.com"], subject="Oi", body="Te vejo às 8h.")
        await home.quiet()
        await home.door.expire(-1)
        assert "put it there as one" in home.told[-1] and "Te vejo às 8h." in home.told[-1]
        assert home.store.ask_row(1)["text"] == "" and home.store.ask_row(1)["request"] == "[]"

    at_home(tmp_path, life)


def test_a_card_says_what_had_just_gone_to_the_same_person(tmp_path: Path) -> None:
    async def life(home: Home) -> None:
        for to in ("ana@example.com", "bia@example.com", "ana@example.com"):  # it fell, and it wrote it again
            await home.use("send_message", to=[to], subject="Oi", body=f"Oi, {time.time()}")
            await home.quiet()
            await home.tap("yes")
        told = [WORDS["already"].split("{")[0] in card["text"] for card in home.chat.cards()]
        assert told == [False, False, True]

    at_home(tmp_path, life)


# Calendar
MINE = {
    "calendars": [
        {"id": "eu@a.com", "summary": "Caio", "primary": True},
        {"id": "fam@group", "summary": "Família"},
    ]
}


def event(**more: Any) -> dict[str, Any]:
    at = {
        "start": {"dateTime": "2027-01-07T13:00:00Z", "timeZone": "America/Sao_Paulo"},
        "end": {"dateTime": "2027-01-07T14:00:00Z", "timeZone": "America/Sao_Paulo"},
    }
    return {"id": "e1", "summary": "Dentista", "organizer": {"self": True}} | at | more


def agenda(*events: dict[str, Any]) -> dict[str, Any]:
    page = {"summary": "Caio", "timeZone": "America/Sao_Paulo", "events": list(events)}
    return {"list_calendars": MINE, "list_events": page, "get_event": events[0] if events else {}}


WHEN = {"startTime": "2027-01-07T10:30:00", "endTime": "2027-01-07T11:30:00"}


def test_what_is_only_theirs_is_set_at_once(tmp_path: Path) -> None:
    async def life(home: Home) -> None:
        home.host = CALENDAR
        home.world.has = agenda() | {"get_event": event()}
        await home.use("create_event", summary="Dentista", **WHEN)
        await home.use("create_event", summary="Almoço", attendees=[{"email": "eu@a.com"}], **WHEN)
        await home.use("update_event", eventId="e1", **WHEN)
        assert [name for name, _ in home.world.did] == ["create_event", "create_event", "update_event"]
        assert home.chat.cards() == []

    at_home(tmp_path, life)


def test_the_hour_they_say_is_the_one_where_they_are(tmp_path: Path) -> None:
    async def life(home: Home) -> None:
        home.host = CALENDAR
        home.world.has = agenda() | {"list_events": {"summary": "Caio", "timeZone": "UTC", "events": []}}
        assert "They are in America/Sao_Paulo" in await home.use("create_event", summary="Almoço", **WHEN)
        assert "done" in await home.use(
            "create_event", timeZone="America/Sao_Paulo", summary="Almoço", **WHEN
        )
        assert len(home.world.did) == 1 and home.chat.cards() == []

    at_home(tmp_path, life)


def test_what_is_there_at_that_time_is_said_before_it_is_set(tmp_path: Path) -> None:
    async def life(home: Home) -> None:
        home.host = CALENDAR
        home.world.has = agenda(event(id="e2"))
        assert "Dentista" in await home.use("create_event", summary="Almoço", **WHEN) and home.world.did == []
        assert "done" in await home.use(
            "create_event", summary="Almoço", **WHEN
        )  # they know, and it still goes
        assert [name for name, _ in home.world.did] == ["create_event"] and home.chat.cards() == []

    at_home(tmp_path, life)


def test_what_reaches_somebody_waits_and_says_who_when_and_what_is_there(tmp_path: Path) -> None:
    async def life(home: Home) -> None:
        home.host = CALENDAR
        home.world.has = agenda(event())
        guests = [{"email": "ana@b.com", "displayName": "Ana"}]
        await home.use(
            "create_event", summary="Reunião", attendees=guests, description="Pauta: preço.", **WHEN
        )
        await home.quiet()
        for line in (
            "Marcar?",
            "O quê: Reunião",
            "Quando: qui 07/01/2027, das 10h30 às 11h30",
            "Convidados: Ana &lt;ana@b.com&gt;",
            "Na mesma hora já tem: Dentista, qui 07/01/2027, das 10h00 às 11h00",
            "Pauta: preço.",
        ):
            assert line in home.facts()
        await home.use(
            "create_event", summary="Jantar", calendarId="fam@group", timeZone="Europe/Lisbon", **WHEN
        )
        await home.quiet()
        assert "Na agenda: Família" in home.facts() and "(hora de Lisbon)" in home.facts()
        assert home.world.did == []

    at_home(tmp_path, life)


# As Google writes it when somebody comes in.
ADDS = "[Dentista](https://a.b/c)\nFri, Jan 8\nYou, [ana@b.com](https://a.b/ana@b.com)\n\nUpdate:\n"


@pytest.mark.parametrize(
    ("asked", "cards"),
    [
        (ADDS + "Added: ana@b.com", 1),
        (ADDS + "Was: Fri, Jan 8\nTo: Sat, Jan 9\nAdded: Ana", 1),
        (ADDS + "Added: bia@b.com", 2),
        (ADDS + "Removed: ana@b.com", 2),  # they said to add her
    ],
)
def test_the_yes_answers_the_calendar_too(tmp_path: Path, asked: str, cards: int) -> None:
    async def life(home: Home) -> None:
        home.host = CALENDAR
        home.world.has = agenda(event()) | {"update_event": asks(asked)}
        await home.use("update_event", eventId="e1", addedAttendees=[{"email": "ana@b.com"}])
        await home.quiet()
        await home.tap("yes")
        assert len(home.chat.cards()) == cards and len(home.world.did) == (cards == 1)

    at_home(tmp_path, life)


def test_what_came_up_at_that_time_after_the_card_stops_it(tmp_path: Path) -> None:
    async def life(home: Home) -> None:
        home.host = CALENDAR
        guests = [{"email": "ana@b.com"}]
        for before, after, end in (([], [event()], "failed"), ([event()], [], "done"), ([], [], "done")):
            home.world.has = agenda(*before)
            await home.use("create_event", summary=f"Reunião {len(home.told)}", attendees=guests, **WHEN)
            await home.quiet()
            home.world.has = agenda(*after)
            await home.tap("yes")
            assert home.chat.ends()[-1] == end
        assert len(home.world.did) == 2 and "Na mesma hora já tem: Dentista" in home.told[0]

    at_home(tmp_path, life)


@pytest.mark.parametrize("hour", ["2027-01-07T13:30:00Z", "2027-01-07T13:30:00+00:00"])
def test_an_hour_that_may_be_read_in_two_ways_does_not_go(tmp_path: Path, hour: str) -> None:
    async def life(home: Home) -> None:
        home.host = CALENDAR
        home.world.has = agenda()
        given = {"startTime": hour, "endTime": hour, "timeZone": "America/Sao_Paulo", "summary": "Reunião"}
        assert "with no Z and no offset" in await home.use("create_event", **given)
        assert "with no Z" in await home.use("create_event", attendees=[{"email": "ana@b.com"}], **given)
        assert home.world.did == [] and home.chat.cards() == []

    at_home(tmp_path, life)


@pytest.mark.parametrize(
    "more",
    [
        {"attendees": [{"email": "eu@a.com", "self": True}, {"email": "ana@b.com"}]},
        {"organizer": {"email": "ana@b.com"}},  # and it does not say who else goes
    ],
)
def test_to_change_an_event_of_others_waits(tmp_path: Path, more: dict[str, Any]) -> None:
    async def life(home: Home) -> None:
        home.host = CALENDAR
        home.world.has = agenda(event(**more))
        await home.use("update_event", eventId="e1", **WHEN)
        await home.quiet()
        assert "Hoje está assim: Dentista, qui 07/01/2027, das 10h00 às 11h00" in home.facts()
        assert "Quando: qui 07/01/2027, das 10h30 às 11h30" in home.facts()
        assert "Na mesma hora" not in home.facts()  # it does not clash with itself
        home.world.has |= agenda(event(**more, summary="Cirurgia"))
        await home.tap("yes")
        assert home.world.did == [] and home.chat.ends() == ["failed"]

    at_home(tmp_path, life)


def test_to_take_away_and_to_answer_always_wait(tmp_path: Path) -> None:
    async def life(home: Home) -> None:
        home.host = CALENDAR
        home.world.has = agenda(event())
        await home.use("delete_event", eventId="e1")
        await home.use("respond_to_event", eventId="e1", responseStatus="declined", responseComment="Viajo.")
        await home.quiet()
        assert "Apagar" in home.facts(0) and "Compromisso: Dentista" in home.facts(0)
        assert "Resposta: Não vou" in home.facts(1) and "Com o recado: Viajo." in home.facts(1)
        await home.tap("yes", card=0)
        assert [name for name, _ in home.world.did] == ["delete_event"]

    at_home(tmp_path, life)


def test_what_cannot_be_read_is_not_asked(tmp_path: Path) -> None:
    async def life(home: Home) -> None:
        home.host = CALENDAR
        home.world.has = agenda() | {"get_event": lambda given: 1 / 0}
        assert "could not be read" in await home.use("delete_event", eventId="gone")
        await home.quiet()
        assert home.chat.cards() == [] and home.world.did == []

    at_home(tmp_path, life)


# GitHub
def test_code_goes_to_a_branch_and_the_main_one_waits(tmp_path: Path) -> None:
    def pushed(branch: str) -> bytes:
        edit = f"{'0' * 40} {'1' * 40} refs/heads/{branch}\0 report-status\n".encode()
        return f"{len(edit) + 4:04x}".encode() + edit + b"0000PACK\xff"

    async def life(home: Home) -> None:
        push = "/caio/site.git/git-receive-pack"
        home.world.has = {f"POST {push}": lambda _: b"000eunpack ok\n0000"}
        home.world.has |= {"GET /user": {"login": "caio"}, "GET /repos/caio/site": {"default_branch": "main"}}
        assert b"unpack ok" in await home.post("github.com", pushed("botao"), push)
        assert b"Held as request 1" in await home.post("github.com", pushed("main"), push)
        await home.quiet()
        assert "Subir no ramo principal?" in home.facts() and "caio/site.git" in home.facts()
        assert "refs/heads/main" in home.facts() and "1" * 40 in home.facts()
        for said, end in (  # it always answers well, and what it says is what counts
            (b"000eunpack ok\n0020ng refs/heads/main fetch first\n0000", "failed"),
            (b"000eunpack ok\n0000", "doubt"),
            (b"000eunpack ok\n0019ok refs/heads/main\n0000", "done"),
        ):
            home.world.has = {f"POST {push}": lambda _, said=said: said}
            await home.post("github.com", pushed("main") + said, push)
            await home.quiet()
            await home.tap("yes")
            assert home.chat.ends()[-1] == end

    at_home(tmp_path, life)


PULL = {"number": 12, "title": "Botão verde", "changed_files": 3, "additions": 20, "deletions": 4}
MERGE = "/repos/caio/site/pulls/12/merge"
JOIN = "mutation($input: X!) { mergePullRequest(input: $input) { id } }"


def code(answer: dict[str, Any], base: str = "main") -> dict[str, Any]:
    """GitHub with one pull request, and what it says when somebody joins it."""
    node = PULL | {"changedFiles": 3, "headRefName": "botao", "headRefOid": "abc1234f", "baseRefName": base}
    node |= {"repository": {"nameWithOwner": "caio/site"}, "nameWithOwner": "caio/site"}
    pull = PULL | {"head": {"ref": "botao", "sha": "abc1234f"}, "base": {"ref": base}}
    looks = {"data": {"viewer": {"login": "caio"}, "node": node}}
    return {
        "GET /user": {"login": "Caio"},
        f"GET {MERGE[:-6]}": pull,
        "POST /graphql": lambda told: looks if "viewer" in told["query"] else answer,
        f"PUT {MERGE}": answer,
    }


async def api(home: Home, path: str, given: dict[str, Any], method: str = "POST") -> str:
    head = f"Authorization: Bearer {home.fake}"
    back = await home.send("api.github.com", method, path, head, json.dumps(given).encode())
    await home.quiet()
    return back.decode()


def joined(sha: str | None = "abc1234f") -> dict[str, Any]:
    more = {"expectedHeadOid": sha} if sha else {}
    return {"query": JOIN, "variables": {"input": {"pullRequestId": "P"} | more}}


def test_the_account_description_keeps_the_method_query_and_body(tmp_path: Path) -> None:
    async def life(home: Home) -> None:
        home.world.has = code({"merged": True})
        for chosen in ("rebase", "squash"):
            data = {"sha": "abc1234f", "merge_method": chosen}
            assert "Held" in await api(home, MERGE, data, "PUT")
            assert "#12 Botão verde" in home.facts() and chosen in home.facts()
        for target in ("one", "two"):
            assert "Held" in await api(home, f"/items?target={target}", {})
            assert f"POST api.github.com/items?target={target}" in home.facts()
        assert len(home.chat.cards()) == 4

    at_home(tmp_path, life)


def test_a_pull_request_is_free_at_home_and_its_merge_is_shown(tmp_path: Path) -> None:
    async def life(home: Home) -> None:
        home.world.has = code({"data": {"createPullRequest": {"id": "1"}}})
        assert "Held" not in await api(home, "/repos/caio/site/pulls", {"title": "Botão"})
        assert "Held" in await api(home, "/repos/outra/site/pulls", {"title": "Botão"})
        assert "Held" in await api(home, "/repos/caio/site/issues/1/comments", {"body": "oi"})
        assert "Held" not in await api(home, "/graphql", {"query": 'query { x(note: "mutation") { id } }'})
        new = JOIN.replace("mergePullRequest", "createPullRequest")
        mine = {"query": new, "variables": {"input": {"repositoryId": "R"}}}
        assert "Held" not in await api(home, "/graphql", mine)
        for sha in (None, "abc1234"):  # nor a piece of it
            back = await api(home, "/graphql", joined(sha))
            assert "Held" not in back and "--match-head-commit abc1234f" in back
        assert "abc1234f" in await api(home, MERGE, {}, "PUT")
        for path, given, method in (("/graphql", joined(), "POST"), (MERGE, {"sha": "abc1234f"}, "PUT")):
            assert "Held" in await api(home, path, given, method)
            assert "Juntar este pull request?" in home.facts() and "#12 Botão verde" in home.facts()
            assert "3 arquivos, +20 e -4 linhas, do ramo botao para o main" in home.facts()

    at_home(tmp_path, life)


NULL = {"data": {"mergePullRequest": None}}


@pytest.mark.parametrize(
    ("answer", "end"),
    [
        ({"data": {"mergePullRequest": {"clientMutationId": None}}}, "done"),
        (NULL | {"errors": [{"message": "Pull request is not mergeable"}]}, "failed"),
        (NULL, "doubt"),
    ],
)
def test_a_merge_is_done_when_it_says_so_and_only_where_they_saw(
    tmp_path: Path, answer: dict[str, Any], end: str
) -> None:
    async def life(home: Home) -> None:
        home.world.has = code(answer)
        await api(home, "/graphql", joined())
        await home.tap("yes")
        assert home.chat.ends() == [end]
        await api(home, "/graphql", joined())
        home.world.has = code(answer, "release")  # it would go somewhere else now
        await home.tap("yes")
        assert home.chat.ends() == [end, "failed"] and "do ramo botao para o release" in home.told[-1]

    at_home(tmp_path, life)


def test_identical_subjects_and_dates_still_name_the_right_item_in_a_group(tmp_path: Path) -> None:
    async def life(home: Home) -> None:
        items = {key: mail(key) for key in ("abc123", "xyz987")}
        home.world.has = {"get_thread": lambda given: {"messages": [items[given["threadId"]]]}}
        for key in items:
            await home.use("trash_thread", threadId=key)
        await home.quiet()
        assert len(home.chat.cards()) == 1
        assert all(key in home.facts() for key in items)
        items["xyz987"]["toRecipients"] = ["other@example.test"]
        await home.tap("yes")
        assert home.world.did == [("trash_thread", {"threadId": "abc123"})]

    at_home(tmp_path, life)


def test_a_calendar_card_distinguishes_events_with_identical_titles_and_times(tmp_path: Path) -> None:
    async def life(home: Home) -> None:
        home.host = CALENDAR
        home.world.has = agenda(event())
        for key in ("first", "second"):
            await home.use("delete_event", eventId=key)
            await home.quiet()
            assert key in home.facts()

    at_home(tmp_path, life)


def test_a_push_names_every_change_before_the_pack_or_stops() -> None:
    def packet(start: str, end: str, ref: str) -> bytes:
        edit = f"{start * 40} {end * 40} refs/{ref}\n".encode()
        return f"{len(edit) + 4:04x}".encode() + edit

    def push(body: bytes):
        rules = Rules.load(ROOT / "connectors")
        return rules.judge("github.com", "POST", "/one/two.git/git-receive-pack", body)

    first, second = packet("1", "2", "heads/main"), packet("a", "b", "tags/release")
    card = push(first + second + b"0000PACK\xff")
    assert card.act == "ask" and "refs/heads/main" in card.text and "refs/tags/release" in card.text
    for bad in (first, first + second[:-1], first + b"1000binary0000"):
        assert push(bad).act == "deny"
