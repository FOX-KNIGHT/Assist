#!/usr/bin/env bash
set -euo pipefail

# Export paths for locally installed tools (including Apple Silicon Homebrew)
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$HOME/.local/julia/bin:$HOME/.cargo/bin:$PATH"
export NVM_DIR="$HOME/.nvm"
[ -s "$NVM_DIR/nvm.sh" ] && \. "$NVM_DIR/nvm.sh"

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
BASE_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
mkdir -p "$BASE_DIR/logs"

# Parse .env safely without executing arbitrary shell syntax and stripping CRLF (\r)
load_env() {
    local env_file="$1"
    [ -f "$env_file" ] || return 0
    while IFS= read -r raw || [ -n "$raw" ]; do
        raw="${raw%$'\r'}"
        case "$raw" in
            ""|\#*) continue ;;
        esac
        if [[ "$raw" == *=* ]]; then
            local key="${raw%%=*}"
            local val="${raw#*=}"
            key="$(printf '%s' "$key" | tr -d '[:space:]')"
            val="${val#\"}"; val="${val%\"}"
            val="${val#\'}"; val="${val%\'}"
            if [[ "$key" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]]; then
                export "$key=$val"
            fi
        fi
    done < "$env_file"
}

load_env "$BASE_DIR/.env"

if [ -z "${IPC_SECRET:-}" ] || [ "$IPC_SECRET" = "default_secret" ]; then
    echo "[FAIL] IPC_SECRET missing or default_secret in $BASE_DIR/.env"
    exit 1
fi
if [ -z "${DASHBOARD_API_KEY:-}" ] || [ "$DASHBOARD_API_KEY" = "your_dashboard_api_key_here" ]; then
    echo "[WARN] DASHBOARD_API_KEY missing or placeholder in $BASE_DIR/.env -- Console & Caregiver auth will reject requests."
fi

if [ ! -x "$BASE_DIR/services/orchestrator/.venv/bin/python" ]; then
    echo "[FAIL] Python venv missing at services/orchestrator/.venv. Run ./scripts/setup-mac.sh first."
    exit 1
fi

for port in 8000 3000; do
    if command -v lsof >/dev/null 2>&1 && lsof -iTCP:"$port" -sTCP:LISTEN -t >/dev/null 2>&1; then
        echo "[WARN] Port :$port is already in use."
    fi
done

PIDS=()
cleanup() {
    for p in "${PIDS[@]}"; do
        kill -TERM -- "-$p" 2>/dev/null || kill -TERM "$p" 2>/dev/null || true
    done
    wait 2>/dev/null || true
}
trap cleanup EXIT INT TERM

launch_bg() {
    local logfile="$1"
    shift
    if command -v setsid >/dev/null 2>&1; then
        setsid "$@" >"$logfile" 2>&1 &
    else
        "$@" >"$logfile" 2>&1 &
    fi
    PIDS+=($!)
}

echo "Step 1: Booting Safety Governance & Orchestrator"

echo "Starting Rust Watchdog..."
if [ -x "$BASE_DIR/native/safety_governance/target/release/rust_governance" ]; then
    launch_bg "$BASE_DIR/logs/rust.log" "$BASE_DIR/native/safety_governance/target/release/rust_governance"
else
    (cd "$BASE_DIR/native/safety_governance" && cargo run --release) >"$BASE_DIR/logs/rust.log" 2>&1 &
    PIDS+=($!)
fi
sleep 2

if [ "${PHYSICS_BACKEND:-native}" = "julia" ] && command -v julia >/dev/null 2>&1; then
    echo "Starting optional Julia Physics backend..."
    (cd "$BASE_DIR/services/julia_physics" && julia --project=. bridge.jl) >"$BASE_DIR/logs/julia.log" 2>&1 &
    PIDS+=($!)
    sleep 2
fi

if [ "${FACE_REC_ENABLED:-0}" = "1" ]; then
    if [ -x "$BASE_DIR/services/face_recognition/.venv/bin/python" ]; then
        echo "Starting Face Recognition Sidecar (:8001 on 127.0.0.1)..."
        (cd "$BASE_DIR/services/face_recognition" && .venv/bin/python -m uvicorn service:app --host 127.0.0.1 --port 8001) >"$BASE_DIR/logs/face_recognition.log" 2>&1 &
        PIDS+=($!)
        sleep 2
    else
        echo "[WARN] FACE_REC_ENABLED=1 but services/face_recognition/.venv/bin/python missing. Run ./scripts/setup-mac.sh."
    fi
fi

if [ "${VISION_SOURCE:-}" = "phone_bridge" ]; then
    echo "Starting Phone Bridge & Mic Listener..."
    if command -v adb >/dev/null 2>&1; then
        adb forward --remove tcp:9100 >/dev/null 2>&1 || true
        adb forward tcp:9100 tcp:9000 >/dev/null 2>&1 || true
        adb forward --remove tcp:9101 >/dev/null 2>&1 || true
        adb forward tcp:9101 tcp:9001 >/dev/null 2>&1 || true
    else
        echo "[WARN] adb not found -- Android USB forwarding skipped (use Wi-Fi pairing or iproxy for iOS)."
    fi
    (cd "$BASE_DIR/services/orchestrator" && .venv/bin/python -u bridges/phone_bridge_process.py --port 9100) >"$BASE_DIR/logs/phone_bridge.log" 2>&1 &
    PIDS+=($!)
    (cd "$BASE_DIR/services/orchestrator" && .venv/bin/python -u mic_listener.py) >"$BASE_DIR/logs/mic_listener.log" 2>&1 &
    PIDS+=($!)
fi

echo "Starting Python Orchestrator (:8000)..."
(cd "$BASE_DIR/services/orchestrator" && .venv/bin/python -u run_server.py) &
PIDS+=($!)
sleep 2

echo "Starting React Console UI (:3000)..."
(cd "$BASE_DIR/apps/console" && npm run dev) &
PIDS+=($!)

echo "All services booted! Console: http://localhost:3000 | Caregiver Admin: http://127.0.0.1:8000/admin"
wait
