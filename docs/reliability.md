# Reliability and implementation choices

The service runs one SQLite database per person. A local commit and an external effect have different failure modes. The service can commit a decision and pending work together. Only the destination can confirm the effect.

## Where work survives

| Interruption | Durable evidence | What happens next |
| --- | --- | --- |
| A card waits for a tap | Frozen request and account binding in `asks` | A tap claims the request once. A changed sign-in, expiry or restored copy invalidates it. |
| A write may have reached an account | Attempt in `door` and the claimed card | Recovery reports uncertainty. Inspect the account before trying again. A successful HTTP status may still carry an application error. |
| A watcher finds something new | Account-bound input and checkpoint in one transaction | A failure before commit leaves the previous checkpoint. A later account change retires the old notice. |
| The assistant accepts a message | `inputs` records the handoff and the turn | Acknowledging input and completing a turn are separate. The computer keeps outgoing events on disk until the service accepts their receipt IDs. |
| An answer or file is ready | `owed` contains the text and any file bytes | Delivery starts by recording an attempt. A restart during that attempt reports uncertainty. There is no general exactly-once guarantee across Telegram and SQLite. |
| The person has a button for the browser | The message, the page and the state it starts from, in one transaction. What they have begun, apart from a newer button. The browser itself keeps which button opened it | Each button has its own address, where they see, open and end only what it was made for. One waits at a time, for a day, and a newer one takes its place. What they have begun stays until they open the newer one. One that was replaced, finished or refused by the chat says that it no longer works. A browser that they open for themselves stays theirs, with a profile of its own. Done hands over only the site that was asked for, when they saw it there. The page says that the assistant knows only after it was told. If the browser ends by itself, or the service falls while it closes, they open it again by the button and tap Done. It goes on from what they did there. A restored copy forgets both, because they may have signed in or paid since. |
| A reminder becomes due | The next clock state and either a queued reminder or an input for the assistant | A confirmed reminder also queues its context. A failed commit leaves the original schedule. Rounds and night work commit their checkpoint with the input. |
| An older backup replaces a volume | The snapshot is evidence up to its capture time | Use the [restore procedure](recovery.md). Never infer the current state of an external account from an old snapshot. |

Reconnection can repeat a local handoff. A new request made by the person or the model is a new operation, even if its wording matches an earlier one. Account retirement cannot retract information already heard or copied to memory.

## Reading the stored state

The [store](../genius/store.py) uses SQLite transactions. The [schema](../genius/schema.py)
upgrades the database on startup. Use the [status command](operations.md) for routine checks.
Keep the previous database offline for rollback. Do not edit these fields by hand.

| Record | Transitions |
| --- | --- |
| `inputs.taken` | Queued (0) becomes accepted by the computer (1) or retired before handoff (3). Acceptance clears the text. For a personal request or a card reply, confirmed completion changes 1 to 2. Context alone needs no response. |
| `receipts.state` | Each handoff starts as `accepted`. Accepting a personal request or card reply marks its receipt `request`. A chat delivery ends as `sent`, `failed` or `doubt`. Replaying an ID cannot insert it again. |
| `owed.sending` | A queued delivery (0) becomes an attempt (1). A retry authorized by the transport can return it to 0. A terminal result consumes the queue item and updates its receipt where present. |
| `asks.state` | A `waiting` card can become `no`, `withdrawn`, `changed`, `unseen`, `expired`, `restored` or `yes`. A `yes` claims the action. Its result can be `done`, `failed`, `doubt`, `part` for mixed outcomes or `asked` for an additional question. |

At a successful turn boundary, the service checks the last request or delivery receipt in
handoff order. Only a confirmed delivery after the latest request can close the group. A later
failed delivery leaves the group open, even if an earlier progress message arrived. A tool can
provide the reply. A completed background job can identify its parent turn. This establishes
delivery, while the model is responsible for answering every part of the question.

On the computer, the [conversation](../computer/conversation.py) moves from idle to working as
the CLI accepts input. It can pause on a model outage, resume on retry, or close to renew the
session. Forgetting takes precedence over an ordinary restart. The [delivery checkpoint](../computer/delivery.py)
holds unacknowledged handoffs and any remaining recovery obligation across process restarts.

## Why these boundaries stay small

Each entry describes what we need from a dependency, what remains ours to maintain, and how to check a change.

### HTTP and the account proxy

[h11](../genius/http.py) handles framing of bounded HTTP/1 bodies. The [proxy](../genius/door.py) keeps the original headers for credential substitution, repeated cookies and frozen requests. It streams responses that need no inspection, including the model's long-running stream. An ordinary HTTP client would normalize the request and could hide redirects or retries. It would still need a trusted intermediary for policy and TLS. Maintain the destination checks, header transformations and size limits here. Adding another HTTP version would require a separate design.

Exercise [framing and decompression](../tests/test_http.py), [policy](../tests/test_policy.py) and [outcomes](../tests/test_record.py).

### Identity and the screen

[PyJWT](../front/front.py) verifies an Access token against the configured issuer, keys and audience. The optional entry point still owns the email-to-socket mapping and admits one HTTP request per authentication, or one upgraded stream. The [page](../genius/page.py) gives WebSocket framing, handshake and control messages to wsproto. It still checks the page origin and size of an assembled binary message. A separate WebSocket server would have to share the same Unix socket identity check and browser lifetime.

[Page tests](../tests/test_page.py) use local keys, fragmented requests, WebSocket frames and a substitute screen. They do not exercise the live identity provider.

### Where one site ends

[publicsuffixlist](../genius/rules.py) says which names, like `com.br`, `adv.br` or `github.io`, hold the sites of many people. Neither the parts of an address nor its ending can tell. `amazonaws.com` is one site, and each name under `s3.amazonaws.com` is another. The list comes with the package, private section included, and is read with no network. The same answer names the files and the page, and limits where a site's key goes and what leaves the browser. A key keeps its narrower limits too, like a cookie of one address. Products under one domain, like those of `google.com`, are still one site.

Refresh the list with `uv lock --upgrade-package publicsuffixlist`, and give [the browser](../window/Dockerfile) the same version, which a test compares. When the service starts, it takes away what it kept under a name that is not, or was not, of a single site.

See [site tests](../tests/test_sites.py) and the [hand-over](../tests/test_hand_over.py).

### The sign-in window

[Xvnc, Matchbox and Chromium](../window/window.py) run together with no external network. xprop reports when the window manager and a browser window exist. Playwright transfers state at the edges of the session. A hosted browser would move the sign-in profile outside this boundary. The remaining costs are tracking browser changes, managing the keyboard map and closing every process after partial startup. See [failure tests](../tests/test_window.py). Verify the complete image when browser packages change.

### Processes

The assistant must talk to a long-lived CLI, hand it messages while it works and interpret acknowledgements. [Claude Code](../computer/claude.py) owns its protocol. [asyncio subprocesses](../computer/children.py) own the pipes and waits. Compose handles container restarts. A container supervisor alone cannot acknowledge a turn or detect that a late transcription belongs to a cancelled job. Keep changes to CLI events covered by [conversation](../tests/test_conversation.py), [child lifetime](../tests/test_children.py) and [handoff](../tests/test_delivery.py) tests. Check the real CLI after a version change.

### Forms

The [form reader](../genius/forms.py) uses the standard library for HTML, JSON, URL encoding and MIME. The server response can suggest labels. It cannot prove which control was activated. A rendered DOM would also miss requests made by scripts or other programs. The HTTP submission supplies the destination and actual fields. Ambiguous labels stay ambiguous. Unsupported content goes back to the person. The site's words and the reviewer's decision can both be wrong.

Keep [tests for repeated fields, duplicate rows and unreadable submissions](../tests/test_sites.py) separate from [real-model evaluation](../tests/rig/review.py).
