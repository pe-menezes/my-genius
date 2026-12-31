# My Genius

My Genius gives one person a persistent assistant in a private Telegram chat. It can work on files,
follow up on reminders and use accounts you connect. Today the assistant runs in Claude Code on a
computer of its own.

Ask it to draft an email while you keep talking. If the connector requires approval to send it,
the service holds the request and shows a card. You can approve it later, decline it or change your
mind. The account's response determines what the service records. A lost confirmation is a reason
to check the account before trying again.

[Architecture](docs/architecture.md) · [Operation](docs/operations.md) · [Backup and recovery](docs/recovery.md) · [Contributing](CONTRIBUTING.md)

## Try a conversation without keys

From a checkout on Linux or macOS, use Bash, Git, Python 3.12 or later and Docker with Compose v2
or later, running Linux containers. The first build downloads the base images, Claude Code, Chromium
and document tools. Leave space for the images and build cache.

```sh
docker compose version
python3 tests/rig/install.py
```

This command copies tracked files into a temporary directory, runs the real installer and starts a
fresh project on an internal network. It pairs a simulated Telegram user, receives a first reply in
English through the real Claude Code CLI and checks that reinstalling cannot overwrite the volumes.
Look for `fresh install, private pairing and first reply in English`. The message and the model's
answer are scripted. No personal credentials or existing memory are needed. It removes the project
when finished.

With `age` and `age-keygen` available on the host, run the same exercise through an encrypted
backup, a restore to new volumes and a return to the original chat. It changes a test note and
document in the recovered project and checks that the originals remain intact.

```sh
python3 tests/rig/install.py --recover
```

## Start your own assistant

Use a machine and Docker daemon you control. The model can run commands inside its computer.
Anyone with administrative access to that Docker host can read its files and the service credentials.
Start with a dedicated test bot and non-sensitive files.

1. Create a new Telegram bot with BotFather. Keep its token private. One installation must be the
   only consumer of updates for that bot.
2. Use `claude setup-token` from a signed-in Claude Code installation to obtain a token for this
   computer. Model calls can consume your subscription allowance.
3. From the checkout, choose a new lowercase project name and run

   ```sh
   bash deploy/setup.sh example
   ```

4. Pick `en` or `pt-BR`, a time zone such as `Europe/Lisbon` and a folder name. Enter the tokens
   at the hidden prompts. The defaults are English, UTC and `Files`.
5. Send the printed pairing code **in a private chat with that bot**. The first matching sender
   becomes the owner. After the confirmation, try “Please create a file called hello.txt containing
   today's date and send it to me.” Check the attachment. Account connectors are optional.

Keep `deploy/example.env` private and back up the volumes. The environment file contains the bot
token and a substitute for the model credential. The real model credential is in the service's data
volume. Use the [operator guide](docs/operations.md) for restarts, updates and diagnosis. Running
setup again is deliberately blocked for an existing project.

## What this installation includes

| Component | Responsibility |
| --- | --- |
| [Service](genius) | Telegram, the clock, account access, policy, approvals, durable queues and the notes hub |
| [Computer](computer) | Claude Code, its tools, the current conversation, local notes and shared files |
| [Reviewer](computer/review.py) | A separate model invocation to assess a site submission |
| [Window](window) | A separate browser for sign-in and steps you take yourself |

The last three containers have no direct network. The service mediates outbound requests. The
[optional front](front) and its identity provider are separate infrastructure. Default Compose
does not publish a web interface. Local notes work with no memory plugin. Synchronization across
machines, speech recognition, the phone browser and some account integrations need
[additional components](docs/operations.md#optional-components).

**Scope and limits.** A connector's rules determine which requests need a card. Website review uses
a model and can be wrong. A restart can recover local work, but external systems can lose a reply
after applying a change. Read the [failure cases](docs/reliability.md) and rehearse
[recovery](docs/recovery.md) before relying on the assistant for important work.

## Develop

Use [uv](https://docs.astral.sh/uv/) with Python 3.14 and the checked-in lockfile. No credentials
are needed for the default suite.

```sh
uv sync --locked
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy
uv run --locked pytest -q -rs
```

See [Contributing](CONTRIBUTING.md) for the real CLI, optional tests, skips and model evaluation.
The [connector guide](docs/connectors.md) walks through account onboarding and extension points.

## License

The repository owner has not selected a project license. The bundled noVNC files carry their
[own terms](genius/static/novnc/LICENSE.txt).
