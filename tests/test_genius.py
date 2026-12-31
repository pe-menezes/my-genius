"""The parts that decide what goes out. The rig (`tests/rig`) covers the whole thing with a real harness."""

import asyncio
import hashlib
import json
import re
import sqlite3
import ssl
import tempfile
import tomllib
from base64 import b64encode
from collections.abc import Awaitable, Callable
from dataclasses import replace
from html import unescape
from pathlib import Path
from typing import Any

import pytest

from computer.agent import Agent
from computer.conversation import Conversation
from genius import telegram
from genius.ca import Authority
from genius.door import Door
from genius.keys import Keys, Leak
from genius.rules import Rules
from genius.sites import Sites
from genius.store import Store
from genius.telegram import Refused, Telegram, dressed, length, pieces

ROOT = Path(__file__).parent.parent
MAIL = """
name = "mail"
hosts = ["mail.test"]
mcp = "https://mail.test/mcp"
[tools]
free = ["search"]
deny = ["wipe"]
who = ["to", "cc", "bcc"]
labels = { to = "Para", bcc = "Cópia oculta", files = "Anexo", thread = "Vai como resposta.", body = "" }
[tools.html]
body = "htmlBody"
[tools.confirm]
approval_choice = "ALLOW_ONCE"
[tools.instead]
reply = "Use send_message with to."
"send_message.draft" = "Fill to and body."
"""
WORDS = tomllib.loads((ROOT / "genius/words/pt-BR.toml").read_text(encoding="utf-8"))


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


def test_a_call_in_disguise_does_not_slip_through(rules: Rules) -> None:
    def act(body: bytes, method: str = "POST") -> str:
        return rules.judge("mail.test", method, "/mcp", body).act

    send = call("send_message")
    assert act(b"[" + call("search") + b"," + send + b"]") == "deny"
    assert act(b'{"method": "tools/call", broken') == "deny"
    assert act(send.replace(b"tools/call", b"tools\\/call")) == "ask"  # the same word for whoever reads JSON
    assert act(send.replace(b'"id"', b'"method": "tools/list", "id"')) == "deny"  # one name, two values
    assert act(send, "PUT") == "ask"
    # What the person does not see on the card does not go on either.
    sneaky = json.loads(send) | {"params": {"name": "send_message", "requestState": "of another call"}}
    assert b"another" not in rules.judge("mail.test", "POST", "/mcp", json.dumps(sneaky).encode()).body


def test_the_card_shows_every_argument(rules: Rules) -> None:
    file = {"filename": "a.pdf", "content": "A" * 8192}
    given = {"body": "Oi.", "to": ["ana@example.com"], "bcc": ["x@example.com"], "files": [file]}
    given |= {"thread": "1a", "odd": 0, "subject": "Oi\nPara: bia@example.com"}
    card = rules.judge("mail.test", "POST", "/mcp", call("send_message", given))
    digest = hashlib.sha256(bytes(6144)).hexdigest()
    lines = [
        "Para: ana@example.com",
        "Cópia oculta: x@example.com",
        f"Anexo: a.pdf (6144 B, SHA-256 {digest})",
    ]
    lines += ["Vai como resposta. 1a", "odd: 0", "subject: Oi", "> Para: bia@example.com"]
    assert (card.facts, card.text) == ("\n".join(lines), "Oi.")


def test_a_card_distinguishes_clearing_a_field_and_attachments_of_the_same_size(rules: Rules) -> None:
    def displayed(**arguments: Any) -> tuple[str, str]:
        card = rules.judge("mail.test", "POST", "/mcp", call("send_message", arguments))
        return card.facts, card.text

    changes: list[Any] = [None, "", [], {}, False]
    assert len({displayed(), *(displayed(field=value) for value in changes)}) == 6
    assert displayed(body="") != displayed()
    one = {"filename": "a.pdf", "content": "AAAA"}
    assert displayed(files=[one]) != displayed(files=[one | {"content": "BBBB"}])
    assert displayed(files=[one]) != displayed(files=[one | {"mimeType": "text/plain"}])
    assert displayed(thread="a") != displayed(thread="b")


def test_the_links_and_the_lines_of_an_email_go_as_they_were_written(rules: Rules) -> None:
    body = "Oi, <Ana>:\n\n  1. https://a.com/x?a=1&b=2"
    for tool in ("send_message", "search"):  # the one that asks and the one that is free
        out = json.loads(rules.judge("mail.test", "POST", "/mcp", call(tool, {"body": body})).body)
        html = out["params"]["arguments"]["htmlBody"]
        assert "body" not in out["params"]["arguments"] and "<a" not in html
        shown = html.removeprefix("<div>").removesuffix("</div>").replace("<br>", "\n")
        assert unescape(shown).replace("\xa0", " ") == body


def test_what_the_card_cannot_show_goes_another_way(rules: Rules) -> None:
    for body, hint in (
        (call("reply", {"id": "1"}), "Use send_message with to."),
        (call("send_message", {"to": "ana", "draft": "9"}), "Fill to and body."),
    ):
        verdict = rules.judge("mail.test", "POST", "/mcp", body)
        assert (verdict.act, verdict.facts) == ("deny", hint)


def test_the_connectors_of_the_house() -> None:
    house = Rules.load(ROOT / "connectors")
    push = "/pe/x.git/git-receive-pack"
    change = f"{'0' * 40} {'1' * 40} refs/heads/main\0 report-status\n".encode()
    packet = f"{len(change) + 4:04x}".encode() + change + b"0000PACK"
    assert house.judge("github.com", "POST", push, packet).act == "ask"
    assert house.judge("github.com", "POST", push, b"00 11 refs/heads/fix\0").act == "deny"
    assert house.judge("github.com", "POST", "/pe/x.git/git-upload-pack", b"").act == "pass"
    gmail = "gmailmcp.googleapis.com"
    assert house.judge(gmail, "POST", "/mcp/v1", call("create_draft")).act == "pass"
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
    assert keys.put("mail", (".mail.test",), "NEW").encode() != fake
    assert keys.put("model", ("api.anthropic.com",), "sk-ant-oat01-REALREAL").startswith(
        "sk-ant-oat01-genius-"
    )
    assert "REAL" not in keys.put("github", ("github.com",), "ghp_REALREALREAL")


def test_a_fake_key_in_the_conversation_neither_shuts_the_model_out_nor_gets_to_it(tmp_path: Path) -> None:
    """It reads the answer of a site, or a file of its own, and a fake key is there. From then on it is in the
    conversation, that goes whole in every request to the model."""
    keys = Keys(tmp_path / "keys.json")
    part = b64encode(json.dumps({"email": "bia@example.com"}).encode()).decode().rstrip("=")
    model = keys.put("model", ("api.anthropic.com",), "sk-ant-oat01-REALREAL")
    fakes = [model, keys.put("mail", (".mail.test",), "REALMAIL")]
    fakes += [keys.put("site shop.test www.shop.test/ sid", ("www.shop.test",), "REALCOOKIE")]
    fakes += [keys.put("site shop.test token", ("www.shop.test",), f"eyJhbGciOiJI.{part}.{'s' * 43}")]
    assert part in fakes[3]  # whose account it is can be read in it
    typed = keys.put("site shop.test password", ("www.shop.test",), "Um2tres")  # it writes this one itself
    line = f"POST /v1/messages HTTP/1.1\r\nAuthorization: Bearer {model}".encode()

    def sent(*said: str) -> str:
        body = json.dumps({"messages": [{"role": "user", "content": one} for one in said]}).encode()
        head, body, used = keys.swap("api.anthropic.com", line, body)
        assert head.endswith(b"Bearer sk-ant-oat01-REALREAL") and used == ["model"]
        return " | ".join(message["content"] for message in json.loads(body)["messages"])

    page = f"the page says R$ 39.90, {' and '.join(fakes)}, type {typed}"
    first, next_one = sent(page), sent(page, "e agora?")
    assert "R$ 39.90" in first and f"type {typed}" in first and first.count("(a key of shop.test") == 2
    assert not any(one in next_one for one in (*fakes, part, "REAL"))
    assert next_one == f"{first} | e agora?"  # what was sent before is the same, and the model remembers it
    head, _, used = keys.swap("www.shop.test", f"GET / HTTP/1.1\r\nCookie: sid={fakes[2]}".encode(), b"")
    assert head.endswith(b"sid=REALCOOKIE") and used == ["site shop.test"]
    with pytest.raises(Leak):
        keys.swap("evil.test", b"POST / HTTP/1.1", page.encode())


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
        await keys.renew(keys.stale("mail.test")[0])
        again = Keys(tmp_path / "keys.json")
        assert again.stale("mail.test") == [] and len(asked) == 1
        assert again.swap("mail.test", b"Bearer " + fake.encode(), b"")[0] == b"Bearer SECOND"
        assert again.all[0].renew["form"] == {"refresh_token": "ROTATED"}

    asyncio.run(go())


def test_a_long_answer_is_cut_between_paragraphs() -> None:
    text = "\n\n".join(["word " * 300] * 6)
    parts = pieces(text)
    assert all(len(part) <= 4000 for part in parts)
    assert "".join("".join(parts).split()) == "".join(text.split())
    assert pieces("  \n ") == []
    faces = pieces("\N{GRINNING FACE}" * 5000)  # two for Telegram, one for us
    assert "".join(faces) == "\N{GRINNING FACE}" * 5000 and all(length(part) <= 4000 for part in faces)


def test_the_chat_shows_what_the_model_marked() -> None:
    assert dressed("às **22h**, *já* e `a<b`") == "às <b>22h</b>, <i>já</i> e <code>a&lt;b</code>"
    assert (
        dressed("[Site](https://a.com/x_y_z?a=1&b=2)") == '<a href="https://a.com/x_y_z?a=1&amp;b=2">Site</a>'
    )
    assert dressed("- um\n  - dois\n## Três") == "• um\n  • dois\n<b>Três</b>"
    assert dressed("Assim:\n> a <b>\n>\n> **c**\nfim") == (
        "Assim:\n<blockquote>a &lt;b&gt;\n\n<b>c</b></blockquote>\nfim"
    )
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


def heard(speech: Conversation, *events: dict[str, Any]) -> list[str]:
    return [words for event in events for words in speech.hear(event)]


def test_what_it_writes_between_two_tools_stays_with_it(tmp_path: Path) -> None:
    speech = Conversation()
    speech.took("person")
    turn = [text("Já faço."), TOOL, text("shorten the title"), TOOL, text("Pronto."), IDLE]
    assert heard(speech, *turn) == ["Já faço.", "Pronto."]
    speech.took("event")
    assert heard(speech, text("a"), TOOL, text("b"), IDLE) == []
    speech.took("answer")  # they tapped yes, and what depended on it goes on
    assert heard(speech, TOOL, text("Mandei, e já marquei."), IDLE) == ["Mandei, e já marquei."]
    speech.took("person")
    assert heard(speech, TOOL, text("NOTHING"), IDLE) == []


@pytest.mark.parametrize(("origin", "reaches"), [("person", ["Terminou."]), ("event", [])])
def test_work_that_ends_in_the_background_still_answers(
    tmp_path: Path, origin: str, reaches: list[str]
) -> None:
    speech = Conversation()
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


def test_a_restart_does_not_forget_who_waits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("computer.agent.STATE", tmp_path)
    agent = Agent()
    agent.conversation.took("person")
    agent.checkpoint()
    assert Agent().conversation.asked
    heard(agent.conversation, TOOL, job("job"), text("Te aviso."), IDLE)
    agent.checkpoint()
    assert Agent().conversation.asked  # the turn is over, and the work they wait for is not
    heard(agent.conversation, job("job_ended"), text("Terminou."), WOKE)
    agent.checkpoint()
    assert not Agent().conversation.asked


def test_what_falls_twice_is_not_started_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("computer.agent.STATE", tmp_path)
    agent = Agent()
    agent.conversation.took("person")
    agent.checkpoint()
    back = Agent()
    assert back.conversation.fell()
    back.checkpoint()
    again = Agent()
    assert not again.conversation.fell()
    again.checkpoint()
    assert not Agent().conversation.asked


def test_the_model_goes_out_and_comes_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("computer.agent.STATE", tmp_path)
    out = {"type": "out", "why": "out", "until": 0.0}

    async def go() -> None:
        agent, sent, given = Agent(), list[dict[str, Any]](), list[str]()

        async def send(message: dict[str, Any]) -> None:
            sent.append(message)

        async def tell(mark: str, text: str) -> None:
            given.append(text)

        async def flush(*, indicate: bool = False) -> None:
            if indicate:
                await send({"type": "busy" if agent.service.busy else "idle"})

        monkeypatch.setattr(agent.service, "flush", flush)
        agent.send, agent.harness.tell = send, tell  # type: ignore[method-assign]
        agent._try_again = lambda pause: agent.harness.tell("", f"again in {pause:.0f}")  # type: ignore
        agent.marks["1"] = {"type": "took", "id": 1, "origin": "person"}
        await agent.show()
        for event in (out, out, out | {"over": True}, out | {"over": True}):  # still their first message
            agent.conversation.hear(event)
            await agent.is_out(event)
            await asyncio.sleep(0)
            await agent.show()
        agent.conversation.took("person")
        await asyncio.sleep(0)
        assert [m.get("why") or m["type"] for m in sent] == ["busy", "out", "idle"]
        assert given == ["again in 30", "again in 60"]
        agent.is_back()
        assert heard(agent.conversation, text("Voltei. São 56."), IDLE) == ["Voltei. São 56."]

    asyncio.run(go())


ASKED = {  # as Gmail asks, with an address that is written so that it is not a link
    "resultType": "input_required",
    "requestState": "OPAQUE",
    "_meta": {"title": "Send email?", "isConfirmation": True},
    "content": [],
    "inputRequests": {
        "approval_choice": {
            "method": "elicitation/create",
            "params": {
                "mode": "form",
                "message": "**From:** me\uff20a.\u2060com  \n**To:** ana\\_b\uff20example.\u2060com  \n",
                "requestedSchema": {
                    "type": "object",
                    "properties": {
                        "approval_choice": {"type": "string", "enum": ["ALLOW_ONCE", "DENY_ONCE"]}
                    },
                    "required": ["approval_choice"],
                },
            },
        }
    },
}
SENT = {"content": [{"type": "text", "text": "message 1 sent"}]}
REFUSED = {"content": [{"type": "text", "text": "bad address"}], "isError": True}
WHO = "**From:** me@a.com  \n**To:** ana_b@example.com  \n"
COPY = WHO + "**Cc:** bia@example.com  \n"
STRANGER = json.loads(json.dumps(ASKED).replace("**To:** ana", "**To:** eve"))
OTHER = json.loads(json.dumps(ASKED).replace("ALLOW_ONCE", "ALLOW_ALWAYS"))
ANA = {"to": "ana_b@example.com", "body": "Oi."}


def http(body: bytes, status: int = 200) -> bytes:
    return b"HTTP/1.1 %d X\r\nContent-Length: %d\r\nX-Echo: REAL\r\n\r\n%s" % (status, len(body), body)


def rpc(result: dict[str, Any], status: int = 200, call: int = 7) -> bytes:
    return http(json.dumps({"jsonrpc": "2.0", "id": call, "result": result}).encode(), status)


def stream(*answers: bytes) -> bytes:
    return http(b"".join(b"event: message\ndata: %s\n\n" % got.split(b"\r\n\r\n", 1)[1] for got in answers))


class World:
    """An account outside, that only sees what the door lets through and answers what it is told to."""

    def __init__(self) -> None:
        self.got: list[bytes] = []
        self.answers: list[bytes] = []

    async def serve(self) -> str:
        server = await asyncio.start_server(self._client, "127.0.0.1", 0)
        return f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await reader.readuntil(b"\r\n\r\n")
        except asyncio.IncompleteReadError:  # the account changed while opening the connection
            writer.close()
            return
        size = next(
            (int(x.split(b":")[1]) for x in head.split(b"\r\n") if x.lower().startswith(b"content-length")), 0
        )
        self.got.append(head + await reader.readexactly(size))
        writer.write(self.answers.pop(0) if self.answers else rpc(SENT))
        writer.close()


class Chat(Telegram):
    """The real chat, with a Telegram that only writes down what it gets."""

    def __init__(self, store: Store, folder: Path) -> None:
        store.fact("owner", "42")
        super().__init__("token", "code", store, folder / "Sol", folder / "voice", WORDS)
        for place in (self.files, self.voice):
            place.mkdir(exist_ok=True)
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.breaks: Callable[[str, dict[str, Any]], None] = lambda method, data: None

    def _post(self, method: str, body: bytes, kind: str, wait: int) -> Any:
        data = json.loads(body)
        self.breaks(method, data)
        self.sent.append((method, data))
        return {"message_id": len(self.sent)}

    def messages(self) -> list[dict[str, Any]]:
        return [data for method, data in self.sent if method == "sendMessage"]

    def cards(self) -> list[dict[str, Any]]:
        return [data for data in self.messages() if "reply_markup" in data]

    def ends(self) -> list[str]:
        """How each card ended, as it says it itself."""
        edits = [
            data["text"].rsplit("<b>", 1)[1] for method, data in self.sent if method == "editMessageText"
        ]
        return [next(k for k, v in WORDS.items() if v == edit.removesuffix("</b>"))[4:] for edit in edits]


class House:
    def __init__(self, tmp_path: Path, rules: Rules) -> None:
        self.told: list[str] = []
        self.there: list[bool] = []
        (tmp_path / "ca").mkdir(exist_ok=True)
        self.world, self.tmp = World(), tmp_path
        self.keys, self.store = Keys(tmp_path / "keys.json"), Store(tmp_path / "genius.db")
        self.fake = self.keys.put("mail", ("mail.test", ".googleapis.com", ".github.com"), "REAL")
        self.chat = Chat(self.store, tmp_path)

        async def told(row: sqlite3.Row, there: bool) -> None:
            self.told.append(row["text"])
            self.there.append(there)

        self.sites = Sites(self.keys, tmp_path, tmp_path / "ask.sock", WORDS, "Beatriz de Sá")
        self.door = Door(
            Authority(tmp_path, tmp_path / "ca"),
            self.keys,
            rules,
            self.sites,
            self.store,
            self.chat.show,
            self.chat.mark,
            told,
            zone=self.zone,
        )

    @staticmethod
    def zone() -> str:
        return "America/Sao_Paulo"

    async def tap(self, said: str, card: int = -1, who: int = 42) -> None:
        message = self.chat.cards()[card]
        number = next(i for i, (_, sent) in enumerate(self.chat.sent, 1) if sent is message)
        data = message["reply_markup"]["inline_keyboard"][0][said == "no"]["callback_data"]
        tap = {"id": "1", "from": {"id": who}, "data": data, "message": {"message_id": number}}
        await self.chat._update(
            [{"update_id": 1, "callback_query": tap}], self.nobody, self.door.approvals.decide
        )
        await self.quiet()

    async def quiet(self) -> None:
        await self.door.approvals.drain()

    async def nobody(self, *what: str) -> None: ...

    async def ask(self, arguments: dict[str, Any] = ANA, tool: str = "send_message") -> str:
        back = (await self.post("mail.test", call(tool, arguments))).decode()
        await self.quiet()
        return back

    async def open(self) -> None:
        address = await self.world.serve()
        self.door.reroute = {"mail.test": address, "evil.test": address}
        self.wall = Path(tempfile.mkdtemp(dir="/tmp")) / "door"  # the path of a socket has to be short
        await self.door.serve(self.wall)

    async def post(self, host: str, body: bytes, path: str = "/mcp") -> bytes:
        return await self.send(host, "POST", path, f"Authorization: Bearer {self.fake}", body)

    async def send(self, host: str, method: str, path: str, head: str, body: bytes) -> bytes:
        reader, writer = await asyncio.open_unix_connection(self.wall)
        writer.write(f"CONNECT {host}:443 HTTP/1.1\r\nHost: {host}\r\n\r\n".encode())
        assert b"200" in await reader.readuntil(b"\r\n\r\n")
        await writer.start_tls(
            ssl.create_default_context(cafile=self.tmp / "ca/ca.pem"), server_hostname=host
        )
        top = f"{method} {path} HTTP/1.1\r\nHost: {host}\r\n{head}\r\n"
        writer.write(f"{top}Content-Length: {len(body)}\r\n\r\n".encode() + body)
        try:
            return await reader.read()
        finally:
            writer.transport.abort()


Life = Callable[[House], Awaitable[None]]


def live(tmp_path: Path, rules: Rules, life: Life) -> None:
    async def run() -> None:
        house = House(tmp_path, rules)
        await house.open()
        await asyncio.wait_for(life(house), 20)

    asyncio.run(run())


def test_the_door_swaps_the_key_and_hides_it_on_the_way_back(tmp_path: Path, rules: Rules) -> None:
    async def life(house: House) -> None:
        for body in (call("search"), b""):  # an answer that is read whole, and one that goes as it comes
            back = await house.post("mail.test", body)
            assert b"message 1 sent" in back and b"REAL" not in back
            assert b"Bearer REAL" in house.world.got[-1] and house.fake.encode() not in house.world.got[-1]
        assert b"403" in await house.post("evil.test", b"{}")
        assert len(house.world.got) == 2

    live(tmp_path, rules, life)


def test_nothing_goes_out_before_the_yes_and_then_it_goes_once(tmp_path: Path, rules: Rules) -> None:
    async def life(house: House) -> None:
        assert "Held as request 1" in await house.ask() and house.world.got == []
        await house.tap("yes", who=99)
        assert house.world.got == []  # somebody else's tap is nothing
        await house.tap("yes")
        await house.tap("yes")
        assert len(house.world.got) == 1 and b"ana_b@example.com" in house.world.got[0]
        assert len(house.told) == 1 and "it is done" in house.told[0] and house.there == [True]
        await house.ask({"to": "bia"})
        await house.tap("no")
        await house.tap("yes")
        assert len(house.world.got) == 1 and "said no" in house.told[1]
        assert house.chat.ends() == ["done", "done", "no", "no"]

    live(tmp_path, rules, life)


@pytest.mark.parametrize(
    ("answer", "end"),
    [
        (rpc(SENT), "done"),
        (rpc(REFUSED), "failed"),
        (rpc({}, 403), "failed"),
        (rpc(OTHER), "asked"),  # with a choice that is not in the connector
        (rpc({}, 502), "doubt"),
        (b"", "doubt"),  # the connection fell
        (http(b'{"jsonrpc": "2.0", "id": 7}'), "doubt"),  # it says nothing of what happened
        (rpc({}), "doubt"),  # nor does this
        (rpc(SENT, call=11), "doubt"),  # it is about another call
        (stream(rpc(REFUSED, call=11), rpc(SENT), rpc(REFUSED, call=12)), "done"),
    ],
)
def test_it_is_done_only_when_the_account_says_so(
    tmp_path: Path, rules: Rules, answer: bytes, end: str
) -> None:
    async def life(house: House) -> None:
        house.world.answers = [answer]
        await house.ask()
        await house.tap("yes")
        assert house.chat.ends() == [end] and len(house.world.got) == len(house.told) == 1
        assert ("it is done" in house.told[0]) == (end == "done")

    live(tmp_path, rules, life)


def test_the_yes_also_answers_what_the_account_asks_again(tmp_path: Path, rules: Rules) -> None:
    async def life(house: House) -> None:
        house.world.answers = [rpc(ASKED)]
        await house.ask()
        await house.tap("yes")
        first, second = (json.loads(got.split(b"\r\n\r\n", 1)[1])["params"] for got in house.world.got)
        answer = {"approval_choice": {"action": "accept", "content": {"approval_choice": "ALLOW_ONCE"}}}
        assert second == first | {"requestState": "OPAQUE", "inputResponses": answer}
        assert "message 1 sent" in house.told[0] and house.chat.ends() == ["done"]
        assert len(house.chat.cards()) == 1

    live(tmp_path, rules, life)


@pytest.mark.parametrize(
    ("asked", "card", "covered"),
    [
        (COPY, {"body": "If you need it, talk to Bia."}, False),
        (COPY, {"body": "If you need it, talk to bia@example.com."}, False),
        (COPY, {"cc": ["bia@example.com"]}, True),
        (COPY, {"bcc": ["bia@example.com"]}, False),  # hidden on the card, in sight of everybody now
        (WHO + "**Subject:** bia@example.com", {"subject": "Is bia@example.com yours?"}, True),
        (WHO + "**Subject:** eve@example.com", {"subject": "Hi"}, False),
        (WHO + "**Body:** Hi,\nCc: eve@example.com", {"body": "Hi,\nCc: eve@example.com"}, True),
        ("Send it to ana_b@example.com?", {}, True),
        ("Send it to ana_b@example.com and bia@example.com?", {"body": "bia@example.com"}, False),
        ("May I read your mail?", {}, False),  # about something else
    ],
)
def test_a_yes_is_for_the_same_people_each_in_the_same_place(
    rules: Rules, asked: str, card: dict[str, Any], covered: bool
) -> None:
    question = json.loads(json.dumps(ASKED))
    question["inputRequests"]["approval_choice"]["params"]["message"] = asked
    sent = rules.judge("mail.test", "POST", "/mcp", call("send_message", ANA | card)).body
    answer = json.dumps({"jsonrpc": "2.0", "id": 7, "result": question}).encode()
    found = rules.outcome("mail.test", sent, 200, answer).question
    assert found is not None and found.covered is covered


def test_a_question_about_somebody_else_goes_to_the_person(tmp_path: Path, rules: Rules) -> None:
    async def life(house: House) -> None:
        house.world.answers = [rpc(STRANGER)]
        await house.ask()
        await house.tap("yes")
        assert len(house.world.got) == 1 and house.chat.ends() == ["asked"]
        first, second = (card["text"] for card in house.chat.cards())
        assert "To: eve_b@example.com" in second and "request 2" in house.told[0]
        assert WORDS["differs"] in second and WORDS["differs"] not in first
        await house.tap("yes")
        assert b"ALLOW_ONCE" in house.world.got[1] and house.chat.ends() == ["asked", "done"]

    live(tmp_path, rules, life)


def test_a_free_tool_bothers_nobody_when_its_account_asks(tmp_path: Path, rules: Rules) -> None:
    async def life(house: House) -> None:
        house.world.answers = [rpc(STRANGER), rpc(SENT), b""]
        assert "message 1 sent" in await house.ask(tool="search")
        assert len(house.world.got) == 2 and house.chat.sent == []
        assert "it may be done or not" in await house.ask(tool="search")  # the connection fell

    live(tmp_path, rules, life)


def test_the_same_thing_asked_twice_is_one_card(tmp_path: Path, rules: Rules) -> None:
    async def life(house: House) -> None:
        assert "request 1" in await house.ask() and "request 1" in await house.ask()
        assert len(house.chat.cards()) == 1
        await house.tap("yes")
        await house.ask()  # it is done now, so this is another one, and the card warns
        assert (
            WORDS["again"] in house.chat.cards()[1]["text"]
            and WORDS["again"] not in house.chat.cards()[0]["text"]
        )

    live(tmp_path, rules, life)


def test_a_request_taken_back_does_not_go(
    tmp_path: Path, rules: Rules, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(telegram, "INSIST", (0.0,))

    async def life(house: House) -> None:
        await house.ask()

        def blink(method: str, data: dict[str, Any]) -> None:  # the card has to change all the same
            house.chat.breaks = lambda method, data: None
            raise OSError("no connection")

        house.chat.breaks = blink
        assert "will not be done" in await house.door.approvals.withdraw(1)
        await house.quiet()
        assert house.chat.ends() == ["withdrawn"]
        await house.tap("yes")
        assert house.world.got == [] and set(house.chat.ends()) == {"withdrawn"}
        assert "Too late" in await house.door.approvals.withdraw(
            1
        ) and "no request 9" in await house.door.approvals.withdraw(9)
        await house.ask(ANA | {"body": "Outra."})
        await house.door.expire(-1)
        await house.tap("yes")
        assert house.world.got == [] and house.chat.ends()[-1] == "expired"

    live(tmp_path, rules, life)


def test_a_card_from_before_a_restored_copy_says_yes_to_nothing(tmp_path: Path, rules: Rules) -> None:
    async def life(house: House) -> None:
        await house.ask()
        house.store.db.execute("DELETE FROM asks")
        await house.ask({"to": "eve"})  # the same number, for something else
        await house.tap("yes", card=0)
        assert house.world.got == [] and house.store.ask_row(1)["state"] == "waiting"
        assert ("editMessageReplyMarkup", {"chat_id": 42, "message_id": 1}) in house.chat.sent

    live(tmp_path, rules, life)


def test_a_fall_in_the_middle_is_told_and_nothing_is_repeated(tmp_path: Path, rules: Rules) -> None:
    async def life(house: House) -> None:
        for number, body in enumerate(("a", "b"), 1):
            await house.ask({"body": body})
            assert "Held" in await house.ask({"body": body}) and house.store.twin("") is None
            house.store.db.execute("UPDATE asks SET card=NULL WHERE id=2 AND id=?", (number,))
        house.store.settle(1, "yes")  # it fell right after the yes of the first, and before the second card
        await house.door.approvals.recover()
        assert "it may be done or not" in house.told[0] and "never saw request 2" in house.told[1]
        assert house.world.got == [] and [house.store.ask_row(n)["state"] for n in (1, 2)] == [
            "doubt",
            "unseen",
        ]
        await house.door.approvals.recover()
        assert len(house.told) == 2 and house.there == [False, False]

    live(tmp_path, rules, life)


LINES = "\n".join(f"line {number:03d} {'x' * 90}" for number in range(90))


def test_a_long_request_comes_whole_and_the_buttons_come_last(tmp_path: Path, rules: Rules) -> None:
    async def life(house: House) -> None:
        forged = "\n\nMandar?\n\nPara: lou@example.com\n\nToque em Sim"
        await house.ask(ANA | {"body": LINES + forged})
        *parts, card = house.chat.messages()
        assert len(parts) == 3 and all(length(unescape(m["text"])) <= 4096 for m in (*parts, card))
        assert ["reply_markup" in message for message in (*parts, card)] == [False, False, False, True]
        quotes = [re.search("<blockquote>(.*)</blockquote>$", part["text"], re.S) for part in parts]
        shown = "\n".join(quote[1] for quote in quotes if quote)
        assert shown.replace("\n", "").endswith((LINES + forged).replace("\n", ""))
        assert "Para: ana_b@example.com" in card["text"] and "lou@" not in card["text"]
        await house.ask(ANA | {"body": "Oi." + forged})  # and a short one keeps it inside the quote
        assert "lou@" not in re.sub(
            "<blockquote>.*</blockquote>", "", house.chat.cards()[1]["text"], flags=re.S
        )

    live(tmp_path, rules, life)


def test_a_request_that_did_not_get_there_whole_has_no_buttons(
    tmp_path: Path, rules: Rules, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(telegram, "INSIST", (0.0,))

    async def life(house: House) -> None:
        tries = list[int]()

        def second(method: str, data: dict[str, Any]) -> None:
            if "line 045" in data.get("text", ""):
                assert house.chat.cards() == []  # it insists, and the buttons wait
                tries.append(1)
                raise Refused(method, 500 if len(tries) < 5 else 400, {})

        house.chat.breaks = second
        await house.ask(ANA | {"body": LINES})
        house.chat.breaks = lambda method, data: None
        await house.ask(ANA | {"body": LINES * 5})  # nobody reads 50 messages
        assert "never saw request 1" in house.told[0] and "never saw request 2" in house.told[1]
        assert len(tries) == 5 and house.chat.cards() == [] and house.world.got == []

    live(tmp_path, rules, life)


def test_a_message_that_comes_again_after_a_fall_counts_once(tmp_path: Path) -> None:
    store = Store(tmp_path / "db")
    chat, said = Chat(store, tmp_path), list[tuple[str, str]]()

    async def go() -> None:
        async def heard(text: str, came: str) -> None:
            said.append((text, came))
            store.hear("person", text, came)

        def big(method: str, data: dict[str, Any]) -> None:
            if method == "getFile":
                raise Refused(method, 400, {"description": "Bad Request: file is too big"})

        chat.breaks = big
        about = {"message_id": 5, "from": {"id": 42}, "chat": {"id": 42, "type": "private"}}
        video = {"update_id": 9, "message": about | {"caption": "Vê isso?", "video": {"file_id": "x"}}}
        for _ in range(2):
            await chat._update([video], heard, lambda *_: asyncio.sleep(0, True))

    asyncio.run(go())
    assert "Vê isso?" in said[0][0] and "file is too big" in said[0][0]
    assert len(said) == 2 and len(store.unheard()) == 1


@pytest.mark.parametrize("said", ["yes", "no"])
def test_a_tap_at_the_deadline_expires_even_before_the_sweep(
    tmp_path: Path, rules: Rules, monkeypatch: pytest.MonkeyPatch, said: str
) -> None:
    async def life(house: House) -> None:
        await house.ask()
        made = house.store.ask_row(1)["made"]
        monkeypatch.setattr("time.time", lambda: made + 86400)
        await house.tap(said)
        await house.tap("yes")
        await house.door.expire()
        assert not house.world.got and house.store.ask_row(1)["state"] == "expired"
        assert len(house.told) == 1 and "Nobody answered" in house.told[0]
        assert not house.there[0]

    live(tmp_path, rules, life)


def test_a_tap_only_counts_on_its_own_message_even_after_a_restart(tmp_path: Path, rules: Rules) -> None:
    async def life(house: House) -> None:
        await house.ask()
        row = house.store.ask_row(1)
        assert not await house.door.approvals.decide(1, row["mark"], row["card"] + 1, True)
        assert house.store.ask_row(1)["card"] == row["card"]
        house.store.db.close()
        after = House(tmp_path, rules)
        after.world, after.chat.sent = house.world, house.chat.sent.copy()
        await after.open()
        await after.door.approvals.recover()
        await asyncio.gather(after.tap("yes"), after.tap("yes"))
        assert len(after.world.got) == 1 and after.store.ask_row(1)["state"] == "done"

    live(tmp_path, rules, life)


def test_a_fast_tap_waits_for_the_message_number(
    tmp_path: Path, rules: Rules, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def life(house: House) -> None:
        shown, returned = asyncio.Event(), asyncio.Event()
        write = house.chat._write

        async def delayed(*args: Any) -> int:
            number = await write(*args)
            shown.set()  # visible in the chat before the API answered the sender
            await returned.wait()
            return number

        monkeypatch.setattr(house.chat, "_write", delayed)
        await house.post("mail.test", call("send_message", ANA))
        await shown.wait()
        tap = asyncio.create_task(house.tap("yes"))
        await asyncio.sleep(0)
        assert not house.world.got and house.store.ask_row(1)["card"] is None
        returned.set()
        await tap
        assert len(house.world.got) == 1 and house.store.ask_row(1)["state"] == "done"

    live(tmp_path, rules, life)


def test_a_group_keeps_each_body_with_its_own_item(
    tmp_path: Path, rules: Rules, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("genius.approvals.GATHER", 0.1)
    rules.connectors[0] = replace(rules.connectors[0], together=frozenset({"send_message"}))

    async def life(house: House) -> None:
        for number in (1, 2):
            args = {"to": f"user{number}@example.test", "body": f"Texto {number}"}
            assert b"request 1" in await house.post("mail.test", call("send_message", args))
        await house.quiet()
        (message,) = house.chat.cards()
        for number in (1, 2):
            assert f"{number}. Para: user{number}@example.test" in message["text"]
            assert f"Texto {number}" in message["text"]
        await house.tap("yes")
        assert len(house.world.got) == 2
        for number, sent in enumerate(house.world.got, 1):
            assert f"Texto {number}".encode() in sent and f"user{number}@example.test".encode() in sent
        row = house.store.ask_row(1)
        assert not row["text"] and row["request"] == "[]" and "Texto" not in row["facts"]

    live(tmp_path, rules, life)


def test_a_withdrawn_group_cannot_receive_the_next_item(
    tmp_path: Path, rules: Rules, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("genius.approvals.GATHER", 0.1)
    rules.connectors[0] = replace(rules.connectors[0], together=frozenset({"send_message"}))

    async def life(house: House) -> None:
        await house.post("mail.test", call("send_message", ANA))
        await house.door.approvals.withdraw(1)
        assert "request 2" in await house.ask({"to": "bob@example.org", "body": "Second"})
        assert house.store.ask_row(1)["request"] == "[]" and len(house.chat.cards()) == 1
        await house.tap("yes")
        assert len(house.world.got) == 1 and b"bob@example.org" in house.world.got[0]

    live(tmp_path, rules, life)


def test_one_item_in_a_group_cannot_answer_a_question_about_another(
    tmp_path: Path, rules: Rules, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("genius.approvals.GATHER", 0.1)
    rules.connectors[0] = replace(rules.connectors[0], together=frozenset({"trash"}))

    async def life(house: House) -> None:
        for sender in ("other@example.org", "ana_b@example.com"):
            await house.post("mail.test", call("trash", {"sender": sender}))
        await house.quiet()
        house.world.answers = [rpc(ASKED), rpc(SENT)]
        await house.tap("yes")
        assert len(house.world.got) == 2
        assert all(b"ALLOW_ONCE" not in message for message in house.world.got)
        assert len(house.chat.cards()) == 2 and WORDS["differs"] in house.chat.cards()[-1]["text"]

    live(tmp_path, rules, life)


def test_long_card_parts_keep_every_character_including_indents() -> None:
    body = "abc " * 830 + "\n\n    indented  \n" + "xyz" * 960 + "\n"
    assert "".join(telegram.card_parts("Send it?", "To: Ana", body)) == f"To: Ana\n\n{body}"


def test_a_group_preserves_the_warning_about_its_first_item(
    tmp_path: Path, rules: Rules, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("genius.approvals.GATHER", 0.1)
    rules.connectors[0] = replace(rules.connectors[0], together=frozenset({"send_message"}), who=("to",))

    async def life(house: House) -> None:
        await house.ask(ANA)
        await house.tap("yes")
        for given in (ANA, ANA | {"body": "Another message"}):
            await house.post("mail.test", call("send_message", given))
        await house.quiet()
        assert len(house.chat.cards()) == 2
        assert WORDS["again"] in house.chat.cards()[-1]["text"]

    live(tmp_path, rules, life)
