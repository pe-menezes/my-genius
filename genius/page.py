"""The pages of the person: their accounts, the browser that they take in their hand, and what went out.

Whoever reaches this socket file is them: a front (`front/front.py`) stands on the internet and knows who is
asking. No page has a key in it, not even one that they have just typed.
"""

from __future__ import annotations

import asyncio
import logging
import re
import socket
import struct
import time
from contextlib import suppress
from html import escape
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from wsproto import ConnectionType, WSConnection, events
from wsproto.connection import ConnectionState
from wsproto.utilities import RemoteProtocolError

from genius.accounts import Accounts
from genius.clock import Clock
from genius.http import Refused, answer, fields, read_body, read_head
from genius.rules import Connector
from genius.sites import is_site, site_of
from genius.wall import either, opening
from genius.window import Pipe, Window

LOG = logging.getLogger("page")
STATIC = Path(__file__).parent / "static"
KINDS = {".js": "text/javascript", ".css": "text/css"}
RULES = (
    "default-src 'none'; style-src 'self'; script-src 'self'; img-src 'self' data:; connect-src 'self'; "
    "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
)
MOST, PING = 1 << 20, 25  # of one message of the page, and seconds between two signs of life
BAR, TOOLS = 56, 60  # what the page itself takes of the screen, as `page.css` says
WEEK = 7 * 24 * 3600


# The parts of noVNC, said at once: found one by one, they would take a while to come.
LOADED = "".join(
    f'<link rel="modulepreload" href="/me/static/{path.relative_to(STATIC)}">'
    for path in sorted(STATIC.glob("novnc/**/*.js"))
)


def e(text: object) -> str:
    return escape(str(text))


class Page:
    def __init__(
        self, accounts: Accounts, window: Window, clock: Clock, words: dict[str, Any], lang: str
    ) -> None:
        self.accounts, self.window, self.clock, self.store = accounts, window, clock, clock.store
        self.words, self.t, self.lang = words, words["pages"], lang

    async def serve(self, path: Path, user: int | None = None) -> asyncio.Server:
        """Only for the user that the front runs as, when it is another one."""

        async def client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                if user is None or caller(writer) == user:
                    with suppress(ConnectionError, ValueError, asyncio.IncompleteReadError):
                        await self._client(reader, writer)
            finally:
                writer.close()

        return await opening(path, client, 256 * 1024)

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if (head := await read_head(reader)) is None:
            return
        method, target, _ = head.split(b"\r\n", 1)[0].decode("latin1").split(" ", 2)
        given, url = fields(head), urlsplit(target)
        ours = given.get(b"origin", b"").split(b"://")[-1] == given.get(
            b"host"
        )  # and not another site's form
        if at := re.fullmatch(r"/me/browser(?:/(\w{32}))?/live", url.path):
            if not ours:
                writer.write(answer(403, "not from here"))
            else:
                await self._live(reader, writer, head, at[1] or "")
            return
        try:
            if method == "POST" and not ours:
                raise Refused(403, "not from here")
            body = (await read_body(reader, head)).decode() if method == "POST" else ""
            form = {name: values[0] for name, values in parse_qs(body or url.query).items()}
            writer.write(await self._reply(method, url.path, form))
        except Refused as no:
            writer.write(answer(no.status, no.text))
        except (OSError, LookupError, ValueError) as error:  # what they were doing is not in the log
            LOG.warning("page request: %s", type(error).__name__)
            writer.write(self._go("/me?said=wrong"))
        await writer.drain()

    async def _reply(self, method: str, path: str, form: dict[str, str]) -> bytes:
        if found := re.fullmatch(r"/me/static/([\w./-]+)", path):
            return self._file(found[1])
        if path == "/connectors/google/callback":  # they said no there, or it is done
            if "code" in form:
                await self.accounts.back_from(form.get("state", ""), form["code"])
            return self._go("/me")
        if at := re.fullmatch(r"/me/browser(?:/(\w{32}))?", path):
            return await self._browser(method, path, at[1] or "", form)
        if path == "/me/record":
            return self._record()
        if path == "/me":
            return self._accounts(form.get("said", ""), form.get("for", ""))
        if method == "POST":
            return await self._do(path, form)
        raise Refused(404, "there is nothing here")

    async def _do(self, path: str, form: dict[str, str]) -> bytes:
        accounts, name = self.accounts, form.get("account", "")
        if path == "/me/key":
            why = await accounts.key(name, form.get("key", ""))
            return self._go(f"/me?said={'refused' if why else 'linked'}")
        if path == "/me/sign-in":
            return self._go(accounts.sign_in(name))
        if path == "/me/pair":
            accounts.pair(name, form.get("phone", ""))
            return self._go("/me?said=pairing")
        if path == "/me/unlink":
            await accounts.unlink(name)
            return self._go("/me?said=unlinked")
        if path == "/me/login":
            host = urlsplit(form["url"] if "//" in form["url"] else f"https://{form['url']}").hostname or ""
            if not is_site(site := site_of(host)) or not form.get("password"):
                return self._go("/me?said=incomplete")
            self.window.sites.login(site, form.get("user", ""), form["password"])
            return self._go("/me?said=kept")
        if path == "/me/leave":
            self.window.sites.leave(form["site"])
            return self._go("/me?said=left")
        raise Refused(404, "there is nothing here")

    async def _browser(self, method: str, here: str, button: str, form: dict[str, str]) -> bytes:
        """At the address of a button is what it asks for, and at the plain one a browser only for them. What
        they see, open and end at each is only that, whatever comes meanwhile."""
        window = self.window
        if method == "POST" and "done" in form:
            said = await window.done(button)
            return self._go(f"/me?said={said}&for={button}" if said else "/me")
        if method == "POST":
            why = await window.open(button, int(form.get("width", 0)), int(form.get("height", 0)))
            return self._go(f"/me?said={why}" if why else here)
        shown = await window.shown()
        if button and not window.asked(button):
            return self._go("/me?said=over")
        return self._window(here, button, shown)

    # What they see
    def _go(self, where: str) -> bytes:
        extra = f"Location: {where}\r\nCache-Control: no-store\r\nReferrer-Policy: no-referrer\r\n"
        return answer(303, "", extra=extra)

    def _file(self, name: str) -> bytes:
        path = (STATIC / name).resolve()
        if not path.is_relative_to(STATIC) or path.suffix not in KINDS or not path.is_file():
            raise Refused(404, "there is nothing here")
        kept = "Cache-Control: private, max-age=3600\r\n"
        return answer(200, path.read_text(encoding="utf-8"), f"{KINDS[path.suffix]}; charset=utf-8", kept)

    def _html(self, title: str, body: str, *, script: bool = False, kind: str = "", again: str = "") -> bytes:
        """`again` is where it goes by itself in a moment, when something is still coming."""
        code = f'<script type="module" src="/me/static/browser.js"></script>{LOADED}' if script else ""
        code += f'<meta http-equiv="refresh" content="3;url={e(again)}">' if again else ""
        page = (
            f'<!doctype html><html lang="{self.lang}"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">'
            f'<title>{e(title)}</title><link rel="stylesheet" href="/me/static/page.css">{code}</head>'
            f'<body class="{kind}">{body}</body></html>'
        )
        extra = f"Content-Security-Policy: {RULES} https://accounts.google.com\r\nCache-Control: no-store\r\n"
        extra += "Referrer-Policy: same-origin\r\nX-Content-Type-Options: nosniff\r\n"
        return answer(200, page, "text/html; charset=utf-8", extra)

    def _body(self, at: str, title: str, lead: str, inside: str) -> str:
        links = (("/me", "accounts"), ("/me/browser", "browser"), ("/me/record", "record"))
        here = ' aria-current="page"'
        nav = "".join(f'<a href="{to}"{here if to == at else ""}>{e(self.t[w])}</a>' for to, w in links)
        return f'<nav>{nav}</nav><main><h1>{e(title)}</h1><p class="lead">{e(lead)}</p>{inside}</main>'

    def _form(self, path: str, label: str, inside: str = "", kind: str = "", **hidden: str) -> str:
        kept = "".join(f'<input type="hidden" name="{e(n)}" value="{e(v)}">' for n, v in hidden.items())
        button = f'<button class="{kind}">{e(label)}</button>'
        return f'<form method="post" action="{path}">{kept}{inside}{button}</form>'

    def _field(self, name: str, label: str, kind: str = "text", hint: str = "") -> str:
        quiet = 'autocomplete="off" autocapitalize="off" spellcheck="false" required'
        return f'<label>{e(label)}<input name="{name}" type="{kind}" placeholder="{e(hint)}" {quiet}></label>'

    def _accounts(self, said: str, button: str) -> bytes:
        t, sites = self.t, self.window.sites
        coming = bool(self.accounts.pairing)
        if said == "pairing" and not coming:  # the phone took the code, or it is too late for it
            by_code = [c for c in self.accounts.rules.connectors if c.link.get("way") == "code"]
            said = "linked" if any(self.accounts.linked(c) for c in by_code) else "unpaired"
        site = self.window.finished.get(button, "")
        told = t.get(f"said_{said}", "").format(site=site) if site or said != "browsed" else ""
        notice = f'<p class="said" role="status">{e(told)}</p>' if told else ""
        cards = "".join(self._account(connector) for connector in self.accounts.rules.connectors)
        lines = "".join(
            f"<li><div><b>{e(site)}</b><span>{e(how)}</span></div>"
            f"{self._form('/me/leave', t['leave'], kind='quiet', site=site)}</li>"
            for site, how in sites.ways(t["with_cookie"], t["with_password"])
        )
        asked = self._field("url", t["address"], hint="light.com.br") + self._field("user", t["user"])
        asked += self._field("password", t["password"], "password")
        inside = f"{notice}<section>{cards}</section><h2>{e(t['sites'])}</h2><p>{e(t['about_sites'])}</p>"
        inside += f'<ul class="rows">{lines}</ul><details><summary>{e(t["add_login"])}</summary>'
        inside += f"<p>{e(t['about_login'])}</p>{self._form('/me/login', t['keep'], asked)}</details>"
        body = self._body("/me", t["accounts"], t["about_accounts"], inside)
        return self._html(t["accounts"], body, again="/me?said=pairing" if coming else "")

    def _account(self, connector: Connector) -> str:
        """One account: how it is, and the one thing to do about it."""
        t, name, link, words = self.t, connector.name, connector.link, connector.words
        linked = self.accounts.linked(connector)
        down = self.accounts.down(connector) if linked else ""
        way, about, form = link.get("way"), f"<p>{e(words.get('link', ''))}</p>", ""
        if way == "key":
            form = self._form("/me/key", t["link"], self._field("key", t["key"], "password"), account=name)
            if key_page := words.get("page") or link.get("page"):
                about += (
                    f'<p><a href="{e(key_page)}" target="_blank" rel="noopener">{e(t["make_key"])}</a></p>'
                )
        elif way == "sign in":
            form = self._form("/me/sign-in", words.get("go", t["link"]), account=name)
        elif way == "code":
            phone = self._field("phone", t["phone"], "tel", "+55 21 99999-9999")
            form = self._form("/me/pair", t["make_code"], phone, account=name)
            if name in self.accounts.pairing:
                code = self.accounts.pairing[name][0]
                form = f'<p class="code" role="status">{e(code or t["code_comes"])}</p>{form}'
        out = self._form("/me/unlink", t["unlink"], kind="quiet", account=name)
        rest = f"<details><summary>{e(t['change'])}</summary>{about}{form}{out}</details>" if linked else ""
        kind, state = ("on", t["linked"]) if linked else ("off", t["not_linked"])
        kind, state = ("down", t["down"]) if down else (kind, state)
        why = f"<p>{e(down)}</p>" if down else ""
        head = f'<h3>{e(connector.title)}</h3><span class="state {kind}">{e(state)}</span>'
        return f'<article id="{e(name)}">{head}{why}{rest or about + form}</article>'

    def _record(self) -> bytes:
        """What was asked of them, and what the assistant did by itself with an account."""
        t, clock = self.t, self.clock
        asked, went = self.store.record(time.time() - WEEK)
        lines = [
            (row["made"], row["title"], self.words[f"was_{row['state']}"], row["facts"]) for row in asked
        ]
        for row in went:
            connector = next((c for c in self.accounts.rules.connectors if c.name == row["keys"]), None)
            what = connector.titles.get(row["path"], row["path"]) if connector else row["path"]
            how = t[f"automatic_{row['outcome']}"]
            lines.append((row["at"], connector.title if connector else row["keys"], how, what))
        rows = "".join(
            f"<li><time>{e(clock.told(at, '%d/%m %H:%M'))}</time><div><b>{e(title)}</b><span>{e(how)}</span>"
            f"<p>{e(facts)}</p></div></li>"
            for at, title, how, facts in sorted(lines, reverse=True)
        )
        inside = f'<ul class="rows record">{rows}</ul>' if rows else f"<p>{e(t['nothing'])}</p>"
        turns = {row["origin"]: row for row in self.store.turns(time.time() - WEEK)}
        if mine := turns.get("person"):
            cost, waited = sum(row["cost"] or 0 for row in turns.values()), round(mine["waited"] or 0)
            about = t["about_week"].format(many=mine["many"], waited=waited, cost=round(cost))
            inside += f"<h2>{e(t['week'])}</h2><p>{e(about)}</p>"
        return self._html(t["record"], self._body("/me/record", t["record"], t["about_record"], inside))

    def _window(self, here: str, button: str, shown: str | None) -> bytes:
        t, wanted = self.t, self.window.asked(button)
        if shown != button:
            # By itself only the first time, and never over something else.
            now = " data-now" if shown is None and "state" in wanted else ""
            at, site = urlsplit(wanted.get("url", "")).hostname, wanted.get("site")
            lead = t["about_browser_at"].format(at=at, site=site) if wanted else t["about_browser"]
            shape = f'data-bar="{BAR}" data-tools="{TOOLS}" data-opening="{e(t["opening"])}"{now}'
            inside = '<div data-state="closed"></div>'
            if shown is not None:  # there is only one
                other = f"/me/browser/{e(shown)}".rstrip("/")
                inside += f'<p>{e(t["busy"])} <a href="{other}">{e(t["back"])}</a></p>'
            inside += f'<form method="post" action="{here}" {shape}><button>{e(t["open"])}</button></form>'
            page = self._body("/me/browser", t["browser"], lead, inside)
            return self._html(t["browser"], page, script=True)
        says = ("connecting", "with_you", "lost", "closing", "odd", "unread", "too_long", "offline")
        said = "".join(f' data-say-{word.replace("_", "-")}="{e(t[word])}"' for word in says)
        quiet = 'autocomplete="off" autocorrect="off" autocapitalize="off" spellcheck="false"'
        typing, shut = f'class="window-typed" aria-label="{e(t["typing"])}" {quiet}', e(t["shut"])
        bar = f'<a class="window-back" href="/me" aria-label="{e(t["accounts"])}">&#8249;</a>'
        whose = t["for_assistant"].format(site=wanted["site"]) if wanted else t["only_theirs"]
        bar += f'<p class="window-now"><strong>{e(whose)}</strong>'
        bar += '<span id="now" role="status"></span></p>'
        bar += f'<button type="button" class="window-shut" id="shut">{shut}</button>'
        bar += f'<form method="post" action="{here}" class="window-done">'
        bar += f'<button name="done" value="1">{e(t["done"])}</button></form>'
        stage = '<div id="screen" class="window-screen"></div><div id="layer" class="window-layer"></div>'
        stage += '<div id="cover" class="window-cover" hidden><p></p></div>'
        stage += f'<div id="away" class="window-cover" hidden><p>{e(t["away"])}</p>'
        stage += f'<button type="button" id="here">{e(t["here"])}</button></div>'
        tools = f'<button type="button" id="keys" aria-pressed="false">{e(t["keyboard"])}</button>'
        tools += f'<button type="button" id="paste">{e(t["paste"])}</button>'
        tools += f'<button type="button" id="shut2">{shut}</button>'
        page = (
            f'<main class="window" data-state="person" data-live="{here}/live"{said}>'
            f'<header class="window-bar">{bar}</header><div id="stage" class="window-stage">{stage}</div>'
            f'<p id="note" class="window-note" role="status" hidden></p>'
            f'<footer class="window-tools">{tools}</footer><textarea id="typed" {typing} rows="1"></textarea>'
            f'<input id="secret" type="password" {typing}></main>'
        )
        return self._html(t["browser"], page, script=True, kind="window-body")

    async def _live(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, head: bytes, button: str
    ) -> None:
        """One binary WebSocket between the person's page and the open screen."""
        channel = WSConnection(ConnectionType.SERVER)
        try:
            channel.receive_data(head)
            if not isinstance(next(channel.events(), None), events.Request):
                raise ValueError("missing upgrade")
        except RemoteProtocolError, ValueError:
            writer.write(answer(400, "invalid WebSocket handshake"))
            return
        if await self.window.shown() != button:
            writer.write(answer(404, "it is not open"))
            return
        try:
            screen, keyboard = await self.window.screen()
        except OSError:
            writer.write(answer(404, "it is not open"))
            return

        async def shown() -> None:
            while True:
                try:
                    async with asyncio.timeout(PING):
                        data = await screen.read(64 * 1024)
                    if not data:
                        return
                    writer.write(channel.send(events.BytesMessage(data=data)))
                except TimeoutError:
                    writer.write(channel.send(events.Ping()))
                await writer.drain()

        try:
            writer.write(channel.send(events.AcceptConnection()))
            await writer.drain()
            await either(shown(), typed(channel, (reader, writer), keyboard))
        finally:
            keyboard.close()
            if channel.state == ConnectionState.OPEN:
                with suppress(ConnectionError):
                    writer.write(channel.send(events.CloseConnection(code=1000)))
                    await writer.drain()


async def typed(channel: WSConnection, page: Pipe, keyboard: asyncio.StreamWriter) -> None:
    """Only complete binary messages reach the screen. Bound the whole message across fragments."""
    reader, writer = page
    pending = bytearray()
    while data := await reader.read(64 * 1024):
        channel.receive_data(data)
        for event in channel.events():
            if isinstance(event, events.BytesMessage):
                if len(pending) + len(event.data) > MOST:
                    writer.write(channel.send(events.CloseConnection(code=1009)))
                    return
                pending.extend(event.data)
                if event.message_finished:
                    keyboard.write(bytes(pending))
                    pending.clear()
                    await keyboard.drain()
            elif isinstance(event, events.Ping):
                writer.write(channel.send(event.response()))
                await writer.drain()
            elif isinstance(event, events.TextMessage):
                writer.write(channel.send(events.CloseConnection(code=1003)))
                return
            elif isinstance(event, events.CloseConnection):
                writer.write(channel.send(event.response()))
                return


def caller(writer: asyncio.StreamWriter) -> int:
    """The user at the other side of a socket file, by the word of the kernel."""
    own, peer = writer.get_extra_info("socket"), getattr(socket, "SO_PEERCRED", 0)
    _, user, _ = struct.unpack("3i", own.getsockopt(socket.SOL_SOCKET, peer, 12))
    return int(user)
