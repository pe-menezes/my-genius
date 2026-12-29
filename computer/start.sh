#!/bin/bash
# Trust the door, which is the only way out, and open the harness.
set -euo pipefail
until [ -s /shared/ca/ca.pem ]; do sleep 1; done
cat /etc/ssl/certs/ca-certificates.crt /shared/ca/ca.pem > "$HOME/.ca.pem"
export NODE_EXTRA_CA_CERTS=/shared/ca/ca.pem SSL_CERT_FILE=$HOME/.ca.pem REQUESTS_CA_BUNDLE=$HOME/.ca.pem \
  CURL_CA_BUNDLE=$HOME/.ca.pem GIT_SSL_CAINFO=$HOME/.ca.pem PIP_CERT=$HOME/.ca.pem
export HTTPS_PROXY=http://genius:8080 HTTP_PROXY=http://genius:8080 NO_PROXY=genius,localhost,127.0.0.1
export https_proxy=$HTTPS_PROXY http_proxy=$HTTP_PROXY no_proxy=$NO_PROXY
mkdir -p "$HOME/Genius" "$HOME/.claude"
ln -sfn /shared/inbox "$HOME/inbox"; ln -sfn /shared/outbox "$HOME/outbox"
cp /opt/computer/HOUSE.md "$HOME/.claude/CLAUDE.md"
exec python3 -u /opt/computer/agent.py
