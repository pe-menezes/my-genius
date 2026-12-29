#!/bin/bash
# Turn one Genius on. You type the keys here, they go straight to its volume and are never shown.
set -euo pipefail
cd "$(dirname "$0")"
name=${1:-genius}; compose=(docker compose -p "$name" --env-file "$name.env")
ask() { read -r -p "$1 " answer; [ -n "$answer" ] || answer=${2:-}; }
hidden() { read -r -s -p "$1 " answer; echo; [ -n "$answer" ] || { echo "nothing typed"; exit 1; }; }

ask "Time zone [America/Sao_Paulo]:" America/Sao_Paulo; zone=$answer
ask "Name of the folder that you share with it [Arquivos]:" Arquivos; files=$answer
hidden "Token of the bot (from @BotFather):"; bot=$answer
hidden "Claude token (from: claude setup-token):"; model=$answer
code=$(od -An -N5 -tx1 /dev/urandom | tr -d " \n")

umask 077
settings() { printf 'TELEGRAM_TOKEN=%s\nTZ=%s\nFILES=%s\nHARNESS=claude\nCLAUDE_CODE_OAUTH_TOKEN=%s\n' "$bot" "$zone" "$files" "$1" > "$name.env"; }
settings ""
"${compose[@]}" build
fake=$(printf '%s\n' "$model" | "${compose[@]}" run --rm -T --no-deps genius python3 -m genius.keys model api.anthropic.com)
printf 'code = "%s"\nzone = "%s"\nlanguage = "pt-BR"\nfiles = "%s"\n' "$code" "$zone" "$files" | "${compose[@]}" run --rm -T --no-deps genius sh -c 'cat > /data/person.toml'
settings "$fake"
"${compose[@]}" up -d
echo; echo "On. Send this to your bot, so it knows you:  $code"
