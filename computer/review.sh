#!/bin/bash
# The reviewer, in a container of its own: the same image, no network, and only the folder where it is asked.
set -euo pipefail
until [ -s /review/ca.pem ] && [ -S /review/door.sock ]; do sleep 1; done
export NODE_EXTRA_CA_CERTS=/review/ca.pem HTTPS_PROXY=http://127.0.0.1:8080 NO_PROXY=localhost,127.0.0.1
exec python3 -u /opt/computer/review.py
