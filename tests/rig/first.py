"""Run over stdin inside the disposable service, on its private network."""

import json
import sys
import time
import tomllib
import urllib.request
from pathlib import Path

from genius.status import status


def call(path, body=None):
    data = json.dumps(body).encode() if body else None
    with urllib.request.urlopen("http://world:9000" + path, data, timeout=5) as reply:
        return json.load(reply)


def exchange(number, text, expected):
    message = {
        "message_id": number,
        "from": {"id": 42},
        "chat": {"type": "private", "id": 42},
        "text": text,
    }
    before = len(call("/_sent"))
    call("/_push", {"update_id": number, "message": message})
    until = time.monotonic() + 60
    while time.monotonic() < until:
        if any(expected in item.get("text", "") for item in call("/_sent")[before:]):
            return
        time.sleep(0.25)
    raise TimeoutError(f"no answer to message {number}")


person = tomllib.loads(Path("/data/person.toml").read_text())
assert person["language"] == "en" and person["zone"] == "UTC" and person["files"] == "Files"
code, stage = sys.argv[1:]
assert person["code"] == code
initial = status(Path("/data"))
assert bool(initial["last_restore"]) == (stage == "restored")
assert initial["paired"] == (stage != "fresh")
if stage == "fresh":
    exchange(1, person["code"], "You're connected")
number = {"fresh": 2, "restored": 3, "original": 4}[stage]
exchange(number, "Hello from a clean install", "Hello! This is our first conversation.")
assert call("/_seen")["model_keys"]
summary = status(Path("/data"))
assert summary["paired"] and not summary["waiting_for_approval"] and not summary["accounts_down"]
result = {
    "fresh": "fresh install, private pairing and first reply in English",
    "restored": "restored chat answered",
    "original": "original chat answered again without pairing",
}
print("ok   " + result[stage])
