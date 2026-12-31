"""Lifetime of programs on the assistant's computer."""

from __future__ import annotations

import asyncio
from contextlib import suppress


async def stop(child: asyncio.subprocess.Process | None, grace: float = 5) -> None:
    """Give a program time to save its state. Never let it hold up the next session."""
    if child is None or child.returncode is not None:
        return
    with suppress(ProcessLookupError):
        child.terminate()
        try:
            async with asyncio.timeout(grace):
                await child.wait()
            return
        except TimeoutError:
            child.kill()
    await child.wait()


async def last_error(errors: asyncio.StreamReader) -> str:
    """Drain stderr throughout the conversation, keeping only the final diagnostic."""
    tail = b""
    while block := await errors.read(65536):
        tail = (tail + block)[-2000:]
    return tail.decode("utf-8", "replace")[-500:]
