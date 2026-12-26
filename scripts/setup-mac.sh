#!/usr/bin/env bash
set -euo pipefail

# One-shot macOS setup for Assistive Navigation System (safe to re-run).
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

export PATH="/opt/homebrew/bin:$HOME/.local/bin:$HOME/.cargo/bin:$HOME/.flutter-sdk/bin:$PATH"

echo "============================================================"
echo "  BLIND ASSISTANT -- macOS dependency & build setup"
echo "============================================================"

MISSING=0
check_cmd() {
    local cmd="$1" label="$2" hint="$3"
    if command -v "$cmd" >/dev/null 2>&1; then
        printf "  [ ok ] %-12s %s\n" "$label" "$(command -v "$cmd")"
    else
        printf "  [FAIL] %-12s missing -- %s\n" "$label" "$hint"
        MISSING=1
    fi
}

echo "[1/7] Checking toolchains..."
check_cmd cmake   "cmake"   "brew install cmake"
check_cmd uv      "uv"      "brew install uv"
check_cmd cargo   "cargo"   "curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh"
check_cmd npm     "npm"     "brew install node"
check_cmd swiftc  "swiftc"  "xcode-select --install"

if command -v julia >/dev/null 2>&1; then
    printf "  [ ok ] %-12s %s\n" "julia" "$(command -v julia)"
else
    echo "  [warn] julia not found (optional reference backend; brew install julia)"
fi

if command -v flutter >/dev/null 2>&1; then
    printf "  [ ok ] %-12s %s\n" "flutter" "$(command -v flutter)"
else
    echo "  [warn] flutter not found (required for macOS/iOS apps)"
fi

if [ "$MISSING" -ne 0 ]; then
    echo "Install missing required toolchains and re-run scripts/setup-mac.sh."
    exit 1
fi

echo "[2/7] Checking .env..."
if [ ! -f "$ROOT/.env" ] && [ -f "$ROOT/.env.example" ]; then
    cp "$ROOT/.env.example" "$ROOT/.env"
    echo "  [ ok ] Created .env from .env.example (edit IPC_SECRET & DASHBOARD_API_KEY)"
elif [ -f "$ROOT/.env" ]; then
    echo "  [ ok ] .env exists (left untouched)"
fi

echo "[3/7] Verifying shared contracts..."
if [ -x "$ROOT/services/orchestrator/.venv/bin/python" ]; then
    "$ROOT/services/orchestrator/.venv/bin/python" "$ROOT/packages/contracts/generate_contracts.py" --check
else
    python3 "$ROOT/packages/contracts/generate_contracts.py" --check
fi

echo "[4/7] Building C++ vision core & Python extension..."
cmake -S "$ROOT/native/vision_core" -B "$ROOT/native/vision_core/build"
cmake --build "$ROOT/native/vision_core/build" -j
"$ROOT/native/vision_core/build/BlindAssistant_Headless" --verify
if compgen -G "$ROOT/native/vision_core/build/blind_vision*.so" >/dev/null; then
    cp -f "$ROOT"/native/vision_core/build/blind_vision*.so "$ROOT/services/orchestrator/"
    echo "  [ ok ] Installed blind_vision*.so into services/orchestrator/"
fi

echo "[5/7] Building Rust safety governance (release)..."
(cd "$ROOT/native/safety_governance" && cargo build --release)

echo "[6/7] Installing React console dependencies..."
if [ -f "$ROOT/apps/console/package-lock.json" ]; then
    (cd "$ROOT/apps/console" && npm ci)
else
    (cd "$ROOT/apps/console" && npm install)
fi

if command -v flutter >/dev/null 2>&1; then
    echo "[7/7] Fetching Flutter packages for Caregiver & Sensor Bridge..."
    (cd "$ROOT/apps/caregiver" && flutter pub get)
    (cd "$ROOT/apps/sensor_bridge" && flutter pub get)
else
    echo "[7/7] Skipping Flutter apps (flutter not on PATH)."
fi

echo ""
echo "Setup complete. Next steps:"
echo "  - Orchestrator + Console: ./scripts/boot-mac.sh"
echo "  - Face sidecar (opt):     ./services/face_recognition/start_service.sh"
echo "  - Caregiver macOS:        (cd apps/caregiver && flutter build macos --release)"
echo "  - Caregiver iOS:          (cd apps/caregiver && flutter build ios --no-codesign)"
echo "  - Sensor Bridge iOS:      (cd apps/sensor_bridge && flutter build ios --no-codesign)"
