"""What an address of GitHub does not tell: whose the project is, and what is in a pull request."""

from __future__ import annotations

import re
from typing import Any

from genius.rules import Read, fact

API = "https://api.github.com"
Words = dict[str, str]
CHANGE = """query($id: ID!) { viewer { login } node(id: $id) {
  ... on Repository { nameWithOwner }
  ... on PullRequest { number title additions deletions changedFiles headRefName headRefOid
    repository { nameWithOwner } } } }"""


async def see(tool: str, given: dict[str, Any], read: Read, words: Words) -> dict[str, Any] | None:
    method, _, path = tool.partition(" ")
    if path.endswith("/graphql"):
        return await graph(given, read, words)
    if found := re.fullmatch(r"/repos/([^/]+/[^/]+)/pulls/(\d+)/merge", path):
        one = await read(f"GET {API}/repos/{found[1]}/pulls/{found[2]}", {})
        about = {"files": one["changed_files"], "more": one["additions"], "less": one["deletions"]}
        return {"show": request(found[1], one | about, one["head"]["ref"], one["head"]["sha"], words)}
    if method == "POST" and (found := re.fullmatch(r"/repos/([^/]+)/([^/]+)/pulls", path)):
        me = await read(f"GET {API}/user", {})
        if found[1].lower() == str(me["login"]).lower():
            return {"act": "pass"}
    return None


async def graph(given: dict[str, Any], read: Read, words: Words) -> dict[str, Any] | None:
    """`gh` speaks this. A question is free, and so is a pull request in a project of theirs."""
    query, about = str(given.get("query", "")), given.get("variables") or {}
    does = re.findall(r"\bmutation\b", re.sub(r'"(?:\\.|[^"\\])*"|#[^\n]*', "", query))
    if not does:
        return {"act": "pass"}
    calls = re.findall(r"\b(\w+)\s*\(\s*input\s*:", query)
    put = about.get("input") if isinstance(about.get("input"), dict) else {}
    target = (put or {}).get("pullRequestId") or (put or {}).get("repositoryId")
    if len(calls) != 1 or not target:
        return None
    found = await read(f"POST {API}/graphql", {"query": CHANGE, "variables": {"id": target}})
    node, me = found["data"]["node"], str(found["data"]["viewer"]["login"]).lower()
    if calls[0] == "createPullRequest" and node["nameWithOwner"].split("/")[0].lower() == me:
        return {"act": "pass"}
    if calls[0] == "mergePullRequest":
        sizes = {"files": node["changedFiles"], "more": node["additions"], "less": node["deletions"]}
        repo, head = node["repository"]["nameWithOwner"], node["headRefName"]
        show = request(repo, node | sizes, head, node["headRefOid"], words)
        return {"show": show, "title": words["merge"]}
    return None


def request(repo: str, one: dict[str, Any], head: str, sha: str, words: Words) -> dict[str, str]:
    change = words["change"].format(files=one["files"], more=one["more"], less=one["less"], head=head)
    return {
        "repo": fact(words["repo"], repo),
        "request": fact(words["request"], f"#{one['number']} {one['title']}"),
        "change": change,
        "at": fact(words["at"], sha[:7]),
    }
