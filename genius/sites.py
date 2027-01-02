"""The sites, that are no account with a connector of its own.

Where the person is signed in, what the site knows them by is as good as a key, so it is kept like one: the
assistant's browser has a fake of it, that the door makes good on the way to that very site. Looking is free.
What is not a look goes first to the reviewer, another model in a place of its own, that sees this one request
and what was pressed for it, and nothing else. So does, anywhere, what says who the person is. What acts for
them waits for their yes, and paying is theirs to do.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from base64 import urlsafe_b64decode
from collections import deque
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, unquote_plus, urlsplit

from publicsuffixlist import PublicSuffixList

from genius.forms import carried, pressed, words_of
from genius.http import fields
from genius.keys import JWT, Keys, typed
from genius.rules import ADDRESS, Outcome, Verdict, on
from genius.telegram import card_parts

LOG = logging.getLogger("sites")
SUFFIXES = PublicSuffixList()  # the public list, that comes with the package and needs no network
SHAPE = {"name", "value", "domain", "path", "expires", "httpOnly", "secure", "sameSite"}
# What opens an account when only the page keeps it: by its name, by its shape, or inside something bigger.
NAMED = re.compile(r"(?i)(sess|auth|token|jwt|bearer|sid$)")
PRIVATE = re.compile(r"(?i)(password|passwd|token|csrf|xsrf|authorization|api[_-]?key|client[_-]?secret)$")
PASSWORD = "[password kept by the service]"
WHOLE = re.compile(r"[\w.+/=~|%:-]{16,}")
INSIDE = re.compile(
    r'(?i)("(?:[\w-]*(?:access|refresh|id|auth|bearer|session)[_-]?token|jwt|session[_-]?id)"\s*:\s*")'
    r'([\w.+/=~|%:-]{16,})(")'
)
KEPT = 60  # tokens of one site, that changes them all the time
WAIT = 60  # seconds for the reviewer
HAND_OVER = (
    "This submission cannot be shown in full. Nothing was sent. Leave it ready, save the browser state "
    "and hand it to the person with `browser_to_them`."
)
PAY = (
    "Paying is theirs to do, and never yours. Leave it ready, save the state of your browser and hand it to "
    "them with `browser_to_them`"
)
UNSEEN = "Whoever checks what goes to a site in their name did not answer, so nothing was sent"


def site_of(host: str) -> str:
    """`light.com.br` for `agencia.light.com.br`: where one sign in holds."""
    host = host.lower().strip(".")
    return SUFFIXES.privatesuffix(host) or host


def is_site(name: str) -> bool:
    """Of one owner, and not where many have theirs, like `com.br`, nor only a part of one."""
    return site_of(f"any.{name}") == name


def ends(token: str) -> float:
    """When a token that says so stops being good."""
    said = token.split(".")[1]
    try:
        return float(json.loads(urlsafe_b64decode(said + "=" * (-len(said) % 4))).get("exp") or 0)
    except AttributeError, TypeError, ValueError:
        return 0.0


def kind_of(head: dict[bytes, bytes]) -> str:
    return head.get(b"content-type", b"").decode("latin1")  # a multipart boundary is case-sensitive


class Sites:
    def __init__(
        self, keys: Keys, shared: Path, reviewer: Path, words: dict[str, str], name: str = ""
    ) -> None:
        self.keys, self.folder, self.reviewer, self.words = keys, shared / "sites", reviewer, words
        names = "|".join(re.escape(one) for one in name.split() if len(one) > 2)
        self.name = re.compile(rf"(?i)\b(?:{names})\b") if names else None
        self.pages: dict[str, deque[tuple[str, str]]] = {}  # the last ones of each site: their path, and all
        self.passed: dict[str, str] = {}  # the last exact request allowed at each site
        self.changed: Callable[[str], None] | None = None
        self.folder.mkdir(parents=True, exist_ok=True)

    def _reset(self, site: str) -> None:
        self.pages.pop(site, None)
        self.passed.pop(site, None)
        if self.changed:
            self.changed(site)

    def knows(self, host: str) -> str:
        """The site where they are signed in that this address is of, or nothing."""
        ours = (key for key in self.keys.all if key.name.startswith("site ") and on(host, key.hosts))
        return next((key.name.split(" ")[1] for key in ours), "")

    def about_them(self, host: str, path: str, given: dict[bytes, bytes], body: bytes) -> bool:
        """Whether what goes to a stranger says who they are: an address of somebody, or their name. It is how
        a form that anyone may fill in is told from what a page sends by itself all the time."""
        if any(on(host, key.hosts) for key in self.keys.all):  # like the model
            return False
        try:
            said = " ".join(value for _, value in carried(kind_of(given), body).fields)
        except ValueError, RecursionError:
            said = unquote_plus(body.decode("utf-8", "replace"))
        said += " " + unquote_plus(path.partition("?")[2])
        return bool(ADDRESS.search(said) or (self.name and self.name.search(said)))

    # What a site gave
    def meet(self, site: str, state: dict[str, Any]) -> str:
        """They signed in, in a browser of their own. This is what the assistant's browser gets of it, in the
        shape that Playwright loads, and where it is for the assistant."""
        self._reset(site)
        cookies = [cookie for cookie in state["cookies"] if site_of(cookie["domain"]) == site]
        kept = [
            {name: value for name, value in cookie.items() if name in SHAPE}
            | {"value": self._cookie(site, cookie), "sameSite": cookie.get("sameSite") or "Lax"}
            for cookie in cookies
        ]
        origins = [
            origin
            | {"localStorage": [item | {"value": self._item(site, item)} for item in origin["localStorage"]]}
            for origin in state["origins"]
            if site_of(urlsplit(origin["origin"]).hostname or "") == site
        ]
        state = {"cookies": kept, "origins": origins}
        (self.folder / f"{site}.json").write_text(json.dumps(state), encoding="utf-8")
        return f"/shared/sites/{site}.json"

    def login(self, site: str, user: str, password: str) -> None:
        """A password that they gave, for the assistant to sign in by itself. It types a fake one."""
        self._reset(site)
        fake = self.keys.put(f"site {site} password", (f".{site}",), password)
        about = f"user: {user}\npassword: {fake}\n"
        (self.folder / f"{site}.login").write_text(about, encoding="utf-8")

    def leave(self, site: str) -> None:
        self._reset(site)
        self.keys.drop(f"site {site}")
        for kind in ("json", "login"):
            (self.folder / f"{site}.{kind}").unlink(missing_ok=True)

    def ways(self, cookie: str, password: str) -> list[tuple[str, str]]:
        """Each site, and how the assistant goes in."""
        ways = {".json": cookie, ".login": password}
        return [
            (path.stem, ways[path.suffix]) for path in sorted(self.folder.iterdir()) if path.suffix in ways
        ]

    def last(self) -> str:
        """The one that they gave last, for the page to say it to them."""
        given = sorted(self.folder.glob("*.json"), key=lambda path: path.stat().st_mtime_ns)
        return given[-1].stem if given else ""

    def retire(self) -> None:
        """An older rule could take for one site the sites of many, and what opened one was good for all. They
        sign in again."""
        kept = {key.name.split(" ")[1] for key in self.keys.all if key.name.startswith("site ")}
        for site in kept | {site for site, _ in self.ways("", "")}:
            if not is_site(site):
                self.leave(site)

    def open(self, state: dict[str, Any]) -> dict[str, Any]:
        """The state of the assistant's browser, made good for the browser of the person."""

        def good(host: str, value: str) -> str:
            for key in self.keys.all:
                if key.name.startswith("site ") and key.fake in value and on(host.lstrip("."), key.hosts):
                    value = value.replace(key.fake, key.real)
            return value

        return {
            "cookies": [c | {"value": good(c["domain"], c["value"])} for c in state.get("cookies", ())],
            "origins": [
                {
                    "origin": origin["origin"],
                    "localStorage": [
                        item | {"value": good(urlsplit(origin["origin"]).hostname or "", item["value"])}
                        for item in origin.get("localStorage", ())
                    ],
                }
                for origin in state.get("origins", ())
            ],
        }

    def _cookie(self, site: str, cookie: dict[str, Any]) -> str:
        """One that no page can read opens the account. The others, by what they look like."""
        name, value, domain = str(cookie["name"]), str(cookie["value"]), str(cookie["domain"])
        closed = cookie.get("httpOnly") and len(value) > 9
        if closed or (NAMED.search(name) and WHOLE.fullmatch(value) and not JWT.search(value)):
            return self.keys.put(f"site {site} {domain}{cookie.get('path') or '/'} {name}", (domain,), value)
        return self._inside(site, value)

    def _item(self, site: str, item: dict[str, str]) -> str:
        name, value = item["name"], item["value"]
        if NAMED.search(name) and WHOLE.fullmatch(value) and not JWT.search(value):
            return self._token(site, value)
        return self._inside(site, value)

    def _inside(self, site: str, text: str) -> str:
        text = JWT.sub(lambda found: self._token(site, found[0]), text)
        return INSIDE.sub(lambda found: found[1] + self._token(site, found[2]) + found[3], text)

    def _token(self, site: str, real: str) -> str:
        if ours := next((key for key in self.keys.all if real in (key.real, key.fake)), None):
            return ours.fake
        begins, now = f"site {site} token ", time.time()
        old = [key.name for key in self.keys.all if key.name.startswith(begins)]
        gone = [key.name for key in self.keys.all if key.name.startswith(begins) and 0 < key.until < now]
        for name in {*gone, *old[:-KEPT]}:
            self.keys.drop(name)
        mark = hashlib.sha256(real.encode()).hexdigest()[:12]
        until = ends(real) if JWT.fullmatch(real) else 0
        return self.keys.put(begins + mark, (f".{site}",), real, until=until)

    def hide(self, site: str, host: str, path: str, top: bytes, data: bytes) -> tuple[bytes, bytes]:
        """An answer of the site, for the assistant's computer. The page is kept for a while, to know later
        what was pressed on it."""
        kind, data = fields(top).get(b"content-type", b"").lower(), self.keys.hide(data)
        top = self.jar(site, host, top)
        data = self.keys.hide(data)
        if b"html" in kind or b"json" in kind:
            data = self._inside(site, data.decode("latin1")).encode("latin1")
        if b"html" in kind:
            pages = self.pages.setdefault(site, deque(maxlen=6))
            pages.appendleft((path.split("?")[0], data.decode("utf-8", "replace")))
        return top, data

    def jar(self, site: str, host: str, top: bytes) -> bytes:
        """A site gives a new value to its cookies now and then. It stays here, and the fake is the same."""
        lines = top.split(b"\r\n")
        for at, line in enumerate(lines):
            if not line.lower().startswith(b"set-cookie:"):
                continue
            pair, *about = line.split(b":", 1)[1].decode("latin1").split(";")
            name, _, value = pair.strip().partition("=")
            attributes = {
                k.strip().lower(): v.strip() for k, _, v in (attribute.partition("=") for attribute in about)
            }
            domain = f".{attributes['domain'].lstrip('.')}" if attributes.get("domain") else host
            if site_of(domain) != site:
                continue
            path = attributes.get("path") or "/"
            old = self.keys.named(f"site {site} {domain}{path} {name}")
            gone = not value or attributes.get("max-age") == "0"
            if old and (gone or old.real != value):
                # The browser can keep its fake, but a yes must not travel with it to a new session.
                self._reset(site)
            if gone:
                if old:
                    self.keys.drop(old.name)
                value = ""
            elif old:
                value = old.fake if old.real == value else self.keys.put(old.name, old.hosts, value)
            else:
                cookie = {"name": name, "value": value, "domain": domain, "path": path}
                value = self._cookie(site, cookie | {"httpOnly": "httponly" in attributes})
            lines[at] = ("Set-Cookie: " + ";".join([f"{name}={value}", *about])).encode("latin1")
        return b"\r\n".join(lines)

    # What goes to it
    async def look(
        self, verdict: Verdict, method: str, url: str, head: bytes, session: str | None
    ) -> Verdict:
        """The reviewer and the person see the same destination and the same complete submission."""
        address, headers = urlsplit(url), fields(head)
        host = address.hostname or ""
        site, inside = site_of(host), "signed in" if self.knows(host) else "not signed in"
        kind = kind_of(headers)
        try:
            if headers.get(b"content-encoding", b"identity").lower() != b"identity":
                raise ValueError("encoded body")
            password = self.keys.named(f"site {site} password")
            body = typed(head, verdict.body, password.fake, PASSWORD) if password else verdict.body
            form = carried(kind, body)
            query = parse_qsl(address.query, keep_blank_values=True, errors="strict")
            if any(PRIVATE.search(k) and v and v != PASSWORD for k, v in (*form.fields, *query)):
                raise ValueError("private field")
            came = urlsplit(headers.get(b"referer", b"").decode("latin1"))
            done = pressed(self.pages.get(site, ()), address.path, came.path, form.fields)
            title = self.words["form"].format(site=site)
            context = {"pressed": ", ".join(done.names), "where": done.where, "page": done.title}
            facts = "\n".join(f"{self.words[name]}: {value}" for name, value in context.items() if value)
            request = [f"{method} {url}", kind.partition(";")[0]]
            text = "\n".join(line for line in (*request, form.text) if line)
            card_parts(title, facts, text)  # no review of a request the person could not see
        except ValueError, RecursionError:
            return replace(verdict, act="deny", title=site, facts=HAND_OVER)

        where = f"the page “{done.title}” {came.path}" if came.path else "a program"
        what = ", ".join(f"“{name}”" for name in done.names) or "not known"
        lines = [f"Site: {site}, where the person is {inside}", f"It comes from {where}"]
        lines += [f"Possible controls on the page: {what}", f"Beside it: {done.where}"]
        about = "\n".join([*lines, "Request:", text])
        for key in self.keys.all:
            if key.fake in about or (key.distinctive and key.real in about):
                return replace(verdict, act="deny", title=site, facts=HAND_OVER)
        # Include the exact wire data in the comparison. Cookies and headers stay out of the review.
        same = hashlib.sha256(json.dumps([session, about]).encode() + head + verdict.body).hexdigest()
        if self.passed.get(site) == same:
            return verdict
        self.passed.pop(site, None)
        try:
            said = await self._ask(about)
        except (OSError, ValueError) as error:
            LOG.warning("the reviewer: %s", type(error).__name__)
            return replace(verdict, act="deny", title=site, facts=UNSEEN)
        LOG.info("site review: %s %s", method, said)
        if said == "pass":
            self.passed[site] = same
            return verdict
        if said == "pay":
            return replace(verdict, act="deny", title=site, facts=PAY)
        if body != verdict.body:
            return replace(verdict, act="deny", title=site, facts=HAND_OVER)
        return replace(verdict, act="ask", title=title, facts=facts, text=text, same=same)

    def outcome(self, status: int, headers: dict[bytes, bytes], data: bytes) -> Outcome:
        """What a site answered to something that went with a yes. It says it to a person, in a page, and a
        page that says no comes as well as one that says yes. So this is never the proof: who asked reads
        it, and looks."""
        text, kind = data.decode("utf-8", "replace"), headers.get(b"content-type", b"")
        text = words_of(text) if b"html" in kind else text if b"json" in kind or b"text" in kind else ""
        if 300 <= status < 400:
            text = f"and went on to {headers.get(b'location', b'').decode('latin1')}"
        return Outcome("failed" if 400 <= status < 500 else "doubt", f"it answered {status} {text}".strip())

    async def _ask(self, about: str) -> str:
        async with asyncio.timeout(WAIT):
            reader, writer = await asyncio.open_unix_connection(self.reviewer)
            try:
                writer.write(json.dumps({"about": about}).encode() + b"\n")
                await writer.drain()
                said: dict[str, str] = json.loads(await reader.readline())
            finally:
                writer.close()
        if not isinstance(said, dict) or said.get("says") not in ("pass", "ask", "pay"):
            raise ValueError("unreadable review")
        return said["says"]
