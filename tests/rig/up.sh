#!/bin/bash
# The whole thing in containers, with a fake world outside. No real key, no real account, and no
# internet for the computer. The images come from the Dockerfiles, or from what is at hand (LOCAL=1).
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd); root=$(cd "$here/../.." && pwd); work=${1:?folder for the state}
service=${SERVICE_IMAGE:-my-genius-service}; computer=${COMPUTER_IMAGE:-my-genius-computer}
extra=(); start=()
if [ "${LOCAL:-}" ]; then
  extra=(--platform linux/amd64 --user 1000:1000 -v "${CLAUDE_LINUX:?a Linux build of Claude Code}:/usr/local/bin/claude:ro"
         -e NODE_EXTRA_CA_CERTS=/shared/ca/ca.pem -e SSL_CERT_FILE=/shared/ca/ca.pem
         -e HTTPS_PROXY=http://genius:8080 -e HTTP_PROXY=http://genius:8080 -e NO_PROXY=genius -e DISABLE_AUTOUPDATER=1)
  start=(python3 -u /opt/computer/agent.py)
fi
docker rm -f mg-world mg-genius mg-computer >/dev/null 2>&1 || true
docker network rm mg-in mg-out >/dev/null 2>&1 || true
docker network create mg-out >/dev/null; docker network create --internal mg-in >/dev/null
mkdir -p "$work"/{data,shared,home/Genius}
printf 'code = "let-me-in"\nzone = "America/Sao_Paulo"\nlanguage = "pt-BR"\n' > "$work/data/person.toml"
printf '# Caio\nThis folder is the memory of an assistant for tests.\n' > "$work/home/Genius/CLAUDE.md"
cat > "$work/data/keys.json" <<K
[{"name":"model","hosts":["api.anthropic.com"],"fake":"genius-model-FAKE","real":"REAL-MODEL-KEY"},
 {"name":"mail","hosts":["mail.test"],"fake":"genius-mail-FAKE","real":"REAL-MAIL-KEY"}]
K
chmod -R a+rwX "$work"
docker run -d --name mg-world --network mg-out -p 127.0.0.1:19000:9000 -v "$here/world.py:/world.py:ro" "$service" python3 /world.py >/dev/null
docker create --name mg-genius --network mg-out -v "$root/genius:/app/genius:ro" -v "$work/data:/data" -v "$work/shared:/shared" \
  -v "$here/connectors:/connectors:ro" -w /app -e TELEGRAM_TOKEN=test -e GENIUS_PATIENCE=6 -e TELEGRAM_API=http://mg-world:9000 \
  -e GENIUS_REROUTE='{"api.anthropic.com":"http://mg-world:9000","mail.test":"http://mg-world:9000","evil.test":"http://mg-world:9000"}' \
  "$service" python3 -u -m genius >/dev/null
docker network connect --alias genius mg-in mg-genius; docker start mg-genius >/dev/null
docker run -d --name mg-computer --network mg-in -e HOME=/home/sol -e TZ=America/Sao_Paulo \
  -v "$work/home:/home/sol" -v "$work/shared:/shared" -v "$root/computer:/opt/computer:ro" -v "$here/mcp.json:/etc/genius/mcp.json:ro" \
  -e ANTHROPIC_AUTH_TOKEN=genius-model-FAKE -e MAIL_KEY=genius-mail-FAKE -e CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 \
  -e CLAUDE_FLAGS="--permission-mode dontAsk --allowedTools Bash,Read,Write,Edit,Glob,Grep,mcp__genius,mcp__mail" \
  ${extra[@]+"${extra[@]}"} "$computer" ${start[@]+"${start[@]}"} >/dev/null
