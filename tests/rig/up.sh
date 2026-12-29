#!/bin/bash
# The whole thing in containers, with a fake world outside. No real key, no real account, and no network
# for the computer. The images come from the Dockerfiles, or from what is at hand (LOCAL=1).
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd); root=$(cd "$here/../.." && pwd); work=${1:?folder for the state}
service=${SERVICE_IMAGE:-my-genius-service}; computer=${COMPUTER_IMAGE:-my-genius-computer}
extra=()
if [ "${LOCAL:-}" ]; then
  extra=(--platform linux/amd64 -v "${CLAUDE_LINUX:?a Linux build of Claude Code}:/usr/local/bin/claude:ro" -e DISABLE_AUTOUPDATER=1)
fi
[ -z "${ENGINE:-}" ] || extra+=(-v "$ENGINE:/opt/memory:ro") # the engine of the memory, where it is at hand
docker rm -f mg-world mg-genius mg-computer >/dev/null 2>&1 || true
docker network rm mg-out >/dev/null 2>&1 || true
docker volume rm mg-shared mg-home mg-files >/dev/null 2>&1 || true
docker network create mg-out >/dev/null; docker volume create mg-shared >/dev/null; docker volume create mg-home >/dev/null; docker volume create mg-files >/dev/null
mkdir -p "$work/data"
printf 'code = "let-me-in"\nzone = "America/Sao_Paulo"\nlanguage = "pt-BR"\nname = "Caio"\nfiles = "Sol"\n' > "$work/data/person.toml"
cat > "$work/data/keys.json" <<K
[{"name":"model","hosts":["api.anthropic.com"],"fake":"sk-ant-oat01-genius-FAKE","real":"REAL-MODEL-KEY"},
 {"name":"mail","hosts":["mail.test"],"fake":"genius-mail-FAKE","real":"REAL-MAIL-KEY"}]
K
chmod -R a+rwX "$work"
docker run -d --name mg-world --network mg-out -p 127.0.0.1:19000:9000 -v "$here/world.py:/world.py:ro" "$service" python3 /world.py >/dev/null
docker run -d --name mg-genius --network mg-out -v "$root/genius:/app/genius:ro" -v "$work/data:/data" -v mg-shared:/shared -v mg-files:/shared/Sol \
  -v "$here/connectors:/connectors:ro" -w /app -e TELEGRAM_TOKEN=test -e TELEGRAM_API=http://mg-world:9000 \
  -e GENIUS_REROUTE='{"api.anthropic.com":"http://mg-world:9000","mail.test":"http://mg-world:9000","evil.test":"http://mg-world:9000"}' \
  "$service" python3 -u -m genius >/dev/null
# The home is made ready by root, because an image at hand may have another user in it.
docker run --rm "${extra[@]+"${extra[@]}"}" --user 0 --entrypoint chown -v mg-home:/home/sol "$computer" 1001:1001 /home/sol
docker run -d --init --name mg-computer --network none --user 1001:1001 -e HOME=/home/sol -e TZ=America/Sao_Paulo -w /home/sol \
  -v mg-home:/home/sol -v mg-shared:/shared -v mg-files:/home/sol/Sol -v "$root/computer:/opt/computer:ro" -v "$here/ears.py:/ears.py:ro" \
  -e GENIUS_HEAR="python3 /ears.py" -e CLAUDE_CODE_OAUTH_TOKEN=sk-ant-oat01-genius-FAKE -e GENIUS_PAUSE=4 \
  -e CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 \
  -e CLAUDE_FLAGS="--permission-mode dontAsk --allowedTools Bash,Read,Write,Edit,Glob,Grep,mcp__genius,mcp__mail,mcp__plugin_memoria_memoria" \
  "${extra[@]+"${extra[@]}"}" "$computer" /opt/computer/start.sh >/dev/null
