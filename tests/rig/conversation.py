"""Opt in with pytest tests/rig/conversation.py. Local Claude, no tools, disposable memory and chat."""

import asyncio
import json
import tomllib
from contextlib import closing
from pathlib import Path

import pytest

from computer import agent
from computer.claude import Claude
from genius.clock import Clock
from genius.link import Link
from genius.store import Store

ROOT = Path(__file__).resolve().parents[2]


def test_live_conversation(short: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run the real message path, with a local chat sink instead of Telegram."""
    for name in ("STATE", "SHARED", "FOLDER", "FILES", "ENGINE"):
        monkeypatch.setattr(agent, name, short / name)
    monkeypatch.setattr(agent, "WAYS", {})
    monkeypatch.setenv(
        "CLAUDE_FLAGS", "--strict-mcp-config --disable-slash-commands --no-session-persistence"
    )
    monkeypatch.setenv("CLAUDE_CODE_DISABLE_AUTO_MEMORY", "1")
    monkeypatch.setenv("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "1")
    monkeypatch.setenv("DISABLE_AUTOUPDATER", "1")
    monkeypatch.setenv("TZ", "UTC")
    agent.FOLDER.mkdir()
    (agent.SHARED / "run").mkdir(parents=True)
    (agent.SHARED / "mcp.json").write_text(json.dumps({"mcpServers": {}}))
    words = tomllib.loads((ROOT / "genius/words/en.toml").read_text())
    rules = (ROOT / "computer/HOUSE.md").read_text()
    original = Claude._command

    def isolated(cli: Claude, settings: dict[str, str]) -> list[str]:
        return [*original(cli, settings), "--tools", "", "--setting-sources", "", "--system-prompt", rules]

    async def unclear(ears: agent.Ears, path: Path) -> dict[str, object]:
        assert path.name == "boxes.ogg"
        return {"text": "Encomende quinze, cinquenta caixas de papel para a reunião.", "doubt": True}

    monkeypatch.setattr(Claude, "_command", isolated)
    monkeypatch.setattr(agent.Ears, "_ask", unclear)

    async def run(store: Store) -> None:
        answers: asyncio.Queue[str] = asyncio.Queue()
        link = Link(store, words, Clock(store, words, "UTC"), answers.put)
        async with await link.serve(agent.SHARED / "run/link.sock"):

            async def session(exchanges: list[tuple[str, str]]) -> None:
                desk = agent.Agent()
                desk.harness.config = short / "skills"
                async with asyncio.TaskGroup() as tasks:
                    computer = tasks.create_task(desk.main())
                    for question, expected in exchanges:
                        async with asyncio.timeout(90):
                            await link.tell("person", question)
                            reply = await answers.get()
                            print(reply)
                            assert expected in reply.casefold()
                            while store.db.execute(
                                "SELECT 1 FROM inputs WHERE origin='person' AND taken != 2"
                            ).fetchone():
                                await asyncio.sleep(0.05)
                    computer.cancel()
                assert answers.empty()

            await session(
                [
                    ("Nossa sala de hoje é a Tulipa 87. Responda apenas com o número da sala.", "87"),
                    ("What's the name of that room? Reply with the name only.", "tulipa"),
                ]
            )
            # Lose the disposable CLI session. The next conversation starts from the daily notes.
            (agent.STATE / "claude").unlink()
            await session(
                [
                    ("O nome e o número da nossa sala de hoje, por favor. Só isso.", "tulipa 87"),
                    ("(voice: boxes.ogg)", "?"),
                ]
            )

    store = Store(short / "genius.db")
    with closing(store.db):
        asyncio.run(run(store))
