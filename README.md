# Assist — Assistive Navigation System

A cross-platform wearable & edge assistive navigation stack pairing a chest-mounted Android phone ([`apps/sensor_bridge`](apps/sensor_bridge)) with a companion laptop/edge compute hub ([`services/orchestrator`](services/orchestrator), [`native/vision_core`](native/vision_core), [`native/safety_governance`](native/safety_governance)), an operator console ([`apps/console`](apps/console)), and a caregiver companion app ([`apps/caregiver`](apps/caregiver)).

---

## Repository Layout

| Directory | Component | Stack |
|---|---|---|
| [`apps/sensor_bridge`](apps/sensor_bridge) | Chest-mounted Android/iOS phone app & desktop stream receiver | Kotlin, Swift, Dart/Flutter, Python |
| [`apps/console`](apps/console) | Operator & debugging Clinical Precision Matrix web console (`:3000`) | React, TypeScript, Vite |
| [`apps/caregiver`](apps/caregiver) | Read-only-by-default caregiver mobile, desktop & LAN web viewer (`/admin`) | Flutter (Android, iOS, macOS, Windows, Web) |
| [`services/orchestrator`](services/orchestrator) | FastAPI hub, in-process NumPy physics, audio mixer, RAG, routing | Python 3.11+, ONNX Runtime |
| [`services/face_recognition`](services/face_recognition) | Opt-in face identity sidecar (`:8001`, provisional caregiver approval) | FastAPI, InsightFace |
| [`services/julia_physics`](services/julia_physics) | Optional external ZMQ `:5555` physics engine (`PHYSICS_BACKEND=julia`) | Julia, ZMQ |
| [`native/vision_core`](native/vision_core) | C++ YOLO/MOG2/Kalman/OccupancyGrid core & pybind11 `blind_vision` | C++17, OpenCV, CMake |
| [`native/safety_governance`](native/safety_governance) | Safety heartbeat watchdog, SOS dispatch, Byzantine & OOD checks | Rust (`tokio`) |
| [`packages/contracts`](packages/contracts) | Single source of truth generating C++ & Python safety constants | JSON + codegen script |
| [`scripts`](scripts) | Setup, build, boot, model download, and feature scan scripts | Batch, Bash, Python |
| [`tools`](tools) | Preflight, audio loopback probe, clock/gyro/thermal diagnostics | Python |
| [`docs`](docs) | Architecture, setup, wire protocol, latency, honesty, & testing guides | Markdown + JSON matrix |

---

## Quick Start

1. **Configure `.env`:** Copy `.env.example` to `.env` and set non-default `IPC_SECRET` (`openssl rand -hex 32`) and `DASHBOARD_API_KEY`. Leave optional cloud keys blank for offline mode.
2. **Verify shared C++/Python contracts:**
   ```bash
   python packages/contracts/generate_contracts.py --check
   ```
3. **Install dependencies & download ONNX/GGUF weights:**
   - Windows: run [`scripts/Setup-Dependencies.bat`](scripts/Setup-Dependencies.bat)
   - macOS/Linux: set up `services/orchestrator/.venv` with `uv`, run `scripts/download_models.py`, and `npm ci` inside `apps/console`.
4. **Boot the stack:**
   - Windows: [`scripts/Boot-System.bat`](scripts/Boot-System.bat)
   - macOS/Linux: [`scripts/boot-mac.sh`](scripts/boot-mac.sh)

See [`docs/SETUP.md`](docs/SETUP.md), [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md), [`docs/SAFETY_AND_HONESTY.md`](docs/SAFETY_AND_HONESTY.md), and [`docs/TESTING.md`](docs/TESTING.md) for full details.

## Architecture

### Assist Architecture

Assist is a wearable assistive navigation system designed for visually impaired users, distributing compute between a chest-mounted phone and an edge compute hub.

- **Sensor Bridge (`apps/sensor_bridge`):** Android/iOS native service streaming 30 FPS camera frames, 200 Hz IMU batches, GPS, audio, and device telemetry over length-prefixed TCP (via USB `adb`/`iproxy` or LAN) to a standalone receiver.
- **Vision & Physics (`native/vision_core`, `services/orchestrator`, `services/julia_physics`):** The C++ vision core (`blind_vision`) and Python ONNX/CoreML run object detection (YOLO), class-agnostic depth estimation, and occupancy grids. Physics evaluation (TCPA/DCPA, ORCA avoidance) runs in-process via NumPy or remotely via Julia over ZeroMQ (`:5555`).
- **Safety Governance (`native/safety_governance`):** A Rust `tokio` daemon running on `:9000` that acts as a watchdog, tracking heartbeats, Byzantine sensor conflicts, out-of-distribution shifts, and blackbox telemetry recording.
- **Audio Guidance Return (`services/orchestrator` -> `:9001`):** A priority-preempted audio arbiter that sends spatialized voice alerts back to the phone speaker/headphones.
- **User Interfaces:** Operator diagnostics console (`apps/console` in React/Vite) for calibration and telemetry, plus a companion app (`apps/caregiver` in Flutter) offering read-only spatial monitoring and an emergency stop override.
