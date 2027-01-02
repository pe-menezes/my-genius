"""What each connector brings: where it lives, its key, and which of its actions wait for the person's ok.

A connector is a folder. `connector.toml` says it with lists, `connector.py`, when lists are not enough,
says what a call is about, `words/` has what the person reads, in each language, and `SKILL.md` teaches how
to use the account. The Genius knows this shape and nothing else: no connector has a line of code here.
"""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
import unicodedata
from base64 import b64decode
from collections.abc import Awaitable, Callable
from copy import deepcopy
from dataclasses import dataclass, field, replace
from html import escape, unescape
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from typing import Any, Literal, TypedDict, cast
from urllib.parse import urlsplit

from publicsuffixlist import PublicSuffixList

Act = Literal["pass", "ask", "deny"]
How = Literal["done", "failed", "doubt", "asked"]
# How the code of a connector looks at its own account: a tool of it, or `GET /path`, and what comes back.
Read = Callable[[str, dict[str, Any]], Awaitable[Any]]
LOOKS, PERSON = ("GET", "HEAD", "OPTIONS"), ("email", "displayName")
UNREADABLE = "What this is about could not be read ({why}), so they could not be asked. Nothing was done."
ADDRESS = re.compile(r"[\w.+%-]{1,64}@[\w-]+(?:\.[\w-]+)+")
LABEL = re.compile(r"\W*(\w+(?: \w+)*)\W*:")
SPACES = re.compile(r"^ +| {2,}", re.M)


class ReadError(OSError):
    """A completed account read. A network error carries no such status."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


class Finding(TypedDict, total=False):
    """What a connector can add to the service's decision."""

    act: Act
    why: str
    title: str
    show: dict[str, str]
    also: str
    warn: str
    names: str
    read: bool


def finding(value: object) -> Finding:
    if value is None:
        return {}
    if not isinstance(value, dict) or value.keys() - Finding.__annotations__.keys():
        raise ValueError("invalid connector result")
    if value.get("act", "ask") not in ("ask", "deny", "pass") or not isinstance(
        value.get("read", False), bool
    ):
        raise ValueError("invalid decision")
    shown = value.get("show", {})
    if not isinstance(shown, dict) or any(
        not isinstance(part, str) for pair in shown.items() for part in pair
    ):
        raise ValueError("invalid card fields")
    if any(not isinstance(v, str) for k, v in value.items() if k not in ("show", "read")):
        raise ValueError("invalid description")
    return cast(Finding, value)


@dataclass(frozen=True)
class Verdict:
    act: Act
    title: str = ""
    facts: str = ""  # to whom, about what: one line each. In a refusal, why
    text: str = ""  # the words that go out, whole
    call: Any = None  # the JSON-RPC id when the request is an MCP tool call
    body: bytes = b""  # what goes out, in the shape this account takes best
    same: str = ""  # equal for two requests that would do the same thing
    connector: Connector | None = None
    tool: str = ""  # its name, or `PUT /path`
    given: dict[str, Any] = field(default_factory=dict)
    seen: dict[str, str] = field(default_factory=dict)  # what the account says of the ids in it
    also: str = ""  # what they should know before they say yes, as it is now
    warn: str = ""  # what the assistant should know before it goes
    names: str = ""  # who is in what it is about, when it reaches nobody: the account may name them
    conditional: bool = False  # only these rules let the connector establish an exception
    read: bool = False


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
    done: re.Pattern[bytes] | None  # what an answer has to say for it to be done
    refused: re.Pattern[bytes] | None  # in an answer that looks fine, what says that it was not

    conditional: bool = False
    read: bool = False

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
    ask: frozenset[str] = frozenset()
    conditional: frozenset[str] = frozenset()
    titles: dict[str, str] = field(default_factory=dict)
    labels: dict[str, str] = field(default_factory=dict)
    who: tuple[str, ...] = ()
    instead: dict[str, str] = field(default_factory=dict)
    html: dict[str, str] = field(default_factory=dict)
    confirm: dict[str, str] = field(default_factory=dict)
    places: dict[str, str] = field(
        default_factory=dict
    )  # how its question calls who gets it, when not the same
    together: frozenset[str] = frozenset()  # twenty of these at once are one card
    http: tuple[Http, ...] = ()
    writes: Act = "ask"  # what is not a look, that no line above names, and that its key would open
    env: str = ""  # where the programs of the computer look for the key
    words: dict[str, str] = field(default_factory=dict)
    program: tuple[str, ...] = ()  # the one that speaks to the account, when nothing else does
    stays: tuple[str, ...] = ()  # the words that keep it listening
    link: dict[str, Any] = field(default_factory=dict)  # how the person links it
    code: Any = None  # connector.py
    skill: Path | None = None

    @staticmethod
    def load(folder: Path, language: str = "pt-BR") -> Connector:
        raw = tomllib.loads((folder / "connector.toml").read_text(encoding="utf-8"))
        tools, skill, words = raw.get("tools", {}), folder / "SKILL.md", folder / "words" / f"{language}.toml"
        said = tomllib.loads(words.read_text(encoding="utf-8")) if words.is_file() else {}
        titles = tools.get("titles", {}) | said.get("titles", {})
        if raw.get("writes", "ask") not in ("pass", "ask", "deny"):
            raise ValueError("invalid default write policy")
        for rule in raw.get("http", ()):
            if rule.get("act") not in ("deny", "pass", "ask"):
                raise ValueError("invalid HTTP policy")
            for flag, act in (("conditional", "ask"), ("read", "pass")):
                enabled = rule.get(flag, False)
                if not isinstance(enabled, bool) or (enabled and rule["act"] != act):
                    raise ValueError(f"invalid HTTP {flag} policy")
        for policy in ("free", "deny", "ask", "conditional", "together"):
            names = tools.get(policy, [])
            if not isinstance(names, list) or not all(isinstance(name, str) and name for name in names):
                raise ValueError(f"invalid tools.{policy} policy")
        return Connector(
            name=raw["name"],
            title=said.get("title") or raw.get("title", raw["name"]),
            hosts=tuple(raw["hosts"]),
            mcp=raw.get("mcp", ""),
            free=frozenset(tools.get("free", ())),
            deny=frozenset(tools.get("deny", ())),
            ask=frozenset(tools.get("ask", ())),
            conditional=frozenset(tools.get("conditional", ())),
            titles=titles,
            labels=tools.get("labels", {}) | said.get("labels", {}),
            who=tuple(tools.get("who", ())),
            instead=dict(tools.get("instead", {})),
            html=dict(tools.get("html", {})),
            confirm=dict(tools.get("confirm", {})),
            places=dict(tools.get("places", {})),
            together=frozenset(tools.get("together", ())),
            http=tuple(
                Http(
                    r["method"],
                    re.compile(r["path"]),
                    re.compile(r["body"].encode()) if "body" in r else None,
                    r["act"],
                    titles.get(r.get("title", ""), r.get("title", "")),
                    done=re.compile(r["done"].encode()) if "done" in r else None,
                    refused=re.compile(r["refused"].encode()) if "refused" in r else None,
                    conditional=r.get("conditional", False),
                    read=r.get("read", False),
                )
                for r in raw.get("http", ())
            ),
            writes=raw.get("writes", "ask"),
            env=raw.get("env", ""),
            words=titles | raw.get("words", {}) | said.get("words", {}),
            program=tuple(raw.get("program", {}).get("line", ())),
            stays=tuple(raw.get("program", {}).get("stays", ())),
            link=raw.get("link", {}),
            code=program(folder / "connector.py"),
            skill=skill if skill.is_file() else None,
        )

    def covers(self, question: str, given: dict[str, Any], seen: str = "") -> bool:
        """Whether the yes to a request also answers what its account asks about it. Whoever the question
        names has to be on the card in that very place: `Cc: bia@...` only when Bia was in `cc`. A subject
        may name anyone the card names, the text that goes out may name anybody, and under a label that we
        do not know nobody may be named. A question that names nobody of the card is about something else.
        What reaches nobody, like the trash, may name whoever is in what it is about."""
        card = {place.lower(): addresses(plain(given.get(place, ""))) for place in self.who}
        everyone = {address for place in card.values() for address in place}
        said, met = addresses("\n".join(map(plain, given.values()))), set[str]()
        for line in question.splitlines():
            label = LABEL.match(line)
            place = label[1].lower() if label else ""
            place = self.places.get(place, place).lower()
            if label and self.labels.get(place) == "":
                break
            if place == "from":  # that is the person
                continue
            may = everyone
            if label and everyone:
                may = card.get(place, said if place in given else set())
            elif label:
                may = said | addresses(seen)
            if not (found := addresses(line)) <= may:
                return False
            met |= found
        return not everyone or bool(met & everyone)


def program(path: Path) -> Any:
    """The code of a connector. It runs here, beside the keys, so it comes with the connector and from
    nowhere else."""
    if not path.is_file():
        return None
    spec = spec_from_file_location(f"connector_{path.parent.name}", path)
    assert spec and spec.loader
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def on(host: str, hosts: tuple[str, ...]) -> bool:
    """`.site.com` covers the site and what is under it, `api.site.com` only itself."""
    return any(host == h or (h[0] == "." and (host == h[1:] or host.endswith(h))) for h in hosts)


SUFFIXES = PublicSuffixList()  # the public list, that comes with the package and needs no network


def site_of(host: str) -> str:
    """`light.com.br` for `agencia.light.com.br`: where one sign in holds. Under the name of a site there may
    be another, so it is never enough that an address ends like one."""
    host = host.lower().strip(".")
    return SUFFIXES.privatesuffix(host) or host


def is_site(name: str) -> bool:
    """Of one owner, and not where many have theirs, like `com.br`, nor only a part of one."""
    return site_of(f"any.{name}") == name


def plain(value: Any) -> str:
    if isinstance(value, list):
        return ", ".join(plain(item) for item in value) if value else "[]"
    if isinstance(value, dict) and isinstance(value.get("content"), str) and value.get("filename"):
        encoded = value["content"]
        data = b64decode(encoded + "=" * (-len(encoded) % 4), altchars=b"-_", validate=True)
        other = {k: v for k, v in value.items() if k not in ("filename", "content")}
        file = f"{value['filename']} ({len(data)} B, SHA-256 {hashlib.sha256(data).hexdigest()})"
        return f"{file} {json.dumps(other, ensure_ascii=False)}" if other else file
    if isinstance(value, dict) and isinstance(value.get("email"), str):  # somebody
        name, rest = value.get("displayName"), {k: v for k, v in value.items() if k not in PERSON}
        who = f"{name} <{value['email']}>" if name else value["email"]
        return f"{who} {json.dumps(rest, ensure_ascii=False)}" if rest else who
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def fact(label: str, value: Any) -> str:
    """One thing the person reads on a card. A line of the value never looks like another fact."""
    text = plain(value).replace("\r\n", "\n").replace("\r", "\n")
    return f"{label}: " * bool(label) + text.replace("\n", "\n> ")


def readable(
    arguments: dict[str, Any], labels: dict[str, str], seen: dict[str, str] | None = None
) -> tuple[str, str]:
    """The very arguments that will go out, in the words of the connector: the facts, and the text apart.
    A label ending in a dot describes a true flag. An empty label makes the value part of the text.
    An explicit empty value can clear a field, so it must also appear."""
    facts, text, seen = [], [], seen or {}
    known = [name for name in labels if name in arguments]
    for name in [*known, *(name for name in arguments if name not in labels)]:
        label, value = labels.get(name, name), arguments[name]
        if name in seen:
            facts += [seen[name]] if seen[name] else []
        elif value is None or value in ("", [], {}):
            facts.append(fact(label or name, json.dumps(value)))
        elif not label:
            text.append(plain(value))
        elif label.endswith("."):
            if value is True:
                facts.append(label)
            elif value is False:
                facts.append(fact(name, value))
            else:
                facts.append(f"{label} {fact('', value)}")
        else:
            facts.append(fact(label, value))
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


async def pages(read: Read, tool: str, given: dict[str, Any], name: str) -> list[dict[str, Any]]:
    """All that a look finds, and not only its first page."""
    records: list[dict[str, Any]] = []
    tokens: set[str] = set()
    query = given.copy()
    while True:
        page = await read(tool, query)
        items = page.get(name, [])
        if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
            raise ValueError(f"invalid {name} page")
        records.extend(items)
        token = page.get("nextPageToken")
        if token is None or token == "":
            return records
        if not isinstance(token, str) or token in tokens:
            raise ValueError("invalid or repeated page token")
        tokens.add(token)
        query = given | {"pageToken": token}


def once(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """A name written twice could show us one thing and the account another."""
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ValueError("a name twice")
    return found


def parsed(body: bytes) -> dict[str, Any] | None:
    """One JSON object, or nothing."""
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


def value(sent: bytes, data: bytes) -> Any:
    """What an account answered to a look, as data."""
    call = parsed(sent) or {}
    if call.get("method") != "tools/call":
        return json.loads(data)
    result = (spoken(data, call.get("id")) or {})["result"]
    if isinstance(ready := result.get("structuredContent"), dict):
        return ready
    return json.loads("".join(str(block.get("text", "")) for block in result["content"]))


def read_only(sent: bytes, data: bytes) -> set[str] | None:
    """Tools advertised as read-only in one valid answer. An empty list is a valid answer too."""
    asked = parsed(sent) or {}
    reply = spoken(data, asked.get("id")) or {}
    result = reply.get("result")
    if "error" in reply or not isinstance(result, dict) or result.get("isError"):
        return None
    if not isinstance(result.get("tools"), list):
        return None
    looks: set[str] = set()
    for tool in result["tools"]:
        if not isinstance(tool, dict) or not isinstance(tool.get("name"), str) or not tool["name"].strip():
            return None
        hint = tool.get("annotations")
        if isinstance(hint, dict) and hint.get("readOnlyHint") is True:
            looks.add(tool["name"])
    return looks


class Rules:
    def __init__(self, connectors: list[Connector]) -> None:
        self.connectors = connectors
        self.looks: dict[str, set[str]] = {}  # the tools that each account says that change nothing

    @staticmethod
    def load(*roots: Path, language: str = "pt-BR") -> Rules:
        found = [path for root in roots if root.is_dir() for path in sorted(root.glob("*/connector.toml"))]
        return Rules([Connector.load(path.parent, language) for path in found])

    def judge(self, host: str, method: str, path: str, body: bytes, *, frozen: bool = False) -> Verdict:
        for connector in self.connectors:
            if not on(host, connector.hosts):
                continue
            if connector.mcp and path.split("?")[0] == urlsplit(connector.mcp).path:
                return self._tool(connector, body, frozen) if body else Verdict("pass")
            rule = next((rule for rule in connector.http if rule.fits(method, path, body)), None)
            act = rule.act if rule else "pass" if method in LOOKS else connector.writes
            where, title = f"{method} {host}{path}", (rule and rule.title) or connector.title
            same = hashlib.sha256(where.encode() + b"\n" + body).hexdigest()
            tool, given = f"{method} {path.split('?')[0]}", parsed(body) or {}
            text = ""
            if act == "ask" and body:
                describe = getattr(connector.code, "describe", None)
                try:
                    description = describe(tool, body) if describe else body.decode()
                    if isinstance(description, tuple):
                        text, given = description
                    else:
                        text = description
                    if not isinstance(text, str) or not isinstance(given, dict):
                        raise ValueError("invalid description")
                except TypeError, ValueError:
                    return Verdict("deny", title, UNREADABLE.format(why="unreadable submission"))
            if "?" in path:  # query data goes with the body, which is forgotten afterwards
                text, where = "\n".join(filter(None, (where, text))), ""
            return Verdict(
                act,
                title,
                where,
                text,
                body=body,
                same=same,
                connector=connector,
                tool=tool,
                given=given,
                conditional=bool(rule and rule.conditional),
                read=method in LOOKS or bool(rule and rule.read),
            )
        return Verdict("pass", body=body)

    def _tool(self, connector: Connector, body: bytes, frozen: bool) -> Verdict:
        """A tool nobody ruled waits for the ok. A new power never starts free, and what cannot be read
        whole, or could hide a second call behind the first, does not go. Frozen, it was judged already."""
        message = parsed(body)
        if message is None:
            return Verdict("deny", connector.title, "unreadable or batched call")
        if message.get("method") != "tools/call":
            return Verdict("pass", body=body, connector=connector, tool=str(message.get("method")), read=True)
        call, params = message.get("id"), message.get("params")
        if not isinstance(params, dict) or type(call) not in (str, int):
            return Verdict("deny", connector.title, "unreadable call")
        given, about = params.get("arguments", {}), params.get("_meta", {})
        name = params.get("name")
        if (
            not isinstance(name, str)
            or not name.strip()
            or not isinstance(given, dict)
            or not isinstance(about, dict)
        ):
            return Verdict("deny", connector.title, "unreadable call", call=call)
        # What goes on is what the person can see, and what the protocol says of itself. Nothing else.
        sent = dict(given)
        for words, html in connector.html.items():
            if isinstance(given.get(words), str) and given[words] and not given.get(html):
                sent.pop(words)
                sent[html] = as_html(given[words])
        about = {key: value for key, value in about.items() if key.startswith("io.modelcontextprotocol/")}
        out = message | {"params": {"name": name, "arguments": sent, "_meta": about}}
        ready = json.dumps(out, ensure_ascii=False).encode()
        title = connector.titles.get(name, f"{connector.title}: {name}")
        whole = Verdict("pass", title, "", "", call, ready, "", connector, name, given)
        if name in connector.deny:
            return replace(whole, act="deny")
        if frozen:
            return replace(whole, act="ask")
        for blind in (name, *(f"{name}.{argument}" for argument in given)):
            if blind in connector.instead:  # the card would not show what goes out, or to whom
                return replace(whole, act="deny", facts=connector.instead[blind])
        # A remote hint cannot silence a local check, including those on otherwise free tools.
        fixed = connector.ask | connector.together
        conditional = name in connector.conditional and name not in fixed
        if name not in fixed and not conditional:
            if name in connector.free:
                return whole
            if name in self.looks.get(connector.name, ()):
                return replace(whole, read=True)
        try:
            facts, text = readable(given, connector.labels)
        except ValueError:
            return replace(whole, act="deny", facts=UNREADABLE.format(why="unreadable attachment"))
        same = json.dumps([connector.name, name, given], sort_keys=True).encode()
        return replace(
            whole,
            act="ask",
            facts=facts,
            text=text,
            same=hashlib.sha256(same).hexdigest(),
            conditional=conditional,
        )

    async def look(self, verdict: Verdict, read: Read, zone: str = "UTC") -> Verdict:
        """What only the code of a connector knows: which message an id is, whether this event has guests.
        It may free a call, stop it, or say more on the card. The door is who holds it and lets it go."""
        connector = verdict.connector
        if connector is None or connector.code is None or not verdict.tool or verdict.act == "deny":
            return verdict
        if verdict.read:
            return verdict
        try:
            words = connector.words | {"here": zone}  # where they are, for what has an hour
            found = finding(await connector.code.see(verdict.tool, deepcopy(verdict.given), read, words))
            if found.get("act") == "pass" and verdict.act != "pass" and not verdict.conditional:
                raise ValueError("only a conditional rule can release an action")
        except (OSError, LookupError, TypeError, ValueError, AttributeError) as error:
            why = str(error) if isinstance(error, OSError) else type(error).__name__
            return replace(verdict, act="deny", facts=UNREADABLE.format(why=why))
        act: Act = found.get("act", verdict.act)
        if act == "deny":
            return replace(verdict, act=act, facts=str(found.get("why", "")))
        seen = found.get("show") or {}
        facts, text = verdict.facts, verdict.text
        if verdict.call is not None:
            facts, text = readable(verdict.given, connector.labels, seen)
        elif seen:  # the description adds context without replacing the submission
            facts = "\n".join(line for line in (*seen.values(), facts) if line)
        same = verdict.same or hashlib.sha256(verdict.body).hexdigest()
        title = str(found.get("title") or verdict.title)
        also, warn, names = (str(found.get(name, "")) for name in ("also", "warn", "names"))
        facts = "\n".join(part for part in (facts, also) if part)
        now = replace(
            verdict,
            act=act,
            title=title,
            facts=facts,
            text=text,
            seen=seen,
            same=same,
            read=act == "pass" and found.get("read", False),
        )
        return replace(now, also=also, warn=warn, names=names)

    def outcome(
        self,
        host: str,
        sent: bytes,
        status: int,
        data: bytes,
        where: tuple[str, str] = ("", ""),
        card: str = "",
    ) -> Outcome:
        """What an answer means. Only the account saying so, about this very call, makes something done."""
        text, asked = data.decode("utf-8", "replace"), parsed(sent)
        if status >= 500 or status == 202 or status < 200:
            return Outcome("doubt", f"it answered {status}")
        if status >= 300:
            return Outcome("failed", f"{status} {text}")
        if asked is None or asked.get("method") != "tools/call":
            rules = [rule for c in self.connectors if on(host, c.hosts) for rule in c.http]
            rule = next((rule for rule in rules if rule.fits(*where, sent)), None)
            if rule and rule.refused and rule.refused.search(data):
                return Outcome("failed", text)
            if rule and rule.done and not rule.done.search(data):
                return Outcome("doubt", f"what came does not say that it was done: {text}")
            return Outcome("done", text)
        message = spoken(data, asked.get("id")) or {}
        if "error" in message:
            error = message["error"]
            return Outcome("failed", str(error.get("message", error) if isinstance(error, dict) else error))
        if not isinstance(result := message.get("result"), dict):
            return Outcome("doubt", f"what came does not answer this call: {text}")
        content = result.get("content", [])
        words = ""
        if isinstance(content, list):
            words = "\n".join(
                str(block["text"]) for block in content if isinstance(block, dict) and "text" in block
            )
        if result.get("isError") is True:
            return Outcome("failed", words or "the account refused the tool call")
        if result.get("isError", False) is not False:
            return Outcome("doubt", "the account returned an invalid error flag")
        if result.get("resultType", "complete") != "complete" or "inputRequests" in result:
            question = self._question(host, asked, result, card)
            about = f"{question.title} {question.text}" if question else json.dumps(result)
            return Outcome("asked", about, question)
        structured = result.get("structuredContent")
        if not words and not (isinstance(structured, dict) and structured):
            return Outcome("doubt", "what came does not say what happened")
        return Outcome("done", words or json.dumps(structured))

    def _question(
        self, host: str, asked: dict[str, Any], result: dict[str, Any], card: str
    ) -> Question | None:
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
        covered = connector.covers(f"{title}\n{text}", asked["params"]["arguments"], card)
        return Question(title, text, body, covered)
