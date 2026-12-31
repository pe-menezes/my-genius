"""Real subprocesses, no credentials, speech model or network."""

from __future__ import annotations

import asyncio
import signal
import sys
from unittest.mock import AsyncMock

import pytest

from computer import review
from computer.agent import Ears
from computer.children import last_error, stop


def test_a_child_ignoring_shutdown_cannot_hold_the_next_conversation() -> None:
    async def run() -> None:
        child = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            "import signal; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
            "print('ready', flush=True); signal.pause()",
            stdout=asyncio.subprocess.PIPE,
        )
        try:
            assert child.stdout and await child.stdout.readline() == b"ready\n"
            async with asyncio.timeout(5):
                await stop(child, grace=0.01)
            assert child.returncode == -signal.SIGKILL
        finally:
            if child.returncode is None:
                child.kill()
                await child.wait()

    asyncio.run(run())


def test_diagnostics_drain_while_the_program_is_alive() -> None:
    async def run() -> None:
        errors = asyncio.StreamReader()
        errors.feed_data(b"old issue" * 100000)
        errors.feed_data(("é" * 499 + "!").encode())
        errors.feed_eof()
        assert await last_error(errors) == "é" * 499 + "!"

    asyncio.run(run())


def test_cancelled_recording_drops_its_transcriber() -> None:
    async def run() -> None:
        voice = Ears()
        pipe = asyncio.subprocess.PIPE
        child = voice.run = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            "import sys; sys.stdin.readline(); print('ready', file=sys.stderr); sys.stdin.readline()",
            stdin=pipe,
            stdout=pipe,
            stderr=pipe,
        )
        first = asyncio.create_task(voice.hear("one.ogg"))
        try:
            async with asyncio.timeout(5):
                assert child.stderr and await child.stderr.readline() == b"ready\n"
                first.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await first
                assert child.returncode is not None and voice.run is None
        finally:
            await voice.close()

    asyncio.run(run())


def test_reviewer_reaps_the_isolated_process(monkeypatch: pytest.MonkeyPatch) -> None:
    async def run() -> None:
        command = [
            sys.executable,
            "-c",
            """import json, sys
sys.stdin.readline()
print(json.dumps({"type": "result", "result": '{"says":"ask"}'}), flush=True)
sys.stdin.readline()
""",
        ]
        monkeypatch.setattr(review, "LINE", command)
        reviewer = review.Reviewer()
        await reviewer.another()
        child = reviewer.ready
        monkeypatch.setattr(reviewer, "another", AsyncMock())
        try:
            async with asyncio.timeout(5):
                assert await reviewer.look("synthetic") == {"says": "ask"}
                assert child and child.returncode is not None
        finally:
            await stop(child)

    asyncio.run(run())
