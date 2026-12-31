"""What stands on the internet, for all the people of one server.

Cloudflare Access asks who they are and says it in a token that it signs. This reads the token, finds whose
Genius that person opens, and passes one request and its reply through a socket. It holds no account
credentials and does not log message contents. `python front.py front.toml`:

    listen = "/run/genius-front/http.sock"      # where the tunnel goes to
    team = "name.cloudflareaccess.com"
    audience = "…"                              # of the application, as Access says it
    rest = "/run/another/http.sock"             # who answers what is not of a Genius, if there is one
    [people]
    "bia@example.com" = "/run/my-genius/bia/page.sock"
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import tomllib
from collections.abc import Awaitable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import h11
import jwt

LOG = logging.getLogger("front")
HEAD = 64 * 1024  # bytes of the top of a request
KEPT = 3600  # seconds that the keys of Access are good for
BACK, STATE = "/connectors/google/callback", "me-"  # where Google sends back who began here
NO = b"HTTP/1.1 403 Genius\r\nContent-Length: 13\r\nConnection: close\r\n\r\nnot from here"
ALIVE = {b"connection", b"keep-alive", b"expect"}
IDENTITY = {b"cookie", b"cf-access-jwt-assertion"}  # who they are is for here, and not for who is behind


class Access:
    """Only an assertion for this team and application can choose a person's socket."""

    def __init__(self, team: str, audience: str) -> None:
        self.issuer, self.audience = f"https://{team}", audience
        self.keys = jwt.PyJWKClient(f"{self.issuer}/cdn-cgi/access/certs", lifespan=KEPT, timeout=10)

    async def who(self, token: str) -> str:
        if not token:
            return ""
        try:
            key = await asyncio.to_thread(self.keys.get_signing_key_from_jwt, token)
            claims = jwt.decode(
                token,
                key.key,
                algorithms=["RS256"],
                audience=self.audience,
                issuer=self.issuer,
                options={"require": ["exp", "iss", "aud", "email"]},
            )
        except jwt.PyJWTError, OSError, TypeError, ValueError:
            return ""
        email = claims.get("email")
        return email.lower() if isinstance(email, str) else ""


class Front:
    def __init__(self, about: dict[str, Any]) -> None:
        self.access = Access(about["team"], about["audience"])
        self.people = {who.lower(): where for who, where in about["people"].items()}
        self.rest = about.get("rest", "")

    async def client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        source = h11.Connection(h11.SERVER, max_incomplete_event_size=HEAD)
        try:
            source.receive_data(await reader.readuntil(b"\r\n\r\n"))
            request = source.next_event()
            if not isinstance(request, h11.Request):
                return
            url = urlsplit(request.target.decode("ascii"))
            callback = url.path == BACK and parse_qs(url.query).get("state", [""])[0].startswith(STATE)
            ours = url.path == "/me" or url.path.startswith("/me/") or callback
            destination = self.rest
            if ours:
                assertion = dict(request.headers).get(b"cf-access-jwt-assertion", b"")
                identity = await self.access.who(assertion.decode("ascii"))
                destination = self.people.get(identity, "")
            if not destination:
                writer.write(NO)
                return
            headers = [
                (k, v) for k, v in request.headers.raw_items() if not ours or k.lower() not in IDENTITY
            ]
            live = dict(request.headers).get(b"upgrade", b"").lower() == b"websocket"
            if not live:
                headers = [(k, v) for k, v in headers if k.lower() not in ALIVE]
                headers.append((b"Connection", b"close"))
            outgoing = h11.Request(method=request.method, target=request.target, headers=headers)
            up, out = await asyncio.open_unix_connection(destination)
            try:
                target = h11.Connection(h11.CLIENT)
                out.write(target.send(outgoing) or b"")
                if live:
                    await both(pour(reader, out), pour(up, writer))
                else:
                    if source.they_are_waiting_for_100_continue:
                        writer.write(b"HTTP/1.1 100 Continue\r\n\r\n")
                        await writer.drain()
                    await body(reader, source, out, target)
                    await pour(up, writer)
            finally:
                out.close()
        except (
            OSError,
            ValueError,
            asyncio.IncompleteReadError,
            asyncio.LimitOverrunError,
            h11.ProtocolError,
        ) as error:
            LOG.info("connection ended: %s", type(error).__name__)
        finally:
            writer.close()


async def body(
    reader: asyncio.StreamReader, source: h11.Connection, writer: asyncio.StreamWriter, target: h11.Connection
) -> None:
    """Forward exactly one body without buffering it. A later request needs its own identity check."""
    while True:
        event = source.next_event()
        if event is h11.NEED_DATA:
            source.receive_data(await reader.read(HEAD))
        elif isinstance(event, (h11.Data, h11.EndOfMessage)):
            writer.write(target.send(event) or b"")
            await writer.drain()
            if isinstance(event, h11.EndOfMessage):
                return
        else:
            raise ValueError("incomplete request")


async def pour(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    while data := await reader.read(HEAD):
        writer.write(data)
        await writer.drain()


async def both(one: Awaitable[None], other: Awaitable[None]) -> None:
    tasks = [asyncio.ensure_future(one), asyncio.ensure_future(other)]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(name)s %(message)s")
    about = tomllib.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    path = Path(about["listen"])
    path.unlink(missing_ok=True)
    server = await asyncio.start_unix_server(Front(about).client, path, limit=HEAD)
    os.chmod(path, 0o660)
    LOG.info("open")
    await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
