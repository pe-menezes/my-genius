"""An account that only speaks through a program of its own, like WhatsApp.

The program runs here, beside the keys, because what it keeps opens the account. The computer never sees
that: it gets a copy of what there is to read, and what only the program can do is a tool of ours.
"""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
import shutil
from collections import defaultdict
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from genius.rules import Connector
from genius.store import Notice, Store

LOG = logging.getLogger("programs")
AGAIN, LEAVE = 30, 10  # seconds between two looks at each program, and that it has to close by itself
LEFT = (
    "{title} is no longer linked: they took it off on their phone, or it left by itself. What was here of it "
    "is gone, and your notes stay. Tell them, and that they can link it again on the page of the accounts."
)


class Programs:
    def __init__(
        self, connectors: list[Connector], data: Path, shared: Path, zone: Callable[[], str], store: Store
    ) -> None:
        self.connectors = [c for c in connectors if c.program]
        self.data, self.shared, self.zone = data, shared, zone
        self.store = store
        self._kept: dict[str, asyncio.subprocess.Process] = {}  # the one of each that stays open
        self._turn: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._copying: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._known: dict[str, bool] = {}
        for connector in self.connectors:
            if store.fact(f"link {connector.name}") is None:
                store.bind(connector.name, secrets.token_hex(16), initial=True)
            self.home(connector).mkdir(mode=0o700, parents=True, exist_ok=True)
            self.copy(connector).mkdir(parents=True, exist_ok=True)

    def home(self, connector: Connector) -> Path:
        """What opens the account. Nothing in it goes to the computer."""
        return self.data / "programs" / connector.name

    def copy(self, connector: Connector) -> Path:
        return self.shared / "accounts" / connector.name

    async def forget(self, connector: Connector) -> None:
        """What the computer reads goes first. What tells that they took it off stays until the end, so that a
        fall in the middle is finished after."""
        async with self._copying[connector.name]:
            self.store.bind(connector.name, secrets.token_hex(16))
            self._known.pop(connector.name, None)
            for folder in (self.copy(connector), self.home(connector)):
                shutil.rmtree(folder, ignore_errors=True)
                folder.mkdir(mode=0o700 if folder == self.home(connector) else 0o755, parents=True)

    def linked(self, connector: Connector, *, certain: bool = False) -> bool:
        """As it was the last time, while its files cannot be read."""
        try:
            self._known[connector.name] = bool(connector.code.linked(self.home(connector)))
        except Exception as error:
            if certain:
                raise OSError("could not check the account") from error
        return self._known.get(connector.name, False)

    def left(self, connector: Connector) -> bool:
        """They took it off, and it is certain. What cannot be read now may still be linked, and one that
        waits for the phone is on its way."""
        with suppress(Exception):
            return not self._turn[connector.name].locked() and connector.code.left(self.home(connector))
        return False

    @asynccontextmanager
    async def alone(self, connector: Connector) -> AsyncIterator[None]:
        """The program lets only one of itself into the account. The one that stays open leaves, and comes
        back after this."""
        async with self._turn[connector.name]:
            await end(self._kept.pop(connector.name, None))
            yield

    async def join(
        self,
        connector: Connector,
        *words: str,
        hear: Callable[[str], None],
        joined: Callable[[], None],
        wait: float,
    ) -> None:
        """Link the account. The program says a code, the phone takes it, and then what was there before
        comes. Nobody waits forever for the phone, and what comes is not cut: the program ends by itself."""
        run = await self._open(connector, words, together=True)

        async def listen() -> None:
            while run.stdout and (line := await run.stdout.readline()):
                hear(line.decode("utf-8", "replace"))

        listening = asyncio.create_task(listen())
        try:
            async with asyncio.timeout(wait):
                while run.returncode is None and not self.linked(connector):
                    await asyncio.sleep(0.2)
            if not self.linked(connector):
                return
            now = datetime.now(ZoneInfo(self.zone()))  # what is from before this is not news
            (self.copy(connector) / "linked").write_text(now.isoformat(timespec="seconds") + "\n")
            joined()
            await run.wait()
        except TimeoutError:
            LOG.warning("%s: no phone took the code", connector.name)
        finally:
            await end(run)
            await listening

    async def command(self, connector: Connector, *words: str, wait: float = 60) -> str:
        """One thing that the program does and ends."""
        run = await self._open(connector, words)
        try:
            async with asyncio.timeout(wait):
                out, errors = await run.communicate()
        except TimeoutError:
            raise OSError(f"{connector.name} did not answer in {wait:.0f} s") from None
        finally:
            await end(run)
        if run.returncode:
            raise OSError(
                errors.decode("utf-8", "replace").strip()[-300:] or f"it ended with {run.returncode}"
            )
        return out.decode("utf-8", "replace")

    async def _open(
        self,
        connector: Connector,
        words: tuple[str, ...],
        heard: int = asyncio.subprocess.PIPE,
        together: bool = False,
    ) -> asyncio.subprocess.Process:
        """`together` is for what the program says to a person, that may come out by any of its two ways."""
        line = [connector.program[0], *connector.program[1:], *words]
        line = [word.format(home=self.home(connector)) for word in line]
        env = {"PATH": os.environ["PATH"], "HOME": str(self.home(connector)), "LANG": "C.UTF-8"}
        nowhere = asyncio.subprocess.DEVNULL
        errors = asyncio.subprocess.STDOUT if together else heard
        return await asyncio.create_subprocess_exec(
            *line, stdin=nowhere, stdout=heard, stderr=errors, env=env
        )

    def tools(self) -> list[dict[str, Any]]:
        return [tool for c in self.connectors if self.linked(c) for tool in getattr(c.code, "TOOLS", ())]

    async def call(self, name: str, given: dict[str, Any]) -> str | None:
        """A tool that a connector brings. Nothing when it is of nobody here."""
        for connector in self.connectors:
            if name in [tool["name"] for tool in getattr(connector.code, "TOOLS", ())]:
                run = lambda *words, wait=60: self.command(connector, *words, wait=wait)  # noqa: E731, B023
                link = self.store.fact(f"link {connector.name}")
                async with self._copying[connector.name]:
                    if link != self.store.fact(f"link {connector.name}") or not self.linked(connector):
                        return "The account is no longer linked."
                    return str(await connector.code.call(name, given, run, self.copy(connector)))
        return None

    async def recover(self, tell: Callable[[Notice], Awaitable[None]]) -> None:
        """Retire a sign-in revoked on the phone, including before the first replay on startup."""
        for connector in self.connectors:
            if self.left(connector):
                async with self.alone(connector):
                    was_linked = (self.copy(connector) / "linked").exists()
                    await self.forget(connector)
                    if was_linked:
                        source = f"link {connector.name}"
                        await tell(
                            Notice(LEFT.format(title=connector.title), {source: self.store.fact(source)})
                        )

    async def run(
        self, changed: Callable[[], Awaitable[None]], tell: Callable[[Notice], Awaitable[None]]
    ) -> None:
        """Keep each program that is linked open, and copy what there is to read. When they take it off on the
        phone it is over here too, as when they do it on the page."""
        known = {c.name: self.linked(c) for c in self.connectors}
        while True:
            await self.recover(tell)
            for connector in self.connectors:
                name = connector.name
                if (linked := self.linked(connector)) != known[name]:
                    known[name] = linked
                    await changed()
                if linked and not self._turn[name].locked():
                    async with self._turn[name]:
                        if self.linked(connector):
                            await self._keep(connector)
                if linked:  # even while the program still brings the old messages
                    await self._share(connector)
            await asyncio.sleep(AGAIN)

    async def _share(self, connector: Connector) -> None:
        async with self._copying[connector.name]:
            if not self.linked(connector):
                return
            try:
                await asyncio.to_thread(
                    connector.code.share, self.home(connector), self.copy(connector), self.zone()
                )
            except Exception as error:  # a copy that fails now is made in a minute
                LOG.warning("%s: %s", connector.name, type(error).__name__)

    async def _keep(self, connector: Connector) -> None:
        kept = self._kept.get(connector.name)
        if kept and kept.returncode is None:
            return
        if kept:
            LOG.warning("%s ended with %s", connector.name, kept.returncode)
        with suppress(OSError):
            nowhere = asyncio.subprocess.DEVNULL
            self._kept[connector.name] = await self._open(connector, connector.stays, nowhere)


async def end(run: asyncio.subprocess.Process | None) -> None:
    """It is asked to leave, so that what it keeps stays whole, and only then made to."""
    if run is None or run.returncode is not None:
        return
    with suppress(ProcessLookupError):
        run.terminate()
        with suppress(TimeoutError):
            async with asyncio.timeout(LEAVE):
                await run.wait()
        if run.returncode is None:
            run.kill()
    await run.wait()
