"""The keys. The assistant's computer only ever holds a fake one, and the door swaps it on the way out."""

from __future__ import annotations

import base64
import json
import os
import re
import secrets
import sys
from dataclasses import dataclass
from pathlib import Path

from genius.rules import on

PREFIX = re.compile(
    r"[a-z]{2,}(?:[-_][a-z0-9]{2,6}){0,2}[-_]"
)  # sk-ant-oat01-, ghp_: public, and some programs look
BASIC = re.compile(rb"(?im)^(authorization: *basic +)([A-Za-z0-9+/=]+)")


class Leak(Exception):
    """A fake key went to an address that is not its own."""


@dataclass(frozen=True)
class Key:
    name: str
    hosts: tuple[str, ...]
    fake: str
    real: str


class Keys:
    """`keys.json`, readable by the Genius alone: `[{name, hosts, fake, real}]`."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.all: list[Key] = []
        self.load()

    def load(self) -> None:
        raw = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else []
        self.all = [Key(k["name"], tuple(k["hosts"]), k["fake"], k["real"]) for k in raw]

    def put(self, name: str, hosts: tuple[str, ...], real: str) -> str:
        """Keep a key and answer its fake. A new value for the same name keeps the same fake."""
        old = next((k for k in self.all if k.name == name), None)
        shape = found[0] if (found := PREFIX.match(real)) else ""
        fake = old.fake if old else f"{shape}genius-{name}-{secrets.token_urlsafe(24)}"
        self.all = [k for k in self.all if k.name != name] + [Key(name, hosts, fake, real)]
        part = self.path.with_suffix(".part")
        handle = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            json.dump([vars(k) | {"hosts": list(k.hosts)} for k in self.all], file)
        part.replace(self.path)
        return fake

    def swap(self, host: str, head: bytes, body: bytes) -> tuple[bytes, bytes, list[str]]:
        """Put the real keys in a request to their own site. Anywhere else, the request stops."""
        used: list[str] = []
        for key in self.all:
            fake, real = key.fake.encode(), key.real.encode()

            def basic(found: re.Match[bytes], fake: bytes = fake, real: bytes = real) -> bytes:
                try:
                    plain = base64.b64decode(found[2])
                except ValueError:
                    return found[0]
                return found[1] + base64.b64encode(plain.replace(fake, real))

            swapped = BASIC.sub(basic, head).replace(fake, real)
            if swapped == head and fake not in body:
                continue
            if not on(host, key.hosts):
                raise Leak(key.name)
            head, body = swapped, body.replace(fake, real)
            used.append(key.name)
        return head, body, used

    def hide(self, data: bytes) -> bytes:
        """If a site sends a real key back, the computer sees the fake one."""
        for key in self.all:
            data = data.replace(key.real.encode(), key.fake.encode())
        return data


def main() -> None:
    """`python -m genius.keys NAME HOST...` keeps the key it reads and answers the fake one."""
    name, *hosts = sys.argv[1:]
    real = sys.stdin.readline().strip()
    if not hosts or len(real) < 8:
        raise SystemExit("usage: python -m genius.keys NAME HOST... < key")
    print(Keys(Path(os.environ.get("GENIUS_DATA", "/data")) / "keys.json").put(name, tuple(hosts), real))


if __name__ == "__main__":
    main()
