"""What each connector brings: where it lives, its key, and which of its actions wait for the person's ok.

A connector is a folder with a `connector.toml` and a `SKILL.md`. The Genius knows this shape and
nothing else about it: no connector has a line of code here.
"""

from __future__ import annotations

import json
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

Act = Literal["pass", "ask", "deny"]


@dataclass(frozen=True)
class Verdict:
    act: Act
    title: str = ""
    detail: str = ""
    call: Any = None  # the JSON-RPC id when the request is an MCP tool call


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
    instead: dict[str, str] = field(default_factory=dict)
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
            instead=dict(tools.get("instead", {})),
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


def on(host: str, hosts: tuple[str, ...]) -> bool:
    """`.site.com` covers the site and what is under it, `api.site.com` only itself."""
    return any(host == h or (h[0] == "." and (host == h[1:] or host.endswith(h))) for h in hosts)


def plain(value: Any) -> str:
    if isinstance(value, list):
        return ", ".join(plain(item) for item in value)
    if isinstance(value, dict) and isinstance(value.get("content"), str) and value.get("filename"):
        return f"{value['filename']} ({max(1, len(value['content']) * 3 // 4096)} KB)"  # a file, in base64
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def readable(arguments: Any, labels: dict[str, str] | None = None) -> str:
    """The very arguments that will go out, in the words of the connector. Nothing is summed up, so
    nothing hides. A label that ends in a dot tells it all, and an empty one lets the text speak."""
    if not isinstance(arguments, dict):
        return json.dumps(arguments, ensure_ascii=False)
    lines, labels = [], labels or {}
    for name, value in sorted(arguments.items(), key=lambda pair: labels.get(pair[0]) == ""):
        if value in (None, "", False, [], {}):
            continue
        label = labels.get(name, name)
        text = f"\n{plain(value)}" if not label else label if label[-1] == "." else f"{label}: {plain(value)}"
        lines.append(text)
    return "\n".join(lines)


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
            if connector.mcp and method == "POST" and b'"tools/call"' in body:
                return self._tool(connector, body)
            for rule in connector.http:
                if rule.fits(method, path, body):
                    where = f"{method} {host}{path.split('?')[0]}"
                    return Verdict(rule.act, rule.title or connector.title, where)
        return Verdict("pass")

    @staticmethod
    def _tool(connector: Connector, body: bytes) -> Verdict:
        """A tool nobody ruled waits for the ok. A new power never starts free."""
        try:
            message = json.loads(body)
        except ValueError:
            return Verdict("deny", connector.title, "unreadable call")
        if not isinstance(message, dict):  # a batch could hide a second call behind the first
            return Verdict("deny", connector.title, "batched call")
        params = message.get("params") or {}
        name, call = str(params.get("name", "")), message.get("id")
        if message.get("method") != "tools/call" or name in connector.free:
            return Verdict("pass")
        title, given = connector.titles.get(name, f"{connector.title}: {name}"), params.get("arguments") or {}
        for blind in (name, *(f"{name}.{argument}" for argument in given)):
            if blind in connector.instead:  # the card would not show what goes out, or to whom
                return Verdict("deny", title, connector.instead[blind], call)
        act: Act = "deny" if name in connector.deny else "ask"
        return Verdict(act, title, readable(given, connector.labels), call)
