#!/bin/bash
set -e

# Export paths for locally installed tools
export PATH="$HOME/.local/bin:$HOME/.local/julia/bin:$HOME/.cargo/bin:$PATH"
export NVM_DIR="$HOME/.nvm"
[ -s "$NVM_DIR/nvm.sh" ] && \. "$NVM_DIR/nvm.sh"

BASE_DIR="$(pwd)"

if [ -f "$BASE_DIR/.env" ]; then
    set -a
    source "$BASE_DIR/.env"
    set +a
fi

echo "Step 1: Booting Microservices"

echo "Starting Rust Watchdog..."
cd "$BASE_DIR/rust_governance"
cargo run &
RUST_PID=$!
sleep 2

echo "Starting Julia Physics..."
cd "$BASE_DIR/julia_engine"
julia bridge.jl &
JULIA_PID=$!
sleep 2

echo "Starting Python Core..."
cd "$BASE_DIR/python_engine"
    # Use local venv to run the server
    .venv/bin/uvicorn main:app --host 0.0.0.0 --port 8000 &
PYTHON_PID=$!
sleep 2

echo "Starting React UI..."
cd "$BASE_DIR/ui_dashboard"
npm run dev &
UI_PID=$!

echo "All services booted!"
echo "Dashboard available at: http://localhost:3000"

# Wait for all background processes
wait
