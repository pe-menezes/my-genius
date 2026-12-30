"""An account that only speaks through a program of its own, like WhatsApp.

The program runs here, beside the keys, because what it keeps opens the account. The computer never sees
that: it gets a copy of what there is to read, and what only the program can do is a tool of ours.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
from collections.abc import Awaitable, Callable
from contextlib import suppress
from pathlib import Path
from typing import Any

from genius.rules import Connector

LOG = logging.getLogger("programs")
AGAIN, STEP = 30, 60  # seconds before it is opened again, and between two copies of what there is to read


class Programs:
    def __init__(
        self, connectors: list[Connector], data: Path, shared: Path, files: Path, zone: Callable[[], str]
    ) -> None:
        self.connectors = [c for c in connectors if c.program]
        self.data, self.shared, self.files, self.zone = data, shared, files, zone
        for connector in self.connectors:
            self.home(connector).mkdir(mode=0o700, parents=True, exist_ok=True)
            self.copy(connector).mkdir(parents=True, exist_ok=True)

    def home(self, connector: Connector) -> Path:
        """What opens the account. Nothing in it goes to the computer."""
        return self.data / "programs" / connector.name

    def copy(self, connector: Connector) -> Path:
        return self.shared / "accounts" / connector.name

    def forget(self, connector: Connector) -> None:
        for folder in (self.home(connector), self.copy(connector)):
            shutil.rmtree(folder, ignore_errors=True)
            folder.mkdir(mode=0o700 if folder == self.home(connector) else 0o755, parents=True)

    def linked(self, connector: Connector) -> bool:
        return bool(connector.code.linked(self.home(connector)))

    async def command(
        self, connector: Connector, *words: str, wait: float = 60, hear: Callable[[str], None] | None = None
    ) -> str:
        """One thing that the program does and ends. What it says meanwhile may be of use."""
        run = await self._open(connector, words)
        try:
            async with asyncio.timeout(wait):
                while hear and run.stdout and (line := await run.stdout.readline()):
                    hear(line.decode("utf-8", "replace"))
                out, errors = await run.communicate()
        except TimeoutError:
            run.kill()
            raise OSError(f"{connector.name} did not answer in {wait:.0f} s") from None
        if run.returncode:
            raise OSError(
                errors.decode("utf-8", "replace").strip()[-300:] or f"it ended with {run.returncode}"
            )
        return out.decode("utf-8", "replace")

    async def _open(
        self, connector: Connector, words: tuple[str, ...], heard: int = asyncio.subprocess.PIPE
    ) -> asyncio.subprocess.Process:
        line = [connector.program[0], *connector.program[1:], *words]
        line = [word.format(home=self.home(connector)) for word in line]
        env = {"PATH": os.environ["PATH"], "HOME": str(self.home(connector)), "LANG": "C.UTF-8"}
        nowhere = asyncio.subprocess.DEVNULL
        return await asyncio.create_subprocess_exec(*line, stdin=nowhere, stdout=heard, stderr=heard, env=env)

    def tools(self) -> list[dict[str, Any]]:
        return [tool for c in self.connectors if self.linked(c) for tool in getattr(c.code, "TOOLS", ())]

    async def call(self, name: str, given: dict[str, Any]) -> str | None:
        """A tool that a connector brings. Nothing when it is of nobody here."""
        for connector in self.connectors:
            if name in [tool["name"] for tool in getattr(connector.code, "TOOLS", ())]:
                run = lambda *words, wait=60: self.command(connector, *words, wait=wait)  # noqa: E731, B023
                return str(await connector.code.call(name, given, run, self.files))
        return None

    async def run(self, changed: Callable[[], Awaitable[None]]) -> None:
        """Keep each program that is linked open, and copy what there is to read."""
        running: dict[str, asyncio.subprocess.Process] = {}
        known = {c.name: self.linked(c) for c in self.connectors}
        while True:
            for connector in self.connectors:
                if (linked := self.linked(connector)) != known[connector.name]:
                    known[connector.name] = linked
                    await changed()
                process = running.get(connector.name)
                if linked and (process is None or process.returncode is not None):
                    if process is not None:
                        LOG.warning("%s ended with %s", connector.name, process.returncode)
                    with suppress(OSError):
                        running[connector.name] = await self._open(
                            connector, connector.stays, asyncio.subprocess.DEVNULL
                        )
                if linked:
                    home, copy = self.home(connector), self.copy(connector)
                    try:
                        await asyncio.to_thread(connector.code.share, home, copy, self.zone())
                    except Exception as error:  # a copy that fails now is made in a minute
                        LOG.warning("%s: %s", connector.name, type(error).__name__)
            await asyncio.sleep(AGAIN)
