# Setup & Boot Guide

## Prerequisites

- **Python 3.11+** with [`uv`](https://docs.astral.sh/uv/) (venv lives at `services/orchestrator/.venv`)
- **Rust (`rustup` / `cargo`)** for `native/safety_governance`
- **Node.js 20+** for `apps/console`
- **Platform C++ / OpenCV (optional for native extension rebuild):**
  - Windows: MSVC Build Tools + OpenCV 4.12 (`native/opencv/build/` or `OPENCV_INCLUDE_DIR`/`OPENCV_LIB_DIR`), then `scripts/build_ext.bat`
  - macOS/Linux: `clang++` / `cmake` + `brew install opencv` (or set `VISION_BACKEND=gpu` to run pure Python + ONNX Runtime CoreML/CPU directly)
- **Android `adb` & Flutter (optional):** Only required when pairing the phone via USB (`apps/sensor_bridge`) or building `apps/caregiver`.

## Environment Configuration (`.env`)

Copy `.env.example` -> `.env` at the repository root and set:

```dotenv
IPC_SECRET=<long-random-hex>        # openssl rand -hex 32 (required by Python, Rust, Face)
DASHBOARD_API_KEY=<long-random-hex> # Required by Console UI & Caregiver App
VISION_SOURCE=phone_bridge          # phone_bridge | webcam
VISION_BACKEND=auto                 # auto | cpp | gpu
PHYSICS_BACKEND=native              # native (NumPy default) | julia
AUDIO_OUTPUT_TARGET=both            # both | phone | laptop
ENABLE_VLM=0                        # Set 1 only if LLaVA GGUF weights (~4.7 GB) are desired
```

## Installing & Downloading Models

1. Install Python deps inside `services/orchestrator`:
   ```bash
   cd services/orchestrator
   uv venv && uv pip install -r requirements.txt
   ```
2. Download ONNX/Haar/optional GGUF weights:
   ```bash
   services/orchestrator/.venv/bin/python scripts/download_models.py
   ```
3. Install Frontend deps:
   ```bash
   cd apps/console && npm ci
   ```
4. Pre-build Caregiver Web Bundle for `/admin` (requires Flutter SDK):
   ```bash
   cd apps/caregiver && flutter pub get && flutter build web --release
   ```

## Phone USB Forwarding (Critical Port Assignments)

`native/safety_governance` owns TCP **`:9000`** on the laptop. Always map phone sensor port `9000` to laptop **`9100`** (`adb forward tcp:9100 tcp:9000`) and guidance audio to **`9101`** (`adb forward tcp:9101 tcp:9001`). Never run `adb forward tcp:9000 tcp:9000`. Run `python tools/phone_preflight.py` to verify device authorization and forwards automatically.

