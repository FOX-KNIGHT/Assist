# 03 — Technical Requirements Document
**BlindAssistant — Doc set v2.1 — 2026-08-15 (verification pass 2)**

> Engineering-level detail. Every claim in this file was checked against source during this pass,
> not carried forward from the prior doc set unverified. Where something could be run, it was run
> — see §6 for exact commands and real output, not paraphrased summaries.

## 1. Tech stack by tier

### 1.1 C++ vision core (`BlindAssistant/`)
- **Language/standard:** C++17, built via CMake (cross-platform) or the Visual Studio project
  files (`.vcxproj`) for the Windows GUI target specifically.
- **Vision library:** OpenCV 4.6+ (`opencv2/opencv.hpp`, `opencv2/dnn.hpp`).
- **Detection models, in the order the pipeline actually tries them:**
  - **YOLO11s**, ONNX format (`yolo11s.onnx`), loaded via `cv::dnn::readNetFromONNX`. Backend
    selection is platform-aware: `DNN_BACKEND_DEFAULT` + `DNN_TARGET_NPU` on Windows (built for a
    machine with an NPU available), `DNN_BACKEND_OPENCV` + `DNN_TARGET_CPU` on
    Linux/ARM (`#if defined(__aarch64__) || defined(__linux__)`).
  - **HOG (Histogram of Oriented Gradients)** person detector — OpenCV's built-in
    `HOGDescriptor::getDefaultPeopleDetector()`, always-on regardless of YOLO availability.
  - **Haar cascade** frontal-face detector, for the face-blur privacy path specifically.
  - Auxiliary classical CV: flood-fill and Sobel-edge-based heuristics for texture-less obstacle
    detection (curbs, glass, low-contrast hazards HOG/YOLO commonly miss).
  - **§1.2 correction, still true this pass:** there is **no Deep SORT model anywhere in this
    codebase.** `KalmanTracker.cpp` implements a hand-written 7-state Kalman filter (position,
    velocity, and size) with IoU + aspect-ratio-based association across frames — a legitimate,
    working multi-object tracker, just not a learned re-identification embedding. Any place this
    doc set or the UI says otherwise is a bug; BUG-47 (a dashboard log string) was the last one
    found, and is fixed.
- **Depth/kinematics:** monocular time-to-collision estimation via known object-height priors and
  frame-to-frame bounding-box growth rate (`KinematicsEngine.cpp`) — classical geometry, not a
  learned depth model.
- **Navigation:** an occupancy-grid-based corridor/lane heuristic (`OccupancyGrid.cpp`) that turns
  tracked obstacle positions into left/center/right steering guidance.
- **TTS:** Windows SAPI (`ISpVoice`) on the Windows build; `espeak-ng` via subprocess on Linux
  (`VoiceGuidance.cpp`'s `#ifndef _WIN32` branch). **Known, documented debt (unchanged from
  v2.0):** the SAPI path does a naive wide-to-narrow string conversion
  (`std::string narrowMessage(message.begin(), message.end())`) that will mangle non-ASCII text;
  low priority since alert strings are currently English-only, but worth fixing before any
  multi-language TTS work lands on the Windows build specifically.
- **Two vision entry points, by design, that have drifted before and are worth watching:**
  `BlindAssistant_VC.cpp` (Windows GUI exe) and `BlindAssistant_Headless.cpp` (Linux/ARM,
  camera-loop + UDP telemetry) both link the same `CORE_SOURCES`, but each owns its own
  video-capture loop and telemetry dispatch. Before this pass, their telemetry completeness had
  quietly diverged (BUG-42); their privacy-blur behavior was already known to diverge (debt #7,
  below) and remains an open, deliberate-for-now item. `blind_vision.cpp` is a third, separate
  pybind11 entry point (see §1.2) that shares the same core but is invoked over HTTP, not a
  standalone process.

### 1.2 Python cognition/orchestration layer (`python_engine/`)
- **Framework:** FastAPI + Uvicorn, async throughout (`asyncio`, `zmq.asyncio`).
- **Vision bridge:** `blind_vision` — a pybind11 extension wrapping the same C++ core, exposed to
  the `/ws/stream` WebSocket route so a browser or client can post JPEG frames and get back
  detections without a separate C++ process. Builds via `python_engine/setup.py` (hardcodes
  `d:\DRDO\...` OpenCV/source paths unless `OPENCV_INCLUDE_DIR` / `OPENCV_LIB_DIR` /
  `BLIND_ASSISTANT_SOURCE_DIR` env vars are set — a real but low-priority rough edge for a new
  contributor, unchanged from v2.0).
- **RAG / episodic memory:** ChromaDB (`PersistentClient`, now with `anonymized_telemetry=False`
  — see debt item below), with `sentence-transformers` for real embeddings when installed and a
  documented default-embedding fallback (with a console warning) when not.
- **LLM factory:** Google Gemini via API key when configured, with an Ollama local-model fallback
  attempt, and an explicit degraded chain-of-thought mode when neither is available — never a
  silent failure, always a logged status.
- **Audio:** `pyttsx3` (offline TTS), `gTTS` (online), `pydub`/`librosa`/`scipy` for spatial HRTF
  panning and DSP, HuggingFace `transformers` (`pipeline("sentiment-analysis")`, Audio Spectrogram
  Transformer for ambient sound classification) — both wrapped in `try/except` at the point of
  *use*, but note `from transformers import pipeline` itself is an **unguarded** top-level import
  in `audio.py` (unlike `pyaudio`, this one is low-risk: `transformers` imports fine with no
  backend present, it only degrades pipeline construction later, which is already handled — but
  it belongs on the same requirements-hygiene list as debt item #10 below).
- **Consensus/safety:** `agents.py`'s `multi_prompt_consistency_agent` — a genuine multi-vote
  agreement check across available reasoning models before any safety-relevant action is taken,
  confirmed to fail closed (`return False`, "Aborting action for safety") when no model is
  available at all, not fail open.
- **Routing:** `networkx`-backed graph search over `scenarios/indoor_layout.json`.
- **Hardware bridges:** GPS (NMEA over UDP), IMU (accelerometer window, fall/free-fall detection
  — `GAP-6`), LiDAR, EEG — all currently fed by simulators with clearly logged
  `[... Bridge] Connecting to ...` startup messages; see `01_HACKATHON_STRATEGY.md` §4 for the
  real-hardware transition plan per sensor.

### 1.3 Rust governance daemon (`rust_governance/`)
- **Runtime:** Tokio (async), `reqwest` (HTTP client, used for the Twilio SOS dispatch calls),
  `native-tls`/`openssl` under the hood for HTTPS.
- **Role:** a deliberately independent, adversarial safety layer — not a passive logger.
  `guardian_angel()` polls shared telemetry state every 5 seconds and can dispatch an emergency
  SOS on sustained low confidence; `latency_watchdog` and the thermal/energy modules
  (`energy.rs`) can throttle or force the vision pipeline to sleep; `sanity.rs` runs an
  out-of-distribution shift check (e.g. ambient light) independent of anything Python concludes;
  `privacy.rs` can force a lockdown (blur, disable cloud calls) that Python must obey, not just
  request.
- **IPC:** custom line-based TCP protocol on `:9000` (see `06_BACKEND_SCHEMA.md` for the exact
  message shape), authenticated with a shared `IPC_SECRET`. **As of this pass, this connection is
  owned by a new, independent `rust_heartbeat_loop()` on the Python side rather than being gated
  behind an unrelated dev-only feed — see BUG-44 in `01_HACKATHON_STRATEGY.md` §1–2.**
- **Also present:** a BLE GATT server stub for a future Braille output device, and a UDP listener
  (`:5559`) for EEG panic-spike detection — currently and honestly a labeled random-walk
  simulator, not real brainwave data (`01_HACKATHON_STRATEGY.md` §4.3).

### 1.4 Julia physics engine (`julia_engine/`)
- **Server:** `bridge.jl`, a ZMQ REP server dispatching to the physics functions by request type.
- **Kinematics:** `kalman_physics.jl` — `calculate_ttc` (returns `Inf` for non-closing velocity,
  matches the Python-side sign convention), lethality/mass-estimation heuristics.
- **Crowd navigation:** `social_force.jl` — a real social-force model (repulsive force from
  nearby pedestrians, attractive force toward a destination), feeding FR-8.
- **Present but not yet wired into `bridge.jl`'s live dispatch table:** trailer-swing prediction,
  bounce-trajectory prediction, safest-grid-center search, slipperiness estimation — implemented
  as functions, exported, but not yet reachable from a real request. Same "built but not yet
  load-bearing" pattern already documented elsewhere in this project for a few Python features;
  listed here explicitly so it isn't mistaken for missing work versus unwired work.

### 1.5 Caregiver dashboard (`ui_dashboard/`)
- **Framework:** React 18 + TypeScript, built with Vite, linted with `oxlint`.
- **Design approach:** deliberately restrained rather than a stock admin-dashboard template —
  dark, high-contrast telemetry surface with a single accent color rather than a busy
  multi-color status palette, which reads better both for the caregiver-monitoring use case and
  for a judge's first impression. See `05_UI_UX_BRIEF.md` for the full rationale.
- **State/data:** WebSocket connections to `/ws/telemetry` and the main stream endpoint, token-gated
  by `DASHBOARD_API_KEY`.
- **Accessibility:** `aria-live` regions throughout; the log terminal's region was over-eager
  (`assertive` on every line) and is now `polite` (P1-5 fix, `01_HACKATHON_STRATEGY.md` §1).
- **Honesty banner:** an explicit, UI-level "what's real vs. simulated" disclosure — a deliberate
  product decision, not boilerplate; see `05_UI_UX_BRIEF.md`.

## 2. Architecture

```
                         ┌─────────────────────────┐
                         │   ui_dashboard (React)   │
                         │   WebSocket client        │
                         └────────────▲──────────────┘
                                      │ /ws/telemetry, /ws/stream (WSS + token)
                         ┌────────────┴──────────────────────────────┐
                         │        python_engine (FastAPI)             │
                         │  cognition · RAG · routing · audio · TTS   │
                         └───┬───────────────┬─────────────┬─────────┘
           UDP :5558 (scene) │   TCP :9000   │  ZMQ :5554/  │ pybind11 (in-process)
           from standalone   │  (heartbeat,  │  :5555 (dev  │  blind_vision → C++ core
           C++ exe           │   governance   │  mock/ADL)   │
                             │   responses)   │              │
                    ┌────────▼────────┐   ┌───▼──────────┐   │
                    │ rust_governance  │   │ julia_engine  │   │
                    │ (Tokio daemon)   │   │ (ZMQ REP)     │   │
                    │ SOS · throttle · │   │ social force, │   │
                    │ privacy lockdown │   │ TTC physics   │   │
                    └──────────────────┘   └───────────────┘   │
                                                                 │
                    ┌────────────────────────────────────────────▼──┐
                    │           BlindAssistant/ C++ core              │
                    │  HybridVisionEngine · KalmanTracker ·           │
                    │  KinematicsEngine · OccupancyGrid ·             │
                    │  VoiceGuidance                                  │
                    │  (three entry points: Windows exe, Linux        │
                    │   headless exe, blind_vision pybind module —    │
                    │   all three share CORE_SOURCES)                 │
                    └──────────────────────────────────────────────┘
```

**BUG-44's fix in this diagram:** the TCP `:9000` link used to only carry data when something
external pushed a message onto the ZMQ `:5554` line first (dev-only mock, not shown as a real
production edge in this diagram because it isn't one). It's now its own independent, always-on
edge, which is what the diagram above reflects.

## 3. IPC contracts (summary — full schemas in `06_BACKEND_SCHEMA.md`)

| Port/channel | Protocol | Direction | Payload | Status |
|---|---|---|---|---|
| `:9000` | TCP, line-delimited, `AUTH`-gated | Python → Rust (heartbeat), Rust → Python (governance responses) | JSON telemetry / `PRIVACY_LOCKDOWN` / `SOS_DISPATCH` / `THROTTLE` | **Fixed this pass (BUG-44)** — now driven independently, verified reachable without any mock running |
| `:5558` | UDP | C++ standalone exe → Python | `{"type": "scene", "labels": [...], "pedestrians": [...]}` | Windows path always correct; Linux/ARM path fixed this pass (BUG-42) |
| `:5557` | UDP | Python → C++ | `AUTH <secret>\|<command>` (e.g. `PRIVACY_ON`, TTS alert triggers) | Unchanged, verified present |
| `:5554` | ZMQ PULL | dev mock (`mock_cpp_publisher.py`) → Python | Ad-hoc detection JSON | **Dev/test only — not a production data path.** Still used by `zmq_hub_loop` for the ADL mock-sequence demo and dashboard `cognitive_agents` visualization; no longer anywhere near the safety-critical heartbeat. |
| `:5555` | ZMQ REQ | Python ↔ Julia | Physics requests (TTC, social force) | Unchanged |
| `:5559` | UDP | EEG simulator → Rust | Panic-spike signal | Simulator, honestly labeled |

## 4. Environment variables of note
- `IPC_SECRET` — shared secret authenticating the `:9000` and `:5557` channels. Required; both
  Rust and Python fail loud (not silently) if unset.
- `EMERGENCY_CONTACT_NUMBER` — canonical SOS destination number, as of BUG-18 (Python) and now
  BUG-48 (Rust) — **all four dispatch points** now agree on this variable, with `TWILIO_TO_NUMBER`
  kept as a legacy fallback on all four rather than two.
- `TWILIO_ACCOUNT_SID` / `TWILIO_AUTH_TOKEN` / `TWILIO_FROM_NUMBER` — standard Twilio credentials;
  every dispatch site checks for presence before attempting a real send and logs "Mock Mode"
  clearly when absent, rather than failing silently.
- `DASHBOARD_API_KEY` — gates the dashboard's WebSocket connections.
- `GOOGLE_API_KEY` — optional; enables Gemini reasoning, absence triggers documented degraded mode.

## 5. Known technical debt (carried forward from v2.0, re-verified still accurate; new item added)
1. `python_engine/setup.py` and `scan_features.py` hardcode `d:\DRDO\...` defaults — overridable
   via env vars, low priority.
2. `requirements.txt` is broader than what's strictly imported — `transformers` is imported
   unguarded in `audio.py` (see §1.2) while several heavier packages (`torch`, `langchain`,
   `llama-cpp-python`) are genuinely optional/guarded; worth a pass to make the file reflect
   reality, not currently blocking anything.
3. Windows SAPI TTS does a naive wide-to-narrow string conversion — will mangle non-ASCII text
   (§1.1).
4. On ARM, if the YOLO ONNX `forward()` call throws once, `m_yoloLoaded` is set `false`
   permanently for the process lifetime with no audible announcement to the user that detection
   quality just dropped to HOG/Haar-only. A start-of-session assertion or periodic retry with a
   spoken notice is the right fix; not yet implemented (tracked as P1-3 in
   `07_IMPLEMENTATION_PLAN.md`, still pending).
5. *(Retired this pass — was "ARM silently has no populated models directory path resolution."
   That was actually BUG-46, now fixed; retired from the debt list into the defect register.)*
6. `mock_cpp_publisher.py` and the real vision paths are easy to confuse for a new contributor
   given both nominally represent "the C++ side" — worth a README-level callout that `:5554` is
   dev/test only, now that it's fully decoupled from anything safety-critical.
7. The two vision entry points' privacy-blur behavior still deliberately diverges (`blind_vision.cpp`
   always blurs faces; the standalone exe respects `m_privacyMode`) — a known, accepted-for-now
   inconsistency, not scheduled for this pass.
8. Rust's `Cargo.lock`, as committed, pins several crates specifically to build under an older
   (1.75) `rustc` for reproducibility in constrained sandboxes. If your environment has rustc
   1.80+, `cargo update` is safe and will move to newer versions without issue — the pins are a
   floor, not an intentional ceiling.
9. `psutil.sensors_battery()` returns `None` on most single-board computers (it's laptop-oriented);
   `rust_heartbeat_loop` already falls back to a sane default (87%) when this happens, but real
   battery telemetry needs a fuel-gauge IC on real H2-tier hardware (see
   `01_HACKATHON_STRATEGY.md` §4.2).
10. **[New this pass]** `chromadb.PersistentClient()`'s default telemetry added measured, real
    startup latency and made an unprompted external network call from a privacy-sensitive device
    — fixed by passing `anonymized_telemetry=False` (see the defect register's hygiene section).

## 6. Verification status — real commands, real output

Run from a clean checkout, in this order:

```bash
# Python
cd python_engine && python3 -m pytest -q
# → 47 passed, 2 skipped in ~2.3s (2 skips are explicitly gated live-stack tests, not silent failures)

# Rust
cd rust_governance && cargo test && cargo build --release
# → running 2 tests ... test result: ok. 2 passed; 0 failed
# → Finished release [optimized] target(s)

# TypeScript dashboard
cd ui_dashboard && npm ci && npx tsc -b && npm run lint && npm run build
# → tsc: no errors · oxlint: 0 warnings, 0 errors · vite build: succeeds
# note: `npm audit` currently reports one high-severity advisory in a transitive dev dependency
# (nanoid, pulled in by the Vite toolchain) — not present in the shipped `dist/` bundle, but
# worth a `npm audit fix` pass before a public release.

# C++ core (Linux/ARM target via CMake)
mkdir build && cd build && cmake ../BlindAssistant -DCMAKE_BUILD_TYPE=Release && make -j
# → Built target BlindAssistant_Headless (clean, 0 errors — see BUG-45/46 for what had to be
#   fixed to get here; this is the first pass in this project's history that this build was
#   actually attempted)
```

**Still not run, honestly:**
- **Julia** — no toolchain available in this sandbox (not installable via apt; `julialang.org`'s
  download infrastructure is outside this sandbox's network allowlist). Verified instead by a
  careful manual read of `bridge.jl`, `kalman_physics.jl`, and `social_force.jl` against their
  callers — no logic issues found, but this is not a substitute for actually running the code.
- **Windows MSVC/SAPI build** — fundamentally out of reach from a Linux sandbox, same as v2.0.

## 7. Corrections to past overclaims (kept from v2.0, still true, restated for completeness)
- No Deep SORT (§1.1). No learned depth model — TTC is classical geometry (§1.1). The RAG layer
  is real but its embeddings silently fall back to a lower-quality default without
  `sentence-transformers` installed (logged, not silent in the sense of hidden — but worth
  knowing before assuming embedding quality in a demo).
