"""The sign-in window owns the screen even if a later startup step fails."""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from window import window


def test_partial_start_and_expiry_release_the_screen(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    server = window.Window()
    child = Mock()
    child.poll.return_value = None
    monkeypatch.setattr(window, "X_LOCK", tmp_path / "lock")
    monkeypatch.setattr(window, "KEYBOARD", tmp_path / "keys")
    monkeypatch.setattr(window, "SCREEN", tmp_path / "screen")
    monkeypatch.setattr(window, "X_FOLDER", str(tmp_path))
    monkeypatch.setattr(subprocess, "Popen", Mock(return_value=child))
    monkeypatch.setattr(server, "_until", Mock())
    monkeypatch.setattr(subprocess, "run", Mock(side_effect=subprocess.TimeoutExpired("xkbcomp", 20)))
    with pytest.raises(subprocess.TimeoutExpired):
        server.open("about:blank", "800x600", "UTC", {}, "en")
    child.terminate.assert_called_once()
    child.wait.assert_called_once()
    assert server.running == []
    server.running.append(child)
    server.until = -1
    assert server.state() == "closed"
    assert child.terminate.call_count == child.wait.call_count == 2


@pytest.mark.parametrize(
    "output,ready", [(b"not found.", False), (b"NAME = ", False), (b"NAME = 0x2a", True)]
)
def test_screen_needs_a_window_id(monkeypatch: pytest.MonkeyPatch, output: bytes, ready: bool) -> None:
    monkeypatch.setattr(
        subprocess, "run", Mock(return_value=subprocess.CompletedProcess([], 0, stdout=output))
    )
    assert window.holds("_NET_CLIENT_LIST") is ready
