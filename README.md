# My Genius

A personal assistant that lives in a chat, remembers the person and works on a computer of its own.

The work is done by a harness (Claude Code today, Codex and OpenCode next), free inside that computer.
It picks its tools, browses, writes code, makes files and splits its own work. **The Genius only does
what no harness does alone**, and that is six things:

1. **Talk.** The chat, and one conversation that stays open.
2. **Remember.** The same memory, whatever harness is running.
3. **Wake.** The clock, and what happens in the accounts.
4. **Keep the keys.** The computer only ever holds fake ones.
5. **Hold.** What moves money, reaches someone or goes to production waits for a yes.
6. **Care for the computer.** Turn it on, update it, back it up.

For every new piece there is one question: does the harness already do this alone? If it does, the
piece stays out. How it all fits is in [docs/architecture.md](docs/architecture.md).

## State

It runs on a server for one test account: the chat, voice notes, the memory, one folder of files shared
with the laptop, the door, the keys, requests for the ok and the clock. What is proven and what is not is
written, line by line, at the end of the architecture.

## Try it

```bash
uv sync && uv run pytest -q
```

```bash
docker build -f genius/Dockerfile -t my-genius-service . && docker build -f computer/Dockerfile -t my-genius-computer . && bash tests/rig/up.sh /tmp/rig && python3 tests/rig/drive.py
```

The second one runs the real harness in the real images against a fake world: a scripted model, a mail
account and a Telegram. It needs no key.

No key, address or name of anyone belongs in this repository. They live in the volume of each person.
