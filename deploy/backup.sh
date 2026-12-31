#!/bin/bash
# Keep the same entry point for the nightly timer.
set -euo pipefail
exec python3 -I "$(dirname "$0")/archive.py" backup "$@"
