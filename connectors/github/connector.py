"""What an address of GitHub does not tell: whose the project is, and what is in a pull request."""

from __future__ import annotations

import re
from typing import Any

from graphql import FieldNode, GraphQLError, OperationDefinitionNode, OperationType, VariableNode, parse

from genius.rules import Finding, Read, fact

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


def describe(tool: str, body: bytes) -> str | tuple[str, dict[str, Any]]:
    """For a push, show every ref and both object IDs from the command packets before the binary pack."""
    if not tool.endswith("/git-receive-pack"):
        return body.decode()
    lines, refs, pos = list[str](), list[str](), 0
    while body[pos : pos + 4] != b"0000":
        size = int(body[pos : pos + 4], 16)
        if size <= 4 or pos + size > len(body):
            raise ValueError("incomplete push")
        packet = body[pos + 4 : pos + size]
        command, _, capabilities = packet.partition(b"\0")
        if b"push-options" in capabilities or (lines and capabilities):
            raise ValueError("unsupported push options")
        old, new, ref = command.decode().rstrip("\n").split(" ")
        if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", old) or not re.fullmatch(r"[0-9a-f]+", new):
            raise ValueError("unreadable commit")
        if len(new) != len(old) or not ref.startswith("refs/") or not ref.isprintable():
            raise ValueError("unreadable ref")
        lines.append(f"{ref}: {old} → {new}")
        refs.append(ref if new.strip("0") else "delete")
        pos += size
    if not lines:
        raise ValueError("no changes in push")
    return "\n".join(lines), {"refs": refs}


async def see(tool: str, given: dict[str, Any], read: Read, words: Words) -> Finding | None:
    method, _, path = tool.partition(" ")
    if method == "POST" and path.endswith("/git-receive-pack"):
        return await branches(path, given["refs"], read)
    if path == "/graphql":
        return await graph(given, read, words)
    if found := re.fullmatch(r"/repos/([^/]+/[^/]+)/pulls/(\d+)/merge", path):
        pull = await read(f"GET {API}/repos/{found[1]}/pulls/{found[2]}", {})
        about = {"files": pull["changed_files"], "more": pull["additions"], "less": pull["deletions"]}
        about |= {"head": pull["head"]["ref"], "base": pull["base"]["ref"]}
        return request(found[1], pull | about, pull["head"]["sha"], given.get("sha"), words)
    if method == "POST" and (found := re.fullmatch(r"/repos/([^/]+)/([^/]+)/pulls", path)):
        me = await read(f"GET {API}/user", {})
        if found[1].lower() == str(me["login"]).lower():
            return {"act": "pass"}
    return None


async def branches(path: str, refs: list[str], read: Read) -> Finding | None:
    """Only ordinary branches in their own project can go without a card."""
    repo = re.fullmatch(r"/([\w.-]+)/([\w.-]+?)(?:\.git)?/git-receive-pack", path, re.ASCII)
    if not repo or not refs or any(not ref.startswith("refs/heads/") for ref in refs):
        return None
    names = {ref.removeprefix("refs/heads/") for ref in refs}
    if any(name.split("/")[0] in {"main", "master", "production", "prod", "release"} for name in names):
        return None
    owner, project = repo.groups()
    me = await read(f"GET {API}/user", {})
    if owner.lower() != me.get("login", "").lower():
        return None
    info = await read(f"GET {API}/repos/{owner}/{project}", {})
    default = info.get("default_branch")
    if isinstance(default, str) and default and default not in names:
        return {"act": "pass"}
    return None


async def graph(given: dict[str, Any], read: Read, words: Words) -> Finding | None:
    """Inspect the operation and the variable actually sent. A second root field is a second action."""
    try:
        document = parse(given.get("query", ""), no_location=True)
    except GraphQLError, RecursionError:
        return {"act": "deny", "why": "Send a single readable GraphQL operation."}
    operations = [item for item in document.definitions if isinstance(item, OperationDefinitionNode)]
    if operations and all(operation.operation == OperationType.QUERY for operation in operations):
        return {"act": "pass", "read": True}
    if len(operations) != 1 or operations[0].operation != OperationType.MUTATION:
        return {"act": "deny", "why": "Send one change at a time."}
    fields = operations[0].selection_set.selections
    if len(fields) != 1 or not isinstance(fields[0], FieldNode):
        return {"act": "deny", "why": "Send one change at a time."}
    field = fields[0]
    call = field.name.value
    if call not in ("createPullRequest", "mergePullRequest"):
        return None
    args = field.arguments
    if len(args) != 1 or args[0].name.value != "input" or not isinstance(args[0].value, VariableNode):
        return {"act": "deny", "why": "Supply the pull request input as a variable."}
    put = (given.get("variables") or {}).get(args[0].value.name.value)
    key = "repositoryId" if call == "createPullRequest" else "pullRequestId"
    if not isinstance(put, dict) or not isinstance(put.get(key), str) or not put[key]:
        return {"act": "deny", "why": f"Supply {key}."}
    target = put[key]
    found = await read(f"POST {API}/graphql", {"query": CHANGE, "variables": {"id": target}})
    node, me = found["data"]["node"], str(found["data"]["viewer"]["login"]).lower()
    if call == "createPullRequest" and node["nameWithOwner"].split("/")[0].lower() == me:
        return {"act": "pass"}
    if call == "mergePullRequest":
        about = {"files": node["changedFiles"], "more": node["additions"], "less": node["deletions"]}
        about |= {"head": node["headRefName"], "base": node["baseRefName"]}
        repo, said = node["repository"]["nameWithOwner"], (put or {}).get("expectedHeadOid")
        return request(repo, node | about, node["headRefOid"], said, words) | {"title": words["merge"]}
    return None


def request(repo: str, one: dict[str, Any], sha: str, said: str | None, words: Words) -> Finding:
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
