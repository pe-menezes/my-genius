"""What stands on the internet, for all the people of one server.

Cloudflare Access asks who they are and says it in a token that it signs. This reads the token, finds whose
Genius that person opens, and passes the request on, to a socket file. It has no key, sees no answer and keeps
nothing. `python front.py front.toml`:

    listen = "/run/genius-front/http.sock"      # where the tunnel goes to
    team = "name.cloudflareaccess.com"
    audience = "…"                              # of the application, as Access says it
    rest = "/run/another/http.sock"             # who answers what is not of a Genius, if there is one
    [people]
    "bia@example.com" = "/run/my-genius/bia/page.sock"
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import time
import tomllib
import urllib.request
from base64 import urlsafe_b64decode
from contextlib import suppress
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.padding import PKCS1v15
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicNumbers
from cryptography.hazmat.primitives.hashes import SHA256

LOG = logging.getLogger("front")
HEAD = 64 * 1024  # bytes of the top of a request
KEPT = 3600  # seconds that the keys of Access are good for
BACK, STATE = "/connectors/google/callback", "state=me-"  # where Google sends back who began here
NO = b"HTTP/1.1 403 Genius\r\nContent-Length: 13\r\nConnection: close\r\n\r\nnot from here"
ALIVE = (b"connection:", b"keep-alive:")
SAID = (b"cookie:", b"cf-access-jwt-assertion:")  # who they are is for here, and not for who is behind


def plain(part: str) -> bytes:
    return urlsafe_b64decode(part + "=" * (-len(part) % 4))


class Access:
    """Who is asking, by the word of Cloudflare Access and of nobody else."""

    def __init__(self, team: str, audience: str) -> None:
        self.team, self.audience = team, audience
        self.keys: dict[str, tuple[int, int]] = {}
        self.at = 0.0

    def _fetch(self) -> dict[str, tuple[int, int]]:
        with urllib.request.urlopen(f"https://{self.team}/cdn-cgi/access/certs", timeout=10) as reply:
            found = json.load(reply)["keys"]
        return {k["kid"]: (int.from_bytes(plain(k["n"])), int.from_bytes(plain(k["e"]))) for k in found}

    async def who(self, token: str) -> str:
        """The e-mail that a good token says, or nothing."""
        try:
            head, said, sign = token.split(".")
            about, claims = json.loads(plain(head)), json.loads(plain(said))
            if about.get("alg") != "RS256":
                return ""
            if time.time() - self.at > (KEPT if about.get("kid") in self.keys else 60):
                self.at = time.time()
                with suppress(OSError):  # the ones that we have are good for a while longer
                    self.keys = await asyncio.to_thread(self._fetch)
            signed, key = f"{head}.{said}".encode(), RSAPublicNumbers(*self.keys[about["kid"]][::-1])
            key.public_key().verify(plain(sign), signed, PKCS1v15(), SHA256())
            to = claims["aud"] if isinstance(claims["aud"], list) else [claims["aud"]]
            good = self.audience in to and claims["iss"] == f"https://{self.team}"
            good = good and claims.get("nbf", 0) <= time.time() < claims["exp"]
            return str(claims.get("email", "")).lower() if good else ""
        except InvalidSignature, KeyError, TypeError, ValueError:
            return ""


class Front:
    def __init__(self, about: dict[str, Any]) -> None:
        self.access = Access(about["team"], about["audience"])
        self.people = {who.lower(): where for who, where in about["people"].items()}
        self.rest = about.get("rest", "")

    async def client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with suppress(OSError, ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            head = await reader.readuntil(b"\r\n\r\n")
            first, *lines = head[:-4].split(b"\r\n")
            given = {n.strip().lower(): v.strip() for n, _, v in (line.partition(b":") for line in lines)}
            path = first.split(b" ")[1].decode("latin1")
            ours = path.split("?")[0] == "/me" or path.startswith("/me/")
            where = self.rest
            if ours or (path.startswith(BACK) and STATE in path):
                who = await self.access.who(given.get(b"cf-access-jwt-assertion", b"").decode("latin1"))
                where = self.people.get(who, "")
                lines = [line for line in lines if not line.lower().startswith(SAID)]
            if where:
                await self.carry(reader, writer, (first, lines, given), where)
            else:
                writer.write(NO)
        writer.close()

    async def carry(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        head: tuple[bytes, list[bytes], dict[bytes, bytes]],
        where: str,
    ) -> None:
        """One request for each connection: the next one on it may be of somebody else."""
        first, lines, given = head
        live = given.get(b"upgrade", b"").lower() == b"websocket"
        if not live:
            lines = [line for line in lines if not line.lower().startswith(ALIVE)]
            lines.append(b"Connection: close")
        up, out = await asyncio.open_unix_connection(where)
        try:
            out.write(b"\r\n".join([first, *lines]) + b"\r\n\r\n")
            if live:
                await both(pour(reader, out), pour(up, writer))
                return
            left = int(given.get(b"content-length", b"0"))
            while left and (data := await reader.read(min(left, HEAD))):
                out.write(data)
                await out.drain()
                left -= len(data)
            await pour(up, writer)
        finally:
            out.close()


async def pour(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    while data := await reader.read(HEAD):
        writer.write(data)
        await writer.drain()


async def both(one: Any, other: Any) -> None:
    tasks = [asyncio.ensure_future(one), asyncio.ensure_future(other)]
    await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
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
