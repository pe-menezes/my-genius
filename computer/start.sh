#!/bin/bash
# Put the assistant's computer in order and open the harness. It has no network: the way out is a door of
# the service, a socket file that `agent.py` brings to this address.
set -euo pipefail
umask 000 # what it leaves in the folder they share, they can change
until [ -s /shared/ca/ca.pem ] && [ -s /shared/names.json ]; do sleep 1; done
name() { python3 -c 'import json, sys; print(json.load(open("/shared/names.json"))[sys.argv[1]])' "$1"; }

cat /etc/ssl/certs/ca-certificates.crt /shared/ca/ca.pem > "$HOME/.ca.pem"
export NODE_EXTRA_CA_CERTS=/shared/ca/ca.pem SSL_CERT_FILE=$HOME/.ca.pem REQUESTS_CA_BUNDLE=$HOME/.ca.pem \
  CURL_CA_BUNDLE=$HOME/.ca.pem GIT_SSL_CAINFO=$HOME/.ca.pem PIP_CERT=$HOME/.ca.pem
export HTTPS_PROXY=http://127.0.0.1:8080 HTTP_PROXY=http://127.0.0.1:8080 NO_PROXY=localhost,127.0.0.1
export https_proxy=$HTTPS_PROXY http_proxy=$HTTP_PROXY no_proxy=$NO_PROXY
export CLAUDE_CODE_DISABLE_AUTO_MEMORY=1 # one memory, and it is the person's
# The browser does not read any of that. It has its own way to be told, whoever opens it.
sed '/-----/d' /shared/ca/ca.pem | tr -d '\n' | jq -R '{CACertificates: [.], ProxyMode: "fixed_servers",
  ProxyServer: "http://127.0.0.1:8080", ProxyBypassList: "localhost;127.0.0.1"}' > "$HOME/.chromium.json"
export PLAYWRIGHT_MCP_EXECUTABLE_PATH=/usr/bin/chromium PLAYWRIGHT_MCP_SANDBOX=${GENIUS_SANDBOX:-true}
# It installs what it misses, and that lasts, in its own home.
export NPM_CONFIG_PREFIX=$HOME/.local PIP_USER=1 PIP_BREAK_SYSTEM_PACKAGES=1 PATH=$HOME/.local/bin:$PATH
git config --global credential.helper "store --file /shared/git-credentials"
GENIUS_LANGUAGE=$(name language)
export GENIUS_LANGUAGE PATH=/opt/computer/bin:$PATH

files=$(name files) talks=$(name talks) forgot=$(name forgot) tasks=$(name tasks) memory=$HOME/Genius
mkdir -p "$memory/.claude" "$HOME/.claude"
export GENIUS_FILES=$HOME/$files
[ -d "$GENIUS_FILES" ] || { echo "$GENIUS_FILES is not mounted, and it is the folder that they share" >&2; exit 1; }
sed -e "s|~/FILES|~/$files|" -e "s|TALKS/|$talks/|" -e "s|FORGOT|$forgot|" \
  -e "s|TASKS|$tasks|" /opt/computer/HOUSE.md > "$HOME/.claude/CLAUDE.md"

# The memory is one more copy of the notes of this person, and the engine keeps it in step with the others.
engine=${GENIUS_MEMORY:-/opt/memory}/scripts/juntar.py
if [ -f "$engine" ]; then
  [ -f "$memory/.claude/memoria-config.json" ] || cp /opt/computer/memory.json "$memory/.claude/memoria-config.json"
  # Even an unchanged chmod touches ctime. The memory engine uses it to recognize this folder.
  find "$memory/.claude" ! -type l -perm /022 -exec chmod go-w {} +
  until python3 "$engine" passada --pasta "$memory" | grep -vq nao_ligada; do
    python3 "$engine" ligar --pasta "$memory" --hub notes@genius:notes && break
    sleep 5
  done
fi
exec python3 -u /opt/computer/agent.py
