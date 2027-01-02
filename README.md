# My Genius

**You should be able to change the AI without changing your assistant.**

My Genius is a self-hosted personal AI assistant with a computer of its own. You talk to it in a
private chat. It keeps working while you're away.

Sometimes it speaks first.

[Start your own assistant](#start-your-own-assistant) · [Try a scripted conversation](#try-a-conversation-without-keys) · [Architecture](docs/architecture.md) · [Operations](docs/operations.md) · [Contributing](CONTRIBUTING.md)

## The idea

Two things are happening at once.

- **AI is getting more capable.** New models can tackle harder problems. The software that runs
  them gets better at using tools and coordinating work.
- **Your assistant is getting to know you.** It learns who you work with, how you like things
  done, and what you've promised to do.

We want those gains to add up. Imagine switching to an AI released this morning. Before you
even ask, it helps you keep a promise you made six months ago.

> Your supplier just emailed the new prices. You told Ana on WhatsApp you'd send her a revised
> quote as soon as prices changed. I've drafted it. Want to take a look?

## How it works

Once you [connect Gmail and WhatsApp](docs/connectors.md#link-a-supported-account), a new email
can wake the assistant. It can follow up on a promise you made in another conversation, use
last month's quote from your shared folder as a template, and
[decide when to speak up](computer/HOUSE.md#when-you-speak-first). You don't have to set up a
workflow for that.

My Genius gives the assistant an isolated computer on a machine you control. It can browse the web,
write and run code, create documents, and work on a task while you keep talking. Its memory lives
in plain text files you can read, edit, and back up. A new session can pick up where you left off.

The agent chooses how to do the work. My Genius wakes it up, keeps your account credentials
outside its computer, and enforces the rules for each account. For example, the Gmail connector
lets the assistant save a draft on its own. Sending the email requires your approval in chat.

## What works today

Each installation serves one person. You talk to your assistant in a private **Telegram** chat.
**Slack** is the next channel we're considering.

You can switch models within **Claude Code**. Ask your assistant which models are available,
choose one, and approve the change in chat.

Claude Code is the only harness My Genius supports today. A harness manages the model's session
and gives it tools. Switching harnesses while keeping the same assistant is a
[design goal](docs/architecture.md#design-principles).

You can [connect Gmail, Google Calendar, GitHub, and WhatsApp](docs/connectors.md). These accounts
are optional. The WhatsApp connector reads synced messages and leaves sending to you.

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

### Scope and limits

A connector's rules determine which requests need an approval card. You can approve or decline
those requests later. Website review uses a model and can be wrong. If a service applies a change
and its confirmation gets lost, check the account before trying again. Read the
[failure cases](docs/reliability.md) and rehearse [backup and recovery](docs/recovery.md) before
relying on the assistant for important work.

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
