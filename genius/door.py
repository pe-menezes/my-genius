"""The one way out of the assistant's computer.

Everything it does outside is HTTP: sites, accounts (MCP), code (git), the model itself. So there
is a single place that swaps the fake keys for the real ones, holds what waits for the person's ok
and writes down where each thing went. Reading is free.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import ssl
from collections.abc import Awaitable, Callable
from contextlib import suppress
from urllib.parse import urlsplit

from genius.ca import Authority
from genius.keys import Keys, Leak
from genius.rules import Rules, Verdict
from genius.store import Store

LOG = logging.getLogger("door")
HEAD, BODY = 256 * 1024, 200 * 1024 * 1024
OURS = {b"proxy-connection", b"proxy-authorization", b"connection", b"keep-alive", b"expect"}

Card = Callable[[int, str, str], Awaitable[None]]
Told = Callable[[str], Awaitable[None]]


class Refused(Exception):
    def __init__(self, status: int, text: str) -> None:
        super().__init__(text)
        self.status, self.text = status, text


async def read_head(reader: asyncio.StreamReader) -> bytes | None:
    try:
        return await reader.readuntil(b"\r\n\r\n")
    except asyncio.IncompleteReadError, ConnectionError:
        return None


def fields(head: bytes) -> dict[bytes, bytes]:
    pairs = (line.partition(b":") for line in head.split(b"\r\n")[1:] if b":" in line)
    return {name.strip().lower(): value.strip() for name, _, value in pairs}


async def read_body(reader: asyncio.StreamReader, head: dict[bytes, bytes]) -> bytes:
    if b"chunked" in head.get(b"transfer-encoding", b"").lower():
        parts, total = [], 0
        while size := int((await reader.readline()).split(b";")[0], 16):
            total += size
            if total > BODY:
                raise Refused(413, "too big")
            parts.append(await reader.readexactly(size))
            await reader.readexactly(2)
        while await reader.readline() not in (b"\r\n", b"\n", b""):
            pass
        return b"".join(parts)
    size = int(head.get(b"content-length", b"0"))
    if size > BODY:
        raise Refused(413, "too big")
    return await reader.readexactly(size) if size else b""


async def copy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    while data := await reader.read(64 * 1024):
        writer.write(data)
        await writer.drain()


async def outside(host: str, port: int) -> str:
    """The address to dial. The computer cannot use the door to look around the inner network."""
    found = await asyncio.get_running_loop().getaddrinfo(host, port, type=1)
    for *_, address in found:
        if ipaddress.ip_address(address[0]).is_global:
            return str(address[0])
    raise Refused(403, "that address is inside the house")


def answer(status: int, text: str, kind: str = "text/plain; charset=utf-8", extra: str = "") -> bytes:
    body = text.encode()
    top = f"HTTP/1.1 {status} Genius\r\nContent-Type: {kind}\r\nContent-Length: {len(body)}\r\n"
    return f"{top}{extra}Connection: close\r\n\r\n".encode() + body


def tool_result(call: object, text: str) -> bytes:
    """Our word in the place of the account's. Marked as an error because the call did not go through,
    and because a tool that promises a shape for its answer has any other one thrown away."""
    result = {"content": [{"type": "text", "text": text}], "isError": True}
    message = {"jsonrpc": "2.0", "id": call, "result": result}
    return answer(200, json.dumps(message, ensure_ascii=False), "application/json")


class Door:
    def __init__(
        self,
        authority: Authority,
        keys: Keys,
        rules: Rules,
        store: Store,
        card: Card,
        told: Told,
        *,
        patience: float = 25,
        reroute: dict[str, str] | None = None,
    ) -> None:
        self.authority, self.keys, self.rules, self.store = authority, keys, rules, store
        self.card, self.told, self.patience = card, told, patience
        self.reroute = reroute or {}  # tests only: host -> http://address
        self._waiting: dict[int, asyncio.Future[bool]] = {}
        self._renewing = asyncio.Lock()

    async def serve(self, host: str, port: int) -> asyncio.Server:
        return await asyncio.start_server(self._client, host, port, limit=HEAD)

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
        if verdict.act == "deny":
            self.store.log(host, method, path, "denied", None, [])
            text = f"Not allowed: {verdict.title}. {verdict.detail}".strip()
            writer.write(tool_result(verdict.call, text) if verdict.call else answer(403, text))
            return
        if verdict.act == "ask":
            frozen = {"scheme": scheme, "host": host, "port": port}
            frozen |= {"head": head.decode("latin1"), "body": body.decode("latin1")}
            if not await self._ok(verdict, frozen, writer, host, method, path):
                return
        await self._send(scheme, host, port, head, body, reader, writer, given)

    async def _ok(
        self,
        verdict: Verdict,
        frozen: dict[str, object],
        writer: asyncio.StreamWriter,
        host: str,
        method: str,
        path: str,
    ) -> bool:
        """Ask, and wait a little. A quick tap goes on as if nothing happened, a slow one comes later."""
        ask_id = self.store.ask(verdict.title, verdict.detail, frozen)
        waiter = self._waiting[ask_id] = asyncio.get_running_loop().create_future()
        await self.card(ask_id, verdict.title, verdict.detail)
        try:
            async with asyncio.timeout(self.patience):
                said_yes = await waiter
        except TimeoutError:
            self._waiting.pop(ask_id, None)
            self.store.log(host, method, path, f"waiting for the ok {ask_id}", None, [])
            text = (
                f"Held as request {ask_id} until the person says yes. Do not repeat it. "
                "You will be told how it ended, so go on with anything else."
            )
            writer.write(tool_result(verdict.call, text) if verdict.call else answer(403, text))
            return False
        if not said_yes:
            text = f"The person said no to request {ask_id}. Do not try another way."
            writer.write(tool_result(verdict.call, text) if verdict.call else answer(403, text))
        return bool(said_yes)

    async def decide(self, ask_id: int, yes: bool) -> str:
        """The tap on the card. Whoever still holds the line gets it, or the door sends it by itself."""
        if not self.store.settle(ask_id, "yes" if yes else "no"):
            row = self.store.ask_row(ask_id)
            return row["state"] if row else "unknown"
        waiter = self._waiting.pop(ask_id, None)
        if waiter and not waiter.done():
            waiter.set_result(yes)
            return "yes" if yes else "no"
        row = self.store.ask_row(ask_id)
        assert row is not None
        if not yes:
            await self.told(f"The person said no to request {ask_id} ({row['title']}).")
            return "no"
        asked = json.loads(row["request"])
        head, body = asked["head"].encode("latin1"), asked["body"].encode("latin1")
        try:
            status, text = await self._replay(asked["scheme"], asked["host"], asked["port"], head, body)
        except (OSError, Refused, ssl.SSLError, asyncio.IncompleteReadError) as error:
            await self.told(
                f"The person said yes to request {ask_id} ({row['title']}), but the connection "
                f"broke ({type(error).__name__}). It may or may not have arrived: check first."
            )
            return "yes"
        await self.told(
            f"The person said yes to request {ask_id} ({row['title']}), and it went out. "
            f"Status {status}. Answer: {text[:4000]}"
        )
        return "yes"

    async def _dial(
        self, scheme: str, host: str, port: int
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        if host in self.reroute:
            to = urlsplit(self.reroute[host])
            return await asyncio.open_connection(to.hostname, to.port, limit=HEAD)
        address = await outside(host, port)
        if scheme == "http":
            return await asyncio.open_connection(address, port, limit=HEAD)
        context = ssl.create_default_context()
        return await asyncio.open_connection(address, port, ssl=context, server_hostname=host, limit=HEAD)

    async def _open(
        self, scheme: str, host: str, port: int, head: bytes, body: bytes, upgrade: bool
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter, list[str]]:
        if self.keys.stale(host):
            async with self._renewing:
                for key in self.keys.stale(host):
                    try:
                        await asyncio.to_thread(self.keys.renew, key)
                    except (OSError, ValueError, KeyError) as error:
                        self.store.log(host, "", "", f"{key.name} not renewed, {error}", None, [])
                        raise Refused(
                            502, f"the account {key.name} wants the person to sign in again"
                        ) from None
        try:
            head, body, used = self.keys.swap(host, head, body)
        except Leak as leak:
            self.store.log(host, "", "", f"stopped, the fake key of {leak} went elsewhere", None, [])
            raise Refused(403, "that key does not belong to this site") from None
        first, *lines = head.rstrip(b"\r\n").split(b"\r\n")
        gone = OURS | {b"content-length", b"transfer-encoding"}
        kept = [x for x in lines if x.partition(b":")[0].strip().lower() not in gone]
        if body or first.split(b" ")[0] in (b"POST", b"PUT", b"PATCH"):
            kept.append(b"Content-Length: %d" % len(body))
        kept.append(b"Connection: Upgrade" if upgrade else b"Connection: close")
        reader, writer = await self._dial(scheme, host, port)
        writer.write(b"\r\n".join([first, *kept]) + b"\r\n\r\n" + body)
        await writer.drain()
        return reader, writer, used

    async def _send(
        self,
        scheme: str,
        host: str,
        port: int,
        head: bytes,
        body: bytes,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        given: dict[bytes, bytes],
    ) -> None:
        method, path, _ = head.split(b"\r\n", 1)[0].decode("latin1").split(" ", 2)
        upgrade = given.get(b"upgrade", b"").lower() == b"websocket"
        try:
            up, out, used = await self._open(scheme, host, port, head, body, upgrade)
        except (OSError, ssl.SSLError) as error:
            self.store.log(host, method, path, f"unreachable, {type(error).__name__}", None, [])
            raise Refused(502, f"could not reach {host}") from None
        try:
            top = await read_head(up)
            if top is None:
                raise Refused(502, f"{host} closed without an answer")
            status = int(top.split(b" ", 2)[1])
            self.store.log(host, method, path, "passed", status, used)
            lines = top.rstrip(b"\r\n").split(b"\r\n")
            keep = [
                x for x in lines if x.partition(b":")[0].strip().lower() not in (b"connection", b"alt-svc")
            ]
            keep.append(b"Connection: Upgrade" if status == 101 else b"Connection: close")
            writer.write(self.keys.hide(b"\r\n".join(keep)) + b"\r\n\r\n")
            await writer.drain()
            back = asyncio.create_task(copy(reader, out)) if status == 101 else None
            await copy(up, writer)  # as it comes, so the model's words stream
            if back:
                back.cancel()
        finally:
            out.close()

    async def _replay(self, scheme: str, host: str, port: int, head: bytes, body: bytes) -> tuple[int, str]:
        method, path, _ = head.split(b"\r\n", 1)[0].decode("latin1").split(" ", 2)
        up, out, used = await self._open(scheme, host, port, head, body, False)
        try:
            top = await read_head(up)
            if top is None:
                raise Refused(502, "no answer")
            status, got = int(top.split(b" ", 2)[1]), fields(top)
            chunked = b"chunked" in got.get(b"transfer-encoding", b"").lower()
            data = await read_body(up, got) if chunked or b"content-length" in got else await up.read()
            self.store.log(host, method, path, "sent after the ok", status, used)
            return status, self.keys.hide(data).decode("utf-8", "replace")
        finally:
            out.close()
