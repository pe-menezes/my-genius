# Architecture

## Design principles

A harness manages the model's session and gives it tools. Today, My Genius supports Claude Code.
Consider how two design principles apply to [the quote for Ana](../README.md#the-idea).

1. **If the harness gets better tomorrow, the assistant should get better with it.**
   The service [wakes the assistant](#what-wakes-the-assistant) when the price list arrives.
   The assistant uses the harness's own tools to find an earlier quote and draft a new one.
   Better search and document editing can help with the next quote without a change to the service.
2. **If the harness disappears tomorrow, the assistant should live on.**
   A replacement should be able to find the promise to Ana in the assistant's [notes](#notes-voice-and-files).
   It should still need your approval to send her the quote. The service keeps the
   [account credentials and approval rules](#following-an-account-request) outside the harness.

## Where behavior belongs

The starting point is a person at a terminal with a capable assistant, a working directory and a
memory. Claude Code can read, choose tools, follow a thread, run programs and decide what matters.
Keep that judgment there. The surrounding service gives it a persistent place to work, wakes it,
provides controlled access to accounts and records what the person must be able to rely on.

A new behavior usually belongs in [HOUSE.md](../computer/HOUSE.md) or an account's `SKILL.md`.
Write code when the system must enforce a rule, preserve state, translate a protocol or do something
while the assistant is asleep. No use case is written in the code. A request that needs a new piece
needs at most a connector for a new account.

## The harness and the Genius

The Genius runs one harness at a time and uses everything it offers natively, including sub-agents,
background work, compaction, sessions and plugins. When a message arrives during a long job, the
computer asks the harness to move that job to the background, as a person would do in the terminal.
There is no job queue here, and no split between a talker and a worker.

The limits of the chosen harness are accepted too. Do not rebuild a capability it lacks, and do not
hold it to what every harness has in common. Prefer a native capability to a piece of this code when
it really replaces the piece and keeps the product's guarantees. Four of those belong to the Genius
with any harness.

- **Security.** Credentials, connector policy and the person's approval stay at the door.
- **Persistence.** Messages, reminders, approvals and notes outlive a session and the harness itself.
- **Isolation.** The limit is a container with no network, not a list of allowed commands. Inside it
  the harness has every permission.
- **Delivery.** A request is answered by its own turn. An uncertain effect is reported, not repeated.

They explain three pieces that may look like exceptions. Claude Code's own memory is off, because the
memory is the person's and is shared, backed up and forgotten as one. Reminders do not rely on its
scheduler, because they have to ring with the model out or the harness closed. Voice notes become text
before they reach it, because transcription is part of adapting the communication channel.

Claude Code is the only harness today. Its protocol is in [Claude](../computer/claude.py) and the
[reviewer](../computer/review.py), and the image, the startup script, the laptop plugin and the list of
models know it too. There is no common interface. Adding a second harness will show which parts
generalize.

## Deployment boundary

```text
                           one installation per person

Telegram <-----> service <----Unix sockets----> computer
                    |                            Claude Code, tools, notes
                    +---------Unix sockets----> reviewer
optional front ---> |                            one site request per model session
                    +---------Unix sockets----> window
                    |                            user's interactive Chromium
                    v
              model provider, sites and connected accounts
```

[Compose](../deploy/compose.yaml) gives the service outbound networking. Each other container has
its own loopback and no direct external network. The computer can execute arbitrary commands and
is treated as untrusted by the service. The reviewer and window have separate socket directories.
The host administrator controls all four. A host running multiple installations must also isolate
their credentials, volumes, socket permissions and operators.

## Following one conversation

1. [Telegram](../genius/telegram.py) pairs a private chat, checks the owner and advances the update
   checkpoint after handling the message. [Store](../genius/store.py) records the input and its
   source ID. Receiving the same update again can reuse the existing work.
2. [Link](../genius/link.py) forwards a queued input over a Unix socket and replays unheard inputs
   when the computer reconnects. [Agent](../computer/agent.py) hands it to the current CLI session.
   The computer acknowledges acceptance separately from completing the answer.
3. [Claude](../computer/claude.py) translates the CLI stream. [Conversation](../computer/conversation.py)
   tracks who is waiting, which background jobs belong to which turn and when a session can change.
   A new message can reach the harness while another job runs. Intermediate model text between tool
   calls stays local. A background task can answer its original turn after a later turn has begun.
4. [Delivery](../computer/delivery.py) saves outgoing events with receipt IDs in
   `~/.genius/waiting`. [Service](../computer/service.py) replays them until acknowledged.
   SQLite commits the receipt and effects together. A completed turn only answers its own inputs
   when the last delivery was confirmed after its latest request. A reminder or outage notice cannot
   count as that answer.
5. The service records an attempt before sending to Telegram. An interrupted attempt may already have
   reached the person. Recovery reports uncertainty. Pending attachments use a snapshot of the bytes,
   so editing the file afterwards cannot change a queued delivery.

The CLI can compact a long conversation. A configuration change can reopen the same session.
A new conversation starts when the current work permits. An interrupted turn gets one recovery
attempt, with instructions to check external effects. Repeated failures stop the turn. A stopped
or abandoned turn cannot be completed by the person's next message. The [reliability guide](reliability.md)
maps interruptions to the durable records and explains the choice of protocol libraries.

## Following an account request

A program in the computer uses the configured proxy. For intercepted HTTPS the computer trusts
the service's local CA. The [door](../genius/door.py) inspects the destination, checks address
restrictions and enforces [connector policy](../genius/rules.py). [Keys](../genius/keys.py)
substitutes service-held credentials for the intended host. The computer receives placeholders
for managed credentials. It can still read information that a person or an account gives it,
including private documents. A permitted read may convey data in its URL.

[Approvals](../genius/approvals.py) owns the lifetime of a held request. Telegram renders the card,
SQLite claims the decision and the door executes the frozen request. Settings changes use the same
approval lifecycle.

- **Presentation.** Visible fields include empty values and unfamiliar arguments. A long card is sent
  in order with buttons on the final part. An incomplete card cannot authorize a send. Embedded file
  metadata includes the byte count and SHA-256. Compare it with the intended file before approving.
  A Git push lists the old and new object IDs for each ref. The payload and the card have distinct
  storage and retention needs.
- **Grouping.** A connector can group compatible items from the same sign-in. The group closes before
  the first part is delivered. Each item is checked again and can have a different outcome.
- **Claim.** A tap must match the Telegram message, the card's mark, the waiting state and its
  24-hour deadline in a single update. Withdrawal, a repeated tap or a restored card cannot claim it.
  Periodic cleanup also expires untouched cards.
- **Revalidation.** The current sign-in and the connector's view of relevant account state must still
  match. A different head commit, calendar conflict or changed recipient can stop the action. When
  an account requests confirmation, only a question covered by the card can reuse that decision.
  Changes in address roles such as moving a hidden recipient to a public field require a new decision.
- **Outcome.** The service records an attempt before sending bytes and interprets the application
  reply. A successful transport alone cannot prove a merge. A generic website page can require an
  explicit check. The final approval result and its notice are committed together. A crash following
  an approval can leave an uncertain effect. The service does not retry that write.

See [connecting accounts](connectors.md) for sign-in, trusted connector code, policy precedence
and examples.

## Sign-in changes and pending work

A new sign-in is tested before it replaces an account. Credential renewal retains the sign-in identity.
Linking again creates a new identity, even for the same provider account. An old refresh cannot undo
a removal. Startup compares the SQLite identity with credentials on disk. Revoked phone sessions are
checked before normal replay.

A notice carries the sign-in that produced it. A browser return depends on the session of its site.
The service checks it in the transaction that queues the text and advances a reading position.
A link change retires only pending notices for the affected identity. The service checks again just
before writing to the socket.

The computer checks an input's number and timestamp against `run/notices.json` before handing a
notice to the harness, including after a restart. SQLite is authoritative. The atomically replaced
list contains no credentials or message text. It is removed before a revocation commits and on
startup. A missing or unreadable list triggers reconnection. Words already given to a model or
written in personal notes cannot be recalled by changing an account.

On an upgrade from a format without notice provenance, old unbound events and card responses are
retired. Legacy clock wakes are identified by the old fixed `Alarm: ` envelope. Personal messages
and clock work stay queued. If an earlier read was never confirmed, the first binding keeps the
watcher's position and queues one warning for the installation. It carries no account data or
read instruction. A confirmed read stays closed.

Early releases kept some frozen requests after a final decision.
An upgrade preserves that decision and clears the obsolete payload before recovering notices.
A waiting card without evidence of its original sign-in or site session loses its authority.
See the [ordered migrations](../genius/schema.py).

## What wakes the assistant

- [Clock](../genius/clock.py) handles one-off and recurring reminders. A one-off retains its instant.
  A recurrence follows wall time when the person's zone changes. A reminder queues its text for the
  chat. A wake queues work for the harness. The next clock state commits with those queues. Confirmed
  reminders become context for the next message, so the person can say “done”. A to-do list is a note
  that the assistant keeps, not a record here.
- [News](../genius/news.py) runs a bounded watcher per account. The first read establishes its
  starting point. An incomplete read leaves the old checkpoint. WhatsApp uses arrival order after
  the pairing cutoff. A catch-up notice has a number so a stale acknowledgement cannot clear the
  next one. The assistant reads the account and confirms with `caught_up`. For messages and mail the
  code reports only that something came, because the assistant can read and judge it. For a calendar it
  reports the change, because only the checkpoint knows how it was before.
- [Rounds](../genius/__main__.py) invite the model to look across accounts during waking hours.
  The nightly prompt asks it to reconcile the notes. A scheduled backup is a separate operator
  responsibility. An event turn is silent unless the assistant chooses to speak. That lets it look at
  many things and mention one.

## Notes, voice and files

The memory is a folder of plain text that the harness opens as its working directory.
[Talks](../computer/talks.py) writes daily notes under `~/Genius`. When a new conversation needs
context, the computer can seed it from recent notes. An optional external memory engine synchronizes
them with a private Git hub through [the notes socket](../genius/notes.py) and a small
[SSH adapter](../computer/bin/ssh). This computer is then one more copy of the person's memory, like
their laptop. The service admits two Git commands and enforces forward-only history. The optional
[macOS integration](../deploy/laptop.sh) maintains a separate client.

Forgetting a topic requires the assistant to edit the relevant notes, because only it knows what the
topic covers. The computer can discard old CLI sessions when starting over. Those are the two places
that forgetting reaches, so the service blanks accepted input text and must not keep it elsewhere.
Approval records, backup archives, Git history and external providers have their own lifetimes.
Editing a note cannot guarantee erasure across all of them.

[Voice transcription](../computer/hear.py) needs local model weights. The computer can transcribe
audio while later text reaches the harness. A decoder failure rejects the note. Whisper's
repetition signal or low confidence can trigger a second pass. A warning from either pass
stays with the transcript in the conversation and the notes. Clear-sounding mistakes remain
possible. No recognized words could also mean that speech was lost in noise. The text
can reach the model provider like any other input.

The shared documents folder is mounted in both containers. It is not a link, because programs such as
`find` do not walk into one. The file tool resolves the requested path inside that folder.

## Sites and the person's browser

[Site state](../genius/sites.py) keeps managed cookies and tokens on the service side. The assistant
can work with substitute values. A page can still return personal data. For a reviewed submission
the service uses [form parsing](../genius/forms.py) to show the method, destination and fields, along
with possible controls from the site's HTML. It preserves duplicate URL-encoded fields and JSON
structure. The labels are hints. Unsupported bodies, uploads and submissions too large to present
go back to the person.

Downloading a bill and paying it can be the same request to the same address, and a list of rules
cannot tell them apart. So the [reviewer](../computer/review.py) is a model. It gets a single request
without tools or access to notes. Cookies and authorization headers stay out of its prompt. Submitted
data can still be private.
A missing review blocks the request. A previous pass can be reused only for the same session,
context, headers and payload. A payment decision hands the site back to the person.
Detection on unsigned sites uses limited signals such as names and email addresses. The reviewer
can misclassify a request. This is a material limitation of website automation.

The [window](../window/window.py) is a separate Chromium, with one profile for what the person opens for
themselves and another for what the assistant asks for. Playwright transfers state at the edges of the
session. The user interacts through the screen relayed by [Page](../genius/page.py).
Each button has its own address, and what it opens is kept with its message. The plain address is a
browser only for the person, even while a request waits. At each one they see, open and end only what
belongs to it. The browser itself keeps which button opened it, because two taps can come together and
the service can fall between two steps. There is one browser. When it is open for something else, the
page says so and opens nothing by itself.

“Done” hands over [one site](reliability.md#where-one-site-ends), which the assistant names when it asks
and the page shows all along. What any other site knows the person by does not leave the browser. So
they can sign in through somebody else, like Google, and the assistant gets the site and not that
account. It gets nothing when they did not see the site there.

Pages are served via a Unix socket. The [optional front](../front/front.py) verifies Access tokens
and maps an authenticated email to a single service socket.

For the deployment prerequisites, data locations and troubleshooting steps see
[operations](operations.md). For a restart, restore or rollback see [recovery](recovery.md).
[Validation](validation.md) distinguishes the automated suite, real-model exercises and remaining
field work.
