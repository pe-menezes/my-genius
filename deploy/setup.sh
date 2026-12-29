#!/bin/bash
# Turn one Genius on. You type the keys here, they go straight to its volume and are never shown.
set -euo pipefail
cd "$(dirname "$0")"
name=${1:-genius}; compose=(docker compose -p "$name" --env-file "$name.env")
ask() { read -r -p "$1 " answer; [ -n "$answer" ] || answer=${2:-}; }
hidden() { read -r -s -p "$1 " answer; echo; [ -n "$answer" ] || { echo "nothing typed"; exit 1; }; }

ask "Your numeric Telegram id:"; owner=$answer
ask "Time zone [America/Sao_Paulo]:" America/Sao_Paulo; zone=$answer
hidden "Token of the bot (from @BotFather):"; bot=$answer
hidden "Claude token (from: claude setup-token):"; model=$answer
[[ $owner =~ ^[0-9]+$ ]] || { echo "the Telegram id is a number"; exit 1; }

umask 077
printf 'TELEGRAM_TOKEN=%s\nTZ=%s\nHARNESS=claude\nCLAUDE_CODE_OAUTH_TOKEN=\n' "$bot" "$zone" > "$name.env"
"${compose[@]}" build
fake=$(printf '%s\n' "$model" | "${compose[@]}" run --rm -T --no-deps genius python3 -m genius.keys model api.anthropic.com)
printf 'telegram = %s\nzone = "%s"\nlanguage = "pt-BR"\n' "$owner" "$zone" | "${compose[@]}" run --rm -T --no-deps genius sh -c 'cat > /data/person.toml'
printf 'TELEGRAM_TOKEN=%s\nTZ=%s\nHARNESS=claude\nCLAUDE_CODE_OAUTH_TOKEN=%s\n' "$bot" "$zone" "$fake" > "$name.env"
"${compose[@]}" up -d
echo "On. Say hi to the bot."
