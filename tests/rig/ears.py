"""Ears with no model: what a voice note says is written in it."""

import json
import sys

for line in sys.stdin:
    with open(line.strip()) as file:
        print(json.dumps({"text": file.read()}), flush=True)
