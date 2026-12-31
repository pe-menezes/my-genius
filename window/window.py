"""The browser in the person's hand. It runs in a container of its own, with no network.

It waits at one socket file for the service, which says `open` (at which page, of what size and from what
state), `close` and `state`. Open, it is a screen that the service carries to the page the person sees on
their phone, with a plain Chromium in it: nothing drives it while they use it. When they are done, what the
sites gave it to know them by goes to the service, and to nobody else, and the browser ends.
"""

from __future__ import annotations

import glob
import json
import os
import socket
import struct
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

from playwright.sync_api import BrowserContext, sync_playwright

DOOR, PROFILE = Path(os.environ.get("WINDOW_DOOR", "/door")), Path("/profile")
HAND, SCREEN, OUT = DOOR / "hand.sock", DOOR / "screen.sock", DOOR / "out.sock"
DISPLAY, X_FOLDER, KEYBOARD, PORT, ASK = ":1", "/tmp/.X11-unix", "/tmp/keyboard.xkb", 18771, 18772
BROWSER = "/opt/browsers/chromium-*/chrome-linux*/chrome"
PATIENCE, LONGEST = 30, 3600  # seconds: to open, and of a whole session
# A download would die with the window.
PREFERENCES = {"download_restrictions": 3, "plugins": {"always_open_pdf_externally": False}}
PREFERENCES |= {"credentials_enable_service": False}
OPTIONS = (
    "--no-first-run",
    "--no-default-browser-check",
    "--password-store=basic",
    f"--user-data-dir={PROFILE}",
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


def exactly(stream: socket.socket, size: int) -> bytes:
    data = b""
    while len(data) < size:
        if not (chunk := stream.recv(size - len(data))):
            raise OSError("the screen closed")
        data += chunk
    return data


def holds(name: bytes) -> bool:
    """Whether the screen has this property: the window manager is there, or a window is."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as x:
        x.settimeout(2)
        try:
            x.connect(f"{X_FOLDER}/X{DISPLAY[1:]}")
        except OSError:
            return False
        x.sendall(struct.pack("<BxHHHHxx", 0x6C, 11, 0, 0, 0))
        head = exactly(x, 8)
        setup = exactly(x, struct.unpack_from("<H", head, 6)[0] * 4)
        if head[0] != 1:
            return False
        vendor, formats = struct.unpack_from("<H", setup, 16)[0], setup[21]
        (root,) = struct.unpack_from("<I", setup, 32 + (vendor + 3) // 4 * 4 + 8 * formats)
        padded = name + bytes(-len(name) % 4)
        x.sendall(struct.pack("<BBHHxx", 16, 1, 2 + len(padded) // 4, len(name)) + padded)
        reply = exactly(x, 32)
        (atom,) = struct.unpack_from("<I", reply, 8)
        if reply[0] != 1 or atom == 0:
            return False
        x.sendall(struct.pack("<BBHIIIII", 20, 0, 6, root, atom, 0, 0, 1))
        kind, _, length = struct.unpack_from("<III", exactly(x, 32), 8)
        return bool(kind) and int(length) == 1


@contextmanager
def asking() -> Iterator[BrowserContext]:
    """The browser that is open, for a moment."""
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


def given(context: BrowserContext) -> dict[str, Any]:
    """What the sites know them by, and where they stopped."""
    items = "Object.entries(localStorage).map(([name, value]) => ({name, value}))"
    kept = f"({{origin: location.origin, localStorage: {items}}})"
    origins = {}
    for frame in (frame for page in context.pages for frame in page.frames):
        with suppress(Exception):  # a frame that keeps nothing, or that is not of a site
            if (found := frame.evaluate(kept))["localStorage"]:
                origins[found["origin"]] = found
    urls = [page.url for page in context.pages]
    return {"cookies": context.cookies(), "origins": list(origins.values()), "urls": urls}


class Window:
    def __init__(self) -> None:
        self.running: list[subprocess.Popen[bytes]] = []
        self.until = 0.0
        self.turn = threading.RLock()

    def state(self) -> str:
        if self.running and (time.time() > self.until or any(one.poll() is not None for one in self.running)):
            self.end()  # the last tab was closed, nobody came, or it was too long
        return "open" if self.running else "closed"

    def open(self, url: str, size: str, zone: str, state: dict[str, Any], language: str) -> None:
        with self.turn:
            self.end()
            os.makedirs(X_FOLDER, exist_ok=True)
            for old in (SCREEN, Path(f"{X_FOLDER}/X{DISPLAY[1:]}"), Path(f"/tmp/.X{DISPLAY[1:]}-lock")):
                old.unlink(missing_ok=True)
            env = os.environ | {"DISPLAY": DISPLAY, "TZ": zone, "LANGUAGE": language.replace("-", "_")}
            self._start(screen(size), env)
            self._until(lambda: SCREEN.exists() and Path(f"{X_FOLDER}/X{DISPLAY[1:]}").exists())
            Path(KEYBOARD).write_text(keymap(), encoding="ascii")
            nowhere = subprocess.DEVNULL
            keys = ["xkbcomp", "-w", "0", KEYBOARD, DISPLAY]
            subprocess.run(keys, env=env, check=True, timeout=20, stdout=nowhere, stderr=nowhere)
            self._start(["matchbox-window-manager", "-use_titlebar", "no"], env)
            self._until(lambda: holds(b"_NET_SUPPORTING_WM_CHECK"))
            kept = PROFILE / "Default/Preferences"
            kept.parent.mkdir(parents=True, exist_ok=True)
            before = json.loads(kept.read_text()) if kept.exists() else {}
            kept.write_text(json.dumps(before | PREFERENCES))
            for lock in PROFILE.glob("Singleton*"):  # of a window that fell
                lock.unlink(missing_ok=True)
            going_on = bool(state.get("cookies") or state.get("origins"))
            self._start([chromium(), *OPTIONS, f"--lang={language}", "about:blank" if going_on else url], env)
            self._until(lambda: holds(b"_NET_CLIENT_LIST"))
            if going_on:
                with asking() as context:
                    put(context, state, url)
            self.until = time.time() + LONGEST

    def _start(self, command: list[str], env: dict[str, str]) -> None:
        nowhere = subprocess.DEVNULL
        self.running.append(subprocess.Popen(command, env=env, stdin=nowhere, stdout=nowhere, stderr=nowhere))

    def _until(self, ready: Callable[[], bool]) -> None:
        end = time.time() + PATIENCE
        while not ready():
            if time.time() > end or any(one.poll() is not None for one in self.running):
                self.end()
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

    def close(self) -> dict[str, Any]:
        """They are done."""
        with self.turn:
            try:
                if self.state() == "closed":
                    return {}
                with asking() as context:
                    return given(context)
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
            )
            return {"ok": True}
        if asked["do"] == "close":
            return {"ok": True, "left": window.close()}
        return {"ok": True, "state": window.state()}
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
    print("the window is ready", flush=True)
    while True:
        asking, _ = door.accept()

        def serve(asking: socket.socket = asking) -> None:
            with asking, asking.makefile("rwb") as line, suppress(OSError, ValueError):
                line.write(json.dumps(answered(window, json.loads(line.readline()))).encode() + b"\n")

        threading.Thread(target=serve, daemon=True).start()


if __name__ == "__main__":
    main()
