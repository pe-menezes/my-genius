# Contributing to My Genius

Start with [the product](README.md), [the project rule](AGENTS.md) and the
[architecture](docs/architecture.md). Describe what you would do for the person in a terminal
with the same tools and memory. The assistant can do that work too.

- To change how it handles a situation, explain the expectation in [HOUSE.md](computer/HOUSE.md)
  or the connector's `SKILL.md`. Try it with a real model, including an empty workspace.
- Use code for what has to hold with any harness: [security, persistence, isolation and
  delivery](docs/architecture.md#the-harness-and-the-genius). Examples include waking it up, calling
  an account, keeping data through a restart and stopping a write until the owner agrees. Do not
  rebuild here a capability that the harness lacks. A requirement to prevent an action belongs at the
  boundary that can actually stop it.
- Keep account details in the [connector](docs/connectors.md). Use the person's time zone and
  language. A new install must work for someone with no history here.

## Work locally

Use Git, [uv](https://docs.astral.sh/uv/) and Python 3.14 on Linux or macOS. CI uses uv 0.10.11.
Install `age` and `age-keygen` to include encryption. Use a checkout with no personal data.
Run these commands from its root before committing.

```sh
uv sync --locked
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy
uv run --locked pytest -q -rs
git diff --check
```

If a dependency changes, update `pyproject.toml`, run `uv lock` and review the lockfile diff.
The service and front use Python 3.14. The computer image, the macOS helper and the scripts that a
host runs to install or recover have older targets in [pyproject.toml](pyproject.toml), and
[a test](tests/test_runtimes.py) holds the formatter to them. Exercise the affected runtime as well.

## Choose a check that could catch the bug

| Change | Start here |
| --- | --- |
| Lost, repeated or cancelled work | [Conversation](tests/test_conversation.py), [delivery](tests/test_delivery.py) and [notices](tests/test_notices.py) |
| State on disk | [Migrations](tests/test_migrations.py), [backup](tests/test_backup.py) and an [isolated restore](docs/recovery.md) |
| Account or approval | [Accounts](tests/test_accounts.py), [policy](tests/test_policy.py), [approvals](tests/test_approvals.py) and [record](tests/test_record.py) |
| Screen, forms or site reviewer | [Window](tests/test_window.py), [page](tests/test_page.py), [hand-over](tests/test_hand_over.py), [sites](tests/test_sites.py) and [real-model evaluation](docs/validation.md#model-judgment) |
| Install, CLI protocol or packaging | [First conversation](README.md#try-a-conversation-without-keys) and the [container exercise](docs/validation.md#real-cli-with-simulated-providers) |

For a fix, first reproduce the symptom. Assert the effect at its destination and the state after
a restart when relevant. Try a failure between acceptance and acknowledgement. Use synthetic
fixtures and a disposable home. The [validation guide](docs/validation.md) explains optional
dependencies and what each exercise can establish.

## Hand off a change

Keep each change small enough to review independently. Include the reason, the regression test,
commands run, skips, remaining uncertainty and any effect on upgrades or recovery. If a stored
format changes, include its migration and try an older snapshot. If a guarantee changes, update
the corresponding guide.

Keep real names, messages, keys, account IDs, archives, environments and production logs out
of commits and bug reports. Use a private report to the maintainer for sensitive issues.
Keep local verification separate from publishing or updating a live installation.
