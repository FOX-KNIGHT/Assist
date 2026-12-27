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
