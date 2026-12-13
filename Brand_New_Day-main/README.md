# BLIND Assistant — engine repository

The laptop side of the assistive navigation system: **five processes in five languages** talking
over local sockets, plus the models, tools, docs and CI that support them. There is no single "app"
to run — every task involves knowing which process owns the code you are changing and which of the
IPC boundaries it crosses.

> For the whole-system view — every model, agent, algorithm and function, their working/broken
> state, and the upgrade plan — see **[`../PROJECT_MASTER_README.md`](../PROJECT_MASTER_README.md)**.
>
> This README replaces an earlier version that described a "7-Tier architecture" and 76 implemented
> features. Neither matched the code. Where this file states a number, it was read from source or
> from a labelled measurement.

---

## The five processes

| Process | Dir | Entry point | Owns | Port |
|---|---|---|---|---|
| **Orchestrator** | [`python_engine/`](python_engine/) | `run_server.py` → `main.py` (4922 lines) | REST/WS API, GPU vision, sensor fusion, agents, RAG, audio DSP, speech, routing. The only always-on hub. | 8000 |
| **Governance** | [`rust_governance/`](rust_governance/) | `src/main.rs` | Heartbeat watchdog, SOS dispatch, thermal/energy throttle, black box, XAI buffer | 9000 |
| **Physics** | [`julia_engine/`](julia_engine/) | `bridge.jl` | Lethality, TTC, dynamic mass, social-force crowd navigation — 12 request types | 5555 |
| **Vision core** | [`BlindAssistant/`](BlindAssistant/) | `BlindAssistant_VC.cpp`, or the `blind_vision` pybind11 module | Camera, MOG2 + foveated YOLO, 7-state Kalman tracking, occupancy grid, SAPI voice, Haar face blur | UDP 5557/5558 |
| **Dashboard** | [`ui_dashboard/`](ui_dashboard/) | `src/App.tsx` | Engineer-facing live view | 3000 |

Plus three supporting processes: [`python_engine/bridges/phone_bridge_process.py`](python_engine/bridges/)
(ZMQ PUB :5560), [`face_recognition_service/`](face_recognition_service/) (:8001), and the vite dev
server.

---

## Directory index

| Directory | Contents | README |
|---|---|---|
| [`python_engine/`](python_engine/) | 38 Python modules, 25 test files, the FastAPI app | [→](python_engine/README.md) |
| [`python_engine/bridges/`](python_engine/bridges/) | phone / IMU / GPS / LiDAR / EEG bridges | [→](python_engine/bridges/README.md) |
| [`python_engine/tests/`](python_engine/tests/) | pytest suite, ~587 cases | [→](python_engine/tests/README.md) |
| [`python_engine/scenarios/`](python_engine/scenarios/) | `indoor_layout.json` — the routing graph | [→](python_engine/scenarios/README.md) |
| [`BlindAssistant/`](BlindAssistant/) | 10 C++ translation units, the VS project, CMakeLists | [→](BlindAssistant/README.md) |
| [`rust_governance/`](rust_governance/) | 7 Rust modules, Cargo project, crash dumps | [→](rust_governance/README.md) |
| [`julia_engine/`](julia_engine/) | 5 Julia files: bridge, physics, social force, tests, benchmark | [→](julia_engine/README.md) |
| [`ui_dashboard/`](ui_dashboard/) | React 19 + Vite + TypeScript, 15 components, 21 vitest cases | [→](ui_dashboard/README.md) |
| [`admin_panel/`](admin_panel/) | Zero-build Leaflet caregiver panel served at `/admin` | [→](admin_panel/README.md) |
| [`face_recognition_service/`](face_recognition_service/) | InsightFace sidecar, own `uv` venv | [→](face_recognition_service/README.md) |
| [`mobile_app/`](mobile_app/) | Prebuilt sensor-bridge APK and install notes | [→](mobile_app/README.md) |
| [`models/`](models/) | ~9 GB of weights | [→](models/README.md) |
| [`tools/`](tools/) | 9 diagnostics and probes | [→](tools/README.md) |
| [`docs/`](docs/) | The v2.x doc set and the per-feature verification report | [→](docs/README.md) |
| [`logs/`](logs/) | The last boot's per-process logs | [→](logs/README.md) |
| [`runs/`](runs/) | Thermal-probe CSVs | [→](runs/README.md) |
| [`systemd/`](systemd/) | A Linux service unit | [→](systemd/README.md) |
| [`.github/workflows/`](.github/workflows/) | Five CI jobs | [→](.github/workflows/README.md) |
| `opencv/` | OpenCV 4.12.0 Windows SDK — **complete in this checkout**, `opencv_world4120.dll` included | — |

### Root files

| File | What it is |
|---|---|
| `Boot-System.bat` | The launcher. Parses `.env`, resolves `cargo`/`adb`/`julia`, sets **both** adb forwards, starts all five processes in order, refuses to start with an insecure `IPC_SECRET` or a second orchestrator. |
| `Setup-Dependencies.bat` | Toolchain check + all dependencies + the ~9 GB of models. Safe to re-run. **Has never been executed end to end.** |
| `build_ext.bat` | Builds the `blind_vision` pybind11 module. Derives `BLIND_ASSISTANT_SOURCE_DIR` / `OPENCV_INCLUDE_DIR` / `OPENCV_LIB_DIR` from its own location and checks them before invoking MSVC. |
| `download_models.py` | Downloads every model to `models/`. Exports the YOLO ONNX at **416**, not 640 — see BUG-64 below. |
| `compile_and_run.py` | Convenience wrapper around the MSVC build + run. |
| `scan_features.py` | Greps `# Feature N:` comments into `features.json`. **Proves a comment exists, not that a feature works** — it says so about itself. |
| `test_ipc_smoke.py` | Minimal ZMQ round-trip smoke test. |
| `.env.example` | All 45 environment variables, documented. Ships `IPC_SECRET=default_secret` **on purpose**, so the system fails loudly rather than running insecure. |
| `docker-compose.yml` | **Cannot build.** Names four Dockerfiles that do not exist anywhere in the repo, predates the dashboard, and defaults `IPC_SECRET` to a value that is not the `.env` value. An unbuilt sketch. |
| `BlindAssistant.sln` | Visual Studio solution for the C++ core. |
| `crash_dump_confidence_critical_*.json` | Rust black-box dumps written when AI confidence fell below the SOS threshold. Seven at the root, thirty more in `rust_governance/`. |
| `features.json` | Generated by `scan_features.py`. 74 KB. See the caveat above. |
| `CLAUDE.md` | 1490 lines of working notes: the zero-regression latency rule, boot-layer defects, gotchas, and the dated record of every review pass. The single densest source of "why is it like this". |
| `PROJECT_OVERVIEW.md` | The presentation narrative — problem, architecture, three engineering decisions, what is verified and how, and what is honestly not finished. |
| `TECHNICAL_DOSSIER.md` | Deep technical narrative. |
| `SETUP_GUIDE_1.md` | **The only setup guide.** `docs/SETUP_GUIDE.md` was a diverged copy and was deleted rather than left to contradict this one. |
| `REMAINING_WORK.md`, `DEEP_SCAN_FINDINGS.md`, `progress-updated.md`, `master_feature_blueprint.md` | Historical audit trail. The blueprint's 135-item feature list is what `# Feature N:` comments refer to. |

---

## Boot

```powershell
Boot-System.bat
```

Manual order — **Rust must be first**, because `zmq_hub_loop` opens its :9000 connection during
Python's startup event:

```powershell
cd rust_governance && cargo run --release        # export IPC_SECRET first if running by hand
julia julia_engine\bridge.jl
adb forward tcp:9100 tcp:9000 ; adb forward tcp:9101 tcp:9001
python python_engine\bridges\phone_bridge_process.py
cd python_engine && uv run python run_server.py
cd ui_dashboard && npm run dev
```

### Three launcher rules that are load-bearing

- **`run_server.py`, never `python -m uvicorn main:app`** (BOOT-06). The uvicorn CLI builds the
  event loop before importing the app, which leaves `main.py`'s `WindowsSelectorEventLoopPolicy` as
  dead code and takes out every `zmq.asyncio` call at runtime while HTTP keeps serving.
- **One orchestrator at a time** (BOOT-07). A second cannot bind :8000 but does not fail fast — it
  boots the whole stack (~30 s, GPU detector and LLaVA included) and only then dies on
  `WinError 10048`, having also lost :5554 and :5558 on the way.
- **`rust_governance` has no dotenv dependency.** It only sees what is already in the process
  environment and `exit(1)`s without `IPC_SECRET`. `Boot-System.bat` loads `.env` for you; a bare
  shell does not.

---

## Ports

9000 TCP Rust heartbeat (`IPC_SECRET`) · 5554 ZMQ PULL dev-only mock publisher ·
5555 ZMQ REQ/REP Julia · 5557 UDP C++ commands (allowlist, `AUTH {secret}|CMD`, 1/500 ms) ·
5558 UDP Python telemetry · 5559 UDP Rust EEG listener · 5560 ZMQ PUB phone bridge ·
8000 HTTP/WS Python · 8001 HTTP face sidecar · 3000 vite (**not guaranteed** — BOOT-05).

`adb forward tcp:9100 tcp:9000` (phone → laptop, sensors) and `adb forward tcp:9101 tcp:9001`
(laptop → phone, guidance audio). **Never `9000:9000`** — Rust owns laptop :9000.

---

## Tests

```powershell
cd python_engine ; pytest tests/ test_phase1.py test_phase0_websocket.py -q   # what CI runs
cd rust_governance ; cargo test
julia julia_engine\test_physics.jl
cd ui_dashboard ; npx tsc -b ; npm run lint ; npm test    # npm test is NOT in CI
BlindAssistant.exe --verify                               # exits 1 — see below
```

Documented figures from the last full run: Python **587 passed / 1 skipped**, Rust 2/2,
Julia 12/12, dashboard 21 vitest + `tsc -b` + oxlint green. Not re-measured in this documentation
pass.

**A green test run says nothing about whether the system boots.** Every suite was green at the same
moment three separate boot-layer defects meant `Boot-System.bat` had never started the system it
documents. And 598 tests passed during a session in which the phone was completely mute.

---

## Known-bad and known-open

| Item | State |
|---|---|
| `BlindAssistant.exe --verify` | **Exits 1.** ~51.03 % tracking precision against a 95 % F1 gate. `MIN_HITS_TO_CONFIRM = 2` moved it only 1 % — the synthetic clutter recurs and re-matches its own Kalman prediction. Do not lower the gate. |
| Frame age | Perception is 29.5 ms isolated but reported 248 ms median in-pipeline; frame *age* climbed to 6.8 s. Cause 1 (a shared thread pool) is fixed; **cause 2 is open**. The ZMQ `SNDHWM` hypothesis was disproven and reverted. Use `tools/clock_domain_probe.py`. |
| Julia budget | `main.py` says 45 ms; `bridge.jl` says 150 ms in six places. Plus a fresh ZMQ REQ socket per dispatch. Needs a measurement and a decision. |
| Dashboard port | `strictPort:false` silently serves :3001, which is not in the CORS allowlist — the dashboard loads, renders and has every call rejected by preflight. |
| `docker-compose.yml` | Cannot build. |
| `setup.py` | Hardcodes `d:\DRDO\...`; only `build_ext.bat` overrides it. |
| Privacy blur | The pybind path always blurs; the standalone exe blurs only in privacy mode. Known inconsistency. |
| YOLO fallback | If YOLO's `forward()` throws once, `m_yoloLoaded` is false for the session and the C++ core silently runs HOG/Haar-only. |
| `camera_intrinsics.yml` | Missing — run `python_engine/calibrate_camera.py` with a chessboard. |

Mocks that are correctly labelled and gated: `bridges/eeg_bridge.py`, `bridges/lidar_bridge.py`
(both `DEMO_MODE`-only), `audio.acoustic_slam_mapping()` (call site deliberately disabled),
`rust_governance/src/privacy.rs` (no call sites), the Braille BLE server in
`rust_governance/src/telemetry.rs` (prints `MOCK`).

---

## Conventions

- **Feature numbers.** `# Feature 99:` / `// Feature 107:` map to `docs/master_feature_blueprint.md`'s
  135-item list. `scan_features.py` greps them into `features.json`.
- **Finding tags.** Review findings use a stable chain referenced in code comments and across the
  docs — `BUG-N` (through 75), `GAP-N`, `CB-N`, `SC-N`, `SEC-N`, `C-N`, `AR-N`, `HACK-N`, plus
  topic families `AUDIO-`, `VIDEO-`, `LATENCY-`, `MOTION-`, `UI-`, `LOG-`, `CI-`, `BOOT-`,
  `BUILD-`, `ASSET-`, `DEPTH-`, `HAZARD-`, `SPEECH-`, `VOICE-`, `FACE-`, `ADMIN-`, `MOCK-`,
  `THERMAL-`, `GYRO-`. **Continue the chain; do not invent a new scheme.** Fixed code carries the
  tag as a comment explaining the consequence — those comments are the audit trail, not clutter.
- **Honesty pattern.** Anything not fully real goes behind a default-off env flag and labels itself
  in its own output. `tests/test_critical_paths.py` has regression tests asserting those strings.
- **Voice output is priority-gated.** A lower-priority message cannot interrupt one in progress;
  only `CRITICAL_EMERGENCY` purges the queue; an identical instruction has a 10 s cooldown.
- **Tunable C++ constants live in `BlindAssistant/SafetyConstants.h`** — put new ones there.

---

## Two things worth knowing before debugging

**Two independent vision paths exist and behave differently.**
(1) In-process pybind11 — the client POSTs JPEGs over `WS /ws/stream`, `main.py` calls
`blind_vision.BlindVisionWrapper.process_frame`, which **always** blurs faces.
(2) Standalone exe — `BlindAssistant.exe` runs its own camera loop and broadcasts to UDP :5558,
blurring only in privacy mode. Same C++ classes, different callers.

**In practice, neither is the default path.** `python_engine/gpu_detector.py` is a CUDA
reimplementation of the C++ contract and is what actually runs, because the C++ path is CPU-only
regardless (`HybridVisionEngine.cpp` pins `DNN_TARGET_CPU`). Read `gpu_detector.py`'s module
docstring — it records exactly which C++ line each constant and formula came from, and which parts
it deliberately does *not* reproduce (MOG2, HOG/Haar, the 7-state Kalman filter, the occupancy grid).
