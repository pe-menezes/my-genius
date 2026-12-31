#!/bin/bash
# A sealed copy of what one person has here: the keys, the record, the memory and the files. Only who has the
# other half of the key opens it. What the computer can make again, like the programs it installed, stays out.
#   backup.sh PERSON RECIPIENT FOLDER    writes FOLDER/PERSON-<when>.tar.age and says its name
# Any part missing and there is no copy at all, and it says so. A half one would only be found out on the day
# that it is needed. For the restore procedure see docs/architecture.md.
set -euo pipefail
umask 077
person=$1 recipient=$2 folder=$3
keys=${KEYS:-/home/$person-keys/my-genius} shared=${SHARED:-/srv/my-genius/$person/shared}
name=$person-$(date -u +%Y%m%dT%H%M%SZ).tar.age
work=$(mktemp -d); trap 'rm -rf "$work" "$folder/.$name"' EXIT
mkdir -p "$work/in/my-genius" "$work/out"
of() { python3 -I -c "$1" "${@:2}"; }

# A base is copied by SQLite itself, so that it is whole even in the middle of something. The programs of the
# accounts, like WhatsApp, have theirs.
tar -C "$keys" --exclude='*.db' --exclude='*.db-*' --exclude='*.sock' -cf - . | tar -C "$work/in/my-genius" -xf -
(cd "$keys" && echo ./genius.db && find . -name '*.db' -type f ! -path ./genius.db) | while read -r base; do
    of 'import sqlite3, sys
with sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True) as old, sqlite3.connect(sys.argv[2]) as new:
    old.backup(new)' "$keys/$base" "$work/in/my-genius/$base"
done
# Only the staged copy. A tap might still arrive in the live service after this instant.
python3 -I "$(dirname "$0")/../genius/restore.py" "$work/in/my-genius/genius.db"
hub=$(of 'import sys, tomllib; print(tomllib.load(open(sys.argv[1], "rb")).get("hub", ""))' "$keys/person.toml")
[ -z "$hub" ] || git -c safe.directory='*' -C "$hub" bundle create -q "$work/in/memory.bundle" --all
files=$(of 'import json, sys; print(json.load(open(sys.argv[1]))["files"])' "$shared/names.json")
tar -C "$work/in" -cf "$work/all.tar" .
tar -C "$shared" --exclude='*.sock' -rf "$work/all.tar" "$files" sites

# It is opened somewhere else before it is sealed, as it would be on that day.
tar -C "$work/out" -xf "$work/all.tar"
of 'import json, pathlib, sqlite3, sys
there = pathlib.Path(sys.argv[1])
for base in there.rglob("*.db"):
    if (found := sqlite3.connect(base).execute("PRAGMA integrity_check").fetchone()[0]) != "ok":
        sys.exit(f"the copy does not open: {base.name}, {found}")
if not json.load(open(there / "keys.json")):
    sys.exit("the copy has no keys")' "$work/out/my-genius"
[ -z "$hub" ] || git clone -q --bare "$work/out/memory.bundle" "$work/out/memory.git"

age -r "$recipient" -o "$folder/.$name" "$work/all.tar"
mv "$folder/.$name" "$folder/$name"
ls -1r "$folder/$person"-*.tar.age | tail -n +8 | while read -r old; do rm -- "$old"; done # a week of them stays
touch "$keys/copied" # the Genius looks at the age of this, and tells them when it is old
echo "$name $(wc -c < "$folder/$name" | tr -d ' ')"
