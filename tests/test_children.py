"""Real subprocesses, no credentials, speech model or network."""

from __future__ import annotations

import asyncio
import os
import signal
import sys
from collections.abc import Generator, Iterator
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from computer import hear, review
from computer.agent import Ears
from computer.children import last_error, stop


def test_a_partial_voice_note_cannot_bypass_decoder_failure() -> None:
    code = "import sys; sys.stdout.buffer.write(b'partial'); sys.exit(7)"
    with pytest.raises(ValueError, match=r"FFmpeg.*exit 7"):
        next(hear.decoded([sys.executable, "-c", code], 128))


def test_verbose_decoder_cannot_block_the_audio_pipe() -> None:
    code = (
        "import signal, sys; signal.alarm(5); sys.stderr.write('warning' * 200000); "
        "sys.stdout.buffer.write(b'abcdefgh')"
    )
    assert list(hear.decoded([sys.executable, "-c", code], 3)) == [b"abc", b"def", b"gh"]


def test_stopping_during_a_recording_reaps_the_decoder() -> None:
    code = "import os, signal; signal.alarm(5); os.write(1,os.getpid().to_bytes(8,'big')); signal.pause()"
    with closing(hear.decoded([sys.executable, "-c", code], 8)) as chunks:
        child = int.from_bytes(next(chunks), "big")
    with pytest.raises(ChildProcessError):
        os.waitpid(child, os.WNOHANG)


def test_a_long_recording_is_transcribed_one_window_at_a_time() -> None:
    heard: list[int] = []

    class Recording(hear.Ears):
        def __init__(self) -> None:
            pass  # no model for this test

        def windows(self, path: Path) -> Generator[range]:
            yield range(hear.SHORT * hear.RATE)
            assert heard == [hear.SHORT * hear.RATE]
            yield range(12)

        def hear(self, sounds: Iterator[range]) -> Iterator[hear.Piece]:
            for sound in sounds:
                heard.append(len(sound))
                yield hear.Piece(0, 1, str(len(sound)), 0)

    assert Recording().note(Path("example.ogg"))["text"] == f"{hear.SHORT * hear.RATE} 12"


@pytest.mark.parametrize(("score", "ratio"), [(-0.32, 7.64), (-0.84, 1.18)])
def test_a_second_listen_does_not_erase_the_first_warning(score: float, ratio: float) -> None:
    class Recording(hear.Ears):
        def __init__(self) -> None:
            pass

        def windows(self, path: Path) -> Generator[range]:
            yield range(12)

        def quick(self, sound: range) -> list[hear.Piece]:
            options = SimpleNamespace(compression_ratio_threshold=2.4)
            info = SimpleNamespace(transcription_options=options)
            part = SimpleNamespace(start=0, end=1, text="first", avg_logprob=score, compression_ratio=ratio)
            return list(hear.transcription(iter([part]), info))

        def hear(self, sounds: Iterator[range]) -> Iterator[hear.Piece]:
            yield hear.Piece(0, 1, "second", -0.56)

    result = Recording().note(Path("example.ogg"))
    assert result["text"] == "second" and result["doubt"]


def test_no_recognized_words_cannot_establish_that_nobody_spoke(monkeypatch: pytest.MonkeyPatch) -> None:
    voice = Ears()
    monkeypatch.setattr(voice, "_ask", AsyncMock(return_value={"text": ""}))
    text, warning = asyncio.run(voice.hear("noise.ogg"))
    assert not text and "no speech could be recognized" in warning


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
