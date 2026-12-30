"""What an address of GitHub does not tell: whose the project is, and what is in a pull request."""

from __future__ import annotations

import re
from typing import Any

from genius.rules import Read, fact

API = "https://api.github.com"
Words = dict[str, str]
CHANGE = """query($id: ID!) { viewer { login } node(id: $id) {
  ... on Repository { nameWithOwner }
  ... on PullRequest { number title additions deletions changedFiles headRefName headRefOid baseRefName
    repository { nameWithOwner } } } }"""
WHICH = (
    "Say which version it is, so that what goes is what they saw and nothing newer. The last commit there "
    "now is {sha}: it is `sha` in the API, and `gh pr merge --match-head-commit {sha}`."
)


async def see(tool: str, given: dict[str, Any], read: Read, words: Words) -> dict[str, Any] | None:
    method, _, path = tool.partition(" ")
    if path.endswith("/graphql"):
        return await graph(given, read, words)
    if found := re.fullmatch(r"/repos/([^/]+/[^/]+)/pulls/(\d+)/merge", path):
        one = await read(f"GET {API}/repos/{found[1]}/pulls/{found[2]}", {})
        about = {"files": one["changed_files"], "more": one["additions"], "less": one["deletions"]}
        about |= {"head": one["head"]["ref"], "base": one["base"]["ref"]}
        return request(found[1], one | about, one["head"]["sha"], given.get("sha"), words)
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
        about = {"files": node["changedFiles"], "more": node["additions"], "less": node["deletions"]}
        about |= {"head": node["headRefName"], "base": node["baseRefName"]}
        repo, said = node["repository"]["nameWithOwner"], (put or {}).get("expectedHeadOid")
        return request(repo, node | about, node["headRefOid"], said, words) | {"title": words["merge"]}
    return None


def request(repo: str, one: dict[str, Any], sha: str, said: str | None, words: Words) -> dict[str, Any]:
    """What joins what, and at which version. GitHub refuses it when a newer one came in the meantime."""
    if said != sha:
        return {"act": "deny", "why": WHICH.format(sha=sha)}
    names = ("files", "more", "less", "head", "base")
    show = {
        "repo": fact(words["repo"], repo),
        "request": fact(words["request"], f"#{one['number']} {one['title']}"),
        "change": words["change"].format(**{name: one[name] for name in names}),
        "at": fact(words["at"], sha),
    }
    return {"show": show}
