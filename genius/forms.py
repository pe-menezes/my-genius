"""What is behind a request that comes from a page: what was pressed there, in the words that a person reads,
and what goes with it. The page is the one that the site itself gave, and not what the assistant says."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from email import policy
from email.parser import BytesParser
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from genius.rules import once

PRESSED, ROWS, SILENT = ("a", "button", "summary", "option"), ("tr", "li", "article"), ("script", "style")
Pairs = list[tuple[str, str]]


@dataclass(frozen=True)
class Pressed:
    title: str = ""  # of the page
    names: tuple[str, ...] = ()  # of what may have been pressed. Most of the time it is one
    where: str = ""  # the line of the page where that is


class Page(HTMLParser):
    """What there is to press: how the site calls each thing, and what a person reads on it and beside it."""

    def __init__(self, html: str) -> None:
        super().__init__()
        self.title, self.words, self.found = "", list[str](), list[dict[str, Any]]()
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
    title = ""
    for number, (at, html) in enumerate(sorted(pages, key=lambda page: page[0] != came)):
        page = Page(html)
        if number == 0:
            title = page.title
        sends = [thing for thing in page.found if thing["form"]]
        exact = [t for t in sends if names.get(t["given"].get("name", "")) == t["given"].get("value", "")]
        inside = [t for t in page.found if any(v in given for given in t["given"].values() for v in values)]
        there = [t for t in sends if at == path if t["form"] == "."] or [
            t for t in sends if leads(t["form"], path)
        ]
        for found in (exact, inside, there):
            if said := list(dict.fromkeys(filter(None, map(named, found)))):
                where = " · ".join(found[0]["row"]) if len(said) == 1 else ""
                return Pressed(page.title, tuple(said), where)
    return Pressed(title)


def leads(action: str, path: str) -> bool:
    return action != "." and path.endswith("/" + urlsplit(action).path.lstrip("./"))


def named(thing: dict[str, Any]) -> str:
    return " ".join((thing["text"].strip() or thing["said"]).split())


@dataclass(frozen=True)
class Form:
    fields: Pairs  # for finding a button and recognizing a name on a public form
    text: str  # the full submission shown to both readers


def _multipart(kind: str, body: bytes) -> Pairs:
    """Only ordinary form fields. The name of a file cannot stand in for its contents."""
    message = BytesParser(policy=policy.default).parsebytes(f"Content-Type: {kind}\r\n\r\n".encode() + body)
    if not message.is_multipart() or message.defects or message.preamble or message.epilogue:
        raise ValueError("incomplete multipart form")
    pairs = []
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if (
            not isinstance(name, str)
            or part.get_content_disposition() != "form-data"
            or part.get_filename() is not None
            or part.get_content_type() != "text/plain"
            or part.get_content_charset("utf-8") != "utf-8"
            or "Content-Transfer-Encoding" in part
            or part.defects
        ):
            raise ValueError("not a text field")
        data = part.get_payload(decode=True)
        if not isinstance(data, bytes):
            raise ValueError("unreadable field")
        pairs.append((name, data.decode()))
    return pairs


def literal(value: str, *, name: bool = False) -> str:
    """Keep a newline or a colon in a field from becoming a second field."""
    if (
        not value
        or value != value.strip()
        or not value.isprintable()
        or value[0] == '"'
        or (name and ":" in value)
    ):
        return json.dumps(value, ensure_ascii=False)
    return value


def carried(kind: str, body: bytes) -> Form:
    """Keep the order, repeated names, hidden fields and empty values. Never present a partial form."""
    if not body:
        return Form([], "")
    charset = re.search(r'(?i);\s*charset\s*=\s*"?([^";\s]+)', kind)
    if charset and charset[1].lower() not in ("utf-8", "utf8"):
        raise ValueError("unsupported character set")
    media = kind.partition(";")[0].strip().lower()
    if media == "multipart/form-data":
        pairs = _multipart(kind, body)
    else:
        text = body.decode()
        if (
            media == "application/json"
            or media.endswith("+json")
            or (not media and text.startswith(("{", "[")))
        ):
            # Look up names even in nested objects. Only the original text preserves types and grouping.
            fields: Pairs = []

            def collect(items: list[tuple[str, Any]]) -> dict[str, Any]:
                fields.extend((k, str(v)) for k, v in items if not isinstance(v, dict))
                return once(items)

            value = json.loads(text, object_pairs_hook=collect)
            if not isinstance(value, dict):
                fields.append(("", str(value)))
            return Form(fields, text)
        if media in ("text/plain", ""):
            return Form([("", text)], text)
        if media != "application/x-www-form-urlencoded" or re.search(r"%(?![a-fA-F0-9]{2})", text):
            raise ValueError("unreadable form")
        pairs = parse_qsl(text, keep_blank_values=True, strict_parsing=True, errors="strict")
    return Form(pairs, "\n".join(f"{literal(key, name=True)}: {literal(value)}" for key, value in pairs))


def words_of(html: str) -> str:
    """What a person reads in a page."""
    page = Page(html)
    return f"{page.title}\n" * bool(page.title) + "\n".join(page.words)
