# Architecture

## The idea

On a laptop, a harness opened on a folder with a memory is already a good assistant. It looks things
up, runs programs, notices that a repository is not cloned yet, tries another way when the first fails.
Nobody taught it each case. This project puts that same thing on a server, behind a chat, and adds only
what it lacks there.

So no use case is written in the code. If a request needs a new piece, it is at most a connector for a
new account.

## Two places

```
   person                    service                                 computer
  ┌────────┐   chat   ┌──────────────────────┐    one line     ┌──────────────────────┐
  │Telegram│ ◄──────► │ link      telegram   │ ◄─────────────► │ agent ─► harness     │
  └────────┘   cards  │ clock     tools      │                 │ the memory folder    │
                      │ keys      store      │   the only way  │ projects, browser,   │
                      │ door ◄───────────────┼──── out ─────── │ terminal, files      │
                      └──────────┬───────────┘                 └──────────────────────┘
                                 ▼                              no key, no other network
                 sites, Gmail, Calendar, GitHub, the model
```

**The computer** (`computer/`) is a container with a disk that lasts. The harness runs in it with every
permission, because the limit is the container and not a list of commands. It has no route to the
internet: its only network has the service on it.

**The service** (`genius/`) has the keys, the chat and the door. It never runs anything the assistant
wrote, and it treats all that comes from the computer as something a stranger could have said.

One pair per person. Two people never share a computer, a key or a database.

## One conversation

`computer/agent.py` opens the harness once and keeps it open. `genius/link.py` hands it whatever arrives
and passes on what it says, as it says it. That is why it can answer "noon" while a job is running: a
new message reaches the harness in the middle of its work, and the harness decides what to do with it.
There is no queue of jobs, no split between who talks and who works, and no list of what may run at the
same time.

- **Nothing is lost.** A message is written down before anything else and stays until the harness says it
  took it in. If the computer falls, it comes back, resumes the same conversation and gets what it missed.
- **Who asked.** A turn the person opened is answered in the chat. A turn an event opened (`<event>`) is
  silent, and the assistant speaks with its `say` tool if it finds it worth it. This is what lets it look
  at a hundred things and mention one.
- **The end of the day.** A new conversation opens once a day, after the memory settled what mattered.
  *Not built yet.*

### Another harness

An adapter is one class in `computer/agent.py` with five verbs: `open`, `tell`, `events`, `stop`, `close`.
Claude Code keeps one process with streaming input. Codex has `app-server` with `turn/steer`, and OpenCode
has `serve`. What a harness learns to do next arrives by updating the image, with nothing to change here.

## The door

Sites, accounts, code and the model itself are all HTTP, so one proxy (`genius/door.py`) sees everything
that leaves. The computer trusts its certificate, and nothing else does. It does four things.

1. **Swaps the keys.** The computer has `genius-gmail-…`. On the way to Gmail, and only to Gmail, it becomes
   the real one. Sent anywhere else, the request stops. The model's own key works the same way, so a
   program that reads the whole computer finds nothing worth taking.
2. **Holds.** A request that a connector says must wait is frozen, byte by byte, and the person gets a card
   with the very content that will go out. A quick yes goes on as if nothing had happened. After a few
   seconds the assistant is told it is held and goes on with its life; when the yes comes, the door sends
   the frozen request itself, once, and tells it how it ended. A no is final. A day without an answer too.
3. **Keeps it out of the house.** Private addresses do not answer through it.
4. **Writes it down.** Where it went, what was decided and which key was used. Never the content.

Reading is free. That is a decision: a page that fools the assistant could make it send out something it
knows, in an address or in a form, and the door does not see through words. What it does guarantee is that
no key leaves, and that nothing a connector marks goes out without a yes.

## Connectors

A connector is a folder: `connector.toml` says where the account lives and what is free, and `SKILL.md`, when
there is something to teach, says how to use it. The Genius knows this shape and has no line of code about
any account. Take the folder away and the account is gone, with all that came with it.

- **Accounts with an MCP server** (Gmail and Calendar have official ones) are used by the harness directly, as
  it uses any other. The rule names the tools that are free. **A tool nobody ruled waits for the yes**, so a
  power that appeared yesterday never starts free.
- **Accounts with a plain API** (GitHub) are ruled by address. Cloning, branches and pull requests are free;
  what reaches the main branch waits.
- **The brake is never the connector's.** It says what each action is, the service decides. A connector that
  could release itself would be a way around the person.
- **A connector of one person lives outside**, in the repository of the program it speaks to, and is only
  installed here.

**Events** are how a connector wakes the assistant: a message arrived, an expense nobody could classify.
Plain code asks the account now and then and only wakes the harness when there is something new. The
[Events extension of MCP](https://modelcontextprotocol.io/extensions/events/overview) is the shape to follow.
*Not built yet.*

## The clock

An alarm has two kinds. `remind` sends its text at the minute, without a model. `wake_me` wakes the assistant
with a note, and it decides whether to speak.

## The memory

The memory is a folder of plain text, with the rules of how to use it inside. The harness opens it as its
working folder, on the server and on a laptop alike, so for the memory the assistant's computer is one more
computer of the person. It is kept by its own engine, in its own repository. *Not connected yet.*

## The person's hands

For a first sign in, a proof of not being a robot or a payment, the person takes the browser: a separate one,
beside the service, seen from the phone. What is typed there never enters the assistant's computer. When they
are done, the door keeps the real cookie and the assistant goes on with a fake. *Not built yet; the swap was
proven on a real site, by hand.*

## What is proven

By `tests/rig`, with Claude Code in a container and a scripted model:

| | |
|---|---|
| The harness works with no internet, only through the door, and the model gets the real key | yes |
| Same conversation from message to message, and after the computer restarts | yes |
| A message in the middle of a job reaches the harness before the job is delivered | yes |
| A free tool runs, a sending waits, a quick yes goes on, a slow yes is sent by the door, once | yes |
| A stolen key does not leave, and there is no network around the door | yes |
| An event stays silent, and the assistant can speak first | yes |

## What is not

- **The harness with every permission.** The rig runs it with a list of allowed tools.
- **A real model making the choices**, with a memory and requests nobody rehearsed. The next step.
- **Real sign in to Google**, and renewing it.
- **The browser through the door.** It worked in an earlier trial, not with this code.
- **Codex and OpenCode.**
- **Escaping the container.** Nobody tried. A stronger wall (gVisor or a small virtual machine) fits in the
  same place.
- Cards longer than a message, and the words of the connectors in other languages.

## In what order

1. One person, one chat, a real model, no account. Requests that nobody planned for.
2. The memory folder.
3. Gmail and Calendar, with events. This is when it starts to speak first.
4. The person's browser, passwords and the sites with a sign in.
5. The other accounts, the backup, the second harness.
