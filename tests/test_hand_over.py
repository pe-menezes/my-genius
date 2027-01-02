"""The browser in their hand: the button, what it opens, and who hears that they are done. It all goes through
`live`, as the service puts itself together, and through its falls."""

import asyncio
import json
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from genius import window
from genius.__main__ import live
from genius.approvals import DAY
from genius.keys import Keys
from genius.rules import Rules
from genius.sites import site_of
from genius.store import Store
from genius.telegram import Refused, Telegram
from tests.test_genius import WORDS

SHOP, PAY = "www.loja.com.br", "https://www.loja.com.br/pagar"
OTHER, ENTER = "www.outra.com.br", "https://www.outra.com.br/entrar"
BANK, PANEL = "www.banco.com.br", "/me/browser"  # and how they go to the browser by themselves
# Who signs them in at the shop, and the page where that begins
PROVIDER = "login.provedor.com"
WITH = f"https://{PROVIDER}/authorize?client_id=loja&redirect_uri=https%3A%2F%2F{SHOP}%2Fvolta"
CART = {"cookies": [{"name": "cart", "value": "full", "domain": SHOP}], "origins": []}
PERSON = {"code": "c", "zone": "UTC", "files": "Files", "page": "https://painel.test/me"}


class Service:
    """The real one, with a Telegram and a browser that only write down what they get."""

    def __init__(self, home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.data, self.shared, self.hand = home / "data", home / "shared", home / "window"
        for folder in (self.data, self.shared, self.hand):
            folder.mkdir()
        self.sent, self.asked = list[dict[str, Any]](), list[dict[str, Any]]()
        self.is_open, self.slow, self.at = False, 0.0, SHOP  # and the site where they are when they tap Done
        self.whose, self.turn, self.works, self.said = "", asyncio.Lock(), True, ""
        self.ends = (PANEL, "done=1")  # where Done goes, in the page that is in front of them
        store = Store(self.data / "genius.db")
        store.fact("owner", "42")
        store.db.close()

        def post(chat: Telegram, method: str, body: bytes, kind: str, wait: int) -> Any:
            if method == "getUpdates":
                time.sleep(0.02)
                return []
            if method == "sendMessage":
                self.sent.append(json.loads(body))
            return {"message_id": len(self.sent)}

        monkeypatch.setattr(Telegram, "_post", post)
        monkeypatch.setenv("TELEGRAM_TOKEN", "made-up")
        monkeypatch.setenv("GENIUS_WINDOW", str(self.hand))

    async def browser(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """As `window/window.py` answers: one thing at a time, and what they left comes once, for the button
        that opened it."""
        asked, said = json.loads(await reader.readline()), dict[str, Any](ok=self.works)
        self.asked.append(asked)
        whose = asked.get("for", "")
        if asked["do"] == "state":
            is_open = self.is_open or self.turn.locked()
            said |= {"state": "open" if is_open else "closed", "for": self.whose}
        elif self.works:
            async with self.turn:
                if asked["do"] == "open":
                    self.is_open, self.whose = True, whose
                elif self.is_open and whose == self.whose:
                    self.is_open = False
                    await asyncio.sleep(self.slow)
                    session = {"name": "sid", "value": "what-opens-it", "httpOnly": True}
                    cookies = [session | {"domain": host} for host in {self.at, SHOP, PROVIDER, BANK}]
                    there = site_of(self.at) == asked["site"]
                    said["left"] = {"cookies": cookies, "origins": [], "there": there}
        writer.write(json.dumps(said).encode() + b"\n")
        writer.close()

    @asynccontextmanager
    async def on(self) -> AsyncIterator[Store]:
        """Until the end of the block. Then it falls, with all that was going on, and its files stay."""
        store, door, before = Store(self.data / "genius.db"), self.hand / "page.sock", asyncio.all_tasks()
        door.unlink(missing_ok=True)
        going = asyncio.create_task(live(self.data, self.shared, store, PERSON, WORDS, Rules([])))
        try:
            while not door.exists():
                assert not going.done()
                await asyncio.sleep(0.01)
            yield store
        finally:
            fallen = asyncio.all_tasks() - before
            for task in fallen:
                task.cancel()
            await asyncio.gather(*fallen, return_exceptions=True)
            store.db.close()

    async def _http(self, door: Path, method: str, target: str, body: str) -> str:
        reader, writer = await asyncio.open_unix_connection(door)
        head = f"{method} {target} HTTP/1.1\r\nHost: painel.test\r\nOrigin: https://painel.test\r\n"
        writer.write(f"{head}Content-Length: {len(body)}\r\n\r\n{body}".encode())
        try:
            return (await reader.read()).decode()
        finally:
            writer.close()

    async def give(self, state: object = CART, url: str = PAY, site: str = "") -> str:
        (self.shared / "Files/cart.json").write_text(json.dumps(state))
        given = {"url": url, "site": site or url, "why": "O carrinho esta pronto.", "state": "cart.json"}
        call = {"id": 1, "method": "tools/call", "params": {"name": "browser_to_them", "arguments": given}}
        return await self._http(self.shared / "run/tools.sock", "POST", "/mcp", json.dumps(call))

    def button(self, which: int = -1) -> str:
        """Where a button of the chat leads. With none there, they go by the panel."""
        keys = [said["reply_markup"]["inline_keyboard"] for said in self.sent if "reply_markup" in said]
        return keys[which][0][0]["url"].removeprefix("https://painel.test") if keys else PANEL

    async def see(self, at: str = "") -> str:
        return await self._http(self.hand / "page.sock", "GET", at or self.button(), "")

    async def open(self, page: str = "") -> tuple[str, list[dict[str, Any]]]:
        """They tap Open in the page they were shown. What the browser had to open, and with which cookies."""
        form = re.search(r'<form[^>]* action="([^"]+)"[^>]* data-opening', page or await self.see())
        assert form, "there is nothing to tap"
        before = len(self.asked)
        self.said = await self._http(self.hand / "page.sock", "POST", form[1], "width=390&height=800")
        opened = [asked for asked in self.asked[before:] if asked["do"] == "open"]
        done = r'action="([^"]+)" class="window-done"><button name="(\w+)" value="(\w+)"'
        if found := re.search(done, await self.see(form[1])):
            self.ends = found[1], f"{found[2]}={found[3]}"
        return (opened[0]["url"], opened[0]["state"]["cookies"]) if opened else ("", [])

    async def done(self, at: str = "") -> str:
        """They tap Done. What comes back, and in `said` the address that it leads to."""
        back = await self._http(self.hand / "page.sock", "POST", at or self.ends[0], self.ends[1])
        self.said = back.partition("Location: ")[2].partition("\r\n")[0]
        return back

    def enters(self) -> list[str]:
        """The sites where the assistant can go in as them."""
        return sorted(path.stem for path in (self.shared / "sites").iterdir())


def told(store: Store) -> list[str]:
    return [row["text"] for row in store.unheard() if row["origin"] == "answer"]


@pytest.fixture
def service(short: Path, monkeypatch: pytest.MonkeyPatch) -> Service:
    return Service(short, monkeypatch)


def run(service: Service, life: Callable[[], Awaitable[None]]) -> None:
    async def go() -> None:
        async with await asyncio.start_unix_server(service.browser, service.hand / "hand.sock"):
            await asyncio.wait_for(life(), 15)

    asyncio.run(go())


def test_the_button_and_what_it_opens_outlive_the_service(service: Service) -> None:
    async def life() -> None:
        async with service.on():
            assert "They have the button" in await service.give()
            (message,) = service.sent
            ((button,),) = message["reply_markup"]["inline_keyboard"]
            assert button["url"].startswith("https://painel.test/me/browser/")
        async with service.on() as store:
            assert SHOP in await service.see()
            assert await service.open() == (PAY, CART["cookies"])
            assert "said=browsed" in await service.done()
            (text,) = told(store)
            assert "They are done" in text and "loja.com.br" in text
            # From here on the button leads nowhere, and nobody hears of what they do in their own browser.
            assert "said=over" in await service.see()
            assert await service.open(await service.see(PANEL)) == ("about:blank", [])
            assert "said=" not in await service.done()
            assert told(store) == [text] and len(service.sent) == 1

    run(service, life)


def test_a_button_opens_what_it_was_made_for_and_nothing_else(service: Service) -> None:
    async def life() -> None:
        async with service.on():
            await service.give()
            shown = await service.see()
            assert SHOP in shown and "data-now" in shown  # nothing else to press
            await service.give(url=ENTER)
            assert await service.open(shown) == ("", [])  # the page of the first one was still there
        async with service.on():
            assert "said=over" in await service.see(service.button(0))
            assert OTHER in await service.see() and (await service.open())[0] == ENTER
            assert "said=over" in await service.see(service.button(0))  # nor does it lead into the open one

    run(service, life)


def test_a_browser_that_they_open_for_themselves_stays_theirs(service: Service) -> None:
    async def life() -> None:
        async with service.on() as store:
            shown = await service.see(PANEL)
            await service.give()
            for page in (shown, await service.see(PANEL)):  # from before the button came, and from after
                assert "data-now" not in page and SHOP not in page
                assert await service.open(page) == ("about:blank", [])
                service.at = BANK
                assert "said=" not in await service.done()
            assert not told(store) and not service.enters()
            assert await service.open() == (PAY, CART["cookies"])  # and the button goes on waiting

    run(service, life)


def test_what_they_had_begun_ends_with_the_next_one_and_not_with_their_own(service: Service) -> None:
    async def life() -> None:
        async with service.on() as store:
            await service.give()
            await service.open()
            await service.give(url=ENTER)
            service.is_open = False  # it ends by itself when nobody touches it
            assert await service.open(await service.see(PANEL)) == ("about:blank", [])
            assert "said=" not in await service.done()
            assert await service.open(await service.see(service.button(0))) == (PAY, [])
            assert (await service.open())[0] == ENTER
            assert "said=over" in await service.see(service.button(0)) and not told(store)

    run(service, life)


def test_what_ended_by_itself_opens_again_only_by_their_hand_and_from_what_they_did(service: Service) -> None:
    async def life() -> None:
        async with service.on() as store:
            await service.give()
            await service.open()
            service.is_open = False
            assert "said=closed" in await service.done() and not told(store)
            page = await service.see()
            assert SHOP in page and "data-now" not in page
            # The cookies of the assistant would sign them out of where they had signed in.
            assert await service.open(page) == (PAY, [])
            assert "said=browsed" in await service.done() and len(told(store)) == 1

    run(service, life)


def test_a_browser_that_does_not_open_takes_nothing_away(service: Service) -> None:
    async def life() -> None:
        async with service.on():
            await service.give()
            service.works = False
            page = await service.see()
            assert await service.open(page) == (PAY, CART["cookies"])
            assert "said=unopened" in service.said
            service.works = True
            page = await service.see()
            assert "data-now" in page and await service.open(page) == (PAY, CART["cookies"])

    run(service, life)


@pytest.mark.parametrize("first", ["Open", "Done"])
def test_one_tap_at_the_same_time_as_another_does_not_give_away_their_own(
    service: Service, first: str
) -> None:
    """They end their own browser in one place and open what the assistant asks in another."""

    async def life() -> None:
        async with service.on() as store:
            await service.open(await service.see(PANEL))
            await service.done()
            await service.open(await service.see(PANEL))
            service.at = BANK
            await service.give()
            taps = [service.open(await service.see()), service.done(PANEL)]
            await asyncio.gather(*(taps if first == "Open" else reversed(taps)))
            assert not told(store) and not service.enters()
            service.at = SHOP
            if not service.is_open:
                await service.open()
            assert "said=browsed" in await service.done(service.button())
            assert service.enters() == ["loja.com.br"] and len(told(store)) == 1

    run(service, life)


def test_a_fall_while_it_opens_does_not_give_one_browser_the_name_of_another(
    service: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def nothing(*_: Any) -> dict[str, Any]:
        await asyncio.Future[None]()
        return {}

    async def life() -> None:
        async with service.on() as store:
            await service.open(await service.see(PANEL))
            service.at = BANK
            await service.give()
            page, button = await service.see(), service.button().rpartition("/")[2]
            with monkeypatch.context() as cut:
                cut.setattr(window.Window, "_hand", nothing)  # the browser did not hear of it
                tap = asyncio.create_task(service.open(page))
                while button not in (store.fact("window opened") or ""):
                    await asyncio.sleep(0.01)
                tap.cancel()
        async with service.on() as store:
            assert "data-live" not in await service.see() and "data-live" in await service.see(PANEL)
            await service.done(service.button())
            assert service.is_open and not told(store) and not service.enters()

    run(service, life)


def test_a_page_shows_opens_and_ends_only_what_its_address_says(service: Service) -> None:
    """There is one browser. Open for something else, the page says so, and does nothing by itself."""

    async def life() -> None:
        async with service.on() as store:
            await service.give()
            await service.open(await service.see(PANEL))
            assert "Só seu" in await service.see(PANEL)
            busy = await service.see()
            assert SHOP in busy and WORDS["pages"]["busy"] in busy and f'href="{PANEL}"' in busy
            assert "data-live" not in busy and "data-now" not in busy
            await service.done(service.button())
            assert service.is_open and "data-live" in await service.see(PANEL)  # it was not about this one
            assert await service.open(busy) == (PAY, CART["cookies"])
            busy = await service.see(PANEL)
            assert WORDS["pages"]["busy"] in busy and f'href="{service.button()}"' in busy
            assert "data-live" not in busy and SHOP not in busy and "data-live" in await service.see()
            await service.done(PANEL)
            assert service.is_open and not told(store)
            assert f'data-live="{service.button()}/live"' in await service.see()
            assert "said=browsed" in await service.done() and len(told(store)) == 1

    run(service, life)


def test_a_second_tap_on_done_waits_for_what_the_first_brings(service: Service) -> None:
    async def life() -> None:
        service.slow = 0.1  # what they left takes longer to come than the word that nothing is open
        async with service.on() as store:
            await service.give()
            await service.open()
            taps = await asyncio.gather(service.done(), service.done())
            assert all("said=browsed" in tap for tap in taps)
            (text,) = told(store)
            assert "They are done" in text

    run(service, life)


def test_a_fall_while_it_closes_is_not_called_done_and_brings_no_old_cart(service: Service) -> None:
    async def life() -> None:
        service.slow = 60
        async with service.on() as store:
            await service.give()
            await service.open()
            tap = asyncio.create_task(service.done())
            while service.is_open:
                await asyncio.sleep(0.01)
            assert not tap.done() and not told(store)
        service.slow = 0
        async with service.on() as store:
            assert SHOP in await service.see()
            assert await service.open() == (PAY, [])  # they may have paid: it goes on from their own browser
            assert "said=browsed" in await service.done() and len(told(store)) == 1

    run(service, life)


def test_it_is_over_only_together_with_what_the_assistant_hears(service: Service) -> None:
    async def life() -> None:
        async with service.on() as store:
            await service.give()
            await service.open()
            store.db.execute("""CREATE TRIGGER no_room BEFORE INSERT ON inputs WHEN new.origin='answer'
                                BEGIN SELECT RAISE(ABORT,'full'); END""")
            assert "said=browsed" not in await service.done()
            store.db.execute("DROP TRIGGER no_room")
            assert SHOP in await service.see() and not told(store)
            await service.open()
            assert "said=browsed" in await service.done() and len(told(store)) == 1

    run(service, life)


@pytest.mark.parametrize("when", ["they are in it", "it closes"])
def test_done_is_about_what_they_opened_and_not_about_a_newer_button(service: Service, when: str) -> None:
    async def life() -> None:
        async with service.on():
            await service.give()
            await service.open()
        async with service.on() as store:  # which is not forgotten in a fall either
            service.slow = 0.2
            tap = asyncio.create_task(service.done()) if when == "it closes" else None
            while tap and service.is_open:
                await asyncio.sleep(0.001)
            said = await service.give(url=ENTER)
            assert "They have the button" in said and "The one for loja.com.br was not over" in said
            assert "said=browsed" in await (tap or service.done())
            (text,), first = told(store), service.said
            assert (
                "loja.com.br" in text and "outra.com.br" not in text and service.enters() == ["loja.com.br"]
            )
            assert OTHER in await service.see() and (await service.open())[0] == ENTER
            service.at = OTHER
            assert "said=browsed" in await service.done() and "outra.com.br" in told(store)[1]
            # What the page says is of that request, and the first one may be on the screen only now.
            assert "terminou em outra.com.br" in await service.see(service.said)
            assert "terminou em loja.com.br" in await service.see(first)

    run(service, life)


def test_to_open_waits_for_the_one_that_closes(service: Service) -> None:
    async def life() -> None:
        async with service.on() as store:
            await service.give()
            page = await service.see()
            await service.open()
            service.slow = 0.2
            tap = asyncio.create_task(service.done())
            while service.is_open:
                await asyncio.sleep(0.001)
            assert await service.open(page) == ("", []) and "said=over" in service.said  # it was this one
            assert "said=browsed" in await tap
            (text,) = told(store)
            await service.give(url=ENTER)
            assert (await service.open())[0] == ENTER
            assert "loja.com.br" in text and "outra.com.br" not in text

    run(service, life)


def test_what_they_do_for_themselves_goes_to_nobody_even_if_a_button_comes(service: Service) -> None:
    async def life() -> None:
        async with service.on() as store:
            await service.open()
            service.at = BANK
            await service.give()
            assert "said=" not in await service.done()
            assert not told(store) and not service.enters()
            assert await service.open() == (PAY, CART["cookies"])

    run(service, life)


@pytest.mark.parametrize("where", [SHOP, BANK, PROVIDER])
def test_only_the_site_that_was_asked_for_goes_whatever_else_is_open(service: Service, where: str) -> None:
    async def life() -> None:
        async with service.on() as store:
            await service.give()
            await service.open()
            assert "loja.com.br, para o assistente" in await service.see()
            service.at = where  # the page of who takes the money, or of who signs them in
            assert "said=browsed" in await service.done()
            (text,) = told(store)
            assert service.enters() == ["loja.com.br"] and "loja.com.br" in text
            assert "banco" not in text and "provedor" not in text
            assert "já sabe que você terminou em loja.com.br" in await service.see(service.said)

    run(service, life)


def test_somebody_else_signs_them_in_and_only_the_site_goes(service: Service) -> None:
    async def life() -> None:
        async with service.on() as store:
            await service.give(url=WITH, site="loja.com.br")
            page = await service.see()
            assert PROVIDER in page and "como você só em loja.com.br." in page
            assert await service.open(page) == (WITH, CART["cookies"])
            assert "loja.com.br, para o assistente" in await service.see()
            service.at = PROVIDER  # not yet back at the shop
            assert "said=away" in await service.done() and not told(store) and not service.enters()
            assert await service.open() == (WITH, [])
            service.at = SHOP
            assert "said=browsed" in await service.done() and len(told(store)) == 1
            assert service.enters() == ["loja.com.br"]

    run(service, life)


def test_the_site_of_a_neighbour_does_not_go(service: Service) -> None:
    """Many people have a site under `adv.br`, and each one is another."""
    mine, other = "www.silva.adv.br", "www.souza.adv.br"

    async def life() -> None:
        async with service.on():
            await service.give(url=f"https://{mine}/")
            await service.open()
            service.at = other
            assert "said=browsed" in await service.done() and service.enters() == ["silva.adv.br"]
            assert other not in (service.shared / "sites/silva.adv.br.json").read_text()

    run(service, life)


def test_a_sign_in_that_joined_many_sites_is_taken_away_at_the_start(service: Service) -> None:
    """An older rule took `adv.br` for one site, and what it kept for one was good for all. The name can be of
    one site, like `amazonaws.com`, and what is under it not."""
    keys, sites = Keys(service.data / "keys.json"), service.shared / "sites"
    keys.put("site adv.br .silva.adv.br/ sid", (".silva.adv.br",), "real-session-1")
    keys.put("site adv.br password", (".adv.br",), "hush")
    keys.put("site github.io .silva.github.io/ sid", (".silva.github.io",), "real-session-3")  # with no file
    keys.put("site loja.com.br .loja.com.br/ sid", (".loja.com.br",), "real-session-2")
    keys.put(
        "site windows.net .a.blob.core.windows.net/ sid", (".a.blob.core.windows.net",), "real-session-4"
    )
    sites.mkdir()
    (sites / "adv.br.login").write_text("user: bia\npassword: fake\n")
    (sites / "broken.com.json").write_text('{"cookies": [{"do')  # a fall cut it
    of = {"adv.br": ".silva.adv.br", "linode.com": ".a.members.linode.com", "loja.com.br": "www.loja.com.br"}
    for name, domain in of.items():
        (sites / f"{name}.json").write_text(json.dumps({"cookies": [{"domain": domain}], "origins": []}))
    origins = [{"origin": f"https://{host}"} for host in ("portal.amazonaws.com", "one.s3.amazonaws.com")]
    (sites / "amazonaws.com.json").write_text(json.dumps({"cookies": [], "origins": origins}))

    async def life() -> None:
        for _ in range(2):
            async with service.on():
                assert service.enters() == ["loja.com.br"]
                keys.load()
                assert [key.real for key in keys.all if key.name.startswith("site ")] == ["real-session-2"]

    run(service, life)


def test_a_site_that_they_did_not_see_does_not_go(service: Service) -> None:
    """Who signs them in may know them from before. To ask for it behind another page does not bring it."""

    async def life() -> None:
        async with service.on() as store:
            await service.give(site=PROVIDER)
            await service.open()
            assert "said=away" in await service.done() and not told(store) and not service.enters()

    run(service, life)


def test_a_button_that_the_chat_refused_leads_nowhere(
    service: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    post = Telegram._post

    def refuse(chat: Telegram, method: str, body: bytes, kind: str, wait: int) -> Any:
        if b"reply_markup" in body:
            raise Refused(method, 400, {"description": "no buttons"})
        return post(chat, method, body, kind, wait)

    monkeypatch.setattr(Telegram, "_post", refuse)

    async def life() -> None:
        async with service.on() as store:
            assert '"isError": true' in await service.give()
            refused = f"{PANEL}/{json.loads(store.fact('window') or '')['button']}"
            assert "said=over" in await service.see(refused)
        async with service.on() as store:
            assert "said=over" in await service.see(refused)
            while store.fact("window"):  # nor does what came with it stay
                await asyncio.sleep(0.01)

    run(service, life)


def test_a_tap_may_come_before_the_chat_says_that_the_button_is_there(
    service: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    post = Telegram._post

    def late(chat: Telegram, method: str, body: bytes, kind: str, wait: int) -> Any:
        said = post(chat, method, body, kind, wait)
        time.sleep(0.3 * (method == "sendMessage"))
        return said

    monkeypatch.setattr(Telegram, "_post", late)

    async def life() -> None:
        async with service.on():
            giving = asyncio.create_task(service.give())
            while not service.sent:
                await asyncio.sleep(0.005)
            assert await service.open() == (PAY, CART["cookies"]) and not giving.done()
            assert "They have the button" in await giving

    run(service, life)


def test_a_button_is_good_for_a_day_and_for_one_more_when_it_is_opened(
    service: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [time.time()]
    monkeypatch.setattr(window, "time", SimpleNamespace(time=lambda: now[0]))

    async def life() -> None:
        async with service.on():
            await service.give()
        now[0] += DAY - 60
        async with service.on():
            assert await service.open() == (PAY, CART["cookies"])
        now[0] += DAY - 60
        async with service.on() as store:
            assert "data-live" in await service.see()
            assert "said=browsed" in await service.done() and len(told(store)) == 1
            await service.give()
            await service.open()
            await service.give(url=ENTER)
            service.is_open = False
        now[0] += DAY
        async with service.on() as store:
            for which in range(3):
                assert "said=over" in await service.see(service.button(which))
            while store.fact("window") or store.fact("window opened"):  # nor do their cookies stay
                await asyncio.sleep(0.01)

    run(service, life)


@pytest.mark.parametrize("site", ["loja", "https://", "o seu banco", "com.br", "adv.br", "github.io"])
def test_it_has_to_say_which_site_it_needs(service: Service, site: str) -> None:
    async def life() -> None:
        async with service.on() as store:
            assert '"isError": true' in await service.give(site=site)
            assert not service.sent and not store.fact("window")
            assert (service.shared / "Files/cart.json").exists()  # it only has to say the site

    run(service, life)


@pytest.mark.parametrize("state", [[], {"cookies": [{}]}, {"cookies": [], "origins": [1]}])
def test_what_their_browser_could_not_open_is_refused_before_the_button(
    service: Service, state: object
) -> None:
    async def life() -> None:
        async with service.on() as store:
            assert "state-save" in await service.give(state)
            assert not service.sent and not store.fact("window")

    run(service, life)
