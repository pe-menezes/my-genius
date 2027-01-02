"""The pages of the person, and what stands on the internet in front of them."""

import asyncio
import json
import re
import sqlite3
import tempfile
import time
import tomllib
from base64 import urlsafe_b64encode
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from cryptography.hazmat.primitives.asymmetric.padding import PKCS1v15
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey, generate_private_key
from cryptography.hazmat.primitives.hashes import SHA256
from jwt.algorithms import RSAAlgorithm
from wsproto import ConnectionType, WSConnection, events

from front.front import Front
from genius.accounts import Accounts
from genius.clock import Clock
from genius.http import read_body
from genius.page import Page
from genius.programs import Programs
from genius.rules import Rules
from genius.store import Notice
from genius.window import Window
from tests.test_genius import WORDS, House, http

ROOT = Path(__file__).parent.parent


class Desk(House):
    """The pages, in front of the real door and of an account that is made up."""

    def __init__(self, tmp_path: Path) -> None:
        super().__init__(tmp_path, Rules.load(ROOT / "connectors"))
        (tmp_path / "google.toml").write_text('client_id = "me"\nclient_secret = "hush"\n')
        self.changes = 0
        rules = self.door.rules
        programs = Programs(rules.connectors, tmp_path, tmp_path, self.zone, self.store)
        self.accounts = Accounts(
            rules, self.keys, programs, self.door, tmp_path, tmp_path, "https://painel.test/me", self.changed
        )
        self.short = Path(tempfile.mkdtemp(dir="/tmp"))  # the path of a socket has to be short
        clock = Clock(self.store, WORDS, "America/Sao_Paulo")
        self.window = Window(
            self.short, "https://painel.test/me/browser", self.sites, clock, self.hear, "Abrir"
        )
        self.page = Page(self.accounts, self.window, clock, WORDS, "pt-BR")

    async def changed(self) -> None:
        self.changes += 1

    async def hear(self, origin: str, text: str | Notice, *, facts: dict[str, str]) -> None:
        self.told.append(text.text if isinstance(text, Notice) else text)
        self.store.keep(facts)

    async def open(self) -> None:
        await super().open()
        self.door.reroute["api.github.com"] = self.door.reroute["mail.test"]
        await self.page.serve(self.short / "page")

    async def see(self, path: str, form: str = "", origin: str = "https://painel.test") -> str:
        reader, writer = await asyncio.open_unix_connection(self.short / "page")
        head = f"{'POST' if form else 'GET'} {path} HTTP/1.1\r\nHost: painel.test\r\nOrigin: {origin}\r\n"
        writer.write(f"{head}Content-Length: {len(form)}\r\n\r\n{form}".encode())
        return (await reader.read()).decode()


def at_the_desk(tmp_path: Path, life: Any) -> None:
    async def run() -> None:
        desk = Desk(tmp_path)
        await desk.open()
        await asyncio.wait_for(life(desk), 20)

    asyncio.run(run())


def test_a_key_stays_only_when_it_opens_the_account(tmp_path: Path) -> None:
    async def life(desk: Desk) -> None:
        assert "GitHub" in (first := await desk.see("/me")) and first.count("Não ligada") == 4
        desk.world.answers = [http(b'{"message": "Bad credentials"}', 401), http(b'{"login": "bia"}')]
        assert "said=refused" in await desk.see("/me/key", "account=github&key=ghp_wrong")
        assert desk.keys.named("github") is None and desk.changes == 0
        assert "said=linked" in await desk.see("/me/key", "account=github&key=ghp_right")
        assert b"Authorization: Bearer ghp_right" in desk.world.got[-1] and desk.changes == 1
        assert "ghp_right" not in await desk.see("/me")
        assert "said=unlinked" in await desk.see("/me/unlink", "account=github")
        assert desk.keys.named("github") is None

    at_the_desk(tmp_path, life)


def test_the_code_for_the_phone_comes_by_itself_and_the_page_says_how_it_ended(tmp_path: Path) -> None:
    async def life(desk: Desk) -> None:
        coming, whatsapp = desk.accounts.pairing, desk.accounts.find("whatsapp")
        assert "refresh" not in await desk.see("/me")
        coming["whatsapp"] = ("", 0.0)
        assert 'content="3;url=/me?said=pairing"' in (seen := await desk.see("/me?said=pairing"))
        assert WORDS["pages"]["code_comes"] in seen
        coming["whatsapp"] = ("ABCD-EFGH", 0.0)
        assert "ABCD-EFGH" in await desk.see("/me?said=pairing")
        coming.clear()
        assert WORDS["pages"]["said_unpaired"] in (seen := await desk.see("/me?said=pairing"))
        assert "refresh" not in seen
        with sqlite3.connect(desk.accounts.programs.home(whatsapp) / "session.db") as base:
            base.execute("CREATE TABLE whatsmeow_device(jid)")
            base.execute("INSERT INTO whatsmeow_device VALUES('5521')")
        assert WORDS["pages"]["said_linked"] in await desk.see("/me?said=pairing")

    at_the_desk(tmp_path, life)


def test_a_form_of_another_site_does_nothing(tmp_path: Path) -> None:
    async def life(desk: Desk) -> None:
        asked = "url=https%3A%2F%2Fwww.loja.com.br%2Fentrar&user=bia&password=segredo"
        assert "403" in await desk.see("/me/login", asked, origin="https://evil.test")
        everybody = asked.replace("www.loja.com.br", "adv.br")  # it would be good for every site there
        assert "said=incomplete" in await desk.see("/me/login", everybody)
        assert not desk.sites.ways("", "")
        assert "said=kept" in await desk.see("/me/login", asked)
        assert "loja.com.br" in (seen := await desk.see("/me?said=<script>")) and "<script>" not in seen
        assert "said=left" in await desk.see("/me/leave", "site=loja.com.br") and not desk.sites.ways("", "")
        assert "404" in await desk.see("/me/static/../page.py") and "404" in await desk.see("/me/static/x")

    at_the_desk(tmp_path, life)


def test_they_sign_in_at_the_account_and_come_back_with_a_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def life(desk: Desk) -> None:
        there = await desk.see("/me/sign-in", "account=gmail")
        assert "accounts.google.com" in there and "hush" not in there
        assert "redirect_uri=https%3A%2F%2Fpainel.test%2Fconnectors%2Fgoogle%2Fcallback" in there
        assert "gmail.modify" in there and "access_type=offline" in there
        with pytest.raises(ValueError, match="did not begin here"):
            await desk.accounts.back_from("me-other", "code")
        assert "said=wrong" in await desk.see("/connectors/google/callback?state=me-other&code=1")

    at_the_desk(tmp_path, life)


def test_the_browser_is_theirs_and_what_it_leaves_is_told(tmp_path: Path) -> None:
    async def life(desk: Desk) -> None:
        asked = list[dict[str, Any]]()
        left = {"cookies": [], "origins": [], "there": False}
        answers = [{"ok": True, "state": "closed"}, {"ok": True}, {"ok": True, "left": left}]

        async def hand(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            asked.append(json.loads(await reader.readline()))
            writer.write(json.dumps(answers.pop(0)).encode() + b"\n")
            writer.close()

        await asyncio.start_unix_server(hand, desk.short / "hand.sock")
        button, kept = desk.window.give("https://www.loja.com.br/entrar", "loja.com.br", {})
        desk.store.keep({name: json.dumps(value) for name, value in kept.items()})
        at = f"/me/browser/{kept['window']['button']}"
        assert button == {"link": f"https://painel.test{at}", "label": "Abrir"}
        seen = await desk.see(at)
        assert "data-now" in seen and "www.loja.com.br" in seen  # nothing else to press
        assert f"Location: {at}\r" in await desk.see(at, "width=390&height=99999")
        assert asked[1]["url"] == "https://www.loja.com.br/entrar" and asked[1]["size"] == "500x1920"
        await desk.see(at, "done=1")
        while not desk.told:
            await asyncio.sleep(0.01)
        assert "what loja.com.br may know them by" in desk.told[0]
        with pytest.raises(ValueError, match="https"):
            desk.window.give("http://192.168.0.1", "loja.com.br", {})

    at_the_desk(tmp_path, life)


@pytest.mark.parametrize(("ending", "code"), [("normal", 1000), ("oversize", 1009), ("text", 1003)])
def test_screen_carries_only_complete_binary_messages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ending: str, code: int
) -> None:
    monkeypatch.setattr("genius.page.MOST", 310)

    async def life(desk: Desk) -> None:
        keyboard = asyncio.get_running_loop().create_future()
        monkeypatch.setattr(desk.window, "shown", AsyncMock(return_value="a" * 32))

        async def screen(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            writer.write(b"picture")
            await writer.drain()
            keyboard.set_result(await reader.read())
            writer.close()

        async with await asyncio.start_unix_server(screen, desk.short / "screen.sock"):
            client = WSConnection(ConnectionType.CLIENT)
            reader, writer = await asyncio.open_unix_connection(desk.short / "page")
            request = events.Request(
                host="painel.test",
                target=f"/me/browser/{'a' * 32}/live",
                extra_headers=[(b"Origin", b"https://painel.test")],
            )
            writer.write(client.send(request))
            client.receive_data(await reader.readuntil(b"\r\n\r\n"))
            assert isinstance(next(client.events()), events.AcceptConnection)

            writer.write(client.send(events.BytesMessage(data=b"k", message_finished=False)))
            writer.write(client.send(events.Ping(payload=b"hi")))
            writer.write(client.send(events.BytesMessage(data=b"ey")))
            writer.write(client.send(events.BytesMessage(data=b"x" * 300)))
            await writer.drain()
            received = []
            while len(received) < 2:
                data = await reader.read(4096)
                assert data
                client.receive_data(data)
                received.extend(client.events())
            assert any(isinstance(e, events.BytesMessage) and e.data == b"picture" for e in received)
            assert any(isinstance(e, events.Pong) and e.payload == b"hi" for e in received)

            if ending == "normal":
                writer.write(client.send(events.CloseConnection(code=1000)))
            elif ending == "oversize":
                writer.write(client.send(events.BytesMessage(data=b"x" * 200, message_finished=False)))
                writer.write(client.send(events.BytesMessage(data=b"y" * 111)))
            else:
                writer.write(client.send(events.TextMessage(data="text")))
            await writer.drain()
            client.receive_data(await reader.read())
            closed = next(client.events())
            assert isinstance(closed, events.CloseConnection) and closed.code == code
            assert await keyboard == b"key" + b"x" * 300
            writer.close()
            await writer.wait_closed()

    at_the_desk(tmp_path, life)


def test_screen_checks_the_origin_and_upgrade_before_opening(tmp_path: Path) -> None:
    async def life(desk: Desk) -> None:
        assert "403" in await desk.see("/me/browser/live", origin="https://other.test")
        assert "400" in await desk.see("/me/browser/live")


def test_the_screen_is_seen_only_at_the_address_of_what_is_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def life(desk: Desk) -> None:
        monkeypatch.setattr(desk.window, "shown", AsyncMock(return_value="a" * 32))
        monkeypatch.setattr(desk.window, "screen", AsyncMock(side_effect=AssertionError))
        for at in ("/me/browser/live", f"/me/browser/{'b' * 32}/live"):
            reader, writer = await asyncio.open_unix_connection(desk.short / "page")
            origin = [(b"Origin", b"https://painel.test")]
            request = events.Request(host="painel.test", target=at, extra_headers=origin)
            writer.write(WSConnection(ConnectionType.CLIENT).send(request))
            assert b" 404 " in await reader.readline()
            writer.close()

    at_the_desk(tmp_path, life)


# Who is asking
def token(key: RSAPrivateKey, **claims: Any) -> str:
    said = {
        "aud": ["app"],
        "iss": "https://t.cloudflareaccess.com",
        "exp": time.time() + 60,
        "email": "Bia@x.com",
    }
    parts = [json.dumps(part).encode() for part in ({"alg": "RS256", "kid": "k"}, said | claims)]
    signed = ".".join(urlsafe_b64encode(part).rstrip(b"=").decode() for part in parts)
    sign = key.sign(signed.encode(), PKCS1v15(), SHA256())
    return f"{signed}.{urlsafe_b64encode(sign).rstrip(b'=').decode()}"


def test_only_who_the_access_says_gets_in_and_only_to_what_is_theirs(monkeypatch: pytest.MonkeyPatch) -> None:
    async def run() -> None:
        folder = Path(tempfile.mkdtemp(dir="/tmp"))
        got = dict[str, list[bytes]](bia=[], rest=[])
        for name, seen in got.items():

            async def behind(
                reader: asyncio.StreamReader,
                writer: asyncio.StreamWriter,
                name: str = name,
                seen: list[bytes] = seen,
            ) -> None:
                seen.append(await reader.readuntil(b"\r\n\r\n"))
                writer.write(http(name.encode()))
                writer.close()

            await asyncio.start_unix_server(behind, folder / name)
        about = {"team": "t.cloudflareaccess.com", "audience": "app", "rest": str(folder / "rest")}
        front = Front(about | {"people": {"bia@x.com": str(folder / "bia")}})
        key, other = (generate_private_key(65537, 2048) for _ in range(2))
        public = json.loads(RSAAlgorithm.to_jwk(key.public_key())) | {
            "kid": "k",
            "alg": "RS256",
            "use": "sig",
        }
        monkeypatch.setattr(front.access.keys, "fetch_data", lambda: {"keys": [public]})
        await asyncio.start_unix_server(front.client, folder / "front")

        async def ask(path: str, said: str = "", more: str = "") -> str:
            reader, writer = await asyncio.open_unix_connection(folder / "front")
            head = f"GET {path} HTTP/1.1\r\nHost: local.test\r\n"
            head += f"Cf-Access-Jwt-Assertion: {said}\r\nCookie: CF=1\r\n"
            writer.write(f"{head}Connection: keep-alive\r\n\r\n{more}".encode())
            return (await reader.read()).decode()

        good = token(key)
        assert (await ask("/me", good)).endswith("bia") and (await ask("/", good)).endswith("rest")
        for no in (
            "",
            "x.y.z",
            token(other),
            token(key, exp=1),
            token(key, nbf=time.time() + 3600),
            token(key, aud="another"),
            token(key, iss="https://evil.test"),
            token(key, email="caio@x.com"),
        ):
            assert "403" in await ask("/me/browser", no)
        # The next request on the same line may be of somebody else, so there is no next one.
        await ask("/me", good, more="GET /me HTTP/1.1\r\n\r\n")
        assert len(got["bia"]) == 2 and b"Connection: close" in got["bia"][1]
        assert b"Cookie" not in got["bia"][0] and b"Jwt" not in got["bia"][0] and b"Jwt" in got["rest"][0]
        assert (await ask("/connectors/google/callback?state=me-1", good)).endswith("bia")
        assert (await ask("/connectors/google/callback?state=1", good)).endswith("rest")
        assert (await ask("/connectors/google/callback?note=state=me-1", good)).endswith("rest")

    asyncio.run(run())


def test_the_words_of_the_pages_are_all_there() -> None:
    pages = tomllib.loads((ROOT / "genius/words/pt-BR.toml").read_text())["pages"]
    source = (ROOT / "genius/page.py").read_text()
    for name in set(re.findall(r"\bt\[[\"'](\w+)[\"']\]", source)) | set(re.findall(r"said=(\w+)", source)):
        assert name in pages or f"said_{name}" in pages, name


@pytest.mark.parametrize("encoding", ["fixed", "chunked"])
def test_front_forwards_one_complete_form(
    short: Path, monkeypatch: pytest.MonkeyPatch, encoding: str
) -> None:
    async def life() -> None:
        received = asyncio.get_running_loop().create_future()

        async def behind(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                head = await reader.readuntil(b"\r\n\r\n")
                received.set_result((head, await read_body(reader, head)))
                writer.write(http(b"accepted"))
            finally:
                writer.close()

        async def identity(assertion: str) -> str:
            return "user@test.local" if assertion == "local" else ""

        front = Front(
            {"team": "t.test", "audience": "app", "people": {"user@test.local": str(short / "page")}}
        )
        monkeypatch.setattr(front.access, "who", identity)
        async with (
            await asyncio.start_unix_server(behind, short / "page"),
            await asyncio.start_unix_server(front.client, short / "front"),
            asyncio.timeout(3),
        ):
            reader, writer = await asyncio.open_unix_connection(short / "front")
            writer.write(b"POST /me/key HTTP/1.1\r\nHost: local.test\r\nCf-Access-Jwt-Assertion: local\r\n")
            writer.write(b"Cookie: local\r\nExpect: 100-continue\r\n")
            if encoding == "chunked":
                writer.write(b"Transfer-Encoding: chunked\r\n\r\n")
                data = b"3\r\nkey\r\n2\r\n=x\r\n0\r\n\r\n"
            else:
                writer.write(b"Content-Length: 5\r\n\r\n")
                data = b"key=x"
            assert (await reader.readuntil(b"\r\n\r\n")).startswith(b"HTTP/1.1 100")
            writer.write(data)
            assert (await reader.read()).endswith(b"accepted")
            writer.close()
            await writer.wait_closed()
            headers, body = await received
            assert body == b"key=x"
            for name in (b"cookie:", b"expect:", b"cf-access-jwt-assertion:"):
                assert name not in headers.lower()

    asyncio.run(life())
