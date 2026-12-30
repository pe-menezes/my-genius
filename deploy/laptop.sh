#!/bin/bash
# Keep the folder that the person shares with the assistant on this Mac too, the same on both sides. It needs
# rclone, and the way in that the notes of the memory already use, on a server that opens the folder to it.
#
#   laptop.sh on  ~/Files  ~/.genius/ssh/config     make it, and keep it in step once a minute
#   laptop.sh off ~/Files                           stop. The files stay where they are
#
# It does not touch the notes. A first round that does not go takes away what this made here, and no file.
#
# With MEMORY=~/Genius WAY=~/.genius NAMES=names.json, what is said to the assistant in the folder of the memory
# goes into the memory when it is said, as in the chat, and what was said in the chat is here in a minute. That
# is a plugin in the folder, and Claude Code takes it from the next conversation on.
set -euo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)
what=${1:?on or off}; folder=${2:?the folder}; name=$(basename "$folder")
label=my-genius.files.$name; agent=$HOME/Library/LaunchAgents/$label.plist; state=$HOME/.local/state/my-genius/$name
apart() { [ ! -f "$1" ] || sed -i '' '/# my-genius, one way/,/# my-genius, until here/d' "$1"; }
stop() {
  launchctl bootout "gui/$UID/$label" 2>/dev/null || true
  [ ! -f "$state/way" ] || apart "$(cat "$state/way")"
  [ ! -f "$state/plugin" ] || rm -rf "$(cat "$state/plugin")"
  rm -f "$agent" "$state/way" "$state/plugin" "$state/run.sh"
}
if [ "$what" = off ]; then stop; echo "off. $folder stays as it is"; exit; fi

config=${3:?the ssh configuration of the notes}; host=$(awk 'tolower($1) == "host" {print $2; exit}' "$config")
rclone=$(command -v rclone) || { echo "it needs rclone (brew install rclone)"; exit 1; }
# The key of the notes may open nothing but the notes. So it knocks first, and makes nothing before the door opens.
if ! ssh -F "$config" "$host" my-genius-files </dev/null >/dev/null; then
  echo "the server does not open the folder to this Mac. Nothing changed here"; exit 1
fi
[ ! -f "$agent" ] || was_on=yes
[ -d "$folder" ] || new_folder=yes
[ -d "$state" ] || new_state=yes
[ -f "$folder/.same-folder" ] || new_mark=yes
undo() {
  trap - EXIT; tail -n 3 "$state/log" 2>/dev/null || true
  if [ "${was_on:-}" ]; then launchctl bootstrap "gui/$UID" "$agent"; echo "it did not go now. What was on stays on"; exit 1; fi
  stop
  [ -z "${new_state:-}" ] || rm -rf "$state"
  [ -z "${new_mark:-}" ] || rm -f "$folder/.same-folder"
  [ -z "${new_folder:-}" ] || rmdir "$folder" 2>/dev/null || echo "$folder stays, with what had already come"
  echo "it did not go, and what it had made here is gone"; exit 1
}
trap undo EXIT
launchctl bootout "gui/$UID/$label" 2>/dev/null || true
mkdir -p "$folder" "$state/gone"
# A file that never changes, on both sides. Without it a round stops: the folder is not the one it was.
echo "This folder is the same on your computer and on your assistant's." > "$folder/.same-folder"
touch -t 202601010000 "$folder/.same-folder"
# To open the way takes nine trips to the server, which is three seconds from far away. The round of each minute
# keeps it open.
open=(ControlMaster=auto ControlPath=/tmp/my-genius-%C ControlPersist=90 ServerAliveInterval=5 ServerAliveCountMax=2)
asked=$(printf ' -o %s' "${open[@]}") notes=":"
if [ "${MEMORY:-}" ]; then
  # At the beginning of a conversation the memory has five seconds to get what was said in the chat, so it goes by
  # that same way. Both have to ask for it in the same words, or one holds the other.
  apart "$config"; echo "$config" > "$state/way"
  { echo "  # my-genius, one way"; printf '  %s\n' "${open[@]}"; echo "  # my-genius, until here"; } >> "$config"
  plugin=$MEMORY/.claude/skills/my-genius; echo "$plugin" > "$state/plugin"
  mkdir -p "$plugin"; cp -R "$here/deploy/laptop/." "$here/computer/talks.py" "$plugin/"
  python3 - "${NAMES:?}" "$plugin/names.json" "$(sed -n 's/^engine=//p' "${WAY:?}/bin/gate.conf")" <<'P'
import json, pathlib, sys
names, there, engine = sys.argv[1:]
given = json.loads(pathlib.Path(names).read_text()) | {"engine": engine, "place": "Mac"}
pathlib.Path(there).write_text(json.dumps(given, ensure_ascii=False))
P
  notes="'$WAY/bin/gate' run codex-fetch >/dev/null 2>&1 </dev/null"
fi
cat > "$state/run.sh" <<R
#!/bin/bash
# Written by deploy/laptop.sh. One round: what changed here goes there, and what changed there comes here.
# Two edits of the same file both stay, with the older one renamed. What it takes from here, because it was
# deleted or changed there, stays for thirty days in $state/gone.
export RCLONE_CONFIG=/dev/null RCLONE_SFTP_SERVER_COMMAND=my-genius-files RCLONE_SFTP_SHELL_TYPE=none
export RCLONE_SFTP_KNOWN_HOSTS_FILE=none # it is ssh that knows the server, by the configuration of the notes
export RCLONE_SFTP_DISABLE_HASHCHECK=true
export RCLONE_SFTP_SSH='ssh -F $config$asked $host'
round=("$rclone" bisync "$folder" ":sftp:/files" --workdir "$state" --resilient --recover --max-lock 2m \\
  --compare size,modtime --conflict-resolve newer --conflict-loser num --conflict-suffix outra \\
  --max-delete 100 --backup-dir1 "$state/gone/\$(date +%F-%H%M)" \\
  --create-empty-src-dirs --exclude .DS_Store --exclude '~\$*' --exclude '.~lock*' --exclude '*.partial' \\
  --timeout 30s --contimeout 10s --retries 1 --log-level NOTICE)
$notes
how=(--check-access --check-filename .same-folder)
ls "$state"/*.path1.lst >/dev/null 2>&1 || how=(--resync --resync-mode newer) # there is no past to compare with
find "$state/gone" -mindepth 1 -mtime +30 -delete 2>/dev/null
"\${round[@]}" "\${how[@]}" >> "$state/log" 2>&1
code=\$?; tail -c 200000 "$state/log" > "$state/log.new" && mv "$state/log.new" "$state/log"; exit \$code
R
chmod 700 "$state/run.sh"
cat > "$agent" <<A
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$label</string>
  <key>ProgramArguments</key><array><string>$state/run.sh</string></array>
  <key>RunAtLoad</key><true/><key>StartInterval</key><integer>60</integer>
  <key>WatchPaths</key><array><string>$folder</string></array>
  <key>ProcessType</key><string>Background</string><key>LowPriorityIO</key><true/>
</dict></plist>
A
"$state/run.sh"
launchctl bootstrap "gui/$UID" "$agent"
trap - EXIT
echo "on. $folder is the same here and there"
