# Before you write code here

**Do not do the work of the harness, nor of the model.** Say first, in the conversation, what you would do if the
person asked you for this in a terminal, with the tools that you have there. The assistant does the same: it is that
harness, with that memory. Code is only for what it cannot do from inside: be woken, reach an account, keep what must
not be lost, and be held back. To read, choose, join, sum up, follow a thread and tell what matters is its part. When
you find yourself choosing how many lines it gets, or how to lay them out so that it understands, you are doing it.

**Use all that the chosen harness has, and accept what it does not.** Do not rebuild what it lacks, nor hold it to
what every harness has in common. Security, persistence, isolation and delivery are ours with any of them.

What it should do in a new case goes in words, as one would tell a person what is expected and not how: in
`computer/HOUSE.md`, or in the `SKILL.md` of an account. The simplest thing that works is the one that stays. A new
piece comes in when use shows that it is missing.

Read @.vibeflow/index.md before changing code.

Why it is built this way is in `docs/architecture.md`. Nothing here may be about one person: it works in another
language, on another model, and with an empty memory.

`ruff check .`, `ruff format --check .`, `mypy` and `pytest` pass before a commit. What depends on what the model does
is tried with the real one.
