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

It runs on a server for one test account. The chat and voice notes, the memory, one folder of files shared with
the laptop, Gmail, Calendar, a finance program and the sites where the person is signed in. It speaks first when
something matters, keeps the to-dos and the reminders, and puts its notes in order at night. What waits for a yes
goes on a card in the chat, and three pages have the accounts, the browser that the person takes in their hand,
and the record. What is proven and what is not is written, line by line, at the end of the architecture.

## Try it

```bash
uv sync && uv run pytest -q -rs
```

```bash
docker build -f genius/Dockerfile -t my-genius-service . && docker build -f computer/Dockerfile -t my-genius-computer . && bash tests/rig/up.sh
```

The second one runs the real harness in the real images against a fake world: a scripted model, a mail
account and a Telegram. Each run has its own temporary containers, volumes and port. It needs no key.
To include the memory engine, point `GENIUS_MEMORY` for pytest or `ENGINE` for the rig at its source
directory. Both use fresh notes. The model and the voice in the rig are scripted.

To exercise the real site reviewer separately, run `uv run pytest -q tests/rig/review.py`. This uses the
local Claude Code sign-in and five model calls. The shop, credentials and chat are fixtures. The regular
suite does not call a model.

No key, address or name of anyone belongs in this repository. They live in the volume of each person.
