#!/usr/bin/env bash
set -euo pipefail

# BlindAssistant — Face Recognition Sidecar (macOS / Linux counterpart to start_service.bat)
# Must stay in its own uv-managed venv (Python >=3.13) isolated from services/orchestrator.

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
cd "$SCRIPT_DIR"

export PATH="$HOME/.local/bin:/opt/homebrew/bin:$PATH"

if ! command -v uv >/dev/null 2>&1; then
    echo "[FACE_SVC] [FAIL] uv not found on PATH."
    echo "           Install uv: https://docs.astral.sh/uv/getting-started/installation/"
    exit 1
fi

if [ -d ".venv" ] && [ ! -x ".venv/bin/python" ]; then
    echo "[FACE_SVC] [FAIL] Existing .venv is not a POSIX venv (likely copied from Windows)."
    echo "           Recreate it natively with: rm -rf .venv && uv sync"
    exit 1
fi

if [ ! -f "$ROOT/.env" ]; then
    echo "[FACE_SVC] [warn] No .env at repo root; service.py will ABORT if IPC_SECRET is unset."
fi

FACE_HOST="${FACE_REC_HOST:-127.0.0.1}"
FACE_PORT="${FACE_REC_PORT:-8001}"
echo "[FACE_SVC] Starting face recognition sidecar on ${FACE_HOST}:${FACE_PORT}..."
echo "[FACE_SVC] First run in a fresh checkout needs 'uv sync' here first."
exec uv run uvicorn service:app --host "$FACE_HOST" --port "$FACE_PORT"
