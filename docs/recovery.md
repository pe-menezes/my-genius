# Backup and recovery

A normal restart continues the live database and the computer's home. A restore starts from an older point
in time. The original system may have sent a message or acted on an approval after that point. **Never run
two copies with the same bot or the same external accounts.** Rehearse using synthetic data and isolated
providers. Opening an archive does not start any process.

## What the archive protects

| State | What comes back |
| --- | --- |
| Service | The private data directory, including configuration, keys, account programs and their SQLite databases, reminders, delivery receipts, the request log and pending inputs. |
| Memory | The bare Git hub, including its default branch and private refs such as `refs/memoria/chave`. This part covers work pushed to the hub. |
| Local notes | With the Compose helper or `GENIUS_COMPUTER_HOME`, the working notes and local delivery checkpoint are sealed separately. |
| Files | The shared documents folder, site state and the voice recordings still referenced by unread messages. Outgoing attachments in progress are in SQLite. |
| Environment | The service's private `env` file when present. For Compose, pass `GENIUS_ENV` pointing to the project environment file when sealing. Keep a separate recovery copy of any external configuration. |
| Outside the archive | The rest of the computer's home, CLI sessions, installed software, browser profiles, model weights and external providers. Without the home option, local-only notes and unacknowledged socket writes are outside the archive too. Rebuild the software from the matching source revision. |

Each SQLite backup includes committed WAL transactions. Git and regular files have separate snapshot times.
For a planned move, finish pending work, synchronize every memory client and stop writers first. A nightly
online copy records several points in time. Protect old archives like live credentials.
They may contain information a person later chose to forget. Keep the private age identity separately.

## Seal a copy

Use Git, Python 3.12 or newer, and `age`. Create the identity once on the recovery machine. Transfer only
the public recipient to the backup job. Keep unencrypted temporary storage private and allow room for
the archive and the verification copy.

```sh
umask 077
age-keygen -o /private/recovery.agekey
age-keygen -y /private/recovery.agekey
```

On the host, set `PERSON`, `RECIPIENT` and `DEST` to the installation name, public recipient and a private
directory outside the source. Set `KEYS` and `SHARED` to override the systemd layout. The shared directory
must include the mounted files folder. The optional `GENIUS_ENV` supplies an environment file only when
the private directory does not already have one.

```sh
install -d -m 700 "$DEST"
bash deploy/backup.sh "$PERSON" "$RECIPIENT" "$DEST"
```

Before sealing, the tool disarms the staged database, opens the tar in a separate directory, checks each
SQLite database, checks the pending attachments and compares the rebuilt Git refs with the manifest.
It rejects unsupported database versions, links and special files. Resolve such errors and retry.
A failed run does not advance `copied`. Each successful run keeps the seven latest archives for the
installation. Move an encrypted copy off the host. Test decryption on a separate recovery machine.

The timer uses `/etc/my-genius/backup-PERSON.env` with `RECIPIENT` and `FOLDER`. Prepare
`$FOLDER/$PERSON` first. Check the timer and its journal. The in-product age warning depends on a
previous successful copy and cannot detect a first run that never happened.

## Compose volumes

The default installation stores working notes in the computer's home. This includes the case where
there is no separate memory engine. The Compose command includes those notes and keeps the original Git
hub separately. It requires a **stopped project** so the notes, local delivery checkpoint and service
queues stay still. Use a private destination writable by the Docker host. Keep it outside the checkout.

From the repository root, replace `example` with the original project name. With `DEST` and `RECIPIENT`
set as above, run

```sh
unset TELEGRAM_TOKEN CLAUDE_CODE_OAUTH_TOKEN TELEGRAM_API TZ FILES
docker compose -p example --env-file deploy/example.env -f deploy/compose.yaml stop
bash deploy/volumes.sh backup example "$DEST" "$RECIPIENT"
```

The one-off job has no network. It uses the installed service image and mounts the home only for
the transfer. A host that manages the same volumes itself can set `GENIUS_COMPUTER_HOME` to a stopped
computer's home alongside `KEYS`, `SHARED` and `GENIUS_ENV`. The home must contain `Genius/`.
After a routine backup, restart the original project with `docker compose -p example --env-file
deploy/example.env -f deploy/compose.yaml start`. For a move, keep it stopped.

After the restore command below succeeds, inspect the result privately. Choose a **new** project name
and load the recovered files into empty volumes.

```sh
bash deploy/volumes.sh load recovered "$NEW"
```

The command copies the recovered Compose environment to `deploy/recovered.env`, sets file ownership,
prints the service status and exits with the assistant offline. It refuses an existing configuration
or existing project volumes. The original volumes remain available for rollback. A failed load may
leave a partial project. Inspect it, keep it offline and use a new name for another attempt.

The working copy is in `.computer/Genius/` when supplied. Its top-level Git and Claude configuration
are excluded. The loader restores notes into a clean home. A saved `.computer/waiting` is for manual
reconciliation only. Activating it would risk replaying a reply already accepted after the snapshot.
For an engine-managed folder, reconcile local edits and the recovered hub before enabling sync.
Older archives can lack this entire directory.

When ready, start the chosen copy using the [operations guide](operations.md). Never start two copies
with the same credentials.

## Restore into a new directory

Use a trusted archive. Set `ARCHIVE` to a sealed file, `KEY` to the identity and `NEW` to a path that does
not exist inside a private parent. From the matching checkout, run

```sh
python3 -I deploy/archive.py restore "$ARCHIVE" --identity "$KEY" "$NEW"
git -C "$NEW/my-genius/memory.git" fsck --full
git -C "$NEW/my-genius/memory.git" for-each-ref --format='%(refname)'
```

The command verifies decryption, database integrity, pending files and the Git mirror before publishing
the directory. It relocates memory to `my-genius/memory.git`, even when the old configuration pointed
to an absolute path. Earlier archives without a manifest can be checked for integrity, but have no ref
inventory for comparison. A missing audio file or missing hub requires another copy or manual recovery.

1. Keep the old installation and its last verified copy separate. Review the staged configuration, account
   identities, remaining inputs, scheduled work and any changes made since the snapshot. Reconcile
   externally completed work before enabling network access. Do not paste secrets or private data into logs.
2. Install `$NEW/my-genius` as the service's private data and `$NEW/shared` as the shared directory in
   a **clean** installation. Never merge databases, WAL files, computer homes or old account caches.
   Only the service user may access the private data. Restore the original user and group ownership
   for shared files. Give the computer read access to shared voice files and write access to the files
   folder. In Compose populate the separate files volume before mounting it in both containers.
3. Review any absolute paths in the environment and systemd mounts. The example systemd unit also
   binds the historical external hub directory. Adapt that bind when using the recovered local hub.
   Rebuild the service, computer, reviewer and window from the matching code. Use a fresh computer home.
4. Start only the chosen installation. Check the owner, a known note, a new conversation, the account
   page, reminders and the next backup. A copied session may require a fresh sign-in. Keep the previous
   installation offline until verification is complete.

## Moving between installations

Write down the last accepted chat update, queued work, reminders, open cards and in-flight actions.
Keep the old runtime, configuration and volumes together. Freeze changes to the files and notes
on every device. A stopped computer can still have local edits or an outgoing receipt on disk.

**From an earlier My Genius.** Make a verified copy before starting a binary that migrates SQLite.
The Compose helper expects a service image containing `deploy/archive.py`. For releases without that
helper, retain the old release's own backup and make a separate offline copy of the stopped
volumes, including the computer home. Test the newer archiver against that copy. Never let a
trial change the only usable version of the data. A restored database deliberately retires old
cards and can require manual reconciliation even during a planned transfer.

**From the earlier Genius application.** Its sealed archive has a different format. Use its own
tools to verify the archive. Retain the entire previous installation. Check the old inbox,
scheduled work and outstanding approvals there. Compare the working notes against the `notas`
branch of `notes.bundle` and the original hub. Resolve unsynchronized changes and inventory any
additional Git refs separately. Stop if the archive reports missing notes or history.

Create a fresh installation. Transfer reviewed documents and Markdown, preserving the original
directory structure for earlier notes. Keep the old application’s structured memory, database
and configuration available offline. A Markdown copy of a task preserves its text only. Recreate
and verify any needed reminders deliberately. Do not copy an old executable plugin, access grant
or active session into the new computer. Verify the owner, link accounts individually and check
their identity. Reconcile the old chat position before connecting a previously used bot.

**Returning to the old version.** Stop the candidate first and make a separate sealed snapshot.
Inventory new messages and changed notes and files since cutover. Reconcile those changes and
any actions that reached external systems. Resolve pending authorizations in the original
installation before accepting taps there. Bring back only the original code and its matching
state. Check the owner, a fresh reply and a known file, then verify another backup. Avoid copying
the candidate's SQLite files into the earlier runtime.

The [isolated installer exercise](../README.md#try-a-conversation-without-keys) tests the
same-version return path with synthetic changes. Cross-version checks also require the actual
older code and a representative, isolated snapshot.

## Outstanding work

- Old buttons lose their authority. A recorded approval without a final result requires checking the
  original account. No request is automatically executed to discover its outcome.
- Unread inputs remain queued. For earlier requests taken by a computer without a confirmed answer,
  the service queues a reconciliation notice. A reply lost with the computer is recoverable only if it was captured with its working notes.
- Before moving an older installation, check for unconfirmed account reads while its writers are
  stopped. If the original sign-in cannot be verified, the upgrade queues a single warning.
  Check the original accounts for missed messages. The warning carries no message text or commands.
- An outgoing reply in the snapshot may already have reached the person. The service warns instead
  of sending it again. The sealed copy retains its contents for private recovery.
- A browser button from before the copy does not bring back what it asked for. Ask the assistant for a
  new one.
- Timed work can be overdue. Check the clock and compare the log to the external accounts before
  resuming. The backup cannot undo or account for changes made after it was sealed.

For a manual database copy, first use SQLite's backup API and stage it off the live path.
From the target release's checkout, run `python3 -I genius/restore.py /path/to/staged/genius.db`
before activation. Both this command and the archive tool migrate the staged database before
queuing a warning about uncertain deliveries. Repeating the command keeps one pending warning.
It cannot recover missing files. A service cannot distinguish an unprepared byte-for-byte rollback
from a normal restart.

For rollback keep the original code and data as a pair. Stop the replacement first, preserve any new
messages and notes, reconcile external actions, and prepare a fresh copy of the earlier data. Do not
point an older binary at an upgraded database.
