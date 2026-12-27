# Setup & Boot Guide

## Prerequisites

- **Python 3.11+** with [`uv`](https://docs.astral.sh/uv/) (venv lives at `services/orchestrator/.venv`)
- **Rust (`rustup` / `cargo`)** for `native/safety_governance`
- **Node.js 20+** for `apps/console`
- **Platform C++ / OpenCV (optional for native extension rebuild):**
  - Windows: MSVC Build Tools + OpenCV 4.12 (`native/opencv/build/` or `OPENCV_INCLUDE_DIR`/`OPENCV_LIB_DIR`), then `scripts/build_ext.bat`
  - macOS: Xcode Command Line Tools + `cmake` + `brew install opencv` (Homebrew OpenCV 4 or 5 supported by `native/vision_core/CMakeLists.txt`), or run `scripts/setup-mac.sh`
  - Linux: `cmake`, `build-essential`, `libopencv-dev`, `python3-pybind11`
  - Fallback without C++ build: set `VISION_BACKEND=gpu` to run pure Python + ONNX Runtime (CoreML on Apple Silicon `arm64`, DirectML on Windows, CPU fallback).
- **Flutter SDK & platform tooling (optional):** Required to build `apps/sensor_bridge` (Android/iOS) or `apps/caregiver` (Android/iOS/macOS/Windows/Web).
  - Android: `adb` + JDK 21 (add `android/key.properties` for release signing; falls back to debug keys for local testing).
  - Apple (iOS/macOS): Xcode + `usbmuxd` (`brew install libimobiledevice` for `iproxy`). Set your Apple Team ID via Xcode Signing & Capabilities or an untracked `Signing.xcconfig` (`DEVELOPMENT_TEAM` is intentionally blank in `project.pbxproj`).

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
   (Or run `scripts/setup-mac.sh` on macOS / `scripts/Setup-Dependencies.bat` on Windows.)
2. Download ONNX/Haar/optional GGUF weights:
   - Full set: `services/orchestrator/.venv/bin/python scripts/download_models.py`
   - Minimal vision + depth set (faster CI/dev): `services/orchestrator/.venv/bin/python scripts/download_minimal.py`
3. Install Frontend deps:
   ```bash
   cd apps/console && npm ci
   ```
4. Pre-build Caregiver Web Bundle for `/admin` (note the required `--base-href`):
   ```bash
   cd apps/caregiver && flutter pub get && flutter build web --release --base-href=/admin/
   ```
   For desktop/mobile builds:
   - macOS: `flutter build macos --release`
   - Windows: `flutter config --enable-windows-desktop && flutter build windows --release`
   - iOS: `flutter build ios --no-codesign` (then sign in Xcode)
   - Android: `flutter build apk --release`

## Phone USB Forwarding & Wireless Pairing (Critical Port Assignments)

`native/safety_governance` owns TCP **`:9000`** on the laptop. Always map phone sensor port `9000` to laptop **`9100`** and guidance audio `9001` to laptop **`9101`**. Never forward laptop `9000 -> 9000`.

- **Android (USB):**
  ```bash
  adb forward tcp:9100 tcp:9000
  adb forward tcp:9101 tcp:9001
  python3 tools/phone_preflight.py
  ```
- **iOS (USB via `iproxy`):**
  ```bash
  iproxy 9100 9000 &
  iproxy 9101 9001 &
  ```
- **Wireless LAN (optional, plaintext TCP + SHA-256 auth):** Open **Wireless pairing** in Sensor Bridge, set a shared secret (≥16 chars, matching `WIRELESS_SHARED_SECRET` on the laptop), and prefer a WireGuard VPN outside a trusted LAN.

