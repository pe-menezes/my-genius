#!/bin/bash
# First installation only. The model token crosses stdin to the service once.
set +x
set -euo pipefail
cd "$(dirname "$0")"
umask 077
name=${1:-genius}
fail() { printf '%s\n' "$1" >&2; exit 1; }
[[ $name =~ ^[a-z0-9][a-z0-9_-]*$ ]] || fail "Use a lowercase project name with letters, digits, _ or -."
[[ ! -e $name.env && ! -L $name.env ]] || fail "Settings already exist. Follow docs/operations.md to restart."
unset COMPOSE_FILE TELEGRAM_TOKEN TELEGRAM_API CLAUDE_CODE_OAUTH_TOKEN TZ FILES bot model
compose=(docker compose -p "$name")
volumes=$(docker volume ls --format '{{.Name}}')
if grep -Eq "^${name}_(data|shared|files|home|review|profile|window)$" <<< "$volumes"; then
  fail "This project already has volumes. Recover its settings or use another name."
fi

read -r -p "Language (en or pt-BR) [en] " language
case ${language:=en} in
  en) default=Files ;;
  pt-BR) default=Arquivos ;;
  *) fail "Choose en or pt-BR." ;;
esac
read -r -p "IANA time zone [UTC] " zone
zone=${zone:-UTC}
[[ $zone =~ ^([A-Za-z0-9_+-]+/)*[A-Za-z0-9_+-]+$ ]] && [[ -f /usr/share/zoneinfo/$zone ]] || fail "Unknown time zone."
read -r -p "Name of the shared folder [$default] " files
files=${files:-$default}
[[ $files =~ ^[[:alnum:]][[:alnum:]_-]*$ ]] || fail "Use a simple folder name, without slashes or spaces."
case $files in
  Genius|run|ca|accounts|shared|voice|sites|my-genius) fail "That folder name is reserved." ;;
esac

FILES="$files" "${compose[@]}" --env-file /dev/null build
read -r -s -p "Telegram bot token (BotFather) " bot; echo
read -r -s -p "Claude token (claude setup-token) " model; echo
[[ $bot =~ ^[0-9]+:[a-zA-Z0-9_-]+$ ]] || fail "Invalid bot token format."
[[ $model =~ ^[a-zA-Z0-9._-]{8,}$ ]] || fail "Invalid Claude token format."
code=$(od -An -N8 -tx1 /dev/urandom | tr -d " \n")

# Reserve the name before creating volumes. Leave this file in place on interruption.
(set -C; printf 'TZ=%s\nFILES=%s\n' "$zone" "$files" > "$name.env")
compose+=(--env-file "$name.env")
run=("${compose[@]}" run --rm -T --no-deps genius)
fake=$(printf '%s\n' "$model" | "${run[@]}" sh -ec '
  test -z "$(ls -A /data)" || { echo "Data volume already in use." >&2; exit 1; }
  exec python3 -m genius.keys model api.anthropic.com')
unset model
printf 'code = "%s"\nzone = "%s"\nlanguage = "%s"\nfiles = "%s"\n' "$code" "$zone" "$language" "$files" |
  "${run[@]}" sh -ec 'umask 077; set -C; cat > /data/person.toml'
printf 'TELEGRAM_TOKEN=%s\nCLAUDE_CODE_OAUTH_TOKEN=%s\n' "$bot" "$fake" >> "$name.env"
"${compose[@]}" up -d
printf '\nSend this one-time code in a private chat with your bot.\n%s\n' "$code"
