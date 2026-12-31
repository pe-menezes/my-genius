#!/usr/bin/env python3
"""A harness with no model: it takes what comes, answers by the script below and keeps its conversations
where the real one does. It speaks the same lines as Claude Code 2.1.356."""

import json
import os
import sys
import time
from pathlib import Path
from uuid import uuid4

past = Path.home() / ".claude/projects/x"
past.mkdir(parents=True, exist_ok=True)
at = sys.argv.index("--resume") + 1 if "--resume" in sys.argv else 0
session = sys.argv[at] if at else str(uuid4())
seed = sys.argv.index("--append-system-prompt-file") + 1 if "--append-system-prompt-file" in sys.argv else 0
before = Path(sys.argv[seed]).read_text() if seed else ""
kept = past / f"{session}.jsonl"
if at and not kept.exists():
    sys.exit("No conversation found with session ID: " + session)


def put(**line):
    print(json.dumps(line), flush=True)


def assistant(**block):
    put(type="assistant", message={"content": [block]})


for raw in sys.stdin:
    line = json.loads(raw)
    if line["type"] != "user":
        continue
    text = line["message"]["content"][0]["text"]
    put(type="system", subtype="init", session_id=session)
    if "STALE" in os.environ.get("FAKE", "") and at:
        put(type="result", num_turns=0, result="UserPromptSubmit operation blocked by hook:\nforgotten")
        continue
    put(type="user", uuid=line["uuid"], message=line["message"])
    with kept.open("a") as file:
        file.write(text + "\n")
    if "forget" in text:
        assistant(type="tool_use", name="mcp__plugin_memoria_memoria__memory_forget", input={})
    if text in ("in front", "behind", "work later"):  # a command that takes a while, and where it runs
        assistant(type="tool_use", name="Bash", id="call", input={})
        put(type="system", subtype="task_started", task_id="1", tool_use_id="call")
        over = {"type": "system", "subtype": "task_notification", "task_id": "1", "tool_use_id": "call"}
        result = {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "call"}]}}
        for said in (over, result) if text == "in front" else (result, over):
            put(**said)
    if text == "work later":
        put(type="result", num_turns=1, result="", terminal_reason="completed", total_cost_usd=0.5)
        put(type="user", origin={"kind": "task-notification"}, message={"content": "<task-id>1</task-id>"})
        assistant(type="text", text="work ready")
        put(type="result", num_turns=1, origin={"kind": "task-notification"}, total_cost_usd=0.6)
        continue
    time.sleep(0.4 if "slowly" in text else 0)
    if text.endswith("no account</event>") or text.endswith("breaks</event>"):  # and how each one ends
        why, error = ("api_error", {"error": "authentication_failed"}) if "account" in text else ("", {})
        put(type="assistant", message={"content": [{"type": "text", "text": "It went wrong."}]}, **error)
        put(type="result", num_turns=1, is_error=True, terminal_reason=why, result="It went wrong.")
        continue
    if text.endswith("silence</event>"):
        put(type="result", num_turns=1, result="", terminal_reason="completed", total_cost_usd=0.5)
        continue
    knows = " after what was said" if "begins here" in before else " in a new one" if before else ""
    assistant(type="text", text=f"heard{knows}: {os.path.expandvars(text)}")
    if "forget" in text:  # what the memory asks for when a turn ends
        feedback = [{"type": "text", "text": "Stop hook feedback:\n[x]: declare it"}]
        put(type="user", uuid=str(uuid4()), isSynthetic=True, message={"content": feedback})
        assistant(type="tool_use", name="mcp__plugin_memoria_memoria__memory_declare", input={})
        assistant(type="text", text="I declared it.")
    put(type="result", num_turns=1, result="ok", terminal_reason="completed", total_cost_usd=0.5)
