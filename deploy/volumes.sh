#!/bin/bash
# Offline transfer between Compose volumes and the same archive used by the server.
set -euo pipefail
umask 077
die() { printf '%s\n' "$1" >&2; exit 1; }
action=${1:-} name=${2:-}
[[ $name =~ ^[a-z0-9][a-z0-9_-]*$ ]] || die "Expected a Compose project name."
[[ -d ${3:-} ]] || die "Expected an existing directory."
path=$(cd "$3" && pwd -P)
cd "$(dirname "$0")"
unset TELEGRAM_TOKEN TELEGRAM_API CLAUDE_CODE_OAUTH_TOKEN TZ FILES
compose=(docker compose -p "$name" --env-file "$name.env" -f compose.yaml -f volumes.yaml)
job=("${compose[@]}" run --rm -T --no-deps)
case $action in
  backup)
    [[ -s $name.env && -n ${4:-} ]] || die "Provide an existing project and an age recipient."
    docker volume inspect "${name}_data" "${name}_home" "${name}_files" "${name}_shared" >/dev/null
    active=$(docker ps -q --filter "label=com.docker.compose.project=$name")
    [[ -z $active ]] || die "Stop the project before copying its local notes."
    "${job[@]}" -v "$path:/sealed" -v "$PWD/$name.env:/settings:ro" \
      -e GENIUS_ENV=/settings -e GENIUS_COMPUTER_HOME=/computer -e KEYS=/data -e SHARED=/shared \
      genius python3 -I deploy/archive.py backup "$name" "$4" /sealed
    ;;
  load)
    [[ -s $path/my-genius/env && -f $path/my-genius/restored ]] || die "Use a restored Compose archive."
    [[ ! -e $name.env && ! -L $name.env ]] || die "Choose a new project."
    volumes=$(docker volume ls --format '{{.Name}}')
    if grep -Eq "^${name}_(data|home|files|shared|review|profile|window)$" <<< "$volumes"; then
      die "Choose a project without volumes."
    fi
    (set -C; cat "$path/my-genius/env" > "$name.env")
    "${compose[@]}" build genius
    "${job[@]}" -v "$path:/from:ro" genius bash -eu -o pipefail -c '
      test -d "/from/shared/$FILES"
      for dir in /data /computer "/shared/$FILES"; do
        test -d "$dir" && test -z "$(ls -A "$dir")" || exit 1
      done
      tar -C /from/my-genius --exclude=./env -cf - . | tar -C /data -xf -
      cp -a /from/shared/. /shared/
      chmod 0755 /shared
      chmod -R a+rX /shared/sites /shared/voice
      chown -R 1001:1001 "/shared/$FILES"
      if [ -d /from/.computer/Genius ]; then
        cp -a /from/.computer/Genius /computer/
        chown -R 1001:1001 /computer/Genius
      fi
      chown 1001:1001 /computer
      python3 -m genius.status'
    echo "Volumes loaded. No assistant started."
    ;;
  *) die "Use backup PROJECT DIRECTORY RECIPIENT or load NEW_PROJECT RESTORED_DIRECTORY." ;;
esac
