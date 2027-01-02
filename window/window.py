"""The browser in the person's hand. It runs in a container of its own, with no network.

It waits at one socket file for the service, which says `open` (for which button, at which page, of what size
and from what state), `close` and `state`. Open, it is a screen that the service carries to the page the
person sees on their phone, with a plain Chromium in it: nothing drives it while they use it. When they are
done with what a button opened, what one site gave it to know them by goes to the service, and the browser
ends. What they opened for themselves only ends, and has a profile of its own.
"""

from __future__ import annotations

import glob
import json
import os
import socket
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from publicsuffixlist import PublicSuffixList

if TYPE_CHECKING:
    from playwright.sync_api import BrowserContext

DOOR, PROFILE = Path(os.environ.get("WINDOW_DOOR", "/door")), Path("/profile")
HAND, SCREEN, OUT = DOOR / "hand.sock", DOOR / "screen.sock", DOOR / "out.sock"
DISPLAY, X_FOLDER, KEYBOARD, PORT, ASK = ":1", "/tmp/.X11-unix", "/tmp/keyboard.xkb", 18771, 18772
X_LOCK = Path(f"/tmp/.X{DISPLAY[1:]}-lock")
BROWSER = "/opt/browsers/chromium-*/chrome-linux*/chrome"
SOON, PATIENCE, LONGEST = 1, 30, 3600  # seconds: to say how it is, to open, and of a whole session
# A download would die with the window.
PREFERENCES = {"download_restrictions": 3, "plugins": {"always_open_pdf_externally": False}}
PREFERENCES |= {"credentials_enable_service": False}
OPTIONS = (
    "--no-first-run",
    "--no-default-browser-check",
    "--password-store=basic",
    f"--remote-debugging-port={ASK}",  # for us, before and after them, and never while they use it
    "--disable-dev-shm-usage",
    "--disable-infobars",
    "--start-maximized",
    "--disable-quic",
    "--disable-smooth-scrolling",  # the picture travels far, and one that moves less sends less
    "--force-prefers-reduced-motion",
    f"--proxy-server=http://127.0.0.1:{PORT}",
    "--proxy-bypass-list=<-loopback>",
)

# The keyboard of the screen. Without a map, the screen makes up a key for a sign it lacks at the moment it
# comes, and Chromium never learns of it. These key codes are tied to nothing in Chromium.
FREE = (
    *(147, 149, 153, 154, 155, 156, 157, 159, 161, 162, 165, 168, 170, 178, 183, 184, 185, 186),
    *(208, 210, 211, 212, 213, 219, 220, 221, 222, 223, 224, 226, 227, 228, 229, 230, 231, 234, 236),
    *range(244, 256),
)
LETTERS = tuple((point, point - 0x20) for point in range(0xE0, 0xFF) if point != 0xF7)
SIGNS = (
    *(0xDF, 0xFF, 0xBA, 0xAA, 0xB0, 0xA7, 0xBF, 0xA1, 0xAB, 0xBB, 0xB2, 0xB3, 0xA3, 0xA5),
    *(0xA9, 0xAE, 0xB7, 0xB1, 0xD7, 0xF7, 0xB9, 0xBD, 0xBC, 0xBE, 0xB4, 0xA8, 0xA2, 0xB5),
)
NAMED: tuple[str, ...] = ("EuroSign", "leftdoublequotemark", "rightdoublequotemark", "leftsinglequotemark")
NAMED += ("rightsinglequotemark", "endash", "emdash", "ellipsis", "enfilledcircbullet", "trademark")


def keymap() -> str:
    """The common keyboard, with every sign above on a key of its own."""
    chain = [f"U{point:04X}" for point in SIGNS] + list(NAMED)
    pairs = [(f"U{small:04X}", f"U{big:04X}") for small, big in LETTERS]
    pairs += [(chain[at], chain[at + 1]) for at in range(0, len(chain), 2)]
    keys = "".join(f"key <I{code}> {{ [ {a}, {b} ] }};" for code, (a, b) in zip(FREE, pairs, strict=True))
    return (
        'xkb_keymap { xkb_keycodes { include "evdev+aliases(qwerty)" }; xkb_types { include "complete" }; '
        f'xkb_compat {{ include "complete" }}; xkb_symbols {{ include "pc+us" {keys} }}; }};'
    )


def screen(size: str) -> list[str]:
    """The screen, on a socket file alone. It ends after five minutes with nobody, or ten with no key."""
    command = ["Xtigervnc", DISPLAY, "-geometry", size, "-depth", "24", "-nolisten", "tcp", "-rfbport", "-1"]
    command += ["-rfbunixpath", str(SCREEN), "-rfbunixmode", "0666", "-SecurityTypes", "None"]
    command += ["-MaxDisconnectionTime=300", "-MaxIdleTime=600", "-AcceptCutText=0", "-SendCutText=0"]
    return [*command, "-AcceptSetDesktopSize=0", "-AllowOverride="]


def holds(name: str) -> bool:
    """Matchbox publishes its window and the windows it manages on the root window."""
    result = subprocess.run(
        ["xprop", "-display", DISPLAY, "-root", "-notype", "-f", name, "32x", name],
        timeout=2,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    return result.returncode == 0 and b"0x" in result.stdout


@contextmanager
def asking() -> Iterator[BrowserContext]:
    """The browser that is open, for a moment."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as play:
        yield play.chromium.connect_over_cdp(f"http://127.0.0.1:{ASK}").contexts[0]


def put(context: BrowserContext, state: dict[str, Any], url: str) -> None:
    """Go on from where the assistant stopped: the same cookies, and what each page had kept."""
    page = context.pages[0]
    context.add_cookies(state.get("cookies") or [])
    for origin in state.get("origins") or ():
        page.route("**/*", lambda route: route.fulfill(content_type="text/html", body=""))
        page.goto(origin["origin"])
        page.evaluate(
            "items => items.forEach(i => localStorage.setItem(i.name, i.value))", origin["localStorage"]
        )
        page.unroute_all()
    page.goto(url, wait_until="commit", timeout=PATIENCE * 1000)


SUFFIXES = PublicSuffixList()  # of the version that the service has: a test compares the two


def site_of(host: str | None) -> str:
    """The same as in `genius/rules.py`. What leaves here is of one site, and the service says which."""
    host = (host or "").lower().strip(".")
    return SUFFIXES.privatesuffix(host) or host


def given(context: BrowserContext, site: str) -> dict[str, Any]:
    """What this site knows them by, and whether they are there. Nothing of another leaves the browser, like
    what who signs them in knows them by."""
    items = "Object.entries(localStorage).map(([name, value]) => ({name, value}))"
    kept = f"({{origin: location.origin, localStorage: {items}}})"
    origins = {}
    for frame in (frame for page in context.pages for frame in page.frames):
        with suppress(Exception):  # a frame that keeps nothing, or that is not of a site
            found = frame.evaluate(kept)
            if found["localStorage"] and site_of(urlsplit(found["origin"]).hostname) == site:
                origins[found["origin"]] = found
    cookies = [cookie for cookie in context.cookies() if site_of(cookie["domain"]) == site]
    there = any(site_of(urlsplit(page.url).hostname) == site for page in context.pages)
    return {"cookies": cookies, "origins": list(origins.values()), "there": there}


class Window:
    def __init__(self) -> None:
        self.running: list[subprocess.Popen[bytes]] = []
        self.until = 0.0
        self.whose = ""  # the button that opened it, or nothing when it is only theirs
        self.turn = threading.RLock()

    def state(self) -> str:
        if not self.turn.acquire(timeout=SOON):
            return "open"  # it is opening, or closing
        try:
            if self.running and (
                time.monotonic() > self.until or any(one.poll() is not None for one in self.running)
            ):
                self.end()
            return "open" if self.running else "closed"
        finally:
            self.turn.release()

    def open(
        self, url: str, size: str, zone: str, state: dict[str, Any], language: str, whose: str = ""
    ) -> None:
        with self.turn:
            self.end()
            self.whose = whose
            try:
                os.makedirs(X_FOLDER, exist_ok=True)
                for old in (SCREEN, Path(f"{X_FOLDER}/X{DISPLAY[1:]}"), X_LOCK):
                    old.unlink(missing_ok=True)
                env = os.environ | {"DISPLAY": DISPLAY, "TZ": zone, "LANGUAGE": language.replace("-", "_")}
                self._start(screen(size), env)
                self._until(lambda: SCREEN.exists() and Path(f"{X_FOLDER}/X{DISPLAY[1:]}").exists())
                Path(KEYBOARD).write_text(keymap(), encoding="ascii")
                nowhere = subprocess.DEVNULL
                keys = ["xkbcomp", "-w", "0", KEYBOARD, DISPLAY]
                subprocess.run(keys, env=env, check=True, timeout=20, stdout=nowhere, stderr=nowhere)
                self._start(["matchbox-window-manager", "-use_titlebar", "no"], env)
                self._until(lambda: holds("_NET_SUPPORTING_WM_CHECK"))
                # Theirs is where the only one was before, that may have what they did for themselves.
                profile = PROFILE / "asked" if whose else PROFILE
                kept = profile / "Default/Preferences"
                kept.parent.mkdir(parents=True, exist_ok=True)
                before = json.loads(kept.read_text()) if kept.exists() else {}
                kept.write_text(json.dumps(before | PREFERENCES))
                for lock in profile.glob("Singleton*"):  # of a window that fell
                    lock.unlink(missing_ok=True)
                going_on = bool(state.get("cookies") or state.get("origins"))
                options = [*OPTIONS, f"--user-data-dir={profile}", f"--lang={language}"]
                self._start([chromium(), *options, "about:blank" if going_on else url], env)
                self._until(lambda: holds("_NET_CLIENT_LIST"))
                if going_on:
                    with asking() as context:
                        put(context, state, url)
                self.until = time.monotonic() + LONGEST
            except BaseException:
                self.end()
                raise

    def _start(self, command: list[str], env: dict[str, str]) -> None:
        nowhere = subprocess.DEVNULL
        self.running.append(subprocess.Popen(command, env=env, stdin=nowhere, stdout=nowhere, stderr=nowhere))

    def _until(self, ready: Callable[[], bool]) -> None:
        end = time.monotonic() + PATIENCE
        while not ready():
            if time.monotonic() > end or any(one.poll() is not None for one in self.running):
                raise OSError("the window did not open")
            time.sleep(0.02)

    def end(self) -> None:
        """The browser first and alone, so that it writes down what it has. The screen after it."""
        for one in reversed(self.running):
            if one.poll() is None:
                one.terminate()
                try:
                    one.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    one.kill()
                    one.wait()
        self.running = []

    def close(self, whose: str, site: str) -> dict[str, Any]:
        """They are done with what this button opened. It says nothing of another, nor of what is theirs."""
        with self.turn:
            if self.state() == "closed" or whose != self.whose:
                return {}
            try:
                if not whose:
                    return {}
                with asking() as context:
                    return given(context, site)
            finally:
                self.end()


def chromium() -> str:
    return sorted(glob.glob(BROWSER))[-1]


def pour(one: socket.socket, other: socket.socket) -> None:
    with suppress(OSError):
        while data := one.recv(1 << 16):
            other.sendall(data)
    with suppress(OSError):
        other.shutdown(socket.SHUT_WR)


def way_out() -> None:
    """What the browser takes for its proxy: every connection goes to the door of the service."""
    here = socket.create_server(("127.0.0.1", PORT))
    while True:
        near, _ = here.accept()
        far = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            far.connect(str(OUT))
        except OSError:
            near.close()
            far.close()
            continue
        for pair in ((near, far), (far, near)):
            threading.Thread(target=pour, args=pair, daemon=True).start()


def answered(window: Window, asked: dict[str, Any]) -> dict[str, Any]:
    try:
        if asked["do"] == "open":
            window.open(
                asked["url"],
                asked["size"],
                asked["zone"],
                asked.get("state") or {},
                asked.get("language", "pt-BR"),
                asked.get("for", ""),
            )
            return {"ok": True}
        if asked["do"] == "close":
            return {"ok": True, "left": window.close(asked.get("for", ""), asked.get("site", ""))}
        return {"ok": True, "state": window.state(), "for": window.whose}
    except Exception as error:
        print(f"{asked.get('do')}: {type(error).__name__}", flush=True)  # and never what they were doing
        return {"ok": False, "why": type(error).__name__}


def main() -> None:
    threading.Thread(target=way_out, daemon=True).start()
    HAND.unlink(missing_ok=True)
    door, window = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM), Window()
    door.bind(str(HAND))
    HAND.chmod(0o666)
    door.listen()
    door.settimeout(5)
    print("the window is ready", flush=True)
    while True:
        try:
            asking, _ = door.accept()
        except TimeoutError:
            window.state()  # cap a session even when the service disappears
            continue

        def serve(asking: socket.socket = asking) -> None:
            with asking, asking.makefile("rwb") as line, suppress(OSError, ValueError):
                line.write(json.dumps(answered(window, json.loads(line.readline()))).encode() + b"\n")

        threading.Thread(target=serve, daemon=True).start()


if __name__ == "__main__":
    main()
