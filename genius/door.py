"""The one way out of the assistant's computer.

Everything it does outside is HTTP: sites, accounts (MCP), code (git), the model itself. So there
is a single place that swaps the fake keys for the real ones, holds what waits for the person's ok
and writes down where each thing went. Reading is free.

A yes is good for the very request the person saw, once, and it is not the end: only the answer of
the account says that something was done.
"""

from __future__ import annotations

import asyncio
import gzip
import ipaddress
import json
import logging
import secrets
import sqlite3
import ssl
import time
from collections.abc import Awaitable, Callable, Coroutine
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from genius.ca import Authority
from genius.http import HEAD, Refused, answer, bare, fields, read_body, read_head, without
from genius.keys import Key, Keys, Leak
from genius.rules import (
    LOOKS,
    Connector,
    Outcome,
    Read,
    ReadError,
    Rules,
    Verdict,
    addresses,
    fact,
    on,
    parsed,
    plain,
    read_only,
    value,
)
from genius.sites import Sites, site_of
from genius.store import Notice, Store
from genius.wall import copy, opening

LOG = logging.getLogger("door")
OURS = {b"proxy-connection", b"proxy-authorization", b"connection", b"keep-alive", b"expect"}
SIZED = {b"content-length", b"transfer-encoding"}
SLOW, DIAL, GLANCE = 300, 8, 20  # seconds: a whole answer, one connection, a look at an account for a card
HOUR, DAY, FELL = 3600, 24 * 3600, "this service fell"
GATHER = 1.5  # seconds with no other like it, and a card for many of them is complete
RELINKED = "the account changed. Check the new account before asking again"
MCP = "2026-07-28"
SPEAKS = {
    "io.modelcontextprotocol/protocolVersion": MCP,
    "io.modelcontextprotocol/clientCapabilities": {},
    "io.modelcontextprotocol/clientInfo": {"name": "genius", "version": "0"},
}
HELD = (
    "Held as request {id}. The person sees all of it on a card, and it goes only with their yes. Do not ask "
    "for it again, nor write it again in the chat. You will be told how it ends, so go on with anything "
    "else. If they give up on it or want a change, withdraw it."
)
MORE = " If there are more like this one, ask for all of them now, one after the other: they go on one card."
UNSAID = "What you just sent to {where} did not fail, whatever that program says. " + HELD
WARN = "Not done yet. {text} If it still makes sense, ask for the very same thing again, and tell them this."
CHANGED = (
    "it is not as it was when they saw it, so nothing was done. Now it is like this: {facts}\n"
    "Look at it again before you ask again, and tell them what changed."
)
DOUBT = (
    "it may be done or not: {text}\nLook there before you say that it is, and before you try again. Tell "
    "them what you found, and if you cannot tell, say so."
)
SAID = {  # how a request ended, for the assistant
    "done": "The person said yes to {about}, and it is done. The answer was: {text}",
    "failed": "The person said yes to {about}, but it was not done. The answer was: {text}",
    "part": "The person said yes to {about}, and the items had different outcomes. {text}",
    "asked": "The person said yes to {about}, but it was not done, because the account asked back: {text}",
    "doubt": "The person said yes to {about}, and " + DOUBT,
    "no": "The person said no to {about}. Do not try another way.",
    "expired": "Nobody answered {about} in a day, so it was not done. If that account keeps drafts, put it "
    "there as one, and tell them where it is. This is what was on the card:\n{text}",
    "unseen": "The person never saw {about} ({text}), so it was not done.",
    "restored": "The card for {about} from before the restore or upgrade is no longer valid. Its outcome "
    "is unknown. Do not repeat it. Ask the person to check the original account.",
}

Asked = dict[str, Any]  # one request, frozen: scheme, host, port, head, body, and what they saw of it
Group = tuple[str, ...]  # account, sign-in, tool, title
Show = Callable[[sqlite3.Row], Awaitable[int]]
Mark = Callable[[sqlite3.Row], Coroutine[Any, Any, None]]
Told = Callable[[sqlite3.Row, bool], Awaitable[None]]  # forward a committed input to the computer


def notice(asked: Asked, text: str) -> str | Notice:
    """Use the link frozen in the request. By the time it ends a different one may be open."""
    if "account" in asked:
        return Notice(text, {f"link {asked['account']}": asked["link"]})
    if "session" in asked:
        return Notice(text, {f"session {site_of(asked['host'])}": asked["session"]})
    return text


async def outside(host: str, port: int) -> list[str]:
    """The addresses to dial. The computer cannot use the door to look around the inner network."""
    found = await asyncio.get_running_loop().getaddrinfo(host, port, type=1)
    if addresses := [str(at[0]) for *_, at in found if ipaddress.ip_address(at[0]).is_global]:
        return addresses
    raise Refused(403, "that address is inside the house")


def tool_result(call: object, text: str) -> bytes:
    """Our word in the place of the account's. Marked as an error because the call did not go through,
    and because a tool that promises a shape for its answer has any other one thrown away."""
    result = {"content": [{"type": "text", "text": text}], "isError": True}
    message = {"jsonrpc": "2.0", "id": call, "result": result}
    return answer(200, json.dumps(message, ensure_ascii=False), "application/json")


def word(call: object, text: str) -> bytes:
    return answer(403, text) if call is None else tool_result(call, text)


@dataclass(frozen=True)
class Answer:
    raw: bytes  # as it came, for whoever is on the line
    status: int
    data: bytes
    means: Outcome
    entry: int


class Door:
    def __init__(
        self,
        authority: Authority,
        keys: Keys,
        rules: Rules,
        sites: Sites,
        store: Store,
        show: Show,
        mark: Mark,
        told: Told,
        *,
        zone: Callable[[], str] = lambda: "UTC",
        reroute: dict[str, str] | None = None,
    ) -> None:
        self.authority, self.keys, self.rules, self.sites, self.store = authority, keys, rules, sites, store
        self.show, self.mark, self.told, self.zone = show, mark, told, zone
        self.reroute = reroute or {}  # tests only: host -> http://address
        for connector in rules.connectors:
            if not connector.program:
                store.bind(connector.name, keys.link(connector.name), initial=True)
        self.rules.looks = {
            c.name: set(json.loads(store.fact(f"looks {c.name}") or "[]")) for c in rules.connectors
        }
        self.own: Callable[[dict[str, Any]], Awaitable[str]] | None = None  # to change something of ours
        self._going: set[asyncio.Task[None]] = set()
        self._filling: dict[Group, tuple[int, asyncio.Task[None]]] = {}  # card number and timer only
        self._warned: set[str] = set()
        self._renewing = asyncio.Lock()
        self.sites.changed = self._site_changed

    def _site_changed(self, site: str) -> None:
        self.store.new_session(site)
        self._retire()

    def changed(self, name: str, looks: set[str]) -> None:
        """A sign-in or a removal, never a routine refresh."""
        self.store.bind(name, self.keys.link(name))
        self._learn(name, looks)
        self._warned.clear()
        self._retire()

    def _current(self, asked: Asked) -> bool:
        if "account" in asked:
            return self.keys.link(asked["account"]) == asked.get("link")
        if "session" in asked:
            return self.store.fact(f"session {site_of(asked['host'])}") == asked.get("session")
        return True

    def _retire(self) -> None:
        for row in self.store.waiting():
            if all(self._current(item) for item in json.loads(row["request"])):
                continue
            if self.store.settle(row["id"], "changed"):
                self._go(self.mark(self.store.ask_row(row["id"])))
                self.store.let_go(row["id"])

    async def serve(self, path: Path) -> asyncio.Server:
        return await opening(path, self._client, HEAD)

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await read_head(reader)
            if head is None:
                return
            method, target, _ = head.split(b"\r\n", 1)[0].decode("latin1").split(" ", 2)
            if method == "CONNECT":
                host, _, port = target.rpartition(":")
                writer.write(b"HTTP/1.1 200 OK\r\n\r\n")
                await writer.drain()
                await writer.start_tls(self.authority.context(host.lower()))
                head = await read_head(reader)
                if head is not None:
                    await self._request("https", host.lower(), int(port), head, reader, writer)
                return
            url = urlsplit(target)
            if url.scheme != "http" or not url.hostname:
                writer.write(answer(400, "this is a proxy"))
                return
            path = (url.path or "/") + (f"?{url.query}" if url.query else "")
            head = head.replace(target.encode("latin1"), path.encode("latin1"), 1)
            await self._request("http", url.hostname, url.port or 80, head, reader, writer)
        except Refused as no:
            writer.write(answer(no.status, no.text, extra="X-Genius: refused\r\n"))
        except (OSError, ValueError, ssl.SSLError, asyncio.IncompleteReadError) as error:
            LOG.info("connection ended: %s", type(error).__name__)
        finally:
            with suppress(OSError, ssl.SSLError, RuntimeError):
                await writer.drain()
                writer.close()

    async def _request(
        self,
        scheme: str,
        host: str,
        port: int,
        head: bytes,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        method, path, _ = head.split(b"\r\n", 1)[0].decode("latin1").split(" ", 2)
        given = fields(head)
        if given.get(b"expect", b"").lower() == b"100-continue":
            writer.write(b"HTTP/1.1 100 Continue\r\n\r\n")
            await writer.drain()
        body = await read_body(reader, given)
        verdict = self.rules.judge(host, method, path, body)
        asked: Asked = {"scheme": scheme, "host": host, "port": port, "head": head.decode("latin1")}
        asked["body"] = verdict.body.decode("latin1")
        if verdict.connector:
            name = verdict.connector.name
            asked |= {"account": name, "link": self.keys.link(name)}
        if verdict.call is not None:
            asked["tool"] = verdict.tool
        site = "" if verdict.connector else self.sites.knows(host)
        if site:
            asked["site"] = site
        review = (
            verdict.act == "pass"
            and not verdict.connector
            and method not in LOOKS
            and (bool(site) or self.sites.about_them(host, path, given, body))
        )
        if site or review:
            asked["session"] = self.store.fact(f"session {site_of(host)}")
        if verdict.connector:
            verdict = await self._look(verdict)
        elif review:
            suffix = "" if (scheme, port) in (("https", 443), ("http", 80)) else f":{port}"
            url = f"{scheme}://{host}{suffix}{path}"
            verdict = await self.sites.look(verdict, method, url, head, asked["session"])
        if not self._current(asked):
            raise Refused(409, RELINKED)
        if verdict.act == "deny":
            self.store.log(host, *self._named(asked), "denied", None, [])
            writer.write(word(verdict.call, f"Not allowed: {verdict.title}. {verdict.facts}".strip()))
        elif verdict.warn and verdict.same not in self._warned:
            self._warned.add(verdict.same)
            writer.write(word(verdict.call, WARN.format(text=verdict.warn)))
        elif verdict.act == "ask":
            # The very same thing asked twice is one request.
            together = verdict.connector is not None and verdict.tool in verdict.connector.together
            held = self.store.twin(verdict.same) or self._hold(verdict, asked, together)
            if verdict.call is None:  # a program shows its own words in the place of ours
                text = UNSAID.format(id=held, where=f"{host}{path.split('?')[0]}")
                if queued := self.store.hear("event", notice(asked, text)):
                    await self.told(queued, False)
            writer.write(word(verdict.call, HELD.format(id=held) + MORE * together))
        elif verdict.call is not None:  # a free tool, and its account may still ask back
            look = verdict.read
            try:
                raw = (await self._carry(asked, "looked" if look else "passed", free=True)).raw
            except (OSError, ValueError, asyncio.IncompleteReadError) as error:
                raw = word(verdict.call, "It went out, and " + DOUBT.format(text=type(error).__name__))
            writer.write(raw)
        elif verdict.connector and verdict.tool == "tools/list":
            answer = await self._fetch(asked, "looked")
            looks = read_only(body, answer.data)
            if answer.status == 200 and looks is not None:
                params = (parsed(body) or {}).get("params")
                name = verdict.connector.name
                if isinstance(params, dict) and params.get("cursor"):
                    looks.update(self.rules.looks.get(name, set()))
                self._learn(name, looks)
            writer.write(answer.raw)
        elif verdict.connector and not verdict.read:
            # A connector can require evidence in the body even for a permitted write.
            writer.write((await self._fetch(asked, "passed")).raw)
        elif site and not given.keys() & {b"upgrade"} and b"event-stream" not in given.get(b"accept", b""):
            try:
                writer.write((await self._fetch(asked, "looked")).raw)
            except (OSError, ValueError, asyncio.IncompleteReadError) as error:
                raise Refused(502, f"{host} did not answer whole ({type(error).__name__})") from None
        else:
            await self._send(asked, head, body, reader, writer, given, read=verdict.read)

    async def _look(self, verdict: Verdict) -> Verdict:
        if verdict.connector is None:
            return verdict
        return await self.rules.look(verdict, self.ask(verdict.connector), self.zone())

    @staticmethod
    def _named(asked: Asked) -> tuple[str, str]:
        """What it is, for the record: a tool by its name, and anything else by its address."""
        if asked.get("tool"):
            return "call", asked["tool"]
        method, path, _ = asked["head"].split("\r\n", 1)[0].split(" ", 2)
        return method, path

    def ask(self, connector: Connector) -> Read:
        """How the code of a connector looks at its own account, with its own key. Never for the computer."""
        link = self.keys.link(connector.name)

        async def read(tool: str, given: dict[str, Any]) -> Any:
            if self.keys.link(connector.name) != link:
                raise OSError(RELINKED)
            method, _, address = tool.partition(" ")
            if address:  # one of its addresses, and not one of its tools
                return await self._glance(connector, method, address, given)
            sent: Any = {"name": tool, "arguments": given, "_meta": SPEAKS}
            sent = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": sent}
            return await self._glance(connector, "POST", connector.mcp, sent, tool)

        return read

    async def _glance(
        self,
        connector: Connector,
        method: str,
        address: str,
        sent: dict[str, Any],
        tool: str = "",
        *,
        trial: Key | None = None,
    ) -> Any:
        key, url, mcp = trial or self.keys.named(connector.name), urlsplit(address), address == connector.mcp
        if key is None:
            raise OSError("the account is not linked")
        path = (url.path or "/") + "?" * bool(url.query) + url.query
        lines = [f"{method} {path} HTTP/1.1", f"Host: {url.netloc}", f"Authorization: Bearer {key.fake}"]
        lines += ["User-Agent: genius", "Content-Type: application/json"]
        if mcp:
            lines += [f"MCP-Protocol-Version: {MCP}", f"Mcp-Method: {sent['method']}"]
            lines += [f"Mcp-Name: {tool}"] * bool(tool) + ["Accept: application/json, text/event-stream"]
        body = json.dumps(sent) if sent else ""
        asked: Asked = {"scheme": "https", "host": url.netloc, "port": 443, "body": body}
        asked |= {"head": "\r\n".join(lines) + "\r\n\r\n"} | ({"tool": tool} if tool else {})
        if not trial:
            asked |= {"account": connector.name, "link": self.keys.link(connector.name)}
        try:
            async with asyncio.timeout(GLANCE):
                answer = await self._fetch(asked, "looked", trial=trial)
        except Refused as no:
            raise OSError(no.text) from None
        if trial and answer.status != 200:
            raise OSError(f"it answered {answer.status}")
        if tool or not mcp:
            if answer.means.how != "done":
                raise ReadError(answer.status, answer.means.text[:300])
            return value(body.encode(), answer.data)
        return read_only(body.encode(), answer.data)

    def _learn(self, name: str, looks: set[str]) -> None:
        self.rules.looks[name] = looks
        self.store.fact(f"looks {name}", json.dumps(sorted(looks)))

    async def knock(self, connector: Connector, key: Key) -> set[str]:
        """Try the candidate alone. Neither the key nor its permissions are live yet."""
        if connector.mcp:
            ask = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {"_meta": SPEAKS}}
            looks = await self._glance(connector, "POST", connector.mcp, ask, trial=key)
            if isinstance(looks, set):
                return looks
        elif probe := connector.link.get("try"):
            method, address = probe.split(" ", 1)
            result = await self._glance(connector, method, address, {}, trial=key)
            field = connector.link.get("try_field")
            if isinstance(result, dict) and result:
                if result.keys() & {"error", "errors"} or result.get("isError"):
                    raise ValueError("the account refused the key")
                if field and not (isinstance(result.get(field), str) and result[field].strip()):
                    raise ValueError("the account did not identify itself")
                return set()
        raise ValueError("the account did not open")

    # What waits for the person
    def hold_own(self, verdict: Verdict, change: dict[str, Any]) -> int:
        """Something of ours that also waits for their yes."""
        asked: Asked = {"own": change, "host": "genius", "tool": "settings"}
        return self.store.twin(verdict.same) or self._hold(verdict, asked)

    def _hold(self, verdict: Verdict, asked: Asked, together: bool = False) -> int:
        item = asked | {
            "facts": verdict.facts,
            "seen": verdict.seen,
            "names": verdict.names,
            "also": verdict.also,
        }
        group = (asked["account"], asked["link"], verdict.tool, verdict.title) if together else ()
        whom, ask_id = self._whom(verdict), None
        if group:
            item |= {"title": verdict.title, "text": verdict.text}
            if pending := self._filling.pop(group, None):
                before, timer = pending
                timer.cancel()
                if self._append(before, verdict, item, whom):
                    ask_id = before
        if ask_id is None:
            ask_id = self.store.ask(verdict.title, verdict.facts, verdict.text, [item], verdict.same, whom)
        self._follow(ask_id, verdict)
        showing = self._go(self._show(ask_id, group))
        if group:
            self._filling[group] = (ask_id, showing)
        self.store.log(asked["host"], *self._named(asked), f"waiting for the ok {ask_id}", None, [])
        return ask_id

    def _append(self, ask_id: int, verdict: Verdict, item: Asked, whom: str) -> bool:
        row = self.store.ask_row(ask_id)
        items = [*json.loads(row["request"]), item]
        title = f"{verdict.title} ({len(items)})"
        facts = "\n".join(f"{n}. {fact('', one['facts'])}" for n, one in enumerate(items, 1))
        texts = [f"{n}. {fact('', one['text'])}" for n, one in enumerate(items, 1) if one["text"]]
        same = f"{row['same']} {verdict.same}"
        people = " ".join(sorted(set(row["whom"].split() + whom.split())))
        return self.store.widen(ask_id, title, facts, "\n\n".join(texts), items, same, people)

    @staticmethod
    def _whom(verdict: Verdict) -> str:
        who = verdict.connector.who if verdict.connector else ()
        return " ".join(sorted(addresses("\n".join(plain(verdict.given.get(place, "")) for place in who))))

    def _follow(self, ask_id: int, verdict: Verdict) -> None:
        """Whether the same was already done, or something reached the same people a moment ago: after a fall
        the assistant may write it again in other words."""
        people = set(self._whom(verdict).split())
        for row in self.store.gone():
            if again := bool(verdict.same) and verdict.same in row["same"]:
                return self.store.followed(ask_id, row["id"], again)
            if people & set(row["whom"].split()) and time.time() - row["settled"] < HOUR:
                self.store.followed(ask_id, row["id"], False)
        return None

    async def _show(self, ask_id: int, group: Group) -> None:
        if group:
            await asyncio.sleep(GATHER)
            del self._filling[group]  # frozen before the first part goes out
        if self.store.ask_row(ask_id)["state"] != "waiting":
            return
        try:
            self.store.shown(ask_id, await self.show(self.store.ask_row(ask_id)))
        except (OSError, ValueError) as error:
            await self._end(ask_id, "unseen", str(error))
            return
        if (row := self.store.ask_row(ask_id))["state"] != "waiting":  # they were faster than us
            await self.mark(row)

    async def decide(self, ask_id: int, mark: str, card: int, yes: bool) -> bool:
        """The tap. It is good once, and only for the request that was on that card."""
        row = self.store.decide(ask_id, mark, card, yes, DAY)
        if row is None:
            row = self.store.find(ask_id)
            if (
                row is None
                or row["card"] != card
                or not mark
                or not secrets.compare_digest(row["mark"].encode(), mark.encode())
            ):
                return False
            if row["state"] != "yes":  # otherwise the real outcome is on the way
                self._go(self.mark(row))
        elif row["state"] == "expired":
            self._go(self._end(ask_id, "expired", self._contents(row)))
        elif row["state"] == "yes":
            self._go(self._do(ask_id))
        else:
            self._go(self._end(ask_id, "no"))
        return True

    async def withdraw(self, ask_id: int) -> str:
        """The person gave up, or it will be asked again with a change."""
        row = self.store.find(ask_id)
        if row is None:
            return f"There is no request {ask_id}."
        if not self.store.settle(ask_id, "withdrawn"):
            return f"Too late: request {ask_id} had already ended, and it ended as: {row['state']}."
        self._go(self.mark(self.store.ask_row(ask_id)))
        self.store.let_go(ask_id)
        return f"Request {ask_id} is withdrawn, and it will not be done."

    @staticmethod
    def _contents(row: sqlite3.Row) -> str:
        return f"{row['facts']}\n\n{row['text']}".strip()

    async def expire(self, older_than: float = DAY) -> None:
        for row in self.store.expire(older_than):
            await self._end(row["id"], "expired", self._contents(row))

    async def recover(self) -> None:
        """What a fall of this process cut in the middle."""
        self._retire()
        for row in self.store.cut():
            state = row["state"]
            if state in ("yes", "waiting"):
                await self._end(row["id"], "doubt" if state == "yes" else "unseen", FELL)
            else:
                # A tap or expiry can be committed before its handler runs. Older services also
                # settled the action before queuing the outcome. Never invoke the action here.
                detail = self._contents(row) if state == "expired" else "the original reply was interrupted"
                await self._end(row["id"], state, detail)

    async def _do(self, ask_id: int) -> None:
        row = self.store.ask_row(ask_id)
        items: list[Asked] = json.loads(row["request"])
        ends = [await self._one(row, item) for item in items]
        (how, text), hows = ends[0], {how for how, _ in ends}
        if len(ends) > 1:
            how = how if len(hows) == 1 else "part"
            left = [f"{item['facts']}: {end[0]}, {end[1]}" for item, end in zip(items, ends, strict=True)]
            text = "\n".join(line for line, end in zip(left, ends, strict=True) if end[0] != "done")
            text = text or f"all {len(ends)} of them"
        await self._end(ask_id, how, text)

    async def _one(self, row: sqlite3.Row, asked: Asked) -> tuple[str, str]:
        """One request of a card, as they saw it: how it ended, and what the account said."""
        if "own" in asked:
            assert self.own
            return "done", await self.own(asked["own"])
        if not self._current(asked):
            return "failed", RELINKED
        try:
            if asked["seen"]:
                method, path, _ = asked["head"].split("\r\n", 1)[0].split(" ", 2)
                sent = asked["body"].encode("latin1")
                now = self.rules.judge(asked["host"], method, path, sent, frozen=True)
                now = await self._look(now)
                if now.act == "deny":
                    return "failed", now.facts
                changed = now.seen != asked["seen"] or now.names != asked["names"]
                if changed or (now.also and now.also != asked["also"]):
                    return "failed", CHANGED.format(facts=now.facts)
            card = f"{asked['facts']}\n{asked['names']}"
            answer = (await self._carry(asked, "sent after the ok", card=card)).means
            if answer.how == "asked" and answer.question:  # and not about what was on the card
                question = answer.question
                parts = (asked.get("text", row["text"]), question.title, question.text)
                more = Verdict(
                    "ask",
                    asked.get("title", row["title"]),
                    asked["facts"],
                    "\n\n".join(filter(None, parts)),
                    seen=asked["seen"],
                    names=asked["names"],
                    also=asked["also"],
                )
                held = self._hold(more, asked | {"body": question.body.decode("latin1")})
                return "asked", f"something for them. It waits as request {held}."
            return answer.how, answer.text[:4000]
        except Refused as no:  # nothing left this door
            return "failed", no.text
        except Exception as error:
            LOG.warning("request %s: %s", row["id"], type(error).__name__)
            return "doubt", f"no answer came ({type(error).__name__})"

    async def _end(self, ask_id: int, how: str, text: str = "") -> None:
        """Write down how it ended, mark the card and tell the assistant."""
        row = self.store.ask_row(ask_id)
        there = row["state"] in ("yes", "no") and text != FELL
        if items := json.loads(row["request"]):  # all items on a card have the same link
            if how == "doubt" and text == FELL:
                text += "\n" + self._contents(row)
            said = SAID[how].format(about=f"request {ask_id} ({row['title']})", text=text)
            result = notice(items[0], said)
        else:  # a restored copy has no proof of which account was on the card
            result = SAID["restored"].format(about=f"request {ask_id}")
            there = False
        card, queued = self.store.finish(ask_id, how, "answer" if there else "event", result)
        if card:
            self._go(self.mark(card))
        if queued:
            await self.told(queued, there)

    def _go(self, work: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        task = asyncio.create_task(work)
        self._going.add(task)
        task.add_done_callback(self._gone)
        return task

    def _gone(self, task: asyncio.Task[None]) -> None:
        self._going.discard(task)
        if not task.cancelled() and (error := task.exception()):
            LOG.warning("%s: %s", type(error).__name__, error)

    # The way out
    async def _carry(self, asked: Asked, what: str, *, free: bool = False, card: str = "") -> Answer:
        """Send it, and repeat the yes if the account asks again about the very same thing."""
        answer = await self._fetch(asked, what, card)
        question = answer.means.question
        if question and (free or question.covered):
            again = asked | {"body": question.body.decode("latin1")}
            answer = await self._fetch(again, what, card, entry=answer.entry)
        return answer

    async def _fetch(
        self, asked: Asked, what: str, card: str = "", *, trial: Key | None = None, entry: int | None = None
    ) -> Answer:
        """One request and its whole answer. Refused means that it never left."""
        head, body, host = asked["head"].encode("latin1"), asked["body"].encode("latin1"), asked["host"]
        method, path, _ = asked["head"].split("\r\n", 1)[0].split(" ", 2)
        head = b"\r\n".join([*without(head, {b"accept-encoding"}), b"Accept-Encoding: identity"])
        up, out, entry = await self._open(asked, head, body, what, trial=trial, entry=entry)
        data, site = b"", asked.get("site", "")
        try:
            async with asyncio.timeout(SLOW):
                top = await read_head(up)
                if top is None:
                    raise ConnectionError("closed without an answer")
                got, status = fields(top), int(top.split(b" ", 2)[1])
                sized = b"chunked" in got.get(b"transfer-encoding", b"").lower() or b"content-length" in got
                if not bare(method, status):
                    data = await read_body(up, got) if sized else await up.read()
        except Refused as no:
            raise ConnectionError(no.text) from None
        finally:
            out.close()
        if not self._current(asked):  # already sent, so it is too late to say that nothing happened
            raise ConnectionError(RELINKED)
        if b"gzip" in got.get(b"content-encoding", b""):  # nobody asked for it
            data, top = gzip.decompress(data), b"\r\n".join([*without(top, {b"content-encoding"}), b"", b""])
        if site:
            top, data = self.sites.hide(site, host, path, top, data)
        else:
            data = self.keys.hide(data)
        lines = without(top, SIZED | {b"connection", b"alt-svc"})
        if data or not bare(method, status):
            lines.append(b"Content-Length: %d" % len(data))
        raw = self.keys.hide(b"\r\n".join([*lines, b"Connection: close"])) + b"\r\n\r\n" + data
        if any(on(host, connector.hosts) for connector in self.rules.connectors):
            means = self.rules.outcome(host, body, status, data, (method, path), card)
        else:
            means = self.sites.outcome(status, fields(top), data)
        self.store.result(entry, status, means.how)
        return Answer(raw, status, data, means, entry)

    async def _dial(
        self, scheme: str, host: str, port: int
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        if host in self.reroute:
            to = urlsplit(self.reroute[host])
            return await asyncio.open_connection(to.hostname, to.port, limit=HEAD)
        ways: list[tuple[int, dict[str, Any]]] = [(port, {})]
        safe = {"ssl": ssl.create_default_context(), "server_hostname": host}
        if scheme == "https":
            ways = [(port, safe)]
        elif port == 80:  # few sites answer only there, and where this runs it may be closed
            ways.append((443, safe))
        last: OSError = OSError("nowhere to go")
        for address in await outside(host, port):
            for number, how in ways:
                try:
                    async with asyncio.timeout(DIAL):
                        return await asyncio.open_connection(address, number, limit=HEAD, **how)
                except OSError as error:
                    last = error
        raise last

    async def _open(
        self,
        asked: Asked,
        head: bytes,
        body: bytes,
        what: str,
        *,
        upgrade: bool = False,
        trial: Key | None = None,
        entry: int | None = None,
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter, int]:
        host = asked["host"]
        if not trial and self.keys.stale(host):
            async with self._renewing:
                for key in self.keys.stale(host):
                    try:
                        await self.keys.renew(key)
                    except (OSError, ValueError, KeyError) as error:
                        self.store.log(
                            host, "", "", f"{key.name} not renewed, {type(error).__name__}", None, []
                        )
                        raise Refused(
                            502, f"the account {key.name} wants the person to sign in again"
                        ) from None
        try:
            head, body, used = self.keys.swap(host, head, body, trial)
        except Leak as leak:
            self.store.log(host, "", "", f"stopped, the fake key of {leak} went elsewhere", None, [])
            raise Refused(403, "that key does not belong to this site") from None
        lines = without(head, OURS | SIZED)
        if body or lines[0].split(b" ")[0] in (b"POST", b"PUT", b"PATCH"):
            lines.append(b"Content-Length: %d" % len(body))
        lines.append(b"Connection: Upgrade" if upgrade else b"Connection: close")
        try:
            reader, writer = await self._dial(asked["scheme"], host, asked["port"])
        except (OSError, ssl.SSLError) as error:
            self.store.log(host, "", "", f"unreachable, {type(error).__name__}", None, [])
            raise Refused(502, f"could not reach {host}") from None
        if not self._current(asked):  # no await between this check and the write
            writer.close()
            raise Refused(409, RELINKED)
        # Record the attempt before the first byte. A follow-up to the account's question
        # belongs to the same operation and still needs an answer of its own.
        try:
            if entry is None:
                entry = self.store.log(host, *self._named(asked), what, None, used)
            else:
                self.store.result(entry, None, "doubt")
            writer.write(b"\r\n".join(lines) + b"\r\n\r\n" + body)
            await writer.drain()
        except BaseException:
            writer.close()
            raise
        return reader, writer, entry

    async def _send(
        self,
        asked: Asked,
        head: bytes,
        body: bytes,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        given: dict[bytes, bytes],
        *,
        read: bool,
    ) -> None:
        host, site = asked["host"], asked.get("site", "")
        upgrade = given.get(b"upgrade", b"").lower() == b"websocket"
        up, out, entry = await self._open(asked, head, body, "looked" if read else "passed", upgrade=upgrade)
        try:
            top = await read_head(up)
            if top is None:
                raise Refused(502, f"{host} closed without an answer")
            if not self._current(asked):
                raise ConnectionError(RELINKED)
            status = int(top.split(b" ", 2)[1])
            # There is no interpreted result for a stream.
            self.store.result(entry, status, "failed" if 400 <= status < 500 else "doubt")
            keep = without(self.sites.jar(site, host, top) if site else top, {b"connection", b"alt-svc"})
            keep.append(b"Connection: Upgrade" if status == 101 else b"Connection: close")
            writer.write(self.keys.hide(b"\r\n".join(keep)) + b"\r\n\r\n")
            await writer.drain()
            back = asyncio.create_task(copy(reader, out)) if status == 101 else None
            await copy(up, writer)  # as it comes, so the model's words stream
            if back:
                back.cancel()
        finally:
            out.close()
