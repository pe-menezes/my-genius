"""The sites where the person is signed in: what opens them never leaves the door, looking is free, what acts
waits for the yes, and paying is theirs."""

import asyncio
import json
from base64 import urlsafe_b64encode
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

import pytest

from genius import forms
from genius.keys import Keys, Leak, typed
from genius.rules import Rules
from genius.sites import Sites, site_of
from tests.test_genius import WORDS, House

SHOP = "www.loja.com.br"
ORDERS = """<html><head><title>Meus pedidos</title></head><body><form action="/pedidos" method="post">
<input type="hidden" name="__STATE" value="abcdef"><input type="hidden" name="__TARGET" value="">
<table><tr><td>A-1041</td><td>Cafeteira</td><td><a href="javascript:go('row1$note')">Baixar nota</a>
<a href="javascript:go('row1$out')">Cancelar pedido</a></td></tr>
<tr><td>A-1077</td><td>Luminária</td><td><a href="javascript:go('row2$out')">Cancelar pedido</a></td></tr>
</table></form><form action="/pagar" method="post"><button name="how" value="card">Pagar com cartão</button>
</form></body></html>"""


def jwt(who: str, sign: str = "s" * 43) -> str:
    head, said = (
        urlsafe_b64encode(json.dumps(part).encode()).rstrip(b"=").decode()
        for part in ({"alg": "HS256", "typ": "JWT"}, {"sub": who, "exp": 4102444800})
    )
    return f"{head}.{said}.{sign}"


def cookie(name: str, value: str, **more: Any) -> dict[str, Any]:
    return {"name": name, "value": value, "domain": ".loja.com.br", "path": "/", "httpOnly": False} | more


# What was pressed
def test_what_was_pressed_is_read_on_the_page_that_the_site_gave() -> None:
    pages = [("/pedidos", ORDERS)]

    def done(path: str, body: str) -> forms.Pressed:
        return forms.pressed(pages, path, "/pedidos", forms.carried("urlencoded", body.encode()))

    out = done("/pedidos", "__STATE=abcdef&__TARGET=row2%24out")
    assert out.names == ("Cancelar pedido",) and out.where == "A-1077 · Luminária"
    assert out.known == {("__STATE", "abcdef"), ("__TARGET", "row2$out"), ("__TARGET", "")}
    assert done("/pedidos", "__STATE=abcdef&__TARGET=row1%24note").names == ("Baixar nota",)
    assert done("/pagar", "how=card").names == ("Pagar com cartão",)
    assert done("/nada", "x=1").names == () and done("/nada", "x=1").title == "Meus pedidos"


@pytest.mark.parametrize(
    ("kind", "body", "pairs"),
    [
        ("application/x-www-form-urlencoded", b"a=1&b=dois+tr%C3%AAs", [("a", "1"), ("b", "dois três")]),
        ("application/json", b'{"a": {"b": [1, 2]}, "c": [{"d": true}]}', [("a.b", "1, 2"), ("c.d", "true")]),
        (
            "multipart/form-data; boundary=x",
            b'--x\r\nContent-Disposition: form-data; name="a"\r\n\r\n1\r\n--x\r\nContent-Disposition: '
            b'form-data; name="f"; filename="x.pdf"\r\n\r\n%PDF\r\n--x--\r\n',
            [("a", "1"), ("f", "(a file)")],
        ),
        ("text/plain", b"ping", [("", "ping")]),
        ("", b"", []),
    ],
)
def test_what_a_request_carries(kind: str, body: bytes, pairs: list[tuple[str, str]]) -> None:
    assert forms.carried(kind, body) == pairs


# What opens them
@pytest.mark.parametrize(
    ("kind", "written"),
    [
        ("application/x-www-form-urlencoded", "u=bia&p={}&go=1"),
        ("application/json", '{{"u":"bia","p":"{}"}}'),
        ("multipart/form-data; boundary=x", '--x\r\nX: name="p"\r\n\r\n{}\r\n--x--'),
    ],
)
def test_a_password_is_a_fake_one_until_the_door(kind: str, written: str, tmp_path: Path) -> None:
    keys, real = Keys(tmp_path / "keys.json"), 'Bó!2&"x y'
    fake = keys.put("site loja.com.br password", (".loja.com.br",), real)
    assert len(fake) == len(real) and fake != real and fake[2] == "!"  # a form may say how long and of what
    ways = {"urlencoded": quote_plus(fake), "json": json.dumps(fake)[1:-1]}
    body = written.format(next((way for name, way in ways.items() if name in kind), fake)).encode()
    head = f"POST / HTTP/1.1\r\nContent-Type: {kind}\r\n\r\n".encode()
    _, out, used = keys.swap(SHOP, head, body)
    assert used == ["site loja.com.br"]
    assert dict(forms.carried(kind, out))["p"] == real
    with pytest.raises(Leak):
        keys.swap("evil.test", head, body)
    assert keys.hide(real.encode()) == real.encode()  # as short as it may be, it is in anything


def test_a_short_password_only_counts_as_a_whole_value() -> None:
    form = b"Content-Type: application/x-www-form-urlencoded\r\n"
    assert typed(form, b"pin=4821&order=94821&n=4821", "4821", "1111") == b"pin=1111&order=94821&n=1111"


def test_what_a_site_knows_them_by_never_reaches_the_assistant(tmp_path: Path) -> None:
    keys = Keys(tmp_path / "keys.json")
    sites = Sites(keys, tmp_path, tmp_path / "ask.sock", WORDS)
    state = {
        "cookies": [
            cookie("SID", "real-session-1", httpOnly=True),
            cookie("theme", "dark"),
            cookie("lang", "pt", httpOnly=True),
            cookie("auth_token", "opaque-but-readable-1"),
            cookie("other", "x" * 30, domain=".outro.com", httpOnly=True),
        ],
        "origins": [
            {
                "origin": f"https://{SHOP}",
                "localStorage": [
                    {"name": "token", "value": jwt("bia")},
                    {"name": "store", "value": json.dumps({"user": {"accessToken": "opaque-1234567890ab"}})},
                    {"name": "cart", "value": '["café"]'},
                ],
            },
            {"origin": "https://outro.com", "localStorage": [{"name": "a", "value": "b"}]},
        ],
    }
    assert sites.meet("loja.com.br", state) == "/shared/sites/loja.com.br.json"
    seen = (tmp_path / "sites/loja.com.br.json").read_text()
    for real in ("real-session-1", "opaque-but-readable-1", "s" * 43, "opaque-1234567890ab", "outro.com"):
        assert real not in seen
    kept = json.loads(seen)
    assert {c["name"]: c["value"] for c in kept["cookies"]}["theme"] == "dark"
    token, store, cart = (item["value"] for item in kept["origins"][0]["localStorage"])
    assert token.split(".")[:2] == jwt("bia").split(".")[:2]  # the page reads it, and it opens nothing
    assert cart == '["café"]' and "accessToken" in store
    theirs = sites.open(kept)  # and their own browser gets the true ones
    assert theirs["cookies"][0]["value"] == "real-session-1"
    assert theirs["origins"][0]["localStorage"][0]["value"] == jwt("bia")
    assert sites.knows("api.loja.com.br") == "loja.com.br" and not sites.knows("outro.com")
    sites.leave("loja.com.br")
    assert not sites.knows(SHOP) and not keys.all and not list((tmp_path / "sites").iterdir())


def test_where_one_sign_in_holds() -> None:
    holds = {"agencia.light.com.br": "light.com.br", "www.loja.com": "loja.com", "a.b.gov.br": "b.gov.br"}
    assert {name: site_of(name) for name in holds} == holds


# At the door
class Reviewer:
    """Says what it is told to, and writes down what it was asked about."""

    def __init__(self, path: Path) -> None:
        self.path, self.says, self.asked = path, "pass", list[str]()

    async def open(self) -> None:
        async def client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            self.asked.append(json.loads(await reader.readline())["about"])
            writer.write(json.dumps({"says": self.says, "why": "x"}).encode() + b"\n")
            writer.close()

        await asyncio.start_unix_server(client, self.path)


class Shop(House):
    def __init__(self, tmp_path: Path) -> None:
        super().__init__(tmp_path, Rules([]))
        state = {"cookies": [cookie("SID", "real-session-1", httpOnly=True)], "origins": []}
        self.sites.meet("loja.com.br", state)
        self.sid = self.keys.all[-1].fake

    async def open(self) -> None:
        await super().open()
        self.door.reroute[SHOP] = self.door.reroute["mail.test"]
        self.sites.reviewer = self.wall.parent / "ask"
        self.reviewer = Reviewer(self.sites.reviewer)

    async def go(self, method: str, path: str, body: str = "") -> str:
        head = f"Cookie: SID={self.sid}\r\nReferer: https://{SHOP}/pedidos\r\n"
        head += "Content-Type: application/x-www-form-urlencoded"
        return (await self.send(SHOP, method, path, head, body.encode())).decode()


def page(body: str, *more: str, status: str = "200 X") -> bytes:
    lines = [f"HTTP/1.1 {status}", "Content-Type: text/html", f"Content-Length: {len(body.encode())}", *more]
    return "\r\n".join(lines).encode() + b"\r\n\r\n" + body.encode()


def at_the_shop(tmp_path: Path, life: Any) -> None:
    async def run() -> None:
        shop = Shop(tmp_path)
        await shop.open()
        await asyncio.wait_for(life(shop), 20)

    asyncio.run(run())


def test_the_site_gets_the_true_cookie_and_the_assistant_a_fake_one(tmp_path: Path) -> None:
    async def life(shop: Shop) -> None:
        new = "Set-Cookie: SID=real-session-2; Path=/; Domain=.loja.com.br; HttpOnly"
        more = "Set-Cookie: seen=1; Path=/"
        shop.world.answers = [page(f"{ORDERS}real-session-1 {jwt('bia')}", new, more), page("ok")]
        back = await shop.go("GET", "/pedidos")
        assert b"SID=real-session-1" in shop.world.got[0]
        assert "real-session" not in back and "s" * 43 not in back and shop.sid in back and "seen=1" in back
        await shop.go("GET", "/pedidos")
        assert b"SID=real-session-2" in shop.world.got[1]  # the site changed it, and the assistant never knew

    at_the_shop(tmp_path, life)


def test_looking_is_free_and_what_acts_waits_with_the_words_of_the_page(tmp_path: Path) -> None:
    async def life(shop: Shop) -> None:
        await shop.reviewer.open()
        shop.world.answers = [page(ORDERS)] + [page("a note")] * 2
        await shop.go("GET", "/pedidos")
        for _ in range(2):  # the second time it is known
            assert "a note" in await shop.go("POST", "/pedidos", "__STATE=abcdef&__TARGET=row1%24note")
        assert len(shop.reviewer.asked) == 1 and "“Baixar nota”" in shop.reviewer.asked[0]

        shop.reviewer.says = "ask"
        assert "Held" in await shop.go("POST", "/pedidos", "__STATE=abcdef&__TARGET=row2%24out&why=barato")
        await shop.quiet()
        card = shop.chat.cards()[0]["text"]
        for told in ("loja.com.br: Cancelar pedido", "A-1077 · Luminária", "why: barato"):
            assert told in card
        assert "__STATE" not in card and "row2" not in card and len(shop.world.got) == 3
        shop.world.answers = [page("", "Location: /pedidos?ok=1", status="302 X")]
        await shop.tap("yes")
        assert b"SID=real-session-1" in shop.world.got[3] and shop.chat.ends() == ["doubt"]
        assert "and went on to /pedidos?ok=1" in shop.told[-1]

    at_the_shop(tmp_path, life)


@pytest.mark.parametrize(
    ("answer", "end", "told"),
    [
        (page("<p>Pedido cancelado.</p>"), "doubt", "Pedido cancelado."),
        (page("<p>Cancelamento recusado. Já saiu para entrega.</p>"), "doubt", "Cancelamento recusado."),
        (page("", "Location: /entrar", status="302 X"), "doubt", "and went on to /entrar"),
        (page("<p>Dado inválido.</p>", status="400 X"), "failed", "Dado inválido."),
        (page("", status="503 X"), "doubt", "it answered 503"),
    ],
)
def test_a_page_is_no_proof_and_who_asked_reads_it(
    tmp_path: Path, answer: bytes, end: str, told: str
) -> None:
    async def life(shop: Shop) -> None:
        await shop.reviewer.open()
        shop.reviewer.says = "ask"
        await shop.go("POST", "/pedidos", "__TARGET=row2%24out")
        await shop.quiet()
        shop.world.answers = [answer]
        await shop.tap("yes")
        assert shop.chat.ends() == [end] and told in shop.told[-1] and "it is done" not in shop.told[-1]
        assert ("Look there before you say that it is" in shop.told[-1]) == (end == "doubt")

    at_the_shop(tmp_path, life)


def test_what_says_who_they_are_is_theirs_to_send_anywhere(tmp_path: Path) -> None:
    async def life(shop: Shop) -> None:
        shop.door.reroute |= {name: shop.door.reroute["mail.test"] for name in ("mesa.test", "model.test")}
        shop.keys.put("model", ("model.test",), "a-key-of-the-model")
        form = "Content-Type: application/x-www-form-urlencoded"

        async def post(host: str, body: str) -> str:
            back = (await shop.send(host, "POST", "/reservas", form, body.encode())).decode()
            await shop.quiet()
            return back

        shop.world.answers = [page("ok")] * 3
        assert "ok" in await post("mesa.test", "page=2&seen=mesas")  # nobody has to look at this
        assert "ok" in await post("model.test", "text=bia%40example.com")  # an account of ours
        assert "Whoever checks" in await post("mesa.test", "nome=x&email=bia%40example.com")
        await shop.reviewer.open()
        assert "ok" in await post("mesa.test", "q=restaurante+da+Beatriz")  # a search
        assert "where the person is not signed in" in shop.reviewer.asked[0]
        shop.reviewer.says = "ask"
        assert "Held" in await post("mesa.test", "nome=Beatriz&pessoas=2&dia=05%2F01")
        card = shop.chat.cards()[0]["text"]
        for told in ("Enviar isto para mesa.test?", "mesa.test/reservas", "nome: Beatriz", "dia: 05/01"):
            assert told in card
        shop.world.answers = [page("Mesa reservada")]
        await shop.tap("yes")
        assert shop.chat.ends() == ["doubt"] and "Mesa reservada" in shop.told[-1]
        assert not shop.sites.knows("mesa.test") and len(shop.world.got) == 4

    at_the_shop(tmp_path, life)


def test_paying_is_theirs_and_with_nobody_to_look_nothing_goes(tmp_path: Path) -> None:
    async def life(shop: Shop) -> None:
        assert "Whoever checks" in await shop.go("POST", "/pagar", "how=card")
        await shop.reviewer.open()
        shop.reviewer.says = "pay"
        assert "browser_to_them" in await shop.go("POST", "/pagar", "how=card")
        shop.reviewer.says = "yes, whatever"
        assert "Whoever checks" in await shop.go("POST", "/pagar", "how=pix")
        assert shop.world.got == [] and not shop.chat.cards()

    at_the_shop(tmp_path, life)
