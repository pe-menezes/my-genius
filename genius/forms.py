"""What is behind a request that comes from a page: what was pressed there, in the words that a person reads,
and what goes with it. The page is the one that the site itself gave, and not what the assistant says."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from genius.rules import plain

PRESSED, ROWS, SILENT = ("a", "button", "summary", "option"), ("tr", "li", "article"), ("script", "style")
LONG = 160  # letters of one value
Pairs = list[tuple[str, str]]


@dataclass(frozen=True)
class Pressed:
    title: str = ""  # of the page
    names: tuple[str, ...] = ()  # of what may have been pressed. Most of the time it is one
    where: str = ""  # the line of the page where that is
    known: frozenset[tuple[str, str]] = field(default_factory=frozenset)  # what the page sends by itself


class Page(HTMLParser):
    """What there is to press: how the site calls each thing, and what a person reads on it and beside it."""

    def __init__(self, html: str) -> None:
        super().__init__()
        self.title, self.words, self.found = "", list[str](), list[dict[str, Any]]()
        self.kept = set[tuple[str, str]]()  # the fields that nobody sees
        self._open: list[tuple[str, dict[str, Any]]] = []
        self._rows: list[tuple[str, list[str]]] = []
        self._form, self._silent = "", 0
        self.feed(html)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = {name: value or "" for name, value in attrs}
        self._silent += tag in SILENT
        if tag == "form":
            self._form = given.get("action") or "."  # to the page itself
        elif tag in ROWS:
            if self._rows and self._rows[-1][0] == tag:  # one that did not say where it ends
                self._rows.pop()
            self._rows.append((tag, []))
        elif tag == "title":
            self._open.append((tag, {"text": ""}))
        elif tag == "img" and self._open and given.get("alt"):
            self._open[-1][1]["text"] += f" {given['alt']}"
        kind = given.get("type", "") if tag == "input" else ""
        if kind == "hidden":
            self.kept.add((given.get("name", ""), given.get("value", "")))
        press = kind in ("submit", "button", "image")
        if press or tag in PRESSED or "onclick" in given or given.get("role") == "button":
            said = next((given[n] for n in ("aria-label", "title", "alt") if given.get(n)), "")
            sends = press or (tag == "button" and given.get("type", "submit") == "submit")
            thing = {"given": given, "said": given.get("value", said) if press else said, "text": ""}
            thing |= {"form": self._form if sends else "", "row": self._rows[-1][1] if self._rows else []}
            self.found.append(thing)
            if tag != "input":
                self._open.append((tag, thing))

    def handle_endtag(self, tag: str) -> None:
        self._silent -= tag in SILENT and self._silent > 0
        if tag == "form":
            self._form = ""
        elif tag in ROWS and self._rows and self._rows[-1][0] == tag:
            self._rows.pop()
        if tag in (name for name, _ in self._open):
            while self._open:
                name, thing = self._open.pop()
                if name == "title":
                    self.title = " ".join(thing["text"].split())
                if name == tag:
                    break

    def handle_data(self, data: str) -> None:
        for _, thing in self._open:
            thing["text"] += data
        if not self._silent and (words := " ".join(data.split())):
            self.words.append(words)
            if self._rows and not self._open:
                self._rows[-1][1].append(words)


def pressed(pages: Iterable[tuple[str, str]], path: str, came: str, pairs: Pairs) -> Pressed:
    """What the person would have pressed for this request, on one of the last pages that they were given."""
    names, values = dict(pairs), {value for _, value in pairs if 3 < len(value) < 300}
    title, known = "", frozenset[tuple[str, str]]()
    for number, (at, html) in enumerate(sorted(pages, key=lambda page: page[0] != came)):
        page = Page(html)
        if number == 0:
            title, known = page.title, frozenset(page.kept)
        sends = [thing for thing in page.found if thing["form"]]
        exact = [t for t in sends if names.get(t["given"].get("name", "")) == t["given"].get("value", "")]
        inside = [t for t in page.found if any(v in given for given in t["given"].values() for v in values)]
        there = [t for t in sends if at == path if t["form"] == "."] or [
            t for t in sends if leads(t["form"], path)
        ]
        for found in (exact, inside, there):
            if said := list(dict.fromkeys(filter(None, map(named, found)))):
                all_given = [given for thing in found for given in thing["given"].values()]
                by = {(n, v) for n, v in pairs if len(v) > 3 and any(v in given for given in all_given)}
                where = " · ".join(found[0]["row"])[:200] if len(said) == 1 else ""
                return Pressed(page.title, tuple(said[:3]), where, frozenset(page.kept | by))
    return Pressed(title, known=known)


def leads(action: str, path: str) -> bool:
    return action != "." and path.endswith("/" + urlsplit(action).path.lstrip("./"))


def named(thing: dict[str, Any]) -> str:
    return " ".join((thing["text"].strip() or thing["said"]).split())[:80]


def carried(kind: str, body: bytes) -> Pairs:
    """What a request carries, name by name."""
    text = body.decode("utf-8", "replace")
    if "multipart" in kind:
        parts = re.split(r"(?:^|\r?\n)--[^\r\n]+(?:\r?\n|$)", text)
        read = [re.match(r'(?is).*?\bname="([^"]*)"(.*?)\r?\n\r?\n(.*)', part) for part in parts]
        return [(part[1], "(a file)" if "filename=" in part[2] else part[3]) for part in read if part]
    try:
        found = json.loads(text)
    except ValueError:
        pairs = parse_qsl(text, keep_blank_values=True) if "=" in text[:4000] else []
        return pairs if len(pairs) > 1 or "urlencoded" in kind else [("", text)] if text else []
    out: Pairs = []

    def walk(name: str, value: Any) -> None:
        if isinstance(value, dict):
            for key, inner in value.items():
                walk(f"{name}.{key}".strip("."), inner)
        elif isinstance(value, list) and any(isinstance(inner, dict | list) for inner in value):
            for inner in value:
                walk(name, inner)
        else:
            out.append((name, plain(value)))

    walk("", found)
    return out


def listed(pairs: Pairs, room: int) -> list[str]:
    lines = list[str]()
    for name, value in pairs:
        value = value if len(value) <= LONG else f"{value[:40]}… ({len(value)})"
        name = name if len(name) <= 60 else f"…{name[-59:]}"  # the end is what tells one from the other
        line = f"{name}: {value}" if name else value
        if (room := room - len(line)) < 0:
            return [*lines, f"… ({len(pairs) - len(lines)})"]
        lines.append(line)
    return lines


def words_of(html: str) -> str:
    """What a person reads in a page."""
    page = Page(html)
    return f"{page.title}\n" * bool(page.title) + "\n".join(page.words)
