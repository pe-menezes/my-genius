"""The accounts of the person: which are linked, how each one gets linked, and what the assistant's computer
gets of them."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import shutil
import time
import tomllib
import urllib.request
from collections.abc import Awaitable, Callable
from contextlib import suppress
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from genius.door import Door
from genius.keys import Keys
from genius.programs import Programs
from genius.rules import Connector, Rules

CODE = re.compile(r"\b[A-Z0-9]{4}-?[A-Z0-9]{4}\b")
PAIRING = 180  # seconds that a code for the phone is good for
LOG = logging.getLogger("accounts")


class Accounts:
    def __init__(
        self,
        rules: Rules,
        keys: Keys,
        programs: Programs,
        door: Door,
        data: Path,
        shared: Path,
        page: str,
        changed: Callable[[], Awaitable[None]],
    ) -> None:
        self.rules, self.keys, self.programs, self.door = rules, keys, programs, door
        self.data, self.shared, self.page, self.changed = data, shared, page, changed
        self._asked: dict[str, tuple[str, float]] = {}  # which account a sign in that began is for
        self.pairing: dict[str, tuple[str, float]] = {}  # the code that the phone has to be told
        self._joining: dict[str, asyncio.Task[None]] = {}
        for one in rules.connectors:  # linked before, its key opens what its connector says now
            if (key := keys.named(one.name)) and key.hosts != one.hosts:
                keys.put(one.name, one.hosts, key.real, key.renew, key.until)

    def linked(self, connector: Connector) -> bool:
        if connector.program:
            return self.programs.linked(connector)
        return self.keys.named(connector.name) is not None

    def down(self, connector: Connector) -> str:
        """Why it is not answering, when it is not."""
        why = self.door.store.fact(f"why {connector.name}") or ""
        return why if float(self.door.store.fact(f"down {connector.name}") or 0) else ""

    def find(self, name: str) -> Connector:
        return next(c for c in self.rules.connectors if c.name == name)

    async def key(self, name: str, key: str) -> str:
        """They pasted a key. It stays only when the account opens with it, and if not, this is why."""
        connector, before = self.find(name), self.keys.named(name)
        self.keys.put(name, connector.hosts, key.strip())
        if why := await self.door.knock(connector):
            self.keys.drop(name) if before is None else self.keys.put(
                name, before.hosts, before.real, before.renew, before.until
            )
            return why
        await self.changed()
        return ""

    def sign_in(self, name: str) -> str:
        """Where they go to sign in, and it is not here. They come back with a code."""
        link, app = self.find(name).link, self._app(self.find(name))
        state = f"me-{secrets.token_urlsafe(24)}"
        self._asked[state] = (name, time.time())
        asked = {"client_id": app["client_id"], "redirect_uri": self.back, "response_type": "code"}
        asked |= {"scope": " ".join(link["scopes"]), "state": state} | link.get("more", {})
        return f"{link['start']}?{urlencode(asked)}"

    async def back_from(self, state: str, code: str) -> str:
        """They are back. The code is good for a minute, and what it gives is the key."""
        name, at = self._asked.pop(state, ("", 0.0))
        if not name or time.time() - at > 600:
            raise ValueError("it did not begin here")
        connector = self.find(name)
        app, link = self._app(connector), connector.link
        given = {"client_id": app["client_id"], "client_secret": app["client_secret"]}
        form = given | {"code": code, "grant_type": "authorization_code", "redirect_uri": self.back}

        def swap() -> dict[str, Any]:
            with urllib.request.urlopen(link["token"], urlencode(form).encode(), timeout=20) as reply:
                got: dict[str, Any] = json.load(reply)
            return got

        got = await asyncio.to_thread(swap)
        renew = {"url": link["token"], "form": given | {"grant_type": "refresh_token"}}
        renew["form"]["refresh_token"] = got["refresh_token"]
        until = time.time() + got.get("expires_in", 3600)
        self.keys.put(name, connector.hosts, got["access_token"], renew, until)
        await self.door.knock(connector)
        await self.changed()
        return name

    @property
    def back(self) -> str:
        """Where the account sends them back to. It has to be known there, letter by letter."""
        return f"{self.page.split('/me')[0]}/connectors/google/callback"

    def _app(self, connector: Connector) -> dict[str, str]:
        """Who this Genius is for that account: one app for every person of a server."""
        path = self.data / f"{connector.link['app']}.toml"
        return tomllib.loads(path.read_text(encoding="utf-8"))

    def pair(self, name: str, phone: str) -> None:
        """An account that is joined with a code typed on the phone. The program says the code, and stays
        until the phone has it. Asked again, the code before this one is good for nothing."""
        connector, number, before = self.find(name), re.sub(r"\D", "", phone), self._joining.get(name)
        words = tuple(word.format(phone=number) for word in connector.link["line"])
        self.pairing[name] = ("", time.time())

        def heard(line: str) -> None:
            if (found := CODE.search(line)) and name in self.pairing:
                self.pairing[name] = (found[0], time.time())

        def joined() -> None:
            self.pairing.pop(name, None)

        async def wait() -> None:
            await stop(before)
            async with self.programs.alone(connector):
                with suppress(OSError):
                    if not self.programs.linked(connector):
                        with suppress(OSError):  # it may still hold one that they took off the phone
                            await self.programs.command(connector, *connector.link["out"])
                        self.programs.forget(connector)  # and the next one begins with nothing of it
                    await self.programs.join(connector, *words, hear=heard, joined=joined, wait=PAIRING)
            joined()

        self._joining[name] = asyncio.create_task(wait())

    async def unlink(self, name: str) -> None:
        connector = self.find(name)
        if connector.program:
            await stop(self._joining.pop(name, None))
            self.pairing.pop(name, None)
            async with self.programs.alone(connector):
                try:
                    await self.programs.command(connector, *connector.link["out"])
                except OSError as error:  # the phone still shows it, and they can take it off there
                    LOG.warning("%s: %s", name, error)
                self.programs.forget(connector)
        else:
            self.keys.drop(name)
        await self.changed()

    def lend(self, zone: str, model: str = "") -> None:
        """What the computer gets of each account that is linked: where it is, a fake key, and how to use it,
        in the shapes that every harness and every program reads."""
        servers: dict[str, Any] = {"genius": {"type": "http", "url": "http://127.0.0.1:7071/mcp"}}
        env, git, skills = {"TZ": zone, "GENIUS_MODEL": model}, "", self.shared / "skills"
        shutil.rmtree(skills, ignore_errors=True)
        skills.mkdir()
        for connector in filter(self.linked, self.rules.connectors):
            if connector.skill:
                (skills / connector.name).mkdir()
                shutil.copy(connector.skill, skills / connector.name / "SKILL.md")
            if not (key := self.keys.named(connector.name)):
                continue
            if connector.mcp:
                headers = {"Authorization": f"Bearer {key.fake}"}
                servers[connector.name] = {"type": "http", "url": connector.mcp, "headers": headers}
            if connector.env:
                env[connector.env] = key.fake
            if "github.com" in connector.hosts:
                git += f"https://x-access-token:{key.fake}@github.com\n"
        (self.shared / "git-credentials").write_text(git, encoding="utf-8")
        (self.shared / "env.json").write_text(json.dumps(env), encoding="utf-8")
        (self.shared / "mcp.json").write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")


async def stop(going: asyncio.Task[None] | None) -> None:
    if going and not going.done():
        going.cancel()
        await asyncio.wait([going])
