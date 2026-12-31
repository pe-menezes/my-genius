#!/bin/bash
# One run owns its containers, port, volumes and network, including when another copy is running.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd); root=$(cd "$here/../.." && pwd)
service=${SERVICE_IMAGE:-my-genius-service}; computer=${COMPUTER_IMAGE:-my-genius-computer}
extra=()
if [ "${LOCAL:-}" ]; then
  extra=(--platform linux/amd64 -v "${CLAUDE_LINUX:?a Linux build of Claude Code}:/usr/local/bin/claude:ro" -e DISABLE_AUTOUPDATER=1)
fi
[ -z "${ENGINE:-}" ] || extra+=(-v "$ENGINE:/opt/memory:ro")

rig=mg-$(python3 -c 'import uuid; print(uuid.uuid4().hex)')
cleanup() {
  if [ "$?" -ne 0 ]; then
    for c in world genius computer; do docker logs --tail 60 "$rig-$c" >&2 || true; done
  fi
  docker rm -f "$rig-world" "$rig-genius" "$rig-computer" >/dev/null || true
  docker network rm "$rig" >/dev/null || true
  docker volume rm "$rig-data" "$rig-shared" "$rig-home" "$rig-files" >/dev/null || true
}
docker network create --internal "$rig" >/dev/null
trap cleanup EXIT
docker run --rm -i --network none -v "$rig-data:/data" "$service" sh -eu <<'SETUP'
printf 'code = "let-me-in"\nzone = "America/Sao_Paulo"\nlanguage = "pt-BR"\nname = "Caio"\nfiles = "Sol"\n' > /data/person.toml
cat > /data/keys.json <<K
[{"name":"model","hosts":["api.anthropic.com"],"fake":"sk-ant-oat01-genius-FAKE","real":"REAL-MODEL-KEY"},
 {"name":"mail","hosts":["mail.test"],"fake":"genius-mail-FAKE","real":"REAL-MAIL-KEY"}]
K
SETUP
docker run -d --name "$rig-world" -p 127.0.0.1::9000 -v "$here/world.py:/world.py:ro" "$service" python3 /world.py >/dev/null
docker network connect --alias world "$rig" "$rig-world"
docker run -d --name "$rig-genius" --network "$rig" -v "$root/genius:/app/genius:ro" -v "$rig-data:/data" -v "$rig-shared:/shared" -v "$rig-files:/shared/Sol" \
  -v "$here/connectors:/connectors:ro" -w /app -e TELEGRAM_TOKEN=test -e TELEGRAM_API=http://world:9000 \
  -e GENIUS_REROUTE='{"api.anthropic.com":"http://world:9000","mail.test":"http://world:9000","evil.test":"http://world:9000"}' \
  "$service" python3 -u -m genius >/dev/null
# The home is made ready by root, because an image at hand may have another user in it.
docker run --rm --network none "${extra[@]+"${extra[@]}"}" --user 0 --entrypoint chown -v "$rig-home:/home/sol" "$computer" 1001:1001 /home/sol
docker run -d --init --name "$rig-computer" --network none --user 1001:1001 -e HOME=/home/sol -e TZ=America/Sao_Paulo -w /home/sol \
  -v "$rig-home:/home/sol" -v "$rig-shared:/shared" -v "$rig-files:/home/sol/Sol" -v "$root/computer:/opt/computer:ro" -v "$here/ears.py:/ears.py:ro" \
  -e GENIUS_HEAR="python3 /ears.py" -e CLAUDE_CODE_OAUTH_TOKEN=sk-ant-oat01-genius-FAKE -e GENIUS_PAUSE=4 \
  -e CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 \
  -e CLAUDE_FLAGS="--permission-mode dontAsk --allowedTools Bash,Read,Write,Edit,Glob,Grep,mcp__genius,mcp__mail,mcp__plugin_memoria_memoria" \
  "${extra[@]+"${extra[@]}"}" "$computer" /opt/computer/start.sh >/dev/null
python3 "$here/drive.py" "http://$(docker port "$rig-world" 9000/tcp)" "$rig-genius" "$rig-computer"
