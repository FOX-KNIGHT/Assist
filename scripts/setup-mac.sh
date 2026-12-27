#!/usr/bin/env bash
set -euo pipefail

# One-shot macOS setup for Assistive Navigation System (safe to re-run).
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$HOME/.cargo/bin:$HOME/.flutter-sdk/bin:$PATH"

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

echo "[1/8] Checking toolchains..."
check_cmd cmake   "cmake"   "brew install cmake"
check_cmd uv      "uv"      "brew install uv"
check_cmd cargo   "cargo"   "curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh"
check_cmd npm     "npm"     "brew install node"
check_cmd swiftc  "swiftc"  "xcode-select --install"

if command -v brew >/dev/null 2>&1 && brew list opencv >/dev/null 2>&1; then
    printf "  [ ok ] %-12s %s\n" "opencv" "$(brew --prefix opencv)"
else
    echo "  [WARN] Homebrew opencv not detected (brew install opencv for C++ blind_vision)."
fi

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

echo "[2/8] Checking .env..."
if [ ! -f "$ROOT/.env" ] && [ -f "$ROOT/.env.example" ]; then
    tr -d '\r' < "$ROOT/.env.example" > "$ROOT/.env"
    echo "  [ ok ] Created .env from .env.example (edit IPC_SECRET & DASHBOARD_API_KEY)"
elif [ -f "$ROOT/.env" ]; then
    echo "  [ ok ] .env exists (left untouched)"
fi

echo "[3/8] Setting up Python orchestrator .venv (uv)..."
(
    cd "$ROOT/services/orchestrator"
    if [ ! -x ".venv/bin/python" ]; then
        rm -rf .venv
        uv venv --python 3.11
    fi
    VIRTUAL_ENV="$PWD/.venv" uv pip install -r requirements.txt
    VIRTUAL_ENV="$PWD/.venv" uv pip install pybind11
)

echo "[4/8] Verifying shared contracts & models..."
"$ROOT/services/orchestrator/.venv/bin/python" "$ROOT/packages/contracts/generate_contracts.py" --check
if [ ! -f "$ROOT/models/yolo11s.onnx" ] || [ ! -f "$ROOT/models/depth_anything_v2_small.onnx" ]; then
    echo "  [WARN] Core ONNX models missing under models/. Run:"
    echo "         services/orchestrator/.venv/bin/python scripts/download_minimal.py"
fi

echo "[5/8] Building C++ vision core & Python extension..."
PY_BIN="$ROOT/services/orchestrator/.venv/bin/python"
cmake -S "$ROOT/native/vision_core" -B "$ROOT/native/vision_core/build" \
    -DPython3_EXECUTABLE="$PY_BIN" -DREQUIRE_PYBIND11=ON
cmake --build "$ROOT/native/vision_core/build" -j
"$ROOT/native/vision_core/build/BlindAssistant_Headless" --verify
if compgen -G "$ROOT/native/vision_core/build/blind_vision*.so" >/dev/null; then
    cp -f "$ROOT"/native/vision_core/build/blind_vision*.so "$ROOT/services/orchestrator/"
    echo "  [ ok ] Installed blind_vision*.so into services/orchestrator/"
fi

echo "[6/8] Building Rust safety governance (release)..."
(cd "$ROOT/native/safety_governance" && cargo build --release)

echo "[7/8] Installing React console dependencies..."
if [ -f "$ROOT/apps/console/package-lock.json" ]; then
    (cd "$ROOT/apps/console" && npm ci)
else
    (cd "$ROOT/apps/console" && npm install)
fi

if command -v flutter >/dev/null 2>&1; then
    echo "[8/8] Fetching Flutter packages for Caregiver & Sensor Bridge..."
    (cd "$ROOT/apps/caregiver" && flutter pub get)
    (cd "$ROOT/apps/sensor_bridge" && flutter pub get)
else
    echo "[8/8] Skipping Flutter apps (flutter not on PATH)."
fi

echo ""
echo "Setup complete. Next steps:"
echo "  - Orchestrator + Console: ./scripts/boot-mac.sh"
echo "  - Face sidecar (opt):     ./services/face_recognition/start_service.sh"
echo "  - Caregiver macOS:        (cd apps/caregiver && flutter build macos --release)"
echo "  - Caregiver iOS:          (cd apps/caregiver && flutter build ios --no-codesign)"
echo "  - Sensor Bridge iOS:      (cd apps/sensor_bridge && flutter build ios --no-codesign)"
