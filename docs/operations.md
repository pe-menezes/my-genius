# Operating one installation

Use the [installer](../README.md#start-your-own-assistant) once per person. These examples assume a
Compose project named `example`. Run them in Bash from the checkout that built the installation.
A different checkout can refer to the same volumes when it uses the same project name.

```bash
unset TELEGRAM_TOKEN CLAUDE_CODE_OAUTH_TOKEN TELEGRAM_API TZ FILES
project=example
genius_compose() {
  docker compose -p "$project" --env-file "deploy/$project.env" -f deploy/compose.yaml "$@"
}
genius_compose ps
genius_compose exec -T genius python3 -m genius.status
```

Check the Docker context before any change. Use a different project name, bot and data for experiments.
Never paste `docker compose config`, container inspection output or a raw environment file into an issue.

## What should be running

`genius` prepares the service sockets. Compose starts `computer`, `reviewer` and `window` after
that check passes. Health checks indicate local readiness only. A healthy container can still have a
bad token, an unavailable account or an exhausted model allowance.

| Check | What it tells you |
| --- | --- |
| `genius_compose logs --tail 80 genius` | Look for `the computer is on`, provider failures and delivery warnings. Inspect locally. |
| `genius_compose logs --tail 40 computer reviewer window` | Check CLI startup, the independent site reviewer and the interactive browser. |
| `python3 -m genius.status` inside the service | A read-only snapshot. It refuses an absent database or another schema version. |
| Ask the assistant to check `how_things_are` or `record` | Inspect account availability, pending cards and the private history of requests. |

In the status output, `paired` records whether a Telegram owner exists. `queued_inputs` includes
work and context awaiting the computer. `open_requests` counts accepted personal messages and card
responses still awaiting completion. `queued_deliveries` and `sending` distinguish unsent items from
attempts in progress. `waiting_for_approval` and `approved_in_progress` distinguish a missing decision
from a claimed action. Recheck a growing queue after the dependency recovers.

`unconfirmed_deliveries` and `failed_deliveries` are historical receipt counts. `cards_to_check`
counts uncertain, partial or invalidated cards in the retained record. These counts can remain after
a person reconciles an effect. Verify the destination before requesting another send.
`accounts_down` lists failed watchers. An empty list cannot prove every account works.
`last_backup` and `last_restore` are UTC timestamps from local markers. A missing marker is reported
as null. A restored marker may predate the snapshot itself. Test the encrypted archive separately.

## Data locations

| Volume or file | Contents |
| --- | --- |
| `deploy/example.env` | Bot token, model placeholder, folder name and time zone. Keep mode 0600. |
| `data` at `/data` | Service configuration, managed credentials, SQLite database and Git hub |
| `home` at `/home/sol` | CLI sessions, working notes in `Genius/`, local delivery checkpoint and installed tools |
| `files` | Documents shared by the service and computer at the configured folder name |
| `shared` | Unix sockets, generated settings, voice inputs, site placeholders and the service CA |
| `review`, `window`, `profile` | Dedicated communication directories and the two private Chromium profiles. The one for the assistant's requests is in `asked`, and the rest is the person's own |

The service rotates completed cards, retired or accepted inputs, the door record and turn metrics after
90 days. What a browser button opens leaves when the person is done, or one day after it came or was
last opened. The assistant's cookies that came with it leave as soon as it opens. Delivery receipt IDs
remain for deduplication. The private record can include a host, path, credential name, card title and
submitted details. Removing a query string does not make a path public.
Local transcripts, external providers and backups have separate retention. Protect all of these volumes.

## Routine operations

- **Restart with the same code.** Run `genius_compose restart`. To stop for maintenance use
  `genius_compose stop` and then `genius_compose start`. Neither step upgrades code.
- **Change a supported setting.** Ask the assistant to show the allowed model names or round intervals.
  A change goes through an approval. A zero interval disables daytime rounds. Independent watchers and
  nightly maintenance continue. For manual changes to `person.toml`, stop first and retain a copy.
  Existing installations without a language entry keep the previous Portuguese default.
- **Update.** Wait for work to finish. Record the source revision and image IDs, synchronize notes,
  inspect status, stop, [back up and verify](recovery.md) before changing the checkout. Keep the old
  environment and volumes separate. Build the candidate with `genius_compose build`. Use
  `genius_compose up -d` to recreate the services. Recheck status, a known note, both directions of
  the chat, a file and the next backup. A schema upgrade happens on first service start. So does the end of
  a sign-in that an earlier version kept for the sites of many people, like all of `adv.br`. They sign in
  again at the one they use.
- **Roll back.** Stop the candidate. An older service can reject a newer schema. Use the matching
  previous code and its untouched volumes, or restore into a separate project. Inventory any messages,
  edits and external effects since the cutover before resuming. Rolling back a volume does not undo an
  action on a provider. Never use `down -v` on a project that contains data you want to keep.
- **Start a recovered project.** After `volumes.sh load`, set `project=recovered` in the shell above,
  check the old project is stopped, then use `genius_compose up -d --build`. Check the owner and notes
  before reconnecting accounts. Rehearse this with the isolated installer first.

## When something fails

| Symptom | First checks |
| --- | --- |
| Setup reports earlier settings or volumes | Check the project name. Use the original environment file. After an interrupted installation, preserve any partial volumes and use a fresh name for a clean test. |
| No pairing confirmation | Check the bot token and ensure a second client is not polling the same bot. Use a private chat. Twenty incorrect attempts block further pairing. An already paired bot ignores another sender. |
| Chat receives messages but does not answer | Check service readiness, the computer connection and pending counts. An unavailable model can leave accepted work waiting. Confirm provider access before repeating a request. |
| An account stops updating | Check `accounts_down`, the account page and the provider. A failed read preserves its checkpoint. Replacing the sign-in invalidates outstanding authorization and may reset its reading position. |
| A card or delivery is uncertain | Check the record and the destination. A lost acknowledgement cannot distinguish all outcomes. |
| Voice notes fail | Check the model directory in the computer and FFmpeg. Use text if the audio cannot be transcribed. |
| No backup marker | Compose has no default backup schedule. Run the [recovery procedure](recovery.md). A warning about an old copy requires a successful first copy. |

## Optional components

- **Memory sync.** Local daily notes work immediately. A compatible external engine with
  `scripts/juntar.py` and Claude Code plugin metadata can be mounted read-only at `/opt/memory`.
  The [startup script](../computer/start.sh) links the working folder to the service Git hub.
  Back up an existing folder and reconcile changes before enabling sync.
- **Voice.** The computer image includes FFmpeg and faster-whisper. Mount compatible model files
  read-only at `/models/faster-whisper-large-v3-turbo`, or set `GENIUS_EARS` in the computer to the
  mounted directory. The computer cannot download missing weights by itself.
- **Account and browser pages.** Provide a protected HTTPS origin ending in `/me` as `page` in
  `person.toml`, set `GENIUS_PAGE` to a dedicated Unix socket and authorize the front's operating
  system user with `GENIUS_FRONT_USER`. A server deployment needs a shared socket path, permissions,
  a tunnel and an Access issuer, audience and identity map. See the [front configuration](../front/front.py)
  and [connector guide](connectors.md). The optional front needs
  `uv sync --locked --no-dev --group front` in its own checkout or environment.
- **Server deployments.** The [systemd unit](../deploy/my-genius@.service) and backup timer are
  templates for a separate host layout with dedicated users and directories. They do not run as part
  of Compose. Adjust paths and ownership to the installation and rehearse in isolation.
- **Laptop.** The [macOS helper](../deploy/laptop.sh) needs an existing notes hub, a compatible engine
  and a configured connection. It is outside the default install.
