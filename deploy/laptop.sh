#!/bin/bash
# Keep the folder that the person shares with the assistant on this Mac too, the same on both sides. It needs
# rclone, and the way in that the notes of the memory already use.
#
#   laptop.sh on  ~/Files  ~/.genius/ssh/config     make it, and keep it in step once a minute
#   laptop.sh off ~/Files                           stop. The files stay where they are
set -euo pipefail
what=${1:?on or off}; folder=${2:?the folder}; name=$(basename "$folder")
label=my-genius.files.$name; agent=$HOME/Library/LaunchAgents/$label.plist; state=$HOME/.local/state/my-genius/$name
launchctl bootout "gui/$UID/$label" 2>/dev/null || true
if [ "$what" = off ]; then rm -f "$agent"; echo "off. $folder stays as it is"; exit; fi

config=${3:?the ssh configuration of the notes}; host=$(awk 'tolower($1) == "host" {print $2; exit}' "$config")
rclone=$(command -v rclone) || { echo "it needs rclone (brew install rclone)"; exit 1; }
mkdir -p "$folder" "$state"
cat > "$state/run.sh" <<R
#!/bin/bash
# Written by deploy/laptop.sh. One round: what changed here goes there, and what changed there comes here.
# Two edits of the same file both stay, with the older one renamed. Nothing is sent if half of it vanished.
export RCLONE_SFTP_SSH='ssh -F $config $host' RCLONE_SFTP_SERVER_COMMAND=my-genius-files RCLONE_CONFIG=/dev/null
round=("$rclone" bisync "$folder" ":sftp:/files" --workdir "$state" --resilient --recover --max-lock 2m \\
  --compare size,modtime --conflict-resolve newer --conflict-loser num --conflict-suffix outra --max-delete 50 \\
  --create-empty-src-dirs --exclude .DS_Store --exclude '~\$*' --exclude '.~lock*' --exclude '*.partial' \\
  --timeout 30s --contimeout 10s --retries 1 --log-level NOTICE)
ls "$state"/*.lst >/dev/null 2>&1 || first=(--resync --resync-mode newer)
"\${round[@]}" "\${first[@]+"\${first[@]}"}" >> "$state/log" 2>&1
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
"$state/run.sh" && launchctl bootstrap "gui/$UID" "$agent" && echo "on. $folder is the same here and there"
