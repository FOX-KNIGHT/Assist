#!/bin/bash
set -e

# Export paths for locally installed tools
export PATH="$HOME/.local/bin:$HOME/.local/julia/bin:$HOME/.cargo/bin:$PATH"
export NVM_DIR="$HOME/.nvm"
[ -s "$NVM_DIR/nvm.sh" ] && \. "$NVM_DIR/nvm.sh"

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
BASE_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
mkdir -p "$BASE_DIR/logs"

if [ -f "$BASE_DIR/.env" ]; then
    set -a
    source "$BASE_DIR/.env"
    set +a
fi

if [ -z "${IPC_SECRET:-}" ] || [ "$IPC_SECRET" = "default_secret" ]; then
    echo "[FAIL] IPC_SECRET missing or default_secret in $BASE_DIR/.env"
    exit 1
fi

PIDS=()
cleanup() {
    for p in "${PIDS[@]}"; do
        kill "$p" 2>/dev/null || true
    done
}
trap cleanup EXIT INT TERM

echo "Step 1: Booting Safety Governance & Orchestrator"

echo "Starting Rust Watchdog..."
(cd "$BASE_DIR/native/safety_governance" && cargo run > "$BASE_DIR/logs/rust.log" 2>&1) &
PIDS+=($!)
sleep 2

if [ "${PHYSICS_BACKEND:-numpy}" = "julia" ] && command -v julia >/dev/null 2>&1; then
    echo "Starting optional Julia Physics backend..."
    (cd "$BASE_DIR/services/julia_physics" && julia bridge.jl > "$BASE_DIR/logs/julia.log" 2>&1) &
    PIDS+=($!)
    sleep 2
fi

if [ "${FACE_REC_ENABLED:-0}" = "1" ]; then
    echo "Starting Face Recognition Sidecar (:8001)..."
    (cd "$BASE_DIR/services/face_recognition" && uv run uvicorn service:app --host 0.0.0.0 --port 8001 > "$BASE_DIR/logs/face_recognition.log" 2>&1) &
    PIDS+=($!)
    sleep 2
fi

if [ "${VISION_SOURCE:-}" = "phone_bridge" ]; then
    echo "Starting Phone Bridge & Mic Listener..."
    if command -v adb >/dev/null 2>&1; then
        adb forward --remove tcp:9100 >/dev/null 2>&1 || true
        adb forward tcp:9100 tcp:9000 >/dev/null 2>&1 || true
        adb forward --remove tcp:9101 >/dev/null 2>&1 || true
        adb forward tcp:9101 tcp:9001 >/dev/null 2>&1 || true
    fi
    (cd "$BASE_DIR/services/orchestrator" && .venv/bin/python -u bridges/phone_bridge_process.py --port 9100 > "$BASE_DIR/logs/phone_bridge.log" 2>&1) &
    PIDS+=($!)
    (cd "$BASE_DIR/services/orchestrator" && .venv/bin/python -u mic_listener.py > "$BASE_DIR/logs/mic_listener.log" 2>&1) &
    PIDS+=($!)
fi

echo "Starting Python Orchestrator (:8000)..."
(cd "$BASE_DIR/services/orchestrator" && .venv/bin/python -u run_server.py) &
PIDS+=($!)
sleep 2

echo "Starting React Console UI..."
(cd "$BASE_DIR/apps/console" && npm run dev) &
PIDS+=($!)

echo "All services booted! Console: http://localhost:3000 | Caregiver Admin: http://localhost:8000/admin"
wait
