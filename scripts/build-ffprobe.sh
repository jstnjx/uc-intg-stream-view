#!/usr/bin/env bash
# Compatibility entrypoint; FFmpeg and FFprobe now share a single build.
set -euo pipefail
exec bash "$(dirname "$0")/build-media-tools.sh" "$@"
