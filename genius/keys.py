"""The keys. The assistant's computer only ever holds a fake one, and the door swaps it on the way out."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import math
import os
import re
import secrets
import string
import sys
import time
import urllib.request
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus, urlencode

from genius.rules import on, site_of

PREFIX = re.compile(
    r"[a-z]{2,}(?:[-_][a-z0-9]{2,6}){0,2}[-_]"
)  # sk-ant-oat01-, ghp_: public, and some programs look
JWT = re.compile(r"eyJ[\w-]{8,}\.eyJ[\w-]{8,}\.[\w-]{16,}")  # what says who it is of, and a signature
BASIC = re.compile(rb"(?im)^(authorization: *basic +)([A-Za-z0-9+/=]+)")


class Leak(Exception):
    """A fake key went to an address that is not its own."""


@dataclass(frozen=True)
class Key:
    name: str
    hosts: tuple[str, ...]
    fake: str
    real: str
    renew: dict[str, Any] = field(default_factory=dict)  # an account that signs in: {url, form}
    until: float = 0

    @property
    def site(self) -> str:
        """The one that it opens, when it is of a site and not of an account."""
        return self.name.split(" ")[1] if self.name.startswith("site ") else ""

    def opens(self, host: str) -> bool:
        """Its own hosts, and of a site nothing outside it, whatever the name of the host ends with."""
        return on(host, self.hosts) and self.site in ("", site_of(host))

    @property
    def distinctive(self) -> bool:
        """Short cookies and passwords can also be everyday text, even a digit in an HTTP status."""
        return not self.name.startswith("site ") or (
            len(self.real) > 9 and not self.name.endswith(" password")
        )


async def exchange(url: str, form: dict[str, str]) -> tuple[str, str, float]:
    """Only the HTTP request runs in a thread. It cannot put back an account that has left."""

    def ask() -> Any:
        with urllib.request.urlopen(url, urlencode(form).encode(), timeout=20) as reply:
            return json.load(reply)

    tokens = await asyncio.to_thread(ask)
    if not isinstance(tokens, dict):
        raise ValueError("the account gave no key")
    real, refresh = tokens.get("access_token"), tokens.get("refresh_token") or form.get("refresh_token")
    if (
        not isinstance(real, str)
        or not real
        or not real.isprintable()
        or not isinstance(refresh, str)
        or not refresh
    ):
        raise ValueError("the account gave no key")
    life = float(str(tokens.get("expires_in", 3600)))
    if not math.isfinite(life) or life <= 0:
        raise ValueError("the account gave no time to use its key")
    return real, refresh, time.time() + life


def like(name: str, real: str) -> str:
    """A fake one, that looks enough like the real one for the programs that look."""
    if name.endswith(" password"):  # a form says how long it may be, and of what
        kinds = (string.digits, string.ascii_lowercase, string.ascii_uppercase)
        plain = (c if c.isascii() else "a" for c in real)
        return "".join(secrets.choice(next((k for k in kinds if c in k), c)) for c in plain)
    if JWT.fullmatch(real):  # a page reads the first parts, and only the last one opens anything
        *said, sign = real.split(".")
        return ".".join([*said, secrets.token_urlsafe(len(sign))[: len(sign)]])
    shape = found[0] if (found := PREFIX.match(real)) else ""
    return f"{shape}genius-{re.sub(r'[^A-Za-z0-9]+', '-', name)}-{secrets.token_urlsafe(24)}"


def typed(head: bytes, body: bytes, fake: str, real: str) -> bytes:
    """A password in what a page sends, in the way that this page writes. It may be as short as four numbers,
    so it only counts where it is a whole value."""
    kind = re.search(rb"(?im)^content-type:(.*)$", head)
    if kind and b"json" in kind[1]:
        return body.replace(json.dumps(fake).encode(), json.dumps(real).encode())
    if kind and b"multipart" in kind[1]:
        return body.replace(f"\r\n\r\n{fake}\r\n".encode(), f"\r\n\r\n{real}\r\n".encode())
    ways = (f"(?:{re.escape(c)}|%{ord(c):02X}|%{ord(c):02x}{'|[+]' * (c == ' ')})" for c in fake)
    written = "".join(c if c.isalnum() else way for c, way in zip(fake, ways, strict=True))
    return re.sub(rf"(?<==){written}(?=&|$)".encode(), lambda _: quote_plus(real).encode(), body)


class Keys:
    """`keys.json`, readable by the Genius alone: a list of `Key`."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.all: list[Key] = []
        self.load()

    def load(self) -> None:
        raw = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else []
        self.all = [Key(**(k | {"hosts": tuple(k["hosts"])})) for k in raw]

    def named(self, name: str) -> Key | None:
        return next((k for k in self.all if k.name == name), None)

    def link(self, name: str) -> str:
        """The fake lasts for one sign-in, even when the account renews its real key."""
        key = self.named(name)
        return hashlib.sha256(key.fake.encode()).hexdigest() if key else ""

    def put(
        self,
        name: str,
        hosts: tuple[str, ...],
        real: str,
        renew: dict[str, Any] | None = None,
        until: float = 0,
    ) -> str:
        """The model and a browser's cookies can rotate while a program is holding the fake."""
        old = self.named(name)
        rotates = name == "model" or (name.startswith("site ") and not name.endswith(" password"))
        fake = old.fake if old and (rotates or old.real == real) else like(name, real)
        self.install(Key(name, hosts, fake, real, renew or {}, until))
        return fake

    def install(self, key: Key) -> None:
        self._save([k for k in self.all if k.name != key.name] + [key])

    def drop(self, name: str) -> None:
        self._save([k for k in self.all if k.name != name and not k.name.startswith(name + " ")])

    def _save(self, keys: list[Key]) -> None:
        part = self.path.with_suffix(".part")
        handle = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            json.dump([vars(k) | {"hosts": list(k.hosts)} for k in keys], file)
        part.replace(self.path)
        self.all = keys

    def stale(self, host: str) -> list[Key]:
        """The keys of this site that end in a moment and know how to get the next one."""
        soon = time.time() + 120
        return [k for k in self.all if k.renew and k.until < soon and on(host, k.hosts)]

    async def renew(self, key: Key) -> None:
        """Ask the account for its next key. The computer notices nothing, the fake is the same."""
        real, refresh, until = await exchange(key.renew["url"], key.renew["form"])
        if self.named(key.name) is not key:
            raise OSError("the account changed while renewing")
        renew = key.renew | {"form": key.renew["form"] | {"refresh_token": refresh}}
        self.install(replace(key, real=real, renew=renew, until=until))

    def swap(
        self, host: str, head: bytes, body: bytes, trial: Key | None = None
    ) -> tuple[bytes, bytes, list[str]]:
        """Put the real keys in a request to their own site. Anywhere else, the request stops."""
        used: list[str] = []
        if not trial and (model := self.named("model")) and on(host, model.hosts):
            swapped = head.replace(model.fake.encode(), model.real.encode())
            return swapped, self.unsaid(body), ["model"] if swapped != head else []
        for key in [trial] if trial else self.all:
            fake, real = key.fake.encode(), key.real.encode()

            def basic(found: re.Match[bytes], fake: bytes = fake, real: bytes = real) -> bytes:
                try:
                    plain = base64.b64decode(found[2])
                except ValueError:
                    return found[0]
                return found[1] + base64.b64encode(plain.replace(fake, real))

            if key.name.endswith(" password"):
                swapped, sent = head, typed(head, body, key.fake, key.real)
            else:
                swapped, sent = BASIC.sub(basic, head).replace(fake, real), body.replace(fake, real)
            if (swapped, sent) == (head, body):
                continue
            if not key.opens(host):
                raise Leak(key.name)
            head, body = swapped, sent
            used.append(" ".join(key.name.split(" ")[:2]))
        return head, body, list(dict.fromkeys(used))

    def unsaid(self, body: bytes) -> bytes:
        """What goes to the model is everything that it said and read, and a fake key may be in the middle. It
        opens nothing, but one may tell whose account it is, and the model has no use for it. The word in its
        place is always the same. A password stays: it is the model that types it."""
        for key in self.all:
            if not key.name.endswith(" password"):
                place = key.site or key.name
                body = body.replace(key.fake.encode(), f"(a key of {place}, kept out of here)".encode())
        return body

    def hide(self, data: bytes) -> bytes:
        """If a site sends a real key back, the computer sees the fake one."""
        for key in self.all:
            if key.distinctive:
                data = data.replace(key.real.encode(), key.fake.encode())
        return data


def main() -> None:
    """`python -m genius.keys NAME HOST...` keeps the key it reads and answers the fake one.

    For an account that signs in, what it reads is `{"url": …, "form": {"refresh_token": …, …}}`.
    """
    name, *hosts = sys.argv[1:]
    real, renew = sys.stdin.readline().strip(), None
    if not hosts or len(real) < 8:
        raise SystemExit("usage: python -m genius.keys NAME HOST... < key")
    if real.startswith("{"):
        real, renew = secrets.token_urlsafe(32), json.loads(real)  # the first request gets the true one
    keys = Keys(Path(os.environ.get("GENIUS_DATA", "/data")) / "keys.json")
    print(keys.put(name, tuple(hosts), real, renew))


if __name__ == "__main__":
    main()
