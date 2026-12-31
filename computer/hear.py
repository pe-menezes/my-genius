#!/usr/bin/env python3
"""Turn into text what is said in a voice note, a recording or a video. `hear FILE` prints it.

It runs here, in the computer, and nothing leaves. The names of the notes of the memory go along, because
that is how it gets the name of a friend right.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from collections.abc import Generator, Iterator
from contextlib import closing
from itertools import chain
from pathlib import Path
from typing import Any, NamedTuple

MODEL = Path(os.environ.get("GENIUS_EARS", "/models/faster-whisper-large-v3-turbo"))
MEMORY = Path(os.environ.get("GENIUS_FOLDER", str(Path.home() / "Genius")))
RATE = 16_000
WINDOW, SEARCH = 600, 5  # seconds at a time, so that memory stays flat, and where to look for a pause
SHORT, LEAST, FRAMES = 28, 10, 100  # seconds of a short note, the least to look at, and frames in each
AGAIN, DOUBT = -0.35, -0.7  # how sure it has to be of its words, not to hear again and not to be guessing
FFMPEG = "ffmpeg -v error -i {} -vn -ac 1 -ar 16000 -f s16le -"


class Piece(NamedTuple):
    start: float
    end: float
    text: str
    score: float
    repetitive: bool = False


def transcription(found: Iterator[Any], info: Any, start: float = 0) -> Iterator[Piece]:
    """Whisper can be confident about a loop. Keep its repetition check on both listening paths."""
    limit = info.transcription_options.compression_ratio_threshold
    for p in found:
        repeated = limit is not None and p.compression_ratio > limit
        yield Piece(start + p.start, start + p.end, p.text.strip(), p.avg_logprob, repeated)


def decoded(command: list[str], size: int) -> Generator[bytes]:
    """A short note can be accepted on the first chunk. Check the decoder before yielding the last one."""
    with subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
    ) as run:
        assert run.stdout
        try:
            while len(chunk := run.stdout.read(size)) == size:
                yield chunk
        except BaseException:  # the caller stopped partway through a long recording
            run.kill()
            raise
    if run.returncode:
        raise ValueError(f"FFmpeg could not decode the recording (exit {run.returncode})")
    if chunk:
        yield chunk


def names(memory: Path, room: int = 400) -> str:
    """The people and things of this person, by the names of their notes, the ones that changed last first."""
    notes = [p for p in memory.rglob("*.md") if not any(part.startswith(".") for part in p.parts)]
    kept: list[str] = []
    for note in sorted(notes, key=lambda p: p.stat().st_mtime, reverse=True):
        name = note.stem
        if name[:1].isupper() and not name.isupper() and name not in kept and len(name) < room:
            kept.append(name)
            room -= len(name) + 2
    return ", ".join(kept)


class Ears:
    def __init__(self, language: str) -> None:
        os.environ["HF_HUB_OFFLINE"] = "1"
        import faster_whisper  # type: ignore[import-not-found,unused-ignore]

        self.language = None if language == "auto" else language[:2]
        threads = os.process_cpu_count() or 4
        self.model = faster_whisper.WhisperModel(str(MODEL), "cpu", compute_type="int8", cpu_threads=threads)
        self.many = faster_whisper.BatchedInferencePipeline(self.model)

    def windows(self, path: Path) -> Generator[Any]:
        import numpy as np  # type: ignore[import-not-found,unused-ignore]

        whole = WINDOW * RATE * 2
        command = [part.format(path) for part in FFMPEG.split()]
        left = np.zeros(0, dtype=np.float32)
        with closing(decoded(command, whole)) as chunks:
            for data in chunks:
                sound = np.concatenate([left, np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768])
                cut, frame = len(sound), RATE // 50
                if len(data) == whole:  # there may be more, so it stops at the quietest moment near the end
                    level = np.abs(sound[-SEARCH * RATE :]).reshape(-1, frame).mean(axis=1)
                    cut += (int(level.argmin()) + 1) * frame - SEARCH * RATE
                left = sound[cut:]
                yield sound[:cut]
        if len(left):
            yield left

    def hear(self, sounds: Iterator[Any]) -> Iterator[Piece]:
        start, known = 0.0, names(MEMORY) or None
        for sound in sounds:
            how = {"language": self.language, "beam_size": 1, "hotwords": known}
            found, info = self.many.transcribe(sound, batch_size=4, vad_filter=True, **how)
            yield from transcription(found, info, start)
            start += len(sound) / RATE

    def quick(self, sound: Any) -> list[Piece]:
        """The model always looks at thirty seconds. To look only at what there is takes a quarter of the
        time, and is as good most of the times: it says itself when it was not. The silence goes first,
        because it hears words in there, and it looks only once. By itself it insists, and the quiet second
        before they let go of the button became a minute of trying to hear what nobody had said."""
        import numpy as np  # type: ignore[import-not-found,unused-ignore]
        from faster_whisper import transcribe, vad  # type: ignore[import-not-found,unused-ignore]

        pauses = vad.VadOptions(min_silence_duration_ms=500)
        spoken = [sound[one["start"] : one["end"]] for one in vad.get_speech_timestamps(sound, pauses)]
        if not spoken:
            return []
        sound = np.concatenate(spoken)
        whole, size = transcribe.pad_or_trim, max(LEAST, len(sound) // RATE + 2) * FRAMES
        transcribe.pad_or_trim = lambda sound, length=0, *, axis=-1: whole(sound, size, axis=axis)
        try:
            how = {"language": self.language, "beam_size": 1, "hotwords": names(MEMORY) or None}
            once = {"temperature": 0.0, "without_timestamps": True, "condition_on_previous_text": False}
            found, info = self.model.transcribe(sound, **how, **once)
            return list(transcription(found, info))
        finally:
            transcribe.pad_or_trim = whole

    def note(self, path: Path) -> dict[str, Any]:
        """A voice note, for whoever is waiting for it: the words, and whether they are to be trusted."""
        begun = time.time()
        quick: list[Piece] = []
        with closing(self.windows(path)) as sounds:
            first = next(sounds, None)
            if first is not None and len(first) < SHORT * RATE:
                quick = self.quick(first)
            pieces = quick
            if first is not None and (not quick or unsure(quick, AGAIN)):
                pieces = list(self.hear(chain((first,), sounds)))
        text = " ".join(p.text for p in pieces)
        doubt = bool(text) and (unsure(quick, DOUBT) or unsure(pieces, DOUBT))
        took = round(time.time() - begun, 1)
        return {"text": text, "doubt": doubt, "sure": round(sureness(pieces), 2), "took": took}


def sureness(pieces: list[Piece]) -> float:
    weight = sum(len(p.text) for p in pieces) or 1
    return sum(len(p.text) * p.score for p in pieces) / weight


def unsure(pieces: list[Piece], threshold: float) -> bool:
    return any(p.repetitive for p in pieces) or sureness(pieces) < threshold


def serve(language: str) -> None:
    """One path a line, one answer a line, with the model at hand between them."""
    ears = None
    for line in sys.stdin:
        try:
            ears = ears or Ears(language)
            said = ears.note(Path(line.strip()))
        except Exception as error:
            said = {"error": f"{type(error).__name__}: {error}"[:300]}
        print(json.dumps(said, ensure_ascii=False), flush=True)


def clock(seconds: float) -> str:
    return f"{int(seconds) // 60:02}:{int(seconds) % 60:02}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path, nargs="?")
    parser.add_argument("--language", default=os.environ.get("GENIUS_LANGUAGE", "auto"), help="pt, en, auto…")
    parser.add_argument("--times", action="store_true", help="when each piece is said")
    parser.add_argument("--serve", action="store_true", help=argparse.SUPPRESS)
    given = parser.parse_args()
    if given.serve:
        return serve(given.language)
    if not given.file or not given.file.exists():
        parser.error("which file?")
    os.nice(10)  # someone may be talking to the assistant meanwhile
    ears = Ears(given.language)
    for piece in ears.hear(ears.windows(given.file)):
        at = f"[{clock(piece.start)} - {clock(piece.end)}] " if given.times else ""
        print(at + piece.text, flush=True)


if __name__ == "__main__":
    main()
