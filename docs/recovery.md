# Backup and recovery

A normal restart continues the live database and the computer's home. A restore starts from an older point
in time. The original system may have sent a message or acted on an approval after that point. **Never run
two copies with the same bot or the same external accounts.** Rehearse using synthetic data and isolated
providers. Opening an archive does not start any process.

## What the archive protects

| State | What comes back |
| --- | --- |
| Service | The private data directory, including configuration, keys, account programs and their SQLite databases, reminders, delivery receipts, the request log and pending inputs. |
| Memory | The bare Git hub, including its default branch and private refs such as `refs/memoria/chave`. Only work pushed to the hub is in this snapshot. |
| Files | The shared documents folder, site state and the voice recordings still referenced by unread messages. Outgoing attachments in progress are in SQLite. |
| Environment | The service's private `env` file when present. For Compose, pass `GENIUS_ENV` pointing to the project environment file when sealing. Keep a separate recovery copy of any external configuration. |
| Outside the archive | The computer's home, its local-only conversations, pending local socket writes, installed software, the browser profile, cached account copies, model weights and external providers. Rebuild the software from the matching source revision. |

Each SQLite backup includes committed WAL transactions. Git and regular files have separate snapshot times.
For a planned move, finish pending work, synchronize every memory client and stop writers first. A nightly
online copy is a recovery point, not a distributed transaction. Protect old archives like live credentials.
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

## Outstanding work

- Old buttons lose their authority. A recorded approval without a final result requires checking the
  original account. No request is automatically executed to discover its outcome.
- Unread inputs remain queued. For earlier requests taken by a computer without a confirmed answer,
  the service queues a reconciliation notice. It cannot recover a reply that existed only in a lost home.
- An outgoing reply in the snapshot may already have reached the person. The service warns instead
  of sending it again. The sealed copy retains its contents for private recovery.
- Timed work can be overdue. Check the clock and compare the log to the external accounts before
  resuming. The backup cannot undo or account for changes made after it was sealed.

For a manual database copy, first use SQLite's backup API and stage it off the live path.
Run `python3 -I genius/restore.py /path/to/staged/genius.db` before activation, even for an earlier
copy. This step is idempotent and does not recover missing files. A service cannot distinguish an
unprepared byte-for-byte rollback from a normal restart.

For rollback keep the original code and data as a pair. Stop the replacement first, preserve any new
messages and notes, reconcile external actions, and prepare a fresh copy of the earlier data. Do not
point an older binary at an upgraded database.
