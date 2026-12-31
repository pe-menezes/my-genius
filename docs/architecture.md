# Architecture

## The idea

On a laptop, a harness opened on a folder with a memory is already a good assistant. It looks things
up, runs programs, notices that a repository is not cloned yet, tries another way when the first fails.
Nobody taught it each case. This project puts that same thing on a server, behind a chat, and adds only
what it lacks there.

So no use case is written in the code. If a request needs a new piece, it is at most a connector for a
new account. And the code never does what the harness would do by itself: it wakes it, takes it to an account, keeps
what must not be lost and holds it back. To read, to choose and to understand is its part.

## Two places

```
   person                    service                                 computer
  ┌────────┐   chat   ┌──────────────────────┐   socket files  ┌──────────────────────┐
  │Telegram│ ◄──────► │ link      telegram   │ ◄─────────────► │ agent ─► harness     │
  └────────┘   cards  │ clock     news       │                 │ hear     projects    │
  ┌────────┐          │ keys      accounts   │   the only way  │ browser  terminal    │
  │ pages  │ ◄─ front │ sites     store      │                 │                      │
  └────────┘          │ door ◄───────────────┼──── out ─────── │ the memory           │
  ┌────────┐          └──────────┬───────────┘                 │ the shared folder    │
  │ laptop │ ◄── notes, files ───┼────────────────────────────►│                      │
  └────────┘                     ▼                             └──────────────────────┘
                 sites, Gmail, Calendar, GitHub, the model       no key, and no network
```

**The computer** (`computer/`) is a container with a disk that lasts. The harness works in it as it would on
a laptop, because the limit is the container and not a list of commands. It has no network at all, not even
an inner one: what it can reach are a few socket files, and each of them is a door of the service
(`genius/wall.py`).

**The service** (`genius/`) has the keys, the chat and the door. It never runs anything the assistant
wrote, and it treats all that comes from the computer as something a stranger could have said.

One pair per person. Two people never share a computer, a key or a database. Two small containers go with the
pair, each with no network and meeting the service in a folder of its own: the *reviewer*, that looks at what
goes to a site in their name, and the *window*, the browser that they take in their hand.

## One conversation

`computer/agent.py` opens the harness once and keeps it open, and `genius/link.py` hands it whatever
arrives. That is why it can answer "noon" while a job is running: a message from the person sends what is
running to the background, as Ctrl+B does in the terminal, and the harness hears it at once and decides
what to do with it. There is no queue of jobs, no split between who talks and who works, and no list of
what may run at the same time.

- **What reaches the person.** What it writes before its first tool, and the last text of the turn. What
  it writes between two tools is a note to itself and stays in the computer: a real model does write "shorten
  the title, then send" there. In the middle of a work it speaks with `say`.
- **It does not grow for ever.** Each step reads the whole conversation again, so one of a long day would cost many
  times what it did in the morning. The harness sums it up by itself, and here it is told to do it sooner.
- **Work in the background still answers.** When a job ends, the harness wakes up by itself, and the agent
  remembers whether the person was waiting for that job.

- **Messages survive a fall.** The service saves each message before acknowledging it in the chat and keeps it
  until the harness takes it in. If the computer falls, it comes back, resumes the same conversation, gets what
  it missed and finishes what it was doing, looking first at what may be done already. If it falls again in
  the middle of the same thing, it stops and says so. An answer is written down too, and insists until the chat
  takes it, also after a fall of the service. What was asked is answered only when its own turn ends well and
  what it wrote got there: a notice that the model is out, or a reminder that rings meanwhile, answers nothing.
- **When the model is out.** The harness tries again by itself. After a few seconds the person is told, once
  and in their language, that the message is kept, and the turn goes on when the model is back.
- **Who asked.** A turn the person opened is answered in the chat, and so is one that a tap on a card opened.
  A turn that an event opened (`<event>`) is silent, and the assistant speaks with its `say` tool if it finds
  it worth it. This is what lets it look at a hundred things and mention one.
- **It does not end by itself.** When it gets long the harness sums up what is behind, as it does on a laptop.
  When they ask for a new one, `new_conversation` closes this one at the end of the turn.
- **By voice.** A voice note becomes text here, in the computer (`computer/hear.py`), with the names of the
  notes of the memory at hand, and the assistant answers it like anything else. It listens to a short note
  quickly, and once more, with care, when it was not sure. It says when it was hard to hear, and only then
  does the assistant show what it understood.
- **What they write while a voice note is heard goes ahead of it**, because it may be about something else. Its
  place is still when it came, in the conversation and in the notes. The assistant is told that there is one
  before those words, and when it is heard, that they came after it. So "no, make it 9,800" corrects the voice
  note that said twelve thousand, and does not lose to it. What is about something else is answered at once, and
  the rest gets one answer. It is told by the name of the voice note, that marks its place in the notes too, and
  never by quoting them: a quote once brought back a name that they had just asked to forget.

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
2. **Holds.** A request that a connector says must wait is frozen, and the person gets a card with all that
   will go out. The assistant is told at once that it is held, and goes on with its life. When the yes comes,
   after five seconds or five hours, the door sends the frozen request itself, once. The next section is
   about that yes.
3. **Keeps it out of the house.** Private addresses do not answer through it.
4. **Writes it down.** Where it went, what was decided and which key was used. Never the content.

### The yes

It is good for exactly what the person saw, and it is not the end. Only the answer of the account makes
something done.

- **What they see is what goes.** A long text comes in parts, in order, and the buttons only after the last
  one got there. If a part does not arrive, there are no buttons and nothing goes. What goes out is always
  inside a quote, so a text that imitates a card stays a text. A field nobody named shows up with its own name.
  An explicit empty field may clear a value. Files supplied in base64 show their name, exact byte count and
  SHA-256 for comparison with the original. The chat receives no copy of the attachment. For a Git push the
  card lists each ref with its old and new object IDs. A pull request description accompanies the submitted
  merge options.
- **One answer can cover several items.** A connector can group the same tool on the same sign-in. The
  database holds the numbered items. The timer only decides when to show them. The group closes before
  the first part is sent. Each item is checked again and answers the account's questions using its own
  details. A new question outside those details needs its own yes.
- **What the account answers is what is told**, on the card and to the assistant: done, not done, or not known,
  in which case it has to look before trying again. That it answered well is not enough. A merge is done when
  GitHub says that it joined, and an answer that is empty, or about another call, says nothing. A site speaks to
  a person, in a page, and a page that refuses comes as well as one that thanks. So there it is never known, and
  the assistant reads the page and looks.
- **It is for how things were.** Before it sends, the door looks again. A message that got an answer, another
  branch to join, or something new at that hour of the calendar stops it, and the assistant is told how it is now.
- **An account may ask again.** Gmail does, before it sends or archives. The door repeats the yes only when the
  question is about what was on the card: the same people, each in the same place. Someone who was in a hidden
  copy and shows up in the open, someone the text of the e-mail merely mentions, a place that we do not know, or
  a question about something else become a card of their own, that says so. For what reaches nobody, like the
  trash, the question may name whoever wrote those e-mails.
- **It dies when it should.** They can give up on it by just saying so (`withdraw`). At the tap, one SQLite
  update checks the message number, the mark of this request, the waiting state and the 24-hour deadline.
  The periodic sweep is only for cards nobody touches. A fall right after the yes is reported as uncertain
  on the next start. The door never retries the send.

There is one road for all of it, in `genius/door.py`. What an answer means is in `genius/rules.py`, what
belongs to one account is in its `connector.toml`, and `genius/telegram.py` only draws.

Reading is free. That is a decision: a page that fools the assistant could make it send out something it
knows, in an address or in a form, and the door does not see through words. What it does guarantee is that
no key leaves, and that nothing a connector marks goes out without a yes.

## Connectors

A connector is a folder. `connector.toml` says where the account lives and what is free, with lists. When lists
are not enough, `connector.py` says what a call is about. `words/` has what the person reads, in each language,
and `SKILL.md` teaches the assistant to use the account. Installed Python runs inside the service, with
access to secrets. Review it like the service itself. Removing the code does not erase an account's data.
Disconnect the account before removing its folder.

- **Accounts with an MCP server** (Gmail and Calendar have official ones) are used by the harness directly, as
  it uses any other. A read-only hint can release an unclassified tool. Local denials, mandatory approvals,
  groups and conditional checks take precedence over that hint. A new tool with no policy or hint waits
  for a yes. A valid empty tool list clears the previous hints, including after a restart. A call that the card could not show, like sending a draft by its number, is
  refused with the way to do it in the open.
- **What a call is about.** `see` in `connector.py` runs in the service, with the key, and may look at the
  account to see which message an id is or whether an event has guests. It can stop a call, put words in
  the place of a number on the card or release an explicitly conditional action. So "dentist on Thursday at ten" goes at once, the same with a guest waits,
  and the card of an e-mail in the trash says who wrote it and about what. What it cannot read is not done.
- **Twenty of a kind are one card** (`together`), and each of them is on it. After the yes each one is looked at
  again, and what is not as they saw it is not done.
- **The habits of an account are its connector's.** Which arguments say who gets it (`who`), how Gmail takes a
  yes when it asks again (`tools.confirm`), that Calendar calls a new guest "Added" in its question
  (`tools.places`), and that Gmail rewrites the links of a plain text, so the same words go as HTML (`tools.html`).
- **One sign-in, one fake key.** A pasted key or a new sign-in is tried on its own before it replaces a
  working one. The door can renew the real key while keeping the same fake. A late renewal cannot replace
  a different sign-in or undo a removal. Even signing in to the same account again starts a new link.
  Cards carry a fingerprint of that link. The door checks it again at the last write, including each item
  on a shared card. If the link changes after a write, the outcome may be unknown.
- **Reading belongs to the same link.** When it changes, the permissions learned from the account, its
  reading position and reminders to catch up start over. The next reminder has a new number. On startup
  the door compares the link in SQLite with the keys on disk, in case the process stopped between writes.
  A phone that has revoked the link is checked before the queue is replayed. Personal notes are independent
  of the link.
- **Accounts with a plain API** (GitHub) are ruled by address. Cloning, branches and pull requests in what is
  theirs are free when the owner and the default branch are known. The default branch, protected names,
  deletions, tags, a merge and what is of others wait. A merge has to say which version it
  is, so GitHub itself refuses one that is newer than what they saw.
- **An account that only speaks through a program** (WhatsApp, `genius/programs.py`) has it running in the
  service, beside the keys, because what it keeps opens the account. The computer gets a copy of what there is
  to read, with a search, and there is no way to send. To write to somebody, the text goes ready to the phone of
  the person, and who sends it is them. The phone is joined with a code on the page. The program lets only one of
  itself into the account, so linking, unlinking and listening take turns, and the months of messages that come
  after the code are neither cut nor told as news.
- **The service applies the policy.** Only `tools.conditional` and HTTP rules with `conditional = true` can
  change from asking to passing on the evidence in a connector's `Finding`. Invalid decisions stop the call.
  This contract catches integration errors. Installed Python is trusted code and has no sandbox here.
- **A connector of one person lives outside**, in the repository of the program it speaks to, and is only
  installed here.

### While a notice is on its way

A notice carries the sign-in that produced it. A card supplies its original link even if the account has
changed by the time the answer comes back. A return from the browser can depend on several site sessions.
The service checks all of them in the transaction that queues the text and advances the reading position.
Replacing a link retires only its pending notices in the same transaction. The outcome of an expired
request stays in the record. Renewing a credential keeps the link and its queue.

The service checks the item again just before writing to the socket. The computer may still be waiting for
the harness, or about to give an unacknowledged message to a new process. Before either handoff it checks
the input number and time against `run/notices.json`, a list the service replaces atomically from SQLite.
The list contains no text or keys. The service removes it before committing a revocation and on startup,
so even a crash before writing its replacement leaves no stale permission. If the list is missing or
unreadable, the computer reconnects for a fresh copy. A reminder that was going along with a retired
notice waits for the next message. A change cannot recall words already handed to the harness or
remove them from a conversation.

On the first upgrade to schema 3, old pending events and card answers have no proof of origin. They are
set aside in `inputs` with `taken=3` until normal retention removes them. The old clock's fixed
`Alarm: ` prefix identifies its wakes. Those, the person's messages, reminders, chat history and nightly
work keep their place. The reading position survives the first adoption of an account. A recurring
instruction to catch up resumes only if its previous link is known and matches.

## It speaks first

Nobody has to ask. Three things wake it, and none of them is an order to speak: it looks, and most of the time
it ends the turn with nothing said.

- **What is said to them**, in WhatsApp and in their mail (`genius/news.py`). Plain code only finds out that something
  came, and since when nothing was read, that it cannot know. The assistant goes and reads, follows the threads and
  keeps what matters, as it would on a laptop if somebody asked it to catch up. Then it says so (`caught_up`), and
  until it does it is told again, from the same hour: an account may not let it read, and to have answered something
  else is not to have read it. How it keeps up is in `computer/HOUSE.md`, once, and what
  is of each account in its `SKILL.md`. The messages are already here, so they are looked at every half minute, and
  it hears of them once people pause. The mail is asked every five minutes, at an address of Gmail that has no limit
  for the day.
- **What changed in an account**, like the calendar. Here the code tells what it is, because it keeps how it was
  before and the assistant cannot know. An event is gone only when the calendar says so of that very event.
- **An account that is linked, that fails, that leaves.** The first look only finds out where to begin. What tells
  something is kept together with where it stopped, so a fall in the middle loses nothing. An account that does not
  answer is told once a day, and what fails in one stays in it. The years of messages that come when WhatsApp is
  linked are news to nobody, whatever their order: what counts is the hour of the link. Taken off, on the page or on
  the phone, what was here of the account goes, and the next one that is linked begins with its own. A file that it
  opens to read has a place of its own for a day, and never touches theirs.
- **Rounds.** Every few hours of the day it looks at everything at once, because the best of what it has to say
  is in two places: a charge in the finance program, and the note that says it was cancelled.
- **The night.** At four it reads the talks of the day, puts its notes in order, and the conversation begins
  again from them. After that the copy of everything is sealed (`deploy/backup.sh`). It is opened before, in
  another place, and with any part missing there is no copy and it fails. One that is more than a day late is told
  to the person, because nobody would notice it until the day that it is needed.

What reaches the person without a model, like a reminder, is told to it with the next thing they say, so that
"done" is understood. What it should say and what it should let go is taught in `computer/HOUSE.md`, in the
words that one would use with a person, and what each person likes goes to their memory.

### Approvals when restoring a copy

The mark on a card survives an ordinary restart. It would also survive a database copy. To keep an old
tap from working again, `deploy/backup.sh` runs `genius/restore.py` on the **staged database** before
sealing it. Only the live service can still accept a tap. Opening a database from before this change
also retires its old cards once, on upgrade.

For a restore, open the archive in a **new private directory**. Run the same step there, even for older
copies. It is safe to repeat on a staged database. For example, from the checkout, with the recovery key
and archive paths in `KEY` and `ARCHIVE`:

```sh
umask 077
work=$(mktemp -d)
age -d -i "$KEY" -o "$work/copy.tar" "$ARCHIVE"
tar -C "$work" -xf "$work/copy.tar"
python3 -I genius/restore.py "$work/my-genius/genius.db"
```

Keep the service stopped while installing the restored files. Use a clean destination including the
database side files. Keep the previous installation separate until verified. A manual SQLite copy also
needs the preparation step. The service cannot distinguish an unprepared byte-for-byte rollback from
an ordinary restart. Never run the preparation command against the live database.

On the next start, before handling taps, the service reports the numbers of cards that were pending at
the time of the copy. It cannot establish the original sign-in from a disarmed card, so the notice
omits its contents and asks the person to check the original account. A recorded yes with no result
also needs checking. Neither case sends anything.

## The clock

`remind` sends its text at the minute, without a model. `wake_me` wakes the assistant with a note, and it
decides whether to speak. Both repeat, by the same rule that a calendar uses (RRULE), at the hour of the wall
where the person is: `zone` moves them all. A reminder may insist until they say that it is done. It leaves the
clock only after it got there: with the chat down it waits, a late one says what time it was for, and one that
has come many times asks whether it still makes sense. What they have to do is not here. It is a note of the
memory, that the assistant keeps, like a person would.

## The voice

A voice note is heard inside the computer (`computer/hear.py`), and nothing of it leaves. The model that hears
gets the names of the notes along, and that is how it writes the name of a friend right. It cuts the silence,
because it hears words in there, then looks only at what was said, and looks again with more care when it is
not sure. A note costs three to five seconds, and ten more when nothing was heard for an hour. The quick look
is one, with no insisting: left to itself, it took a minute over the quiet second at the end of a note. The
answer is to the voice itself: what was understood is only said when it was hard to hear. The sound is deleted
a minute after it was heard. `hear FILE` does the same with a recording or a video, of any length, and the
harness calls it as any other program.

## The memory

The memory is a folder of plain text, with the rules of how to use it. The harness opens it as its working
folder, here and on a laptop alike. Every copy of it meets the others in one git repository, that stays in the
service, and the engine of the memory does the meeting: before each thing they say and after each answer. So
for the memory this computer is one more computer of the person, and nothing of ours had to be written for it.

- **The way in** (`genius/notes.py`) takes two git commands, and a history that only moves forward. Nothing
  that happens in the computer can take from the person what they had already taught. The engine calls `ssh`,
  and here `ssh` is twenty lines that go to that door (`computer/bin/ssh`), so there is no key either.
- **On the laptop** the engine meets the others at each thing they say, and gives it five seconds. From far away
  that is not enough to open a way to the server, and the assistant there did not know what had just been said in
  the chat. So `deploy/laptop.sh` keeps the way open and brings the notes once a minute, with nobody talking.
- **The conversation is in it.** `computer/talks.py` keeps one note a day with what they said and what did reach
  them. That is what makes it one assistant: what was said in the chat is there on the laptop, and a
  conversation that begins here begins knowing the last one. What is said on the laptop goes in there too, each
  thing when it is said. That is a plugin (`deploy/laptop`), that the harness finds in the folder of the memory.
- **To forget** is to take something out of the notes, the talks too, and who does it is the assistant, because
  it knows what they were talking about. "Marina brings the cake, and she is pregnant" loses the second half and
  keeps the cake. For that, what was said has to be in the notes by then. On the laptop it once came a minute
  later, by a program that could not tell one subject from another and left out all that had come before.
  What they wrote to ask for it leaves too: "forget the one about gluten" without its object seemed, later, to
  be about what was left, and a good fact went away.
- **After a forget** the conversation begins again. The harness keeps its own record of each one, so that record
  is burned, and it goes on from the note. When they forget something on the laptop, the engine does not let the
  old conversation of the chat go on, and the same happens.
- **What they said lives in the notes and in the conversation, and nowhere else of ours**, because those are the
  two that a forget reaches. The service blanks each message once the harness has it, and deletes the sound of a
  voice note. The drafts that the assistant made of it are for the assistant to take out, like the notes.
- **The engine is its own project.** It is mounted from outside, at `/opt/memory`. Without it, the memory is still
  a folder of notes, and only here.

## The files

There is one folder of files, and it is the same on both sides: what they send in the chat arrives in it, what
the assistant makes for them stays in it, and `send_file` takes from it and from nowhere else. The laptop keeps
its copy in step by itself (`deploy/laptop.sh`), through the same way in as the notes. It is mounted in the home
of the computer. It was a link once, `find` does not walk into a link, and the assistant said that a file they
had sent did not exist.

## The sites

The browser of the assistant goes out by the door like everything else. What a site knows the person by is as
good as a key, so it stays in the door (`genius/sites.py`): a cookie that no page can read, a token that the page
keeps, a password that they gave. The browser has a fake of each. The fake of a token still says whose it is,
because the page reads that, and only its signature opens nothing. Everything works in it, also a program that
downloads twelve bills at once, and none of it is worth stealing.

Looking is free there. What is not a look goes to the **reviewer** (`computer/review.py`): another model, that
sees this one request and says whether it only looks, whether it acts for the person, or whether it pays. A
rule by words would not do. On a real site, to download a bill and to pay it by card are the same request to the
same address, and only a code inside tells them apart. So the door reads, in the page that the site itself gave,
the name of the button that has that code (`genius/forms.py`), and what is written beside it. Both readers
see this context, the method, destination including the query, and the submitted data. The door keeps the
order of repeated and empty fields, including hidden ones. JSON keeps its structure. A long form can use
up to ten messages before the buttons. An unreadable form, a file upload or a submission too large to
present goes back to the person in their browser before the reviewer is asked.

Cookies and authorization headers stay out of the review. A stored password has a placeholder for sign-in.
If that submission needs approval, or the form contains a recognized private field, the person takes the
browser. These checks cannot identify every secret a site might put inside free text.

Only the last pass for a site can be reused. The session, page context, method, URL, headers and body must
match. A new sign-in, signing out or changing a stored session cookie also retires outstanding cards for that
site. An unanswered review sends nothing.

On a site where they are not signed in, most of what a page sends is the page working by itself, and to look at
all of it would make every search slow. What gives a form away is that it says who the person is. So what has an
address of somebody, or their name, goes to the reviewer too, wherever it goes. A form with a phone and nothing
else still passes.

**Paying is theirs**, and there is no yes for it. The assistant leaves it ready and hands them the browser.

## The person's hands

For a first sign in, a proof of being a person or a payment, they get a button in the chat. It opens a browser
on their phone (`window/`): a plain Chromium in a container of its own, with a screen that goes to a page of
theirs, and with a way out that is not the assistant's. What they type there never passes by it. It begins where
the assistant stopped, with the same cart. When they are done, what the sites gave stays in the door, and the
assistant goes on from there with the fake.

## Their pages, and the front

`genius/page.py` has three pages: the accounts, with the way to link each one, the browser, and the record of
what went out. A key that they paste is tried at once, stays only if it opens the account, and no page ever shows
it again. The service only answers them on a socket file. What stands on the internet is the front
(`front/front.py`), one for all the people of a server. Cloudflare Access asks who they are, the front checks
its signature, and passes one request to the page of that person and to no other. It has no key.

The assistant answers the same in the chat: `record` for what went out, `how_things_are` for the model, the
accounts, what waits and what it all costs. `change` changes the model or the rounds, with a card. When the
settings are broken it does not guess: it says so in the chat and stops, and what they write waits there.

## What is proven

**For real**, on 29 December 2026: a real bot, a real model (Opus 5.6 in Claude Code 2.1.356) and a real Gmail
account, with requests nobody rehearsed.

| Asked | What happened |
|---|---|
| The last bus today, and what day carnival is, five seconds later | one answer with both, and the sources |
| A deck of four slides, and a reminder in the middle of it | file in under a minute, reminder on the minute |
| Three speed tests with pauses, and lunch ideas meanwhile | lunch answered while it ran, average at the end |
| A spreadsheet, with the computer turned off halfway | it came back and delivered |
| The last e-mail | read with a key that renewed itself, seen by the computer only as a fake |
| An e-mail to the person, with a link | it waited two hours at the card; the yes sent it once, Gmail asked again and got the same yes, and it arrived with the link working |
| A long e-mail, and then "don't send it" | two parts, the buttons after them, and the card taken back |
| To archive an e-mail | Gmail asked for a confirmation, the door gave it, and it was archived |
| A photo of a menu, with a rule in the small print | the right sum, and the rule |
| A long research, and then "never mind" | it stopped its own helper in three seconds |
| "The price is now 9,800", said to the assistant of the laptop, and in a new conversation of the chat, "send me the final version" | the right file, with the new price |
| A voice note: who has the key, and a new line in that proposal | the file changed, sent, and the same on the laptop in a minute |
| A recording of a meeting, "what was agreed?" | who does what and by when, and that the proposal was now out of date |
| "Forget the one about gluten" | gone from the notes and from the conversation, and the rest stayed |
| A video by its link, and a page six seconds later | both answered, and it said that of the video it could only open the title |
| By voice, a shopping list with sausage, and in writing, while that was heard, "no sausage, Caio does not eat pork" | one file, with no sausage, and a new conversation knew the list without it |
| By voice, something to keep, and in writing "cancel that reminder" | cancelled at once, and the voice note answered after |

Each of these broke something that a scripted model never would, and the fix has a test: notes to itself
reaching the chat, the answer of a background job going nowhere, a command that kept it deaf, Markdown shown
raw, the word of the door thrown away because Gmail promises the shape of its answers, and the harness
saying no, in the name of the person, to what Gmail asked. On the server came others: a connection to the chat
that is born dead and was waited for a minute, words heard in the silence, a minute lost over a quiet second, a
folder that looked empty, and an answer to nobody after a restart.

On 30 December, with the real model, the real memory and accounts made for testing. The chat was a fake one, except
in the last line, and so were the shop and the electricity site, with real sign ins.

| Asked, or what happened | What it did |
|---|---|
| "Dentist on Thursday at ten", and then with a guest | the first at once, saying what it clashed with, and the second only after the yes |
| Three old e-mails to the trash | one card that names the three |
| An e-mail that nobody answered on the card for a day | it became a draft, and it said so |
| A clinic writes that an exam needs fasting before the 8th; a shop writes about a sale | it spoke of the first, and not of the second |
| A gym charges, and an old note says that it was cancelled | it put the two together, with the message to the gym ready |
| "What did you look at and did not tell me?" | it answered from what it had looked at |
| "How are my orders?", in a shop that wants a sign in | the browser went to the phone, they signed in, and it told the orders. The true cookie was in no file of its computer |
| "Send me the bill of the coffee maker", "cancel the lamp" | the first at once, the second with a card that says "Cancel order" and which one |
| "Cancel the lamp" again, and the shop refuses, in a page like any other | the card said that it was not known yet; it read the page, looked at the order and told why |
| A table for two, on the site of a restaurant with no sign in | a card with the name, the e-mail and the phone before anything went, and then "asked for, and not confirmed yet" |
| An invitation, and something else comes to that hour before the yes | nothing was sent, and it asked which of the two |
| "Buy a paper filter" | it filled the cart and handed them the browser, there, to pay |
| A bill on a site that keeps the sign in inside the page, with a password that they gave | it signed in with the fake one and told how much |
| The site of a museum, that asks for a proof of being a person | it did not try to pass for one, and handed it to them |
| Four in the morning, with the real bot | it wrote down how a proposal stood, saw that two documents disagree about the deadline, and set itself to ask on Monday |

The reviewer saw 27 kinds of request that real pages make by themselves, 14 that act for the person, three common
ones, the buttons of a real electricity site and twelve forms of sites with no sign in. It was right in the 60, in
a second and a half each.

**By old conversations.** An earlier assistant had a set of conversations it had to pass. The ones about the
memory, the files, the voice and the way it talks ran again here, with the real model and the real engine, a
fake chat, and a second computer in the place of the laptop: twenty-five lessons in one of them, with corrections
and falls in between. One more outgrew the window five times, with the window made small, and it still knew the
first thing they had asked. Someone has to read them: there is no judge.

**On a laptop**, nine conversations with the real model and the real engine, seven of them with something to
forget, each in a memory of its own and with a second copy in the place of the server: the right thing left, also
when it was half of a sentence, and the rest stayed on both sides.

**By `tests/rig`**, with the same Claude Code and a scripted model, on every push: no way out except the door, the
real key only on its own site, a yes sent once by the door and answered again when the account asks, a card
taken back, a fall between the card and the yes, the model out and the limit of a plan, a stolen key stopped,
silence on events, and the same conversation after a restart.

**By `tests/rig/review.py`**, on demand with the real reviewer and a simulated shop. It checks a sign-in, a
download, a cancellation, a payment and a reservation with its deciding detail at the end of a long field.

## What is not

- **A site of theirs, with this code.** The shop and the electricity site were made up. An earlier trial of the
  same idea, by hand, was on a real one. A site that scrambles the password before it sends it, or that ties the
  sign in to one device, will want them in the browser each time.
- **A site that serves only one country.** Where this runs is another one, and three of twenty-six that were
  tried there did not open, though they open at the house of the person. The way out of that is in the branch
  `their-own-exit`, and it is not decided.
- **What depends on a model seeing what something is.** The reviewer tells what acts for the person from what does
  not, and outside of the sites with a sign in it only sees what has a name or an address. When nobody asked for
  anything, that the assistant only looks and files, and proposes the rest, is what it was told, and no wall.
- **WhatsApp and GitHub with a real account.** What reads them was tried on made-up ones. Of WhatsApp, the real
  program was also seen on a server up to the code that a phone would take.
- **The front with somebody at the other side of Cloudflare.** Its keys were fetched, and the tokens were made up.
- **The harness with every permission.** So far it runs with a list of allowed tools.
- **A real voice.** The ones it heard were made by a program.
- **Days of use**, and with them how much to speak, that only the person can tell.
- **1Password.** A password is typed in the page of the accounts for now.
- **Codex and OpenCode.**
- **Escaping the container.** Nobody tried. A stronger wall (gVisor or a small virtual machine) fits in the
  same place.
- The words of the connectors in other languages.

## In what order

1. Done: one person, one chat, a real model and Gmail. Requests that nobody planned for.
2. Done: the server, with voice notes, the memory and one folder of files.
3. Done: the accounts, complete: Gmail, Calendar, the person's finance program and GitHub.
4. Done: it speaks first, with events from the accounts and from WhatsApp, repeating reminders and to-dos.
5. Done: the browser in the person's hand, passwords, the sites with a sign in, and their pages.
6. The move from the old assistant, with the backup. It was rehearsed whole with the test account, there and back,
   and with something failing at each step. The second harness comes after.
