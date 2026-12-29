"""The parts that decide what goes out. The rig (`tests/rig`) covers the whole thing with a real harness."""

import asyncio
import json
import ssl
import time
from pathlib import Path
from typing import Any

import pytest

from computer.agent import Speech
from genius.ca import Authority
from genius.door import Door
from genius.keys import Keys, Leak
from genius.rules import Rules
from genius.store import Store
from genius.telegram import dressed, pieces

ROOT = Path(__file__).parent.parent
MAIL = """
name = "mail"
hosts = ["mail.test"]
mcp = "https://mail.test/mcp"
[tools]
free = ["search"]
deny = ["wipe"]
labels = { to = "Para", bcc = "Cópia oculta", files = "Anexo", thread = "Vai como resposta.", body = "" }
[tools.instead]
reply = "Use send_message with to."
"send_message.draft" = "Fill to and body."
"""


def call(name: str, arguments: dict[str, Any] | None = None) -> bytes:
    params = {"name": name, "arguments": arguments or {}}
    return json.dumps({"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": params}).encode()


@pytest.fixture
def rules(tmp_path: Path) -> Rules:
    (tmp_path / "c/mail").mkdir(parents=True)
    (tmp_path / "c/mail/connector.toml").write_text(MAIL)
    return Rules.load(tmp_path / "c")


def test_only_what_a_connector_calls_free_goes_without_asking(rules: Rules) -> None:
    def act(body: bytes) -> str:
        return rules.judge("mail.test", "POST", "/mcp", body).act

    assert act(call("search")) == "pass"
    assert act(call("send_message")) == "ask"
    assert act(call("a tool that appeared yesterday")) == "ask"
    assert act(call("wipe")) == "deny"
    assert act(b"[" + call("search") + b"," + call("send_message") + b"]") == "deny"
    assert act(b'{"method": "tools/call", broken') == "deny"


def test_the_card_shows_every_argument(rules: Rules) -> None:
    file = {"filename": "a.pdf", "content": "A" * 8192}
    given = {"body": "Oi.", "to": ["ana@example.com"], "bcc": ["x@example.com"], "files": [file]}
    detail = rules.judge(
        "mail.test", "POST", "/mcp", call("send_message", given | {"thread": "1a", "odd": 3})
    )
    lines = ["Para: ana@example.com", "Cópia oculta: x@example.com", "Anexo: a.pdf (6 KB)"]
    assert detail.detail == "\n".join([*lines, "Vai como resposta.", "odd: 3", "", "Oi."])


def test_what_the_card_cannot_show_goes_another_way(rules: Rules) -> None:
    for body, hint in (
        (call("reply", {"id": "1"}), "Use send_message with to."),
        (call("send_message", {"to": "ana", "draft": "9"}), "Fill to and body."),
    ):
        verdict = rules.judge("mail.test", "POST", "/mcp", body)
        assert (verdict.act, verdict.detail) == ("deny", hint)


def test_the_connectors_of_the_house() -> None:
    house = Rules.load(ROOT / "connectors")
    push = "/pe/x.git/git-receive-pack"
    assert house.judge("github.com", "POST", push, b"00 11 refs/heads/main\0").act == "ask"
    assert house.judge("github.com", "POST", push, b"00 11 refs/heads/fix\0").act == "pass"
    assert house.judge("github.com", "POST", "/pe/x.git/git-upload-pack", b"").act == "pass"
    gmail = "gmailmcp.googleapis.com"
    assert house.judge(gmail, "POST", "/mcp/v1", call("get_thread")).act == "pass"
    assert house.judge(gmail, "POST", "/mcp/v1", call("send_message")).act == "ask"


def test_a_key_works_only_on_its_own_site(tmp_path: Path) -> None:
    keys = Keys(tmp_path / "keys.json")
    fake = keys.put("mail", (".mail.test",), "REAL").encode()
    head, _, used = keys.swap("api.mail.test", b"Authorization: Bearer " + fake, b"")
    assert (head, used) == (b"Authorization: Bearer REAL", ["mail"])
    with pytest.raises(Leak):
        keys.swap("mail.test.evil.com", b"GET /?k=" + fake, b"")
    with pytest.raises(Leak):
        keys.swap("evil.com", b"POST /", b"k=" + fake)
    assert keys.hide(b"token=REAL") == b"token=" + fake
    assert (tmp_path / "keys.json").stat().st_mode & 0o077 == 0
    assert keys.put("mail", (".mail.test",), "NEW").encode() == fake
    assert keys.put("model", ("api.anthropic.com",), "sk-ant-oat01-REALREAL").startswith(
        "sk-ant-oat01-genius-"
    )
    assert "REAL" not in keys.put("github", ("github.com",), "ghp_REALREALREAL")


def test_a_key_inside_basic_auth(tmp_path: Path) -> None:
    from base64 import b64decode, b64encode

    keys = Keys(tmp_path / "keys.json")
    fake = keys.put("github", ("github.com",), "REAL")
    line = b"Authorization: Basic " + b64encode(f"x-access-token:{fake}".encode())
    head, _, _ = keys.swap("github.com", b"GET / HTTP/1.1\r\n" + line, b"")
    assert b64decode(head.rsplit(b" ", 1)[1]) == b"x-access-token:REAL"
    with pytest.raises(Leak):
        keys.swap("evil.com", b"GET / HTTP/1.1\r\n" + line, b"")


def test_an_account_gets_its_next_key_by_itself(tmp_path: Path) -> None:
    asked: list[bytes] = []

    async def account(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        asked.append(await reader.readuntil(b"refresh_token=OLD"))
        body = b'{"access_token": "SECOND", "refresh_token": "ROTATED", "expires_in": 3600}'
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(body) + body)
        writer.close()

    async def go() -> None:
        server = await asyncio.start_server(account, "127.0.0.1", 0)
        url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/token"
        keys = Keys(tmp_path / "keys.json")
        fake = keys.put("mail", ("mail.test",), "FIRST", {"url": url, "form": {"refresh_token": "OLD"}})
        assert [key.name for key in keys.stale("mail.test")] == ["mail"] and keys.stale("other.test") == []
        await asyncio.to_thread(keys.renew, keys.stale("mail.test")[0])
        again = Keys(tmp_path / "keys.json")
        assert again.stale("mail.test") == [] and len(asked) == 1
        assert again.swap("mail.test", b"Bearer " + fake.encode(), b"")[0] == b"Bearer SECOND"
        assert again.all[0].renew["form"] == {"refresh_token": "ROTATED"}

    asyncio.run(go())


def test_a_request_is_settled_once(tmp_path: Path) -> None:
    store = Store(tmp_path / "db")
    ask = store.ask("Send?", "to: ana", {})
    assert store.settle(ask, "yes") and not store.settle(ask, "yes") and not store.settle(ask, "no")
    old = store.ask("Send?", "to: ana", {})
    assert [row["id"] for row in store.expire(-1)] == [old]
    assert not store.settle(old, "yes")


def test_an_alarm_rings_once_and_a_repeated_one_does_not_pile_up(tmp_path: Path) -> None:
    store, now = Store(tmp_path / "db"), time.time()
    store.alarm(now - 1, "leave", "say")
    store.alarm(now - 10 * 3600, "water", "say", every=3600)
    assert sorted(row["text"] for row in store.due(now)) == ["leave", "water"]
    assert store.due(now) == []
    assert [row["text"] for row in store.due(now + 3601)] == ["water"]


def test_a_long_answer_is_cut_between_paragraphs() -> None:
    text = "\n\n".join(["word " * 300] * 6)
    parts = pieces(text)
    assert all(len(part) <= 4000 for part in parts)
    assert "".join("".join(parts).split()) == "".join(text.split())
    assert pieces("  \n ") == []


def test_the_chat_shows_what_the_model_marked() -> None:
    assert dressed("às **22h**, *já* e `a<b`") == "às <b>22h</b>, <i>já</i> e <code>a&lt;b</code>"
    assert (
        dressed("[Site](https://a.com/x_y_z?a=1&b=2)") == '<a href="https://a.com/x_y_z?a=1&amp;b=2">Site</a>'
    )
    assert dressed("- um\n  - dois\n## Três") == "• um\n  • dois\n<b>Três</b>"
    for plain in ("2 * 3 * 4", "nome_do_arquivo", "https://a.com/_x_/"):
        assert dressed(plain) == plain
    assert dressed("```py\n**a**\n```") == "<pre>**a**</pre>"


def text(words: str) -> dict[str, Any]:
    return {"type": "text", "text": words}


def job(what: str, name: str = "1") -> dict[str, Any]:
    return {"type": what, "job": name}


TOOL, IDLE, WOKE = (
    {"type": "tool", "name": "x"},
    {"type": "idle", "own": False},
    {"type": "idle", "own": True},
)


def heard(speech: Speech, *events: dict[str, Any]) -> list[str]:
    return [words for event in events for words in speech.hear(event)]


def test_what_it_writes_between_two_tools_stays_with_it(tmp_path: Path) -> None:
    speech = Speech(tmp_path / "waiting")
    speech.took("person")
    turn = [text("Já faço."), TOOL, text("shorten the title"), TOOL, text("Pronto."), IDLE]
    assert heard(speech, *turn) == ["Já faço.", "Pronto."]
    speech.took("event")
    assert heard(speech, text("a"), TOOL, text("b"), IDLE) == []
    speech.took("person")
    assert heard(speech, TOOL, text("NOTHING"), IDLE) == []


@pytest.mark.parametrize(("origin", "reaches"), [("person", ["Terminou."]), ("event", [])])
def test_work_that_ends_in_the_background_still_answers(
    tmp_path: Path, origin: str, reaches: list[str]
) -> None:
    speech = Speech(tmp_path / "waiting")
    speech.took(origin)  # it ends when nothing else is going on
    heard(speech, TOOL, job("job"), IDLE)
    assert heard(speech, job("job_ended"), text("Terminou."), WOKE) == reaches
    speech.took(origin)  # it ends while another answer is going out, and is only told in the next turn
    heard(speech, TOOL, job("job"), IDLE)
    speech.took("person")
    assert heard(speech, job("job_ended"), text("São 56."), IDLE) == ["São 56."]
    assert heard(speech, text("Terminou."), WOKE) == reaches
    speech.took(origin)  # it is told in the middle of a turn that nobody waits for
    heard(speech, TOOL, job("job"), IDLE)
    speech.took("event")
    assert heard(speech, TOOL, job("job_ended"), job("job_told"), text("Terminou."), IDLE) == reaches


def test_a_restart_does_not_forget_who_waits(tmp_path: Path) -> None:
    speech = Speech(tmp_path / "waiting")
    speech.took("person")
    assert Speech(tmp_path / "waiting").asked
    heard(speech, TOOL, job("job"), text("Te aviso."), IDLE)
    assert Speech(tmp_path / "waiting").asked  # the turn is over, and the work they wait for is not
    heard(speech, job("job_ended"), text("Terminou."), WOKE)
    assert not Speech(tmp_path / "waiting").asked


class World:
    """A server outside, that only sees what the door lets through."""

    def __init__(self) -> None:
        self.got: list[bytes] = []

    async def serve(self) -> str:
        server = await asyncio.start_server(self._client, "127.0.0.1", 0)
        return f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = await reader.readuntil(b"\r\n\r\n")
        size = next(
            (int(x.split(b":")[1]) for x in head.split(b"\r\n") if x.lower().startswith(b"content-length")), 0
        )
        self.got.append(head + await reader.readexactly(size))
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 7\r\nX-Echo: REAL\r\n\r\narrived")
        writer.close()


class House:
    def __init__(self, tmp_path: Path, rules: Rules, patience: float) -> None:
        self.cards: list[tuple[int, str, str]] = []
        self.told: list[str] = []
        (tmp_path / "ca").mkdir()
        self.world, self.tmp = World(), tmp_path
        self.keys, self.store = Keys(tmp_path / "keys.json"), Store(tmp_path / "db")
        self.fake = self.keys.put("mail", ("mail.test",), "REAL")

        async def card(*what: object) -> None:
            self.cards.append(what)  # type: ignore[arg-type]

        async def told(text: str) -> None:
            self.told.append(text)

        authority = Authority(tmp_path, tmp_path / "ca")
        self.door = Door(authority, self.keys, rules, self.store, card, told, patience=patience)

    async def open(self) -> None:
        address = await self.world.serve()
        self.door.reroute = {"mail.test": address, "evil.test": address}
        self.port = (await self.door.serve("127.0.0.1", 0)).sockets[0].getsockname()[1]

    async def post(self, host: str, body: bytes) -> bytes:
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        writer.write(f"CONNECT {host}:443 HTTP/1.1\r\nHost: {host}\r\n\r\n".encode())
        assert b"200" in await reader.readuntil(b"\r\n\r\n")
        await writer.start_tls(
            ssl.create_default_context(cafile=self.tmp / "ca/ca.pem"), server_hostname=host
        )
        top = f"POST /mcp HTTP/1.1\r\nHost: {host}\r\nAuthorization: Bearer {self.fake}\r\n"
        writer.write(f"{top}Content-Length: {len(body)}\r\n\r\n".encode() + body)
        return await reader.read()


def test_the_door_swaps_the_key_and_hides_it_on_the_way_back(tmp_path: Path, rules: Rules) -> None:
    async def run() -> None:
        house = House(tmp_path, rules, 5)
        await house.open()
        back = await house.post("mail.test", call("search"))
        assert back.endswith(b"arrived") and b"REAL" not in back
        assert b"Bearer REAL" in house.world.got[0] and house.fake.encode() not in house.world.got[0]
        assert b"403" in await house.post("evil.test", b"{}")
        assert len(house.world.got) == 1

    asyncio.run(run())


def test_nothing_goes_out_before_the_yes_and_then_it_goes_once(tmp_path: Path, rules: Rules) -> None:
    async def run() -> None:
        house = House(tmp_path, rules, 0.3)
        await house.open()
        held = await house.post("mail.test", call("send_message", {"to": "ana"}))
        assert b"Held as request 1" in held and house.world.got == []
        assert house.cards == [(1, "mail: send_message", "Para: ana")]
        assert await house.door.decide(1, True) == "yes"
        assert await house.door.decide(1, True) == "yes"  # the second tap reads the state and sends nothing
        assert len(house.world.got) == 1 and b'"to": "ana"' in house.world.got[0]
        assert len(house.told) == 1 and "arrived" in house.told[0]
        await house.post("mail.test", call("send_message"))
        assert await house.door.decide(2, False) == "no"
        assert len(house.world.got) == 1

    asyncio.run(run())
