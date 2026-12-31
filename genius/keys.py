"""The keys. The assistant's computer only ever holds a fake one, and the door swaps it on the way out."""

from __future__ import annotations

import base64
import json
import os
import re
import secrets
import string
import sys
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus, urlencode

from genius.rules import on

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

    def put(
        self,
        name: str,
        hosts: tuple[str, ...],
        real: str,
        renew: dict[str, Any] | None = None,
        until: float = 0,
    ) -> str:
        """Keep a key and answer its fake. A new value for the same name keeps the same fake."""
        old = self.named(name)
        same = old and (old.real == real or not name.endswith(" password"))
        fake = old.fake if old and same else like(name, real)
        new = Key(name, hosts, fake, real, renew or {}, until)
        self.all = [k for k in self.all if k.name != name] + [new]
        self._save()
        return fake

    def drop(self, begins: str) -> None:
        self.all = [k for k in self.all if not k.name.startswith(begins)]
        self._save()

    def _save(self) -> None:
        part = self.path.with_suffix(".part")
        handle = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            json.dump([vars(k) | {"hosts": list(k.hosts)} for k in self.all], file)
        part.replace(self.path)

    def stale(self, host: str) -> list[Key]:
        """The keys of this site that end in a moment and know how to get the next one."""
        soon = time.time() + 120
        return [k for k in self.all if k.renew and k.until < soon and on(host, k.hosts)]

    def renew(self, key: Key) -> None:
        """Ask the account for its next key. The computer notices nothing, the fake is the same."""
        form = urlencode(key.renew["form"]).encode()
        with urllib.request.urlopen(key.renew["url"], form, timeout=20) as reply:
            got = json.load(reply)
        rotated = {"refresh_token": got["refresh_token"]} if got.get("refresh_token") else {}
        renew = key.renew | {"form": key.renew["form"] | rotated}
        self.put(key.name, key.hosts, got["access_token"], renew, time.time() + got.get("expires_in", 3600))

    def swap(self, host: str, head: bytes, body: bytes) -> tuple[bytes, bytes, list[str]]:
        """Put the real keys in a request to their own site. Anywhere else, the request stops."""
        used: list[str] = []
        if (model := self.named("model")) and on(host, model.hosts):
            swapped = head.replace(model.fake.encode(), model.real.encode())
            return swapped, self.unsaid(body), ["model"] if swapped != head else []
        for key in self.all:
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
            if not on(host, key.hosts):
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
                place = key.name.split(" ")[1] if key.name.startswith("site ") else key.name
                body = body.replace(key.fake.encode(), f"(a key of {place}, kept out of here)".encode())
        return body

    def hide(self, data: bytes) -> bytes:
        """If a site sends a real key back, the computer sees the fake one."""
        for key in self.all:
            if not key.name.endswith(" password"):  # as short as it may be, it is in anything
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
