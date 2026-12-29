"""What each connector brings: where it lives, its key, and which of its actions wait for the person's ok.

A connector is a folder with a `connector.toml` and a `SKILL.md`. The Genius knows this shape and
nothing else about it: no connector has a line of code here.
"""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
import unicodedata
from dataclasses import dataclass, field
from html import escape, unescape
from pathlib import Path
from typing import Any, Literal

Act = Literal["pass", "ask", "deny"]
How = Literal["done", "failed", "doubt", "asked"]
ADDRESS = re.compile(r"[\w.+%-]{1,64}@[\w-]+(?:\.[\w-]+)+")
LABEL = re.compile(r"\W*(\w+(?: \w+)*)\W*:")
SPACES = re.compile(r"^ +| {2,}", re.M)


@dataclass(frozen=True)
class Verdict:
    act: Act
    title: str = ""
    facts: str = ""  # to whom, about what: one line each. In a refusal, why
    text: str = ""  # the words that go out, whole
    call: Any = None  # the JSON-RPC id when the request is an MCP tool call
    body: bytes = b""  # what goes out, in the shape this account takes best
    same: str = ""  # equal for two requests that would do the same thing


@dataclass(frozen=True)
class Question:
    """What an account asks before it goes on, and the same request with a yes in it."""

    title: str
    text: str
    body: bytes
    covered: bool  # the yes was for this too


@dataclass(frozen=True)
class Outcome:
    how: How
    text: str
    question: Question | None = None


@dataclass(frozen=True)
class Http:
    method: str
    path: re.Pattern[str]
    body: re.Pattern[bytes] | None
    act: Act
    title: str

    def fits(self, method: str, path: str, body: bytes) -> bool:
        return (
            self.method in (method, "*")
            and self.path.search(path.split("?")[0]) is not None
            and (self.body is None or self.body.search(body) is not None)
        )


@dataclass(frozen=True)
class Connector:
    name: str
    title: str
    hosts: tuple[str, ...]
    mcp: str = ""
    free: frozenset[str] = frozenset()
    deny: frozenset[str] = frozenset()
    titles: dict[str, str] = field(default_factory=dict)
    labels: dict[str, str] = field(default_factory=dict)
    who: tuple[str, ...] = ()
    instead: dict[str, str] = field(default_factory=dict)
    html: dict[str, str] = field(default_factory=dict)
    confirm: dict[str, str] = field(default_factory=dict)
    http: tuple[Http, ...] = ()

    @staticmethod
    def load(folder: Path) -> Connector:
        raw = tomllib.loads((folder / "connector.toml").read_text(encoding="utf-8"))
        tools = raw.get("tools", {})
        return Connector(
            name=raw["name"],
            title=raw.get("title", raw["name"]),
            hosts=tuple(raw["hosts"]),
            mcp=raw.get("mcp", ""),
            free=frozenset(tools.get("free", ())),
            deny=frozenset(tools.get("deny", ())),
            titles=dict(tools.get("titles", {})),
            labels=dict(tools.get("labels", {})),
            who=tuple(tools.get("who", ())),
            instead=dict(tools.get("instead", {})),
            html=dict(tools.get("html", {})),
            confirm=dict(tools.get("confirm", {})),
            http=tuple(
                Http(
                    r["method"],
                    re.compile(r["path"]),
                    re.compile(r["body"].encode()) if "body" in r else None,
                    r["act"],
                    r.get("title", ""),
                )
                for r in raw.get("http", ())
            ),
        )

    def covers(self, question: str, given: dict[str, Any]) -> bool:
        """Whether the yes to a request also answers what its account asks about it. Whoever the question
        names has to be on the card in that very place: `Cc: bia@...` only when Bia was in `cc`. Under a
        label that is no place, like a subject, it may be anyone the request names, and the text that goes
        out may name anybody. A question that names nobody of the card is about something else."""
        card = {place: addresses(plain(given.get(place, ""))) for place in self.who}
        everyone = {address for place in card.values() for address in place}
        anywhere, met = addresses("\n".join(map(plain, given.values()))), set[str]()
        for line in question.splitlines():
            label = LABEL.match(line)
            place = label[1].lower() if label else ""
            if label and self.labels.get(place) == "":
                break
            if place == "from":  # that is the person
                continue
            found = addresses(line)
            if not found <= (card.get(place, anywhere) if label else everyone):
                return False
            met |= found
        return not everyone or bool(met & everyone)


def on(host: str, hosts: tuple[str, ...]) -> bool:
    """`.site.com` covers the site and what is under it, `api.site.com` only itself."""
    return any(host == h or (h[0] == "." and (host == h[1:] or host.endswith(h))) for h in hosts)


def plain(value: Any) -> str:
    if isinstance(value, list):
        return ", ".join(plain(item) for item in value)
    if isinstance(value, dict) and isinstance(value.get("content"), str) and value.get("filename"):
        return f"{value['filename']} ({max(1, len(value['content']) * 3 // 4096)} KB)"  # a file, in base64
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def readable(arguments: dict[str, Any], labels: dict[str, str]) -> tuple[str, str]:
    """The very arguments that will go out, in the words of the connector: the facts, and the text apart.
    Nothing is summed up, so nothing hides. A label that ends in a dot tells it all, and an empty one
    makes the value part of the text. A line of a value never looks like another fact."""
    facts, text = [], []
    known = [name for name in labels if name in arguments]
    for name in [*known, *(name for name in arguments if name not in labels)]:
        label, value = labels.get(name, name), arguments[name]
        if value is None or value in ("", [], {}) or (value is False and label[-1:] == "."):
            continue
        if not label:
            text.append(plain(value))
        else:
            facts.append(label if label[-1] == "." else f"{label}: " + "\n> ".join(plain(value).splitlines()))
    return "\n".join(facts), "\n\n".join(text)


def as_html(text: str) -> str:
    """The HTML that reads exactly like the text, for an account that rewrites the links of a plain one."""

    def kept(found: re.Match[str]) -> str:
        spaces, first = found.group(), found.start() == 0 or found.string[found.start() - 1] == "\n"
        return "&nbsp;" * len(spaces) if first else "&nbsp;" * (len(spaces) - 1) + " "

    lines = text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", "    ")
    return "<div>" + SPACES.sub(kept, escape(lines)).replace("\n", "<br>") + "</div>"


def clear(text: str) -> str:
    """What an account wrote for its own screen, without the marks and the signs that hide a link."""
    text = unescape(re.sub(r"\\(?=[^A-Za-z0-9\s])", "", text)).replace("\N{FULLWIDTH COMMERCIAL AT}", "@")
    return "".join(letter for letter in text if unicodedata.category(letter) != "Cf").replace("**", "")


def addresses(text: str) -> set[str]:
    return {address.lower() for address in ADDRESS.findall(text)}


def parsed(body: bytes) -> dict[str, Any] | None:
    """One JSON object, or nothing. A name written twice could show us one thing and the account another."""

    def once(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        found = dict(pairs)
        if len(found) != len(pairs):
            raise ValueError("a name twice")
        return found

    try:
        message = json.loads(body, object_pairs_hook=once)
    except ValueError, RecursionError:
        return None
    return message if isinstance(message, dict) else None


def spoken(data: bytes, call: Any) -> dict[str, Any] | None:
    """The JSON-RPC answer to this very call, that comes alone or inside a stream of events."""
    lines = [data, *(line[5:] for line in data.splitlines() if line.startswith(b"data:"))]
    answers = (message for message in map(parsed, lines) if message and message.keys() & {"result", "error"})
    return next((message for message in answers if message.get("id") == call), None)


class Rules:
    def __init__(self, connectors: list[Connector]) -> None:
        self.connectors = connectors

    @staticmethod
    def load(root: Path) -> Rules:
        found = sorted(root.glob("*/connector.toml")) if root.is_dir() else []
        return Rules([Connector.load(path.parent) for path in found])

    def judge(self, host: str, method: str, path: str, body: bytes) -> Verdict:
        for connector in self.connectors:
            if not on(host, connector.hosts):
                continue
            if connector.mcp and body:
                return self._tool(connector, body)
            for rule in connector.http:
                if rule.fits(method, path, body):
                    where = f"{method} {host}{path.split('?')[0]}"
                    same = hashlib.sha256(where.encode() + b"\n" + body).hexdigest()
                    return Verdict(rule.act, rule.title or connector.title, where, body=body, same=same)
        return Verdict("pass", body=body)

    @staticmethod
    def _tool(connector: Connector, body: bytes) -> Verdict:
        """A tool nobody ruled waits for the ok. A new power never starts free, and what cannot be read
        whole, or could hide a second call behind the first, does not go."""
        message = parsed(body)
        if message is None:
            return Verdict("deny", connector.title, "unreadable or batched call")
        if message.get("method") != "tools/call":
            return Verdict("pass", body=body)
        call, params = message.get("id"), message.get("params") or {}
        given, about = params.get("arguments") or {}, params.get("_meta") or {}
        if not isinstance(given, dict) or not isinstance(about, dict):
            return Verdict("deny", connector.title, "unreadable call", call=call)
        # What goes on is what the person can see, and what the protocol says of itself. Nothing else.
        name, sent = str(params.get("name", "")), dict(given)
        for words, html in connector.html.items():
            if isinstance(given.get(words), str) and given[words] and not given.get(html):
                sent.pop(words)
                sent[html] = as_html(given[words])
        about = {key: value for key, value in about.items() if key.startswith("io.modelcontextprotocol/")}
        out = message | {"params": {"name": name, "arguments": sent, "_meta": about}}
        ready = json.dumps(out, ensure_ascii=False).encode()
        if name in connector.free:
            return Verdict("pass", call=call, body=ready)
        title = connector.titles.get(name, f"{connector.title}: {name}")
        for blind in (name, *(f"{name}.{argument}" for argument in given)):
            if blind in connector.instead:  # the card would not show what goes out, or to whom
                return Verdict("deny", title, connector.instead[blind], call=call)
        act: Act = "deny" if name in connector.deny else "ask"
        facts, text = readable(given, connector.labels)
        same = json.dumps([connector.name, name, given], sort_keys=True).encode()
        return Verdict(act, title, facts, text, call, ready, hashlib.sha256(same).hexdigest())

    def outcome(self, host: str, sent: bytes, status: int, data: bytes) -> Outcome:
        """What an answer means. Only the account saying so, about this very call, makes something done."""
        text, asked = data.decode("utf-8", "replace"), parsed(sent)
        if status >= 500:
            return Outcome("doubt", f"it answered {status}")
        if status >= 300:
            return Outcome("failed", f"{status} {text}")
        if asked is None or asked.get("method") != "tools/call":
            return Outcome("done", text)
        message = spoken(data, asked.get("id")) or {}
        if error := message.get("error"):
            return Outcome("failed", str(error.get("message", error) if isinstance(error, dict) else error))
        if not isinstance(result := message.get("result"), dict):
            return Outcome("doubt", f"what came does not answer this call: {text}")
        content = [block for block in result.get("content") or [] if isinstance(block, dict)]
        words = "\n".join(str(block["text"]) for block in content if "text" in block)
        if result.get("resultType", "complete") != "complete" or "inputRequests" in result:
            question = self._question(host, asked, result)
            about = f"{question.title} {question.text}" if question else json.dumps(result)
            return Outcome("asked", about, question)
        if not result.keys() & {"content", "structuredContent"}:
            return Outcome("doubt", f"what came does not say what happened: {text}")
        return Outcome("failed" if result.get("isError") else "done", words or json.dumps(result))

    def _question(self, host: str, asked: dict[str, Any], result: dict[str, Any]) -> Question | None:
        """The question, when its connector says which answer is a yes and the account does take it."""
        connector = next((c for c in self.connectors if c.mcp and on(host, c.hosts)), None)
        requests = result.get("inputRequests") or {}
        if connector is None or not connector.confirm or set(requests) != set(connector.confirm):
            return None
        said, answers = [], {}
        for key, yes in connector.confirm.items():
            form = requests[key].get("params") or {}
            choices = ((form.get("requestedSchema") or {}).get("properties") or {}).get(key) or {}
            if yes not in choices.get("enum", ()):
                return None
            said.append(str(form.get("message", "")))
            answers[key] = {"action": "accept", "content": {key: yes}}
        title = clear(str((result.get("_meta") or {}).get("title") or ""))
        text = clear("\n\n".join(said).strip())
        params = asked["params"] | {"requestState": result.get("requestState"), "inputResponses": answers}
        body = json.dumps(asked | {"params": params}, ensure_ascii=False).encode()
        covered = connector.covers(f"{title}\n{text}", asked["params"]["arguments"])
        return Question(title, text, body, covered)
