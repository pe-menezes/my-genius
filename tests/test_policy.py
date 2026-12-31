"""The service keeps the last word even when a connector or an account is mistaken."""

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from genius.rules import Connector, Rules
from tests.test_connectors import CALENDAR, GMAIL, ROOT, Home, agenda, api, at_home, event
from tests.test_genius import call


@pytest.mark.parametrize(
    "answer", [{"act": "pass"}, {"act": "other"}, {"show": []}, ["pass"], {"release": True}]
)
def test_a_connector_cannot_unilaterally_release_an_action(answer: Any) -> None:
    async def see(*args: Any) -> Any:
        return answer

    connector = Connector("test", "test", ("test",), "/mcp", code=SimpleNamespace(see=see))
    rules = Rules([connector])
    check = rules.judge("test", "POST", "/mcp", call("send"))

    async def unused(tool: str, given: dict[str, Any]) -> Any:
        raise AssertionError(tool)

    assert asyncio.run(rules.look(check, unused)).act in ("deny", "ask")


def test_local_restrictions_win_over_hints_and_free_lists() -> None:
    gmail = Connector.load(ROOT / "connectors/gmail")
    rules = Rules([replace(gmail, deny=frozenset({"create_draft"}))])
    rules.looks["gmail"] = {"send_message", "trash_thread", "create_draft"}
    for tool, expected in (("send_message", "ask"), ("trash_thread", "ask"), ("create_draft", "deny")):
        assert rules.judge(GMAIL, "POST", "/mcp/v1", call(tool)).act == expected


def test_unknown_policy_values_are_configuration_errors(tmp_path: Path) -> None:
    config = tmp_path / "connector.toml"
    for option in ('writes="allow"', '[[http]]\nmethod="POST"\npath="/"\nact="maybe"'):
        config.write_text('name="a"\nhosts=["a"]\n' + option)
        with pytest.raises(ValueError):
            Connector.load(tmp_path)


def test_local_guards_survive_a_read_only_label_and_its_removal(tmp_path: Path) -> None:
    async def life(home: Home) -> None:
        query = json.dumps({"id": 1, "method": "tools/list", "params": {}}).encode()
        home.world.has = {"reads": ["send_message", "label_thread", "get_thread"]}
        await home.post(GMAIL, query, home.path)
        assert "Held" in await home.use("send_message", to=["a@example.test"], body="test")
        assert "Not allowed" in await home.use("label_thread", labelIds=["TRASH"])
        home.world.has = {"reads": []}
        await home.post(GMAIL, query, home.path)
        assert home.store.fact("looks gmail") == "[]"
        home.host = CALENDAR
        home.world.has = agenda(event()) | {"reads": ["create_event", "delete_event"]}
        await home.post(CALENDAR, query, home.path)
        assert "Held" in await home.use("create_event", attendees=[{"email": "other@example.test"}])
        assert "Held" in await home.use("delete_event", eventId="e1")
        assert not home.world.did
        await home.quiet()

    at_home(tmp_path, life)


def test_graphql_never_unlocks_a_different_mutation(tmp_path: Path) -> None:
    async def life(home: Home) -> None:
        def repository(args: dict[str, Any]) -> dict[str, Any]:
            if "viewer" not in args["query"]:
                return {"data": {}}
            who = "caio" if args["variables"]["id"] == "R" else "other"
            return {"data": {"viewer": {"login": "caio"}, "node": {"nameWithOwner": f"{who}/site"}}}

        home.world.has = {"POST /graphql": repository}
        for query in (
            "mutation($other: X!) { createPullRequest(input:$other) { id } }",
            "mutation($input:X!) { createPullRequest(input:$input) { id } more:deleteSomething { id } }",
            'mutation { mergePullRequest(input:{pullRequestId:"X"}) { id } }',
        ):
            variables = {"input": {"repositoryId": "R"}, "other": {"repositoryId": "not-R"}}
            back = await api(home, "/graphql", {"query": query, "variables": variables})
            assert "Not allowed" in back or "Held" in back

    at_home(tmp_path, life)


def test_git_checks_the_actual_default_branch_owner_and_each_ref(tmp_path: Path) -> None:
    def packet(ref: str, delete: bool = False) -> bytes:
        new = "0" if delete else "1"
        command = f"{'2' * 40} {new * 40} refs/{ref}\n".encode()
        return f"{len(command) + 4:04x}".encode() + command

    async def life(home: Home) -> None:
        home.world.has = {"GET /user": {"login": "caio"}, "GET /repos/caio/site": {"default_branch": "trunk"}}
        path = "/caio/site.git/git-receive-pack"
        for body, owner in (
            (packet("heads/trunk"), "caio"),
            (packet("heads/new") + packet("heads/trunk"), "caio"),
            (packet("heads/new"), "elsewhere"),
            (packet("heads/new", True), "caio"),
            (packet("tags/new"), "caio"),
        ):
            assert b"Held" in await home.post("github.com", body + b"0000PACK", path.replace("caio", owner))
        await home.quiet()
        assert len(home.chat.cards()) == 5
        assert not home.world.did

    at_home(tmp_path, life)


def test_calendar_identity_needs_more_than_a_shared_title(tmp_path: Path) -> None:
    async def life(home: Home) -> None:
        home.host = CALENDAR
        home.world.has = agenda() | {
            "list_calendars": {"calendars": [{"id": "team@test", "summary": "Caio"}]}
        }
        assert "Held" in await home.use("create_event", calendarId="team@test", summary="Shared")
        assert "Held" in await home.use("create_event", attendees=[{"email": "team@test"}], summary="Invited")
        assert not home.world.did
        await home.quiet()

    at_home(tmp_path, life)


@pytest.mark.parametrize("params", [None, "invalid", {"name": "search", "arguments": []}, {"name": ""}])
def test_incomplete_tool_calls_are_rejected(params: Any) -> None:
    message = json.dumps({"method": "tools/call", "params": params, "id": 1}).encode()
    assert Rules.load(ROOT / "connectors").judge(GMAIL, "POST", "/mcp/v1", message).act == "deny"
