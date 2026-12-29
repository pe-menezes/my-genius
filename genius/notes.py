"""The door to the memory.

The memory is a folder of notes, and every copy of it, in the assistant's computer or on a laptop, meets
the others in one git repository, which stays here. The engine of the memory does the meeting. This is
only the way in: two git commands, and a history that only moves forward, so that nothing that happens
in the computer can take from the person what they had already taught.
"""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
from contextlib import suppress
from pathlib import Path

from genius.wall import copy, opening

LOG = logging.getLogger("notes")
HOOKS = Path(__file__).parent / "hooks"
ASKED = {b"git-upload-pack 'notes'": "upload-pack", b"git-receive-pack 'notes'": "receive-pack"}
BOUNDS = (
    f"core.hooksPath={HOOKS}",
    "receive.denyNonFastForwards=true",
    "receive.denyDeletes=true",
    "receive.fsckObjects=true",
    "receive.maxInputSize=50000000",
    "receive.autogc=false",
)


class Notes:
    def __init__(self, hub: Path) -> None:
        self.hub = hub
        if not hub.exists():
            subprocess.run(["git", "init", "-q", "--bare", "-b", "notas", str(hub)], check=True)

    async def serve(self, path: Path) -> asyncio.Server:
        return await opening(path, self._client, 64 * 1024)

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with suppress(ConnectionError, ValueError):
            if command := ASKED.get((await reader.readline()).strip()):
                await self._git(command, reader, writer)
        writer.close()

    async def _git(self, command: str, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        env = {"PATH": os.environ["PATH"], "LANG": "C.UTF-8", "HOME": "/nonexistent"}
        env |= {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
        bounds = [part for bound in BOUNDS for part in ("-c", bound)]
        pipe = asyncio.subprocess.PIPE
        run = await asyncio.create_subprocess_exec(
            "git",
            *bounds,
            command,
            str(self.hub),
            stdin=pipe,
            stdout=pipe,
            stderr=asyncio.subprocess.DEVNULL,
            env=env,
        )
        assert run.stdin and run.stdout
        sending = asyncio.create_task(self._hand(reader, run.stdin))
        try:
            await copy(run.stdout, writer)
        finally:
            sending.cancel()
            if run.returncode is None:
                with suppress(ProcessLookupError):
                    run.terminate()
            if await run.wait():
                LOG.info("%s ended with %s", command, run.returncode)

    @staticmethod
    async def _hand(reader: asyncio.StreamReader, stdin: asyncio.StreamWriter) -> None:
        with suppress(ConnectionError):
            await copy(reader, stdin)
        stdin.close()
