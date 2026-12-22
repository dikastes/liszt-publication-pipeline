#!/usr/bin/env bash
# Lokaler Wrapper für manuelle Läufe (z. B. in DDEV-Nähe auf dem Host).
# Verwendung: scripts/run-portal-publish.sh [pipeline.toml]
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd -- "${SCRIPT_DIR}/.." && pwd)"
CONFIG_PATH="${1:-${PROJECT_DIR}/pipeline.toml}"

cd "${PROJECT_DIR}"
exec uv run portal-publish run --config "${CONFIG_PATH}" "${@:2}"
