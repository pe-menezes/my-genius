"""The Claude Code command, its session on disk and the events on its JSON stream."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import time
from collections.abc import AsyncIterator
from contextlib import suppress
from pathlib import Path
from typing import Any

from computer.children import last_error, stop

BROWSER = Path("/usr/local/lib/node_modules/playwright-core/lib/tools/skills")  # it comes with its own
# Each step reads the whole conversation again, and it goes on all day. The harness sums it up by itself when
# it gets to this many tokens. By its own count it would wait for more than twice as many.
ROOM = "150000"
ACCOUNT = ("authentication_failed", "oauth_org_not_allowed", "billing_error")  # it does not pass by itself
PASSING = ("overloaded", "server_error", "rate_limit", "unknown", *ACCOUNT)
TRIES = 4
LIMIT = 64 * 1024 * 1024


class Claude:
    """Claude Code, open for as long as the computer is on. A new message reaches it mid-work."""

    def __init__(self, state: Path, shared: Path, folder: Path, engine: Path) -> None:
        self.shared, self.folder, self.engine = shared, folder, engine
        self.config = Path.home() / ".claude"
        self.session, self.seed = state / "claude", state / "seed"  # which it is, and how the next begins
        self.run: asyncio.subprocess.Process | None = None
        self.errors: asyncio.Task[str] | None = None
        self.front: set[str] = set()  # the calls it is standing in front of, and that ran for a while
        self.error, self.until = "", 0.0  # of the model: what it last failed with, and when a limit ends
        self.closing = False  # this conversation is over, and the next one will take what comes
        self.spent = 0.0  # what this process of it says that it cost so far

    @property
    def needs_seed(self) -> bool:
        return not self.session.exists() and not self.seed.exists()

    def seed_with(self, seed: str) -> None:
        self.seed.write_text(seed, encoding="utf-8")

    def _command(self, settings: dict[str, str]) -> list[str]:
        command = ["claude", "--print", "--verbose"]
        command += ["--input-format", "stream-json", "--output-format", "stream-json"]
        command += ["--replay-user-messages"]  # it says when it takes each message in
        command += ["--mcp-config", str(self.shared / "mcp.json")]
        if self.engine.is_dir():
            command += ["--plugin-dir", str(self.engine)]
        if self.seed.exists():  # it is not something they said, so it does not go with their words
            command += ["--append-system-prompt-file", str(self.seed)]
        command += os.environ.get("CLAUDE_FLAGS", "--permission-mode bypassPermissions").split()
        if model := settings.get("GENIUS_MODEL"):  # they chose it, and the last one is the one that counts
            command += ["--model", model]
        if self.session.exists():
            command += ["--resume", self.session.read_text().strip()]
        return command

    async def open(self) -> None:
        self.closing, self.spent = False, 0.0
        self.front.clear()
        self.error, self.until = "", 0.0
        learn(self.config, self.shared)
        settings = lent(self.shared)
        os.environ["TZ"] = settings.get("TZ") or os.environ.get("TZ", "UTC")
        time.tzset()
        self.run = await asyncio.create_subprocess_exec(
            *self._command(settings),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=self.folder,
            env={"CLAUDE_CODE_AUTO_COMPACT_WINDOW": ROOM} | os.environ | settings,
            limit=LIMIT,
        )
        assert self.run.stderr
        self.errors = asyncio.create_task(last_error(self.run.stderr))

    async def tell(self, mark: str, text: str) -> None:
        content = [{"type": "text", "text": text}]
        await self._write({"type": "user", "uuid": mark, "message": {"role": "user", "content": content}})

    async def loosen(self) -> None:
        """What is running goes on in the background, so that it hears them at once. A command that began
        less than three seconds ago cannot be loosened yet, and this has to come again when it can."""
        await self._control("background_tasks")

    async def stop(self) -> None:
        await self._control("interrupt")

    async def _control(self, what: str) -> None:
        await self._write({"type": "control_request", "request_id": what, "request": {"subtype": what}})

    async def _write(self, line: dict[str, Any]) -> None:
        assert self.run and self.run.stdin
        with suppress(ConnectionError):  # `open` hands over again what it had not taken
            self.run.stdin.write(json.dumps(line, ensure_ascii=False).encode() + b"\n")
            await self.run.stdin.drain()

    async def events(self) -> AsyncIterator[dict[str, Any]]:
        assert self.run and self.run.stdout and self.errors
        async for raw in self.run.stdout:
            if self.closing:  # it may even say that it took a message in, and nobody would answer that one
                continue
            try:
                line = json.loads(raw)
            except ValueError:
                continue
            kind = line.get("type")
            if kind == "system" and line.get("subtype") == "init":
                self.session.write_text(line["session_id"])
            elif kind == "system" and line.get("subtype") == "api_retry":
                if line["attempt"] >= TRIES:
                    yield self._out(line.get("error"))
            elif kind == "rate_limit_event":
                limit = line.get("rate_limit_info") or {}
                self.until = float(limit.get("resetsAt") or 0) if limit.get("status") == "rejected" else 0.0
            elif kind == "assistant" and line.get("error"):
                self.error = line["error"]
            elif kind == "system" and line.get("subtype") == "task_started":
                self.front.add(line.get("tool_use_id", ""))
                yield {"type": "job", "job": line["task_id"]}
            elif kind == "system" and line.get("subtype") == "task_notification":
                # What ran in front of it ends in its own result, and nobody comes back to tell.
                yield {
                    "type": "job_ended",
                    "job": line["task_id"],
                    "front": line.get("tool_use_id", "") in self.front,
                }
            elif kind == "user" and (line.get("origin") or {}).get("kind") == "task-notification":
                for job in re.findall(r"<task-id>([^<]+)</task-id>", str(line["message"]["content"])):
                    yield {"type": "job_told", "job": job}
            elif kind == "user" and (done := results(line)):
                self.front -= done
            elif kind == "user" and line.get("isSynthetic") and "hook feedback" in str(line["message"])[:120]:
                yield {"type": "chores"}
            elif kind == "user" and line.get("uuid") and not line.get("isSynthetic"):
                yield {"type": "took", "mark": line["uuid"]}
            elif kind == "assistant" and not line.get("parent_tool_use_id"):
                for block in line["message"]["content"]:
                    if block["type"] == "text" and block["text"].strip():
                        yield {"type": "text", "text": block["text"]}
                    elif block["type"] == "tool_use":
                        yield {"type": "tool", "name": block["name"]}
            elif kind == "result":
                error, self.error, why = self.error, "", str(line.get("terminal_reason"))
                if not line.get("num_turns") and "blocked by hook" in str(line.get("result")):
                    yield {"type": "stale"}  # the memory does not let this conversation go on
                    continue
                if why == "api_error" and error in PASSING:
                    yield self._out(error) | {"over": True}
                    continue
                if line.get("is_error") and not why.startswith("aborted"):  # aborted: the person asked it to
                    yield {"type": "trouble", "text": str(line.get("result") or line.get("subtype"))[:500]}
                total = float(line.get("total_cost_usd") or 0)
                cost, self.spent = max(total - self.spent, 0.0), total
                well = not line.get("is_error")
                yield {"type": "idle", "own": bool(line.get("origin")), "cost": cost, "well": well}
        said = await self.errors
        if "No conversation found" in said:  # it was put away for being old, and a new one opens
            self.session.unlink(missing_ok=True)
        yield {"type": "closed", "text": said}

    def _out(self, error: str | None) -> dict[str, Any]:
        until = self.until if self.until > time.time() else 0.0
        return {"type": "out", "why": "account" if error in ACCOUNT else "out", "until": until}

    async def close(self) -> None:
        """What it only reads when it opens is new. The conversation goes on in the next process, and that one
        may be open before this one is seen to end."""
        self.closing, run, errors = True, self.run, self.errors
        await stop(run)
        if errors:
            await errors

    async def renew(self, seed: str, *, burn: bool) -> None:
        """Close this conversation, and begin the next one with these words. Burned, nothing stays of the
        ones before: what they asked to forget may be in the middle of any of them."""
        self.session.unlink(missing_ok=True)
        self.seed_with(seed)
        await self.close()
        self.session.unlink(missing_ok=True)
        for kept in ("projects", "file-history") if burn else ():
            shutil.rmtree(self.config / kept, ignore_errors=True)


def lent(shared: Path) -> dict[str, str]:
    """The fake keys of the accounts that programs find by themselves, like `GH_TOKEN`."""
    try:
        found: dict[str, str] = json.loads((shared / "env.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found


def learn(config: Path, shared: Path) -> None:
    """How to use each account, and the browser, where the harness looks for what it can do."""
    skills = config / "skills"
    if skills.is_symlink():
        skills.unlink()
    shutil.rmtree(skills, ignore_errors=True)
    skills.mkdir(parents=True)
    ours = [*shared.glob("skills/*"), *BROWSER.glob("playwright-cli")]
    for skill in ours:
        (skills / skill.name).symlink_to(skill)


def results(line: dict[str, Any]) -> set[str]:
    """The calls that this line answers."""
    content = line["message"]["content"]
    return {
        block["tool_use_id"]
        for block in (content if isinstance(content, list) else [])
        if block.get("type") == "tool_result"
    }
