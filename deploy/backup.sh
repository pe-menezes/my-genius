#!/bin/bash
# A sealed copy of what one person has here: the keys, the record, the memory and the files. Only who has the
# other half of the key opens it. What the computer can make again, like the programs it installed, stays out.
#   backup.sh PERSON RECIPIENT FOLDER    writes FOLDER/PERSON-<when>.tar.age and says its name
# To put it back: age -d -i KEY FILE | tar -x, and each part goes where the paths below say.
set -euo pipefail
umask 077
person=$1 recipient=$2 folder=$3
keys=/home/$person-keys/my-genius shared=/srv/my-genius/$person/shared
work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
mkdir "$work/my-genius"
# The base is copied by SQLite itself, so that it is whole even in the middle of something.
python3 -I -c 'import sqlite3, sys
with sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True) as old, sqlite3.connect(sys.argv[2]) as new:
    old.backup(new)' "$keys/genius.db" "$work/my-genius/genius.db"
tar -C "$keys" --exclude='./genius.db*' --exclude='*.sock' -cf - . | tar -C "$work/my-genius" -xf -
hub=$(python3 -I -c 'import sys, tomllib; print(tomllib.load(open(sys.argv[1], "rb")).get("hub", ""))' "$keys/person.toml")
[ -z "$hub" ] || git -c safe.directory='*' -C "$hub" bundle create -q "$work/memory.bundle" --all 2>/dev/null || true
files=$(python3 -I -c 'import json, sys; print(json.load(open(sys.argv[1]))["files"])' "$shared/names.json")
name=$person-$(date -u +%Y%m%dT%H%M%SZ).tar.age
{ tar -C "$work" -cf - . ; } > "$work.tar"
tar -C "$shared" --exclude='*.sock' -rf "$work.tar" "$files" sites
age -r "$recipient" -o "$folder/.$name" "$work.tar"
rm -f "$work.tar"; mv "$folder/.$name" "$folder/$name"
echo "$name $(stat -c %s "$folder/$name")"
