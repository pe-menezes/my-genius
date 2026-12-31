# What the checks establish

Use fabricated messages, accounts and notes. Keep the old deployment running or stopped as agreed
with its owner. Never run two consumers on the same bot. Treat a test of a provider double and a
test of the provider as distinct evidence.

## Default suite

Follow [Contributing](../CONTRIBUTING.md). The suite uses temporary homes, SQLite, Git, local
sockets, processes and scripted peers. Tests inject restarts and failures around the durable
checkpoints described in [reliability](reliability.md). Read the skip reasons from `pytest -rs`.

- The laptop tests require macOS.
- Two encrypted round trips require `age` and `age-keygen`. A test envelope also exercises
  archive handling independently of encryption.
- The sync tests look for a compatible engine at `/opt/memory` or `GENIUS_MEMORY`. Supply its
  source directory, with `scripts/juntar.py`, **never a person's notes**. Tests create their own hub.

## Real CLI with simulated providers

With Docker running Linux containers, run from the repository root.

```sh
docker build -f genius/Dockerfile -t my-genius-service .
docker build -f computer/Dockerfile -t my-genius-computer .
bash tests/rig/up.sh
```

The [driver](../tests/rig/drive.py) sends input while the CLI is working, interrupts processes,
checks approvals and inspects the effects at a simulated mail account. The CLI and service are real.
Telegram, model output, mail and speech recognition are scripted. Each run uses disposable resources
and a loopback port. To exercise sync, set `ENGINE` to the same source directory used above.

Use the separate [Compose installer check](../README.md#try-a-conversation-without-keys) for pairing,
first use, settings, recovery on new volumes and a return to the original volumes. Each stage
requires a new reply. Only the first stage permits pairing. It starts without a memory engine.
The first build needs network access. The fixture services run on an internal network. A successful
run does not validate a real subscription or bot.

## Model judgment

Opt in from a machine with an authorized Claude Code sign-in. This uses five model calls against
synthetic requests and can consume subscription allowance. Run it separately from the default suite.

```sh
uv run --locked pytest -q tests/rig/review.py
```

The [reviewer exercise](../tests/rig/review.py) expects login and download to proceed, a cancellation
and a reservation to wait for a card, and payment to return to the person. It checks the actual
decision and what reached the fictional shop. Record the model and CLI versions, failures and reruns.
Passing these examples gives no general guarantee about unfamiliar sites.

For the conversation itself, use a separate opt-in exercise with the same local sign-in. This
uses two fresh CLI processes, synthetic requests and a chat sink. Tools and persistent CLI
sessions are disabled. The service link, agent, model, delivery receipts and daily notes are real.

```sh
uv run --locked pytest -q -s tests/rig/conversation.py
```

The exercise checks a follow-up in English after a message in Portuguese, recovery from the
notes without a CLI session, and a request for clarification. Read the last answer. It should
resolve the ambiguity between fifteen and fifty before ordering. That input uses a scripted
transcript and warning, so the test cannot evaluate speech recognition.

## Before moving an installation

1. Keep the old code, matching environment, data and a verified backup. Practise the
   [move and return](recovery.md#moving-between-installations) with test credentials first. Check the owner, notes, files,
   pending work and the ability to converse on both sides.
2. Check simultaneous messages, a restart during work, delayed decisions and a changed or removed
   account. Count external effects. Reconcile uncertain actions before requesting them again.
3. Interrupt a watcher and a model turn separately. Check what is still waiting and whether it
   resumes. Check an empty installation and a second language.
4. Use authorized test accounts for live integrations. Listen to actual recordings and compare the
   person's intent with the transcript and reply. Include unclear speech. A synthesized sample can
   exercise the decoder, but cannot answer this question.
5. Observe real use across days, including memory continuity, reminders, unnecessary interruptions
   and the daily backup. Advancing a clock tests a schedule only. Obtain the owner's decision before
   a live cutover.

## Historical evidence

The project notes from 29–30 December 2026 describe an earlier bot, a real model and Gmail,
a delayed send, file and memory work, test accounts and a set of 60 site decisions. The notes also
describe limitations including synthetic voice, mock sites and untested identity-provider behavior.
The original record is preserved in Git (`git show 07844bf:docs/architecture.md`, “What is proven”
and “What is not”). Recheck the affected paths on the revision to be deployed. Historical trials
cannot certify a later implementation or a particular account.
