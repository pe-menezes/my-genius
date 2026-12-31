"""Renewal and recovery do not depend on a CLI process or a service socket."""

import asyncio
from pathlib import Path

import pytest

from computer import agent
from computer.conversation import Conversation, Phase, Renewal


def test_a_nightly_change_waits_for_the_background_answer() -> None:
    conversation = Conversation()
    conversation.took("person")
    conversation.hear({"type": "tool", "name": "Bash"})
    conversation.hear({"type": "job", "job": "1"}, "turn-a")
    conversation.request(Renewal.NIGHT)
    assert not conversation.closing()
    conversation.hear({"type": "idle", "own": False})
    assert not conversation.closing()
    conversation.hear({"type": "job_ended", "job": "1"})
    assert not conversation.closing()
    conversation.hear({"type": "job_told", "job": "1"})
    assert conversation.background == {"turn-a"}
    assert not conversation.closing()
    conversation.hear({"type": "idle", "own": True})
    assert conversation.closing() == Renewal.NIGHT
    assert conversation.phase == Phase.CLOSING
    assert not conversation.closing()


def test_forget_survives_other_reasons_to_change_session() -> None:
    conversation = Conversation()
    conversation.request(Renewal.NIGHT)
    conversation.hear({"type": "tool", "name": "mcp__memory_forget"})
    conversation.request(Renewal.REOPEN)
    conversation.request(Renewal.ASKED)
    assert not conversation.closing()
    conversation.hear({"type": "idle", "own": False})
    assert conversation.closing() == Renewal.FORGOT


def test_repeated_hook_refusals_stop_until_a_deliberate_retry() -> None:
    conversation = Conversation()
    for _ in range(2):
        conversation.hear({"type": "stale"})
        assert conversation.closing() == Renewal.FORGOT
    conversation.hear({"type": "stale"})
    assert not conversation.closing()
    conversation.request(Renewal.ASKED)
    assert conversation.closing() == Renewal.FORGOT


def test_only_one_retry_can_be_waiting_and_a_fall_cancels_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(agent, "STATE", tmp_path)
    computer = agent.Agent()
    event = {"type": "out", "over": True, "why": "out", "until": 0.0}

    async def life() -> None:
        await computer._event(event)
        first = computer.again
        await computer._event(event)
        second = computer.again
        assert first and second and first != second
        await asyncio.sleep(0)
        assert first.cancelled() and not second.done()
        await computer._event({"type": "closed"})
        await asyncio.sleep(0)
        assert second.cancelled() and computer.again is None

    asyncio.run(life())
