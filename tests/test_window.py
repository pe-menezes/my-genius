"""The sign-in window owns the screen even if a later startup step fails."""

from __future__ import annotations

import json
import subprocess
import threading
import tomllib
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urlsplit

import pytest

from genius import sites
from window import window

ROOT = Path(__file__).parent.parent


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


def test_what_they_left_goes_only_to_the_button_that_opened_it(monkeypatch: pytest.MonkeyPatch) -> None:
    server, left = window.Window(), {"cookies": [], "origins": [], "there": True}
    monkeypatch.setattr(window, "asking", nullcontext)
    monkeypatch.setattr(window, "given", lambda _, site: left if site == "shop.test" else {})
    ask = lambda do, whose: window.answered(server, {"do": do, "for": whose, "site": "shop.test"})  # noqa: E731

    def nowhere(*_: object, **__: object) -> None:
        raise OSError

    with monkeypatch.context() as broken:
        broken.setattr(window.os, "makedirs", nowhere)
        begin = {"do": "open", "url": "about:blank", "size": "800x600", "zone": "UTC", "for": "one"}
        assert not window.answered(server, begin)["ok"] and server.whose == "one"

    def opened(whose: str) -> None:
        running = Mock()
        running.poll.return_value = None
        server.running, server.until, server.whose = [running], float("inf"), whose

    opened("one")
    assert ask("close", "another")["left"] == ask("close", "")["left"] == {}
    assert ask("state", "")["state"] == "open" and ask("state", "")["for"] == "one"
    assert ask("close", "one")["left"] == left
    assert ask("state", "")["state"] == "closed" and ask("close", "one")["left"] == {}
    opened("")  # and what is only theirs does not leave it
    assert ask("close", "")["left"] == {} and ask("state", "")["state"] == "closed"


def page(url: str, **kept: str) -> SimpleNamespace:
    origin = "{0.scheme}://{0.netloc}".format(urlsplit(url))
    stored = [{"name": name, "value": value} for name, value in kept.items()]
    frame = SimpleNamespace(evaluate=lambda _: {"origin": origin, "localStorage": stored})
    return SimpleNamespace(url=url, frames=[frame])


def test_the_browser_and_the_service_agree_on_where_a_site_ends() -> None:
    """Each has its own image, and the list changes with its version."""
    packages = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))["package"]
    (version,) = (package["version"] for package in packages if package["name"] == "publicsuffixlist")
    assert f" publicsuffixlist=={version} " in (ROOT / "window/Dockerfile").read_text(encoding="utf-8")
    for host in (
        "www.loja.com.br",
        "a.adv.br",
        "adv.br",
        "a.amazonaws.com",
        "a.s3.amazonaws.com",
        ".b.test",
        "",
    ):
        assert window.site_of(host) == sites.site_of(host)


def test_only_what_is_of_the_site_leaves_the_browser() -> None:
    domains = [
        "shop.test",
        ".shop.test",
        "www.shop.test",
        "provider.test",
        "notshop.test",
        "shop.test.evil.test",
    ]
    cookies = [{"name": "sid", "domain": domain} for domain in domains]
    pages = [page("https://www.shop.test/cart", token="a"), page("https://provider.test/", token="b")]
    context = SimpleNamespace(cookies=lambda: cookies, pages=pages)
    left = window.given(context, "shop.test")  # type: ignore[arg-type]
    assert [cookie["domain"] for cookie in left["cookies"]] == domains[:3]
    assert [origin["origin"] for origin in left["origins"]] == ["https://www.shop.test"] and left["there"]
    context.pages = pages[1:]
    assert not window.given(context, "shop.test")["there"]  # type: ignore[arg-type]
    # Under the name of one site there may be another.
    cookies[:] = [{"name": "sid", "domain": domain} for domain in (".amazonaws.com", "a.s3.amazonaws.com")]
    context.pages = [page("https://a.s3.amazonaws.com/", token="c")]
    left = window.given(context, "amazonaws.com")  # type: ignore[arg-type]
    assert [cookie["domain"] for cookie in left["cookies"]] == [".amazonaws.com"]
    assert not left["origins"] and not left["there"]


def test_their_own_browser_and_what_is_asked_of_them_do_not_know_each_other(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server, started = window.Window(), list[list[str]]()
    child = Mock()
    child.poll.return_value = None

    def start(command: list[str], **_: object) -> Mock:
        started.append(command)
        return child

    for name, value in {
        "X_LOCK": "lock",
        "KEYBOARD": "keys",
        "SCREEN": "screen",
        "PROFILE": "profile",
    }.items():
        monkeypatch.setattr(window, name, tmp_path / value)
    monkeypatch.setattr(window, "X_FOLDER", str(tmp_path))
    monkeypatch.setattr(window, "chromium", lambda: "chrome")
    monkeypatch.setattr(subprocess, "Popen", start)
    monkeypatch.setattr(subprocess, "run", Mock())
    monkeypatch.setattr(server, "_until", Mock())
    where = {}
    for whose in ("", "one", "another"):
        server.open("about:blank", "800x600", "UTC", {}, "en", whose)
        (folder,) = [word for word in started[-1] if word.startswith("--user-data-dir=")]
        where[whose] = Path(folder.partition("=")[2])
        assert json.loads((where[whose] / "Default/Preferences").read_text())["download_restrictions"] == 3
    assert where[""] == tmp_path / "profile"  # where it was before there were two
    assert where["one"] == where["another"] != where[""]


def test_while_it_opens_it_is_not_closed() -> None:
    server, begun, over = window.Window(), threading.Event(), threading.Event()

    def opening() -> None:
        with server.turn:
            server.whose = "one"
            begun.set()
            over.wait(5)

    one = threading.Thread(target=opening)
    one.start()
    begun.wait(5)
    try:
        said = window.answered(server, {"do": "state"})
        assert one.is_alive() and (said["state"], said["for"]) == ("open", "one")
    finally:
        over.set()
        one.join()
    assert server.state() == "closed"


@pytest.mark.parametrize(
    "output,ready", [(b"not found.", False), (b"NAME = ", False), (b"NAME = 0x2a", True)]
)
def test_screen_needs_a_window_id(monkeypatch: pytest.MonkeyPatch, output: bytes, ready: bool) -> None:
    monkeypatch.setattr(
        subprocess, "run", Mock(return_value=subprocess.CompletedProcess([], 0, stdout=output))
    )
    assert window.holds("_NET_CLIENT_LIST") is ready
