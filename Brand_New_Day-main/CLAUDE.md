# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

> **Updated 2026-09-01, pass 5 — frame rate and the GPU.** See **The 2026-09-01 pass** below:
> the reported 3-5 fps was a blocking Mistral-7B consensus vote inside the frame loop, not the
> phone, the transport, or CPU YOLO. Python is now **502 passed / 3 skipped**.
>
> **Updated 2026-08-31, verification pass 4 — the launcher pass.** Every test suite in this repo
> was run (Python 471 passed / 1 skipped, Rust 2, Julia 12, dashboard 21 vitest + `tsc -b` + oxlint,
> all green) and the last boot's `logs/` were read. **The source is healthy; the launcher was not.**
> Three separate defects meant `Boot-System.bat` had never actually started the system it
> documents — see **The boot layer** below. All three are fixed in this pass, and the corrected
> facts are folded into the sections underneath. Where this file previously stated something that
> is no longer true, the line now says so rather than being quietly deleted.
>
> Read `docs/01_HACKATHON_STRATEGY.md` §0 for the older defect register. That register and
> `docs/` are still the 2026-08-15 v2.1 pass; the boot-layer findings here are newer than
> anything in `docs/`.


## ⚡ ZERO-REGRESSION LATENCY RULE (standing requirement, 2026-09-01)

**Every change must reduce latency, hold it, or carry a measured and documented justification for
an increase. The default assumption is that no increase is acceptable.** This is a real-time
safety system: a correct warning about a four-second-old scene is a wrong warning.

**Before writing any change, ask:** does it add computation, another model inference, another
IPC/network hop, disk I/O, serialisation, an image copy, a lock, a blocking call, more frames
processed, more memory pressure, or another timer — and does any of that land on the frame path?
If yes, find the lower-latency implementation first.

**Never on the critical path:** LLM/LLaVA inference, large image transforms, disk or database
work, network requests, expensive logging, model re-initialisation, redundant face or depth
inference. Optional work is dispatched, rate-limited, cached, or shed — never awaited.

**Prefer reusing what already exists** over computing it again: existing model outputs, tracker
state, previous-frame information, cached results, ROI processing, lower-frequency updates,
confidence gating, early exits.

**Timing distinction that matters:** *interaction* timing may be slow (a 5 s face-registration
dwell is a deliberate user interaction). *Safety-response* timing may not — a hazard warning is
never debounced, dwelled or hysteresis-delayed.

### The benchmark is the gate

```
python tools/latency_benchmark.py --save tools/latency_baseline.json   # establish
python tools/latency_benchmark.py --compare tools/latency_baseline.json # after every change
```

Reports **P50/P95/P99**, never averages — a mean hides the tail that actually misses hazards. It
flags a regression at >15% and >0.5 ms on P50 and exits non-zero.

Baseline on the RTX 3050 with a real 20 KB phone frame (2026-09-01):

| stage | P50 | P95 | P99 |
|---|---|---|---|
| jpeg_decode | 1.72 | 2.22 | 3.07 |
| detection_yolo | 13.22 | 19.06 | 21.25 |
| depth | 16.60 | 20.20 | 20.73 |
| **process_frame_total** | **29.08** | **42.30** | **42.75** |
| speech_compose | 0.00 | 0.00 | 0.01 |
| face_payload_b64 | 0.05 | 0.07 | 0.22 |

**What the benchmark does NOT measure**, and must never be reported as if it did: queueing,
thread-pool contention, IPC round trips, and frame age. Those need the full system with a phone
attached. The gap is not academic — isolated perception measured 29.5 ms while the same work
in-pipeline reported a median of **248 ms**. Both were true; the difference was contention, and
only having both numbers made it findable. If something cannot be measured, write **NOT MEASURED**
rather than an estimate.

### Latency findings so far

- **LATENCY-11**: the detector ran on `run_in_executor(None, …)`, the shared default pool that
  also runs LLaVA. It now has a dedicated single-thread executor. One ONNX session should have
  exactly one frame in flight.
- **LATENCY-14**: the face-recognition hop `await`ed an HTTP round trip inline (up to a 500 ms
  timeout) and did a redundant `imdecode` + `imencode` of a frame already decoded — 4.5 ms P50
  wasted and a 39% larger payload. Now dispatched off-path with an in-flight guard, sending the
  original JPEG bytes.
- **Disproven**: frame age was blamed on the publisher's `SNDHWM = 200` (200 ÷ 30 fps ≈ 6.7 s vs a
  measured 6.844 s). Sweeping depth 1→1000 showed lags of 58–112 frames **with no trend**. The
  match was coincidence; the change was reverted. Frame-age cause is still open — use
  `tools/clock_domain_probe.py`.

## Where you are

This checkout is the **combined** layout: two sibling repos under one parent.

```
assistive-navigation-system/
├── Brand_New_Day-main/     <- this repo. Five processes, the docs, CLAUDE.md.
└── blind app/              <- the Android sensor-bridge companion repo (Flutter + Kotlin).
                               Owns PROTOCOL.md and receiver.py, which are authoritative
                               and deliberately NOT vendored into this one.
```

**There is a third copy, and it is not junk.** `C:\Users\Ayush\Documents\blind\` holds the same
two repos in their original form: source ~8 days older, but it is the git checkout and it has
every large binary this one is missing — the OpenCV SDK, the real 38 MB YOLO model, a built
`BlindAssistant.exe` and a built `blind_vision.pyd`. **Newer source here, working binaries there.**
Don't develop against that copy, and don't assume an asset is unavailable because it is absent
here — see ASSET-03 for the table and what to copy.

`phone_bridge_process.py:_load_receiver()` resolves `../blind app/receiver.py` from this layout
with no configuration — verified this pass. `PHONE_BRIDGE_REPO` is only needed if you move it.

## What This Is

BlindAssistant is an assistive navigation system for blind/low-vision users, built as **five
separate processes in five languages** that talk over local sockets. There is no single
"app" to run — every task involves knowing which process owns the code you're changing and
which of the six IPC boundaries it crosses.

| Process | Dir | Entry | Owns |
|---|---|---|---|
| Vision core | `BlindAssistant/` | `BlindAssistant_VC.cpp` (`wWinMain`) | Camera, YOLO11s/MOG2/HOG/Haar detection, Kalman tracking, occupancy grid, SAPI voice |
| Orchestrator | `python_engine/` | `main.py` (FastAPI, 3341 lines) | REST/WS API, RAG, agents, audio DSP, routing — the only always-on hub |
| Governance | `rust_governance/` | `src/main.rs` | Heartbeat watchdog, SOS dispatch, energy/quantization, black box |
| Physics | `julia_engine/` | `bridge.jl` | Lethality, TTC, dynamic mass, social-force crowd nav |
| Dashboard | `ui_dashboard/` | `src/App.tsx` | Caregiver telemetry + 3 emergency actions |

## Commands

```bash
# Python (from python_engine/)
pytest tests/ -q                                # 471 passed, 1 skipped (~40 s) as of 2026-08-31
pytest tests/ test_phase1.py test_phase0_websocket.py    # what CI runs
pytest tests/test_critical_paths.py::TestRoutingEngine::test_get_route_returns_nonempty_string -v
python main.py                                  # or: uvicorn main:app --host 0.0.0.0 --port 8000

# Rust (from rust_governance/)
cargo test
cargo run --release

# Julia (from julia_engine/)
julia test_physics.jl
julia bridge.jl

# TypeScript (from ui_dashboard/)
npx tsc -b        # typecheck (CI's real gate)
npm run lint      # oxlint
npm test          # 21 vitest cases over lib/telemetry.ts — NOT run by CI, see below
npm run dev       # serves on :3000 — but only if :3000 is free; see BOOT-05

# C++ (from repo root, Windows/MSVC only)
msbuild BlindAssistant.sln /p:Configuration=Release /p:Platform=x64
BlindAssistant.exe --verify      # runs VerifyPipeline QA suite headless, exit code = pass/fail
build_ext.bat                    # builds the blind_vision pybind11 module Python imports.
                                 # Needs the OpenCV SDK at opencv\build\ (only licence files are
                                 # committed) or OPENCV_INCLUDE_DIR/OPENCV_LIB_DIR set. It now
                                 # checks and says which, before invoking MSVC (BUILD-01).
```

```bash
# Fresh clone
Setup-Dependencies.bat                     # toolchain check + all deps + the ~9 GB of models.
                                           # Safe to re-run; it checks before it acts and never
                                           # overwrites an edited .env.

# Flutter, from admin_app/ (a SIBLING of this repo, not inside it)
flutter pub get
flutter test                               # 17 tests
flutter build apk --release                # Android
flutter build web --release                # web
flutter run -d chrome                      # or -d <emulator-id>

# Testing the location path with no handset attached
python tools/fake_gps_publisher.py         # walks a 60 m loop, 1 fix/s, real type-2 packets
python tools/fake_gps_publisher.py --static      # stationary, to watch fix age go stale
python tools/detection_viewer.py           # live bounding boxes, independent of the orchestrator
```

```bash
# Diagnostics added 2026-08-30 — run before trusting a session
python tools/phone_preflight.py            # sets up BOTH adb forwards (9100 and 9101)
python tools/audio_loopback_check.py       # real tone through the real wire format; LISTEN
python tools/audio_loopback_check.py --self-test    # verifies the tool with no phone attached
pytest tests/test_feature_matrix.py -s -k report    # the 135-feature matrix
```

CI (`.github/workflows/ci.yml`) runs **five** jobs, not the four this file used to claim:
`build-cpp` (msbuild), `test-python` (pytest), `test-rust` (cargo test), `test-julia`, and
`test-ui` (added as CI-01 — `tsc -b`, oxlint, `npm run build`). When adding a check, extend these
rather than introducing a new runner.

One real gap: `test-ui` does **not** run `npm test`. `src/lib/telemetry.test.ts` has 21 cases
covering the WebSocket lifecycle and they all pass, but nothing in CI would notice if they stopped.

Everything in this repo is driven through `uv` on this machine — `python_engine/` has a `.venv`
but no `pyproject.toml`, so `uv run <cmd>` picks up that venv without a project. Prefix the Python
commands above with `uv run` if a bare `python` gives you the Windows Store app-execution alias.

**Setup lives in exactly one place: `SETUP_GUIDE_1.md` at the repo root.** `docs/SETUP_GUIDE.md`
was an older, diverged copy of it and was deleted 2026-08-30 rather than left to contradict it —
it still claimed `AUDIO_OUTPUT_TARGET` defaults to `laptop`, which stopped being true in the same
pass. If you find yourself writing a second setup guide, update that one instead.

**Boot order matters** — Python connects to Rust's :9000 at startup, so Rust must be up
first: `cargo run` → `julia bridge.jl` → `uv run python run_server.py` → `BlindAssistant.exe` →
dashboard. `Boot-System.bat` does all five in order on Windows.

**Launch the orchestrator through `run_server.py`, never `python -m uvicorn main:app`** — see
BOOT-06; the uvicorn CLI builds the event loop before importing the app, which leaves main.py's
`WindowsSelectorEventLoopPolicy` as dead code and takes out every `zmq.asyncio` call at runtime
while HTTP keeps serving.

**Only ONE orchestrator at a time.** A second cannot bind :8000, but it does not fail fast — it
boots the whole stack (GPU detector, LLaVA, ~30 s) and only then dies on `WinError 10048`, having
also lost :5554 and :5558 on the way. The console reads as a crash when nothing crashed and the
first instance is fine. `Boot-System.bat` refuses to start in that state (BOOT-07).

⚠️ **If you run `cargo run` by hand, export `IPC_SECRET` first.** `rust_governance` has no dotenv
dependency and no source that reads a `.env` — it only sees what is already in the process
environment, and it `exit(1)`s without it. `Boot-System.bat` now loads `.env` for you (BOOT-01);
a bare shell does not.

## The boot layer — read this before debugging a "running" system

Verified 2026-08-31 by reading the last boot's `logs/`, not the source. Every test suite in this
repo was green at the same moment all three of these were true. **A green test run says nothing
about whether the system boots**, and every one of these failures left a `cmd /k` window open
looking like a healthy process.

- **BOOT-01 — Rust governance never started, on any boot.** `Boot-System.bat` never put `.env`
  into the environment, and Rust reads nothing else, so its SEC-05 guard fired every time:
  `CRITICAL: IPC_SECRET environment variable is missing or insecure. Refusing to start.` +
  `exit code: 1`. That was the entire contents of `logs/rust.log`. Because `zmq_hub_loop` opens
  its :9000 connection during Python's startup event, the consequence was not one dead window —
  the **whole safety-governance tier was structurally absent** (watchdog, SOS dispatch, energy
  management, black box) while the other four processes came up healthy and the dashboard
  reported a running system. Fixed: the bat parses `.env` into the batch environment and refuses
  to boot at all on a missing/`default_secret` value, matching what both ends already do.
- **BOOT-02 — Julia never started either.** The bat hardcoded
  `%USERPROFILE%\.julia\juliaup\julia-1.12.6+0.x64.w64.mingw32\bin\julia.exe`, a juliaup layout
  pinned to one patch release. Julia on this machine is 1.12.7 in `%LOCALAPPDATA%\Programs` and on
  PATH. `logs/julia.log` was 44 bytes: `The system cannot find the path specified.` Every TTC and
  lethality dispatch fell through to `[Julia: timeout]`, which `main.py` cannot tell apart from
  Julia being merely slow. Fixed: PATH first, juliaup glob second, actionable message third.
- **BOOT-03 — the sensor `adb forward` was documented as automatic and never actually run.**
  This file, `SETUP_GUIDE_1.md` §8/§11.2 and `.env.example` all said "both mappings are now set up
  by `Boot-System.bat`". Only `tcp:9101` (audio) was. `tcp:9100 → tcp:9000` was a comment saying
  "Needs, one time:". So on any machine where nobody had typed it by hand,
  `phone_bridge_process.py` connected to nothing and `logs/python.log` filled with
  `Vision source 'phone_bridge' has produced no frame for 5 s` on a five-second loop forever.
  Fixed, and **moved before** the phone bridge starts — it used to be set up after.
- **BOOT-04 — `cargo` and `adb` were assumed to be on PATH.** `adb` ships with the Android SDK
  platform-tools and usually is not; `tools/phone_preflight.py` already carried a search list for
  exactly this reason and the bat ignored it. A bare command name inside `start ... cmd /k` fails
  into a redirected log, not onto your screen. Both are now resolved the same way
  `phone_preflight.py` does it.
- **BOOT-05 — the dashboard silently gives up port 3000.** `vite.config.ts` pins 3000 but sets
  `strictPort: false`, so with 3000 taken vite prints `Port 3000 is in use, trying another one...`
  and serves **:3001**. `main.py`'s CORS allowlist is 3000 and 5173 only, so the dashboard then
  loads, renders, and has every API call rejected by the browser's preflight before it reaches
  FastAPI — alive, blank, and no error anywhere on the laptop. `logs/dashboard.log` recorded
  exactly this. The bat now warns when :3000 is already LISTENING. The real fix is a decision
  someone should make: either `strictPort: true` (fail loudly) or add :3001 to the allowlist.
  Note the dashboard window is deliberately **not** redirected to a file — `SystemLogHub` does not
  tail a dashboard log, and vite's first three lines are the only place the real port appears.
  (`logs/dashboard.log` on disk is a stale artefact of an older bat.)

## Architecture: What Requires Reading Multiple Files

### Two independent vision paths exist, and they behave differently

1. **In-process (pybind11)** — the dashboard/client POSTs JPEG frames over `WS /ws/stream`;
   `main.py:process_video_frame` calls `blind_vision.BlindVisionWrapper.process_frame`
   (`BlindAssistant/blind_vision.cpp`), which runs detection + tracking in C++ and returns
   `(list[dict], blurred_jpeg_bytes)`. This path **always** blurs faces, regardless of privacy mode.
2. **Standalone exe (UDP)** — `BlindAssistant.exe` runs its own camera loop and broadcasts
   `{"type":"scene","labels":[...],"pedestrians":[...]}` to UDP :5558 every 5s, picked up by
   `udp_telemetry_loop`. This path blurs only when `m_privacyMode` is on.

Same C++ classes, different callers, different behavior. Changing `HybridVisionEngine` affects
both; changing `BlindAssistant_VC.cpp` affects only the second.

### The hazard→alert chain crosses four languages

`HybridVisionEngine::DetectFrame` (MOG2 motion crop → foveated YOLO, **or** HOG/Haar if YOLO
didn't load — they are mutually exclusive branches, never layered) → `KalmanTracker::UpdateTracks`
(7-state filter, IoU + aspect-ratio association) → `KinematicsEngine` (monocular depth from
assumed real-world heights ÷ focal length) → Python dispatches high-hazard vehicles to Julia
over ZMQ REQ :5555 with a 150ms timeout → `agents.multi_prompt_consistency_agent` votes on
consequential actions → `TTSMixer.generate_speech`. Tunable constants for the C++ half live in
one place, `SafetyConstants.h` — put new ones there.

### Julia's `mass == 0.0` sentinel

`main.py` deliberately sends `mass: 0.0`; `bridge.jl` treats `0.0` (or legacy `1500.0`) as
"estimate it" and calls `estimate_dynamic_mass(w, h, d)` from bbox volume × density. Don't
"fix" the zero — it's the contract.

### Rust trusts nothing and holds its own state

`main.rs` runs a TCP :9000 listener requiring `AUTH {IPC_SECRET}\n` as the first line, then
parses per-field-optional heartbeat JSON (`ai_confidence`, `thermal`, `battery`, `variance`,
`prev_pos_m`/`curr_pos_m`/`dt_s`, `hazard_type`, `latitude`/`longitude`) and replies with one
of `ACTION: OK | VETO_HALLUCINATION | THROTTLE | PRIVACY_LOCKDOWN | SOS_DISPATCH`. A separate
5-second poll loop reads the shared `TelemetryState` and independently drives `guardian_angel`
(SOS below 0.30 confidence, 3 retries → local UDP fallback to :5558), quantization, and the
black box. Both halves must be understood together — the reply path and the poll path can fire
for the same condition.

### Ports (all loopback)

9000 TCP Rust heartbeat (`IPC_SECRET`) · 5554 ZMQ PULL Python (dev only, mock publisher) ·
5555 ZMQ REQ/REP Julia · 5557 UDP C++ commands (`AUTH {secret}|CMD`, rate-limited to 1/500ms) ·
5558 UDP Python telemetry · 5559 UDP Rust EEG listener · **5560 ZMQ PUB phone bridge →
orchestrator** · 8000 HTTP/WS Python · 8001 HTTP face-recognition sidecar (optional) ·
3000 vite dev server (**not guaranteed — see BOOT-05**).

Two `adb forward` mappings, both laptop-local ends in the 91xx range so a local service claiming a
low port can never collide with them by coincidence:

| Mapping | Direction | Carries |
|---|---|---|
| `tcp:9100 → tcp:9000` | phone → laptop | the eight sensor streams |
| `tcp:9101 → tcp:9001` | **laptop → phone** | **guidance audio** (AUDIO-07) |

They are separate mappings in opposite directions; the sensor forward does nothing for audio.
Both are now set up by `Boot-System.bat` — **as of 2026-08-31; before that only `tcp:9101` was,
despite this file and `SETUP_GUIDE_1.md` both claiming otherwise (BOOT-03)** — and by
`tools/phone_preflight.py`, which has always done both. The phone binds `:9001` only **while a
capture session is running**, not merely while the app is open.

### The phone bridge (:5560) and the `VisionSource` seam

The Android sensor bridge publishes eight streams (`frame`, `imu`, `gps`, `baro`, `audio`,
`devstate`, `header`, `framemeta`) from a **separate process** — deliberately not imported into
the orchestrator, because the phone sheds frames when its outbound queue fills and an in-process
receiver would let a slow vision engine throttle *capture*.

That process is `python_engine/bridges/phone_bridge_process.py`. It owns a `Receiver` from the
bridge repo's `receiver.py` (**not vendored** — that repo's `PROTOCOL.md` is authoritative and a
vendored copy is one that goes stale; located via `PHONE_BRIDGE_REPO` or the sibling checkout)
and republishes each packet **with its 13-byte protocol header intact**:

```
[topic][<BQI: u8 type, u64 timestamp_ns, u32 length>][payload]        all streams
[b"frame"][<BQI header>][jpeg or I420][type-7 metadata json]          frames, metadata paired
```

Nothing is re-encoded, so `PhoneBridgeSource` decodes straight against `PROTOCOL.md` and the ZMQ
hop cannot invent a second format to keep in sync. Run it, and replay recordings, with:

```bash
adb forward tcp:9100 tcp:9000            # NOT 9000:9000 — Rust owns :9000, see Gotchas
python bridges/phone_bridge_process.py
python bridges/phone_bridge_process.py --replay walk.bin --realtime
```

Frames arrive on their own socket and are drained to the newest; everything else comes through
`poll_streams()`, which the frame path and the heartbeat both call. The phone's `thermal_status`
and battery reach Rust through `governance_telemetry()`, its GNSS joins `last_gps_fix`, and its
rotation vector corrects the spatial-audio azimuth for how far the head turned during the frame's
~100 ms of age.

`python_engine/vision_source.py` is the single seam all camera frames enter through
(`WebcamSource` / `StandaloneExeSource` / `PhoneBridgeSource`), selected by `VISION_SOURCE`.
The phone is a **surrogate for the C++ rig, never a third parallel path** — `check_exclusive()`
logs loudly if more than one source is live (AR-01). Three rules that produce silently wrong
behaviour rather than errors if broken:

- **Never re-stamp on arrival.** `Frame.capture_ns` is the device clock. IMU arrives ~1 ms old,
  frames ~100 ms old; fusing by arrival order puts head pose ~100 ms ahead of the scene.
- **Forward-predict before reasoning.** `_process_video_frame_inner` extrapolates every
  `depth_m` by the frame age before the Julia TTC dispatch. The error is directional — stale
  depth always reports hazards *further away than they are*.
- **No fx, no distance.** Monocular depth needs real intrinsics from the session header; a
  guessed focal length makes every TTC wrong in a way that still looks plausible. `derived: true`
  intrinsics are surfaced in dashboard telemetry, `source: "unavailable"` is refused outright, and
  `intrinsics_output` is used in preference to rescaling `intrinsics` by hand.

A fourth rule, added when the real protocol landed: **the device clock is not this machine's
clock.** `capture_ns` is the phone's `elapsedRealtimeNanos`, counting from *its* boot; subtracting
it from `time.monotonic_ns()` subtracts two unrelated epochs. `DeviceClock` estimates the offset
from the freshest packet the link has delivered, and `Frame.clock_offset_ns` carries it alongside
the untouched stamp. The age this yields is *relative* — LATENCY.md is emphatic that the ~105 ms
glass-to-glass figure comes from `tools/latency.py` and that quoting one where the other is meant
is the easiest mistake to make here.

`tools/phone_viewer.py` is a standalone debug viewer (frame age + horizon from the rotation
vector); it imports nothing from the orchestrator and survives its restart.

## Gotchas That Will Waste Your Time

Verified against current source as of the 2026-08-15 audit. The long list of integration breakages
that used to live here is **fixed** — see `docs/01_HACKATHON_STRATEGY.md` §1 for the full register
of 41 defects and their IDs. Fixed code carries a `BUG-N`/`GAP-N`/`SEC-N` comment explaining the
consequence; don't "clean those up", they're the audit trail.

Still true, and still able to cost you an afternoon:

- **Boot order is a hard dependency.** `zmq_hub_loop` opens its :9000 connection during Python's
  startup event, so Rust must already be listening. `cargo run` → `julia bridge.jl` →
  `python main.py` → `BlindAssistant.exe` → dashboard.
- **`main.py` hard-crashes at import if `IPC_SECRET` is missing or still `default_secret`**, and
  Rust now `exit(1)`s at startup for the same reason. Intentional (SEC-01/SEC-05); `.env.example`
  ships the insecure value on purpose so it fails loudly.
- **Two vision paths, different privacy behaviour.** `blind_vision.cpp` (pybind, used by
  `/ws/stream`) blurs faces *always*; `BlindAssistant_VC.cpp` (standalone exe, UDP :5558) blurs only
  when `m_privacyMode` is on. Same C++ classes, different callers. Known inconsistency, TRD debt #7.
- **YOLO and HOG/Haar are mutually exclusive branches, never layered.** If YOLO's `forward()`
  throws, `m_yoloLoaded` is set false *permanently* and the system silently runs HOG/Haar-only —
  a large capability loss with no announcement. This is the main ARM porting hazard (TRD debt #4).
- **The mass sentinel is `<= 0.0`, not `== 0.0 || == 1500.0`.** 1500.0 is a car's real mass from
  `EstimateDynamicMass`. Don't "restore" the old check.
- **Velocity sign flips at the Python↔Julia boundary.** C++ reports `velocityZ < 0` for closing;
  Julia needs a positive closing speed. `main.py` negates. Don't remove that.
- **:9000 is newline-framed.** One JSON object per line. Rust reads with `BufReader::read_line`
  because raw `read()` breaks on TCP coalescing (BUG-30).
- **:5557 is an allowlist, not free text.** Unknown tokens are logged and dropped, never spoken.
  Prose must use the `SAY:` prefix (SEC-06).
- **`scan_features.py` proves a comment exists, not that a feature works.** `features.json` and the
  dashboard's Honesty Banner are generated from `# Feature N:` greps. Verify manually before
  claiming anything.
- **`python_engine/setup.py` hardcodes `d:\DRDO\...`** for OpenCV and sources unless
  `OPENCV_INCLUDE_DIR`/`OPENCV_LIB_DIR`/`BLIND_ASSISTANT_SOURCE_DIR` are set. Everything else
  resolves via `os.path.abspath(__file__)` (Python) or `GetModelsDir()` (C++) — follow those,
  not CWD.
- **Both halves of the old EEG note are now stale.** `bridges/eeg_bridge.py` no longer emits a
  random walk by default — it is gated behind `DEMO_MODE` and otherwise refuses to connect rather
  than fabricate a cognitive-state reading (the Honesty pattern). And Rust's listener does not
  misprint its port: `main.rs:341` says 5559 and `main.rs:342` binds 5559. Left here because the
  old text is quotable and wrong.
- **Without `sentence-transformers`, RAG runs in degraded lexical mode and says so** (GAP-7).
  It used to fall through to ChromaDB's default embedder, which downloads a 79 MB ONNX model on
  the *first query* — so the first voice query on an offline device hung indefinitely. Obtain
  collections via `RAGOrchestrator._get_collection()`; creating one bare re-arms that download.
- **OpenCV 4 returns `HoughLinesP` as `(N,1,4)`, OpenCV 5 as `(N,4)`.** The common `lines[:, 0]`
  idiom yields scalar ints on 5.x — it raises on unpack, or silently iterates garbage. Use
  `perception._hough_segments()`.
- **ASSET-03 — this checkout is a source-only copy. The binaries it needs already exist, in the
  older checkout next door.** `C:\Users\Ayush\Documents\blind\Brand_New_Day` is a git repo (this
  one is not) whose source is ~8 days older, but which has everything large that was left behind
  here:

  | Asset | Where it is | State |
  |---|---|---|
  | OpenCV 4.12.0 SDK | `blind\Brand_New_Day\opencv\build\` | complete, incl. `x64\vc16\bin\opencv_world4120.dll` |
  | `models\yolo11s.onnx` | `blind\Brand_New_Day\models\` | **real, 37,954,621 bytes** |
  | `models\haarcascade_frontalface_default.xml` | same | 930 KB |
  | `BlindAssistant.exe` + PDB | `blind\Brand_New_Day\x64\Release\` | built 2026-08-20 |
  | `blind_vision.cp311-win_amd64.pyd` | `blind\Brand_New_Day\python_engine\` | built, cp311 — matches this venv |

  So "vision engine offline" here is a *missing-copy* problem, not a missing-tool problem. To
  build the pybind module in this checkout, point it at that SDK — `build_ext.bat` already takes
  the overrides:

  ```bat
  set OPENCV_INCLUDE_DIR=C:\Users\Ayush\Documents\blind\Brand_New_Day\opencv\build\include
  set OPENCV_LIB_DIR=C:\Users\Ayush\Documents\blind\Brand_New_Day\opencv\build\x64\vc16\lib
  set OPENCV_DLL_DIR=C:\Users\Ayush\Documents\blind\Brand_New_Day\opencv\build\x64\vc16\bin
  build_ext.bat
  ```

  Copying `opencv\build\` and `models\` across is the cleaner fix — both paths are `.gitignore`d,
  which is exactly why they did not come with the source.
- **ASSET-01 — Python and C++ resolve `models/` to two different directories.**
  `python_engine/model_paths.py` sets `MODELS_DIR = <repo_root>/models`, and that is where
  `download_models.py` puts everything — and, confirmed against the working checkout, where the
  real models actually live (`blind\Brand_New_Day\models\`, with **no** `BlindAssistant\models\`
  there at all). `GetModelsDir()` in `HybridVisionEngine.cpp:52` walks up from the *loaded
  module's* directory, so it depends on who loaded the C++ code: from
  `BlindAssistant/x64/Release/BlindAssistant.exe` it would find `BlindAssistant/models` first
  (third candidate, `..\..\models`), while `blind_vision.pyd` in `python_engine/` finds
  `<repo_root>/models`. In the working checkout only the latter exists, so both resolve to it and
  the split never bites. **In this checkout someone created `BlindAssistant/models/` — which is
  the directory the exe prefers — and put a stub in it.** That is what makes ASSET-02 dangerous
  rather than merely wrong.
- **ASSET-02 — `BlindAssistant/models/yolo11s.onnx` is a 1058-byte stub, not YOLO11s.** Its ONNX
  graph is literally named `tiny_probe_model`: one Conv node, input `images`, output `output`.
  The real export next door is **37,954,621 bytes** — 36,000× larger — Ultralytics 8.4.123,
  opset 12, 80 COCO classes, and correctly `imgsz: [416, 416]` (so BUG-64's export fix *was*
  applied when it was generated; don't re-export it at 640). Nothing in this repo produces the
  stub — the NPU/CUDA probe at `HybridVisionEngine.cpp:177` builds its blob in memory and never
  writes a file — so it was dropped in by hand under the real model's filename. Consequence once
  the C++ core is built here: the DNN loads "successfully", then produces garbage or throws inside
  `forward()`, and per the gotcha below `m_yoloLoaded` is set false *permanently* and the session
  silently runs HOG/Haar only. **Delete the stub and copy the real model to `<repo_root>/models/`.**
  Never treat the presence of a file named `yolo11s.onnx` as evidence a model is installed —
  check the size. `.gitignore` ignores `models/` at any depth, so neither file is tracked.
- **YOLO's ONNX must be exported at 416, not 640** (BUG-64). `HybridVisionEngine.cpp:264` feeds
  a 416x416 blob; YOLO11's attention block bakes a fixed Reshape for the export resolution, so a
  640-export throws `computeShapeByReshapeMask` on the first frame — *after* printing "Successfully
  loaded" — and the engine drops to HOG/Haar for the session. `download_models.py` exported at 640,
  so following the repo's own procedure guaranteed the degraded path.
- **`DNN_TARGET_NPU` is selected on Windows and stock OpenCV rejects it** (BUG-63) — but only
  inside `forward()`, via `validateBackendAndTarget`, so the try/catch around `setPreferableTarget`
  catches nothing. `HybridVisionEngine` now probes the pairing with a real forward pass at load and
  falls back to CPU, announcing it. Verified: on this machine YOLO only runs because of that probe.
- **A built `blind_vision.pyd` still will not import without `os.add_dll_directory`** (BUG-62).
  Python 3.8+ ignores PATH for an extension's DLL dependencies, so `opencv_world4120.dll` is
  unreachable however you set PATH. Handled at the **top of `main.py` at module scope** (lines
  ~6–43), not in a function — this file used to name a `_register_opencv_dll_dir()` that does not
  exist. The env var is **`OPENCV_DLL_DIR`**, not `OPENCV_BIN_DIR`; it falls back to the repo's own
  `opencv/build/x64/vc16/bin`. `_has_opencv_dll()` requires the directory to actually *contain* an
  `opencv_world*.dll` rather than merely exist, because a real `.env` here once pointed it at
  `C:\Windows\System32`, which passes an `isdir` check and then suppresses the working fallback.
  Symptom if removed: `Vision engine offline` — the same message as never having built it at all,
  and the same message as a failed build (see BUILD-01).
- **BUILD-01 — `build_ext.bat` set none of the three variables `setup.py` reads**, so
  `python_engine/setup.py` fell back to its hardcoded `d:\DRDO\...` defaults and the build failed
  on a missing include path. Combined with the point above, three distinct failures (never built /
  build failed / built but DLLs unreachable) all surfaced as the single line
  `Vision engine offline! C++ core unavailable`. `build_ext.bat` now derives
  `BLIND_ASSISTANT_SOURCE_DIR` / `OPENCV_INCLUDE_DIR` / `OPENCV_LIB_DIR` from `%~dp0`, checks them
  before invoking MSVC, and builds with the same interpreter the orchestrator runs on (a `.pyd` is
  ABI-locked to its build interpreter). `setup.py` itself still carries the `d:\DRDO` defaults —
  they are now unreachable through the bat but still bite a bare `python setup.py build_ext`.
- **The min-hits claim in this file was out of date — it has since been implemented.**
  `KalmanTracker` now takes `minHitsToConfirm`, defaulting to `Safety::MIN_HITS_TO_CONFIRM = 2`,
  and `KalmanTracker.cpp:211` gates confirmation on `totalTrackedFrames >= m_minHitsToConfirm`.
  The old text here said it had "no min-hits confirmation" and that this was "deliberately not
  fixed"; both statements are now wrong. **What `BlindAssistant.exe --verify` actually exits with
  is unverified** — the C++ core was not built or run in this pass. It is buildable here (MSVC
  Build Tools 18 is installed, the OpenCV SDK is in the other checkout — see ASSET-03), and a
  `BlindAssistant.exe` built 2026-08-20 already sits in `blind\Brand_New_Day\x64\Release\`, but
  that binary predates the min-hits change so its exit code proves nothing about current source.
  Re-measure before repeating any claim about the F1 gate either way. What is still true: don't
  relax the 95% F1 gate in `VerifyPipeline.cpp:160` to make it green.
- **LATENCY-04 — the Julia critical budget is 45 ms now, and the Julia side still targets 150.**
  `main.py:361` defines `CRITICAL_PHYSICS_TIMEOUT_MS = 45` and the TOP-hazard-vehicle dispatch at
  `main.py:1373` polls on that. But `bridge.jl` and `test_physics.jl` state the budget as **150 ms**
  in six places, and `warm_jit()`'s success criterion — "First real request now answers well inside
  Python's 150 ms budget" — was measured and tuned against 150, not 45. Nothing verifies the warmed
  first request lands under 45. Compounding it: `main.py:1319-1323` creates, connects and closes a
  **fresh ZMQ REQ socket on every dispatch**, so each high-hazard frame pays a new TCP connect
  inside that 45 ms rather than only the first one paying it. This is a real safety-budget
  tradeoff (a missed vehicle threat vs. a blown frame budget) and wants a measurement and a
  decision, not a quiet edit to either number. `julia_request()`'s generic default is still 150 ms;
  only the critical path was cut.
- **Julia's first request costs ~90 ms even after warmup, and used to cost 224 ms** (BUG-59).
  Python's lethality dispatch budget was 150 ms when this was written (see LATENCY-04 above — it
  is 45 ms now), so a cold bridge silently
  timed out on the *first high-hazard vehicle of every session* — the one moment the chain exists
  for — and a timeout there is indistinguishable from Julia not running. `bridge.jl:warm_jit()`
  now compiles the physics, the JSON round trip **and a real ZMQ socket round trip** before
  binding :5555. Warming only the physics was measured to be insufficient (278 ms); the cost was
  in `ZMQ.recv`/`send` specialising inside the serving loop. Don't delete the probe socket.
- **`adb forward tcp:9000 tcp:9000` collides with Rust.** The bridge repo's docs say exactly that,
  and Rust governance binds loopback :9000 for the heartbeat. Whichever starts second loses, and if
  adb wins, Python's heartbeat connects to a phone that answers in a format it cannot parse. Use
  `adb forward tcp:9100 tcp:9000`; `phone_bridge_process.py` defaults to 9100 for this reason.
- **Session header key names are not what PROTOCOL.md's prose implies** (BUG-56/57). The session
  id is `session.id`, not `session.uuid`; the array sizes are `active_array_size` and
  `pre_correction_active_array_size`, not the shortened forms. Check
  `python_engine/tests/fixtures/real_session_header.json` — a type-6 packet captured from a real
  S23 FE — before trusting any key name, and prefer it over the hand-built fixture.
- **Setting `VISION_SOURCE` alone does not start anything** (BUG-53). `from_env()` registers the
  sources and records the choice; `vision_capture_loop()` in `main.py` is what calls `select()` →
  `start()` → `read()`. It runs automatically only for `phone_bridge`, because `/ws/stream` is how
  frames normally arrive and opening a local webcam as well would create the two-live-source
  condition AR-01 exists to prevent. `VISION_CAPTURE_LOOP=1|0` overrides.
- **Three phone-bridge faults are in the transport, not the decoders** (BUG-50/51/52), so a green
  unit suite says nothing about them. `ZMQ_CONFLATE` silently discards *every* multipart message,
  so the obvious "keep only the newest frame" option delivers no frames at all with all counters
  reading zero. SUB subscriptions are **prefix** matches, so `b"frame"` also receives `framemeta`,
  which then displaces the image it was describing. And a PUB-side session header published once
  is lost to ZMQ's slow joiner and never re-sent to a late consumer — the orchestrator then reports
  a fully calibrated camera as having no intrinsics. All three were found by running the bridge
  against a recording; run `--replay` before believing this path works.
- **`docker-compose.yml` cannot build — none of the four Dockerfiles it names exist.** It declares
  `rust_governance`, `julia_physics`, `python_orchestrator` and `cpp_vision_core`, each with
  `dockerfile: Dockerfile` in its own directory, and there is not a single `Dockerfile` anywhere in
  the repo. It also predates the dashboard (no `ui_dashboard` service) and defaults `IPC_SECRET` to
  `blind_edge_secure`, which is not the `.env` value. Docker is not a supported path here; use
  `Boot-System.bat`. Treat the compose file as an unbuilt sketch, and don't cite it as evidence
  the system containerises.
- **`audio.py:717`'s comment contradicts `audio.py:747`'s code, three lines apart.** The comment
  still says `AUDIO_OUTPUT_TARGET: "laptop" (default)`; the code reads
  `os.environ.get("AUDIO_OUTPUT_TARGET", "both")`. AUDIO-04 changed the default to `both` and
  missed this one comment. `both` is correct — the phone gets every clip *and* the laptop keeps
  speaking, so an untested Android playback path degrades to previously-verified behaviour rather
  than to silence. Worth a one-line fix; left alone here so the change is the maintainer's.

## Conventions

- **Feature numbers.** Comments like `# Feature 99:` / `// Feature 107:` map to
  `docs/master_feature_blueprint.md`'s 135-item list. `scan_features.py` greps them into
  `features.json` — that proves a comment exists, not that the feature works.
- **Finding tags.** Review findings use a stable chain referenced in code comments and across the
  doc set. Continue it; don't invent a new scheme. Numbered families: `BUG-N` (through 72),
  `GAP-N`, `CB-N`, `SC-N`, `SEC-N`, `C-N`, `AR-N`, `HACK-N`. Topic families, each introduced by the
  pass that found them: `AUDIO-01..09`, `VIDEO-01..06`, `LATENCY-01..04`, `MOTION-01..04`,
  `UI-01..09`, `LOG-01..02`, `CI-01..02`, and — new in the 2026-08-31 launcher pass —
  **`BOOT-01..06`** (things that stop the system starting), **`BUILD-01`** (the pybind build), and
  **`ASSET-01..02`** (model files and where they are looked for).
- **Honesty pattern.** Anything not fully real goes behind an explicit, default-off env flag and
  labels itself in its own output — see `DEMO_MODE` in `vision.py`, which returns
  `[DEMO MODE — NOT A REAL VERIFICATION]` / `[OFFLINE — VLM model not loaded]` rather than a
  plausible-looking result. Copy this for any new mock; `tests/test_critical_paths.py` has
  regression tests asserting these strings.
- **Voice output is priority-gated** (`VoiceGuidance::SpeakAlert`): a lower-priority message
  cannot interrupt one in progress, only `CRITICAL_EMERGENCY` purges the SAPI queue, and repeat
  instructions have cooldowns (10s for an identical instruction). New alerts must take an
  `AlertPriority`, never speak unconditionally.

## The 2026-08-30 pass (audio / video / latency / motion / dashboard)

Read `docs/FEATURE_VERIFICATION_REPORT.md` first — it is the per-feature status of all 135 with
evidence attached, generated from `docs/feature_matrix.json` and enforced by
`python_engine/tests/test_feature_matrix.py`. New finding tags continue the existing chain:

- **AUDIO-01..08** — guidance audio to the phone. `AUDIO_OUTPUT_TARGET` now defaults to `both`,
  not `laptop` (that default was the whole "no sound on the phone" report — the channel was
  implemented on both sides and never invoked). The phone always receives WAV, never MP3, because
  MP3 export shells out to ffmpeg which is not present on this machine and the failure was
  swallowed into one log line. `adb forward tcp:9101 tcp:9001` is now set up by `Boot-System.bat`
  and `tools/phone_preflight.py`. `tools/audio_loopback_check.py` and `GET /api/audio/status`
  make a dead channel visible instead of silent.
- **AUDIO-10..11 — the phone was silent because the APK on it was stale, and every check lied.**
  Read this before debugging anything on the phone. The audio classes were written, unit-tested
  and present in `blind app/` source; the APK actually installed on the device had been built
  before they existed and contained **no copy of them** (`AudioPlaybackServer -> 0 matches`,
  while `CameraCapture -> 10`). Two rules came out of it:
  1. **Source present is not code running.** After touching anything under `blind app/`, run
     `flutter build apk --release` and `adb install -r`, then confirm the classes are in the
     installed artifact — pull it back with `adb shell pm path` + `adb pull` and grep the DEX.
     Sensor streaming working proves nothing about audio; they ship in the same APK but were
     added years apart.
  2. **`adb forward` accepts before it checks.** A local `connect()` to `tcp:9101` succeeds — and
     `sendall()` succeeds into a buffer adb then discards — even when nothing on the phone is
     listening on 9001. That is why "link UP" and "sent 38444 bytes" were printed for a session
     in which not one clip ever played. `PhoneAudioClient._verify_peer_held` (AUDIO-11) now
     requires the peer to *hold* the connection for 300ms before the link counts as up, paid once
     per connection, never per utterance. It is validated against real adb, not only a fake.
  The one authoritative check is the phone's own logcat:
  `adb logcat -s AudioPlaybackServer:V GuidanceAudioPlayer:V MediaPlayer:V` — `accepted audio
  connection from ...` followed by `MediaPlayer: No video` is playback actually happening.
  Verified on hardware 2026-09-01 (Galaxy S23 FE). Note the app binds `:9001` **only while a
  capture session is running** — `CaptureController.stop()` tears the audio server down too, so
  "app is open" is not enough.
- **VIDEO-01..06** — encode quality is now stated rather than inherited from OpenCV's default;
  MJPG is negotiated before the resolution request (a raw-YUY2 negotiation silently drops most
  UVC cameras to 640x480 while still reporting 720p back); the C++ re-encode runs ABOVE the
  phone's capture quality to stop generational loss compounding; frames reach the dashboard as
  binary WebSocket messages instead of base64-in-JSON (measured >32% fewer bytes).
- **LATENCY-01..03** — `CAP_PROP_BUFFERSIZE=1`; the heartbeat's hardcoded `"fps": 30,
  "latency": 33` are gone (they overwrote the frame path's real measurements on the same channel
  every 2 s); `LAP_BUDGET_MS` is enforced and counted. **The <50 ms end-to-end requirement is not
  met and cannot be met laptop-side** — see `docs/LATENCY_BUDGET.md` before quoting any figure.
- **MOTION-01..03** — walking/stopping/standing/sitting sensing did not exist.
  `python_engine/motion_state.py` is new. `ingest_imu` was discarding the phone's 200 Hz
  accelerometer one function short of a consumer, Python never sent the `variance` field
  `main.rs` parses, and `variance_history` was seeded with five fabricated "sitting" literals.
  All three fixed; Feature 111 still cannot *enact* its decision (no C++ sleep token, SEC-06).
- **UI-01..09** — the dashboard's WebSocket handler was dropping `level` from every system log
  line, so all severity colouring rendered grey and the WARN/ERROR filters always matched zero
  rows. `index.css` rewritten (removed a permanently-animating radial gradient behind the live
  video feed, panel hover-jump, and nine no-op `backdrop-filter` passes).

**Found only by booting the stack** (reading the code had missed all four):

- **LOG-01** — `bridge.jl` never called `flush(stdout)`. Julia block-buffers when redirected and
  the bridge never exits, so `logs/julia.log` was 0 bytes for the entire run and the dashboard's
  Julia pane was permanently empty on a healthy bridge. All four `println` sites now go through
  a flushing `log_line` helper.
- **LOG-02** — even with the file populated, Julia logs 3 lines at startup and nothing after,
  while Rust emits ~5 lines every 5 s. The 500-entry ring buffer filled with Rust poll chatter
  and evicted Julia within minutes. Measured live before the fix: a fresh client received
  294 rust + 224 python + **0 julia**. `SystemLogHub` now keeps a `PER_SOURCE_HISTORY` floor per
  source and merges it into the replay.
- **MOTION-04** — Python sent `variance: 0.0` alongside `motion_state: "unknown"`. Rust has no
  `state` field to disambiguate against, so it read "no data" as "stationary" and slept the
  vision models: `User is stationary (Variance: 0.000). Forcing C++ YOLO pipelines into SLEEP
  mode.` on a machine with no IMU at all. `variance` is now omitted unless it was measured —
  absent means "not reported" and must never be spelled 0.0.
- **AUDIO-09** — the phone-audio health fields were published only from the frame path, so the
  "is the user still being spoken to?" tile went blank exactly when the vision pipeline stalled.
  Moved onto the 2 s heartbeat, which does not depend on frames.

**Two buffering traps when redirecting output** (neither is a fault): use `python -u` for the
orchestrator, and expect `logs/julia.log` to be empty for the first 60-90 s while the bridge
JIT-compiles before binding `:5555`. `Boot-System.bat` now passes `-u` on every redirected Python
process, and says so in its final "check in this order" block.

## The 2026-08-31 pass (the launcher)

Scope: run everything, read the last boot's logs, fix the launcher. **No application source was
changed** — the defects were in `Boot-System.bat` and `build_ext.bat`, and the rest are recorded
above for someone to decide on.

What passed, so you don't re-run it: `pytest tests/` 471 passed / 1 skipped; `pytest test_phase1.py
test_phase0_websocket.py` 16 passed / 2 skipped; `cargo test` 2 passed; `julia test_physics.jl` 8+4
passed; `npx tsc -b` clean; `npm run lint` clean; `npm test` 21 passed. `rust_governance` was run
directly with `IPC_SECRET` exported and reached
`[Rust] TCP Heartbeat listener bound successfully` — confirming BOOT-01 was purely the missing
environment, not a Rust fault.

What was **not** verified here: anything requiring a phone (no device attached), and anything
requiring the C++ core — it was not built in this pass.

Correcting an earlier statement in this same pass: the C++ core is **not** unbuildable on this
machine. Both prerequisites are present, just not where a default build looks —
**MSVC Build Tools 18** at `C:\Program Files (x86)\Microsoft Visual Studio\18\BuildTools` (MSBuild
is not on PATH; use the Developer Command Prompt or `VsDevCmd.bat`), and the **OpenCV 4.12.0 SDK**
in the older checkout, see ASSET-03. `BlindAssistant.exe` and a cp311 `blind_vision.pyd` were both
built there on 2026-08-20, so the toolchain demonstrably works. `BlindAssistant.exe --verify`
remains unrun, and its exit code unknown.

The finding that generalises: **every test suite in this repo was green while three of the five
processes could not start.** The suites test source; nothing tested the launcher. If you add one
check from this pass, make it a boot smoke test.

Note for anyone working on the dashboard: `ui_dashboard/src/components/` is a complete, unused
design system. `main.tsx` renders `App.tsx`, which imports none of it.

## The 2026-09-01 pass (frame-rate and the GPU)

Scope: a reported 3-5 fps with unusable latency on the phone-bridge topology. **The phone was not
the cause and neither was the transport** — the Android bridge captures at a steady 30 fps and
`blind app/LATENCY.md` already measured its contribution (median ~109 ms glass-to-glass, transport
negligible). Everything below is laptop-side, in `python_engine/`.

Measured on this machine (RTX 3050 6 GB Laptop, driver 581.86), identical 640x480 frames through
the whole of `process_video_frame`:

| backend | median | p95 | fps |
|---|---|---|---|
| C++ core, `DNN_TARGET_CPU` | 60.5 ms | 164.5 ms | 16.5 |
| `gpu_detector` on CUDA | 35.5 ms | 122.1 ms | 28.2 |

Detector alone, same frames: C++ 52.2 ms vs GPU 18.1 ms (9.7 ms of that inference).

- **GPU-01 — nothing in this stack was using the GPU, and OpenCV cannot.** `torch` is `2.4.0+cpu`,
  `onnxruntime` was the CPU wheel, `llama_cpp_python` reports `llama_supports_gpu_offload() ==
  False`, and `cv2.cuda.getCudaEnabledDeviceCount()` is **0** — the pip `opencv-python` wheel has
  no CUDA. So `HybridVisionEngine.cpp:225`'s `DNN_BACKEND_CUDA` branch is structurally unreachable
  here however the machine is configured, and the core logs "Successfully loaded YOLO11s ONNX
  model (CPU)" every boot. Fixing that inside the C++ path means building OpenCV with cuDNN;
  `python_engine/gpu_detector.py` instead runs the same `models/yolo11s.onnx` through ONNX Runtime
  and reimplements the C++ kinematics/threat/mass contract line-for-line (its docstring cites each
  source line). Opt in with **`VISION_BACKEND=gpu`**; default `auto` keeps the C++ core, which also
  owns MOG2, the HOG/Haar scan, the Kalman filter and the occupancy grid that the GPU path does
  **not** reproduce. That trade is why it is configuration and not a silent upgrade.
  - **Version coupling is sharp and fails silently.** `onnxruntime-gpu` 1.29 links CUDA **13**
    DLLs (`cudart64_13.dll`), which the `nvidia-*-cu12` wheels do not provide; and cuDNN 9.25
    fails ORT 1.22's frontend with `CUDNN_BACKEND_API_FAILED`. On either mismatch ORT logs one
    line, **falls back to CPU, and still reports `CUDAExecutionProvider` from `get_providers()`**.
    `GpuVisionEngine` therefore proves the GPU with a probe inference at construction rather than
    trusting that list. Verified combination: `onnxruntime-gpu==1.22.0` +
    `nvidia-cudnn-cu12==9.8.0.87` + the `nvidia-*-cu12` runtime wheels, all pinned in
    `requirements.txt`. There is no CUDA toolkit on this machine (`nvcc` absent) and none is
    needed — `ort.preload_dlls()` loads them out of the pip packages.
- **LATENCY-05 — the BFT consensus vote blocked the frame pipeline for seconds.**
  `main.py` awaited `agents.multi_prompt_consistency_agent` inline, which runs **three sequential
  Mistral-7B generations** over a 4.37 GB Q4_K_M through llama.cpp on the CPU, and lazily loads
  those 4.37 GB from disk on first call. It was the only expensive stage in
  `_process_video_frame_inner` with **no cadence gate** (its neighbours use `% 5`, `% 6`, `% 10`,
  `% 15`), and its trigger `urgency > 2` is reached by the GPS drift warning, the epistemic
  uncertainty advice or an ADL warning on their own. `run_in_executor` did not help: the capture
  loop awaits `process_video_frame` before reading the next frame, so the whole pipeline stopped —
  which is *also* why frames then arrived seconds stale. (`PhoneBridgeSource.read()` already
  drains to the newest frame and always did; the staleness was never a missing conflate, it was
  the consumer not reading for seconds.) Now an asynchronous auditor: a cached verdict applies
  immediately, an uncached one schedules a background vote and the frame proceeds on the Shadow
  Evaluator's rigid, fail-closed approval, and a rejection is **sticky** for that action. Keyed on
  the action text before the first `|`, because the per-frame `[Julia Physics: ...]` decoration
  would otherwise make every frame a cache miss.
- **LATENCY-06 — episodic memory was re-embedded on every frame.** `rag_orchestrator.process_scene`
  was ungated. It hands off to a daemon thread (`rag.py:732`) so it never blocked directly, but it
  started a **new thread per frame** — ~30/s, each computing an embedding, writing to Chroma,
  scanning a 1000-row collection under `_enforce_capacity`, then running a proactive RAG query.
  That is GIL and CPU contention with the frame budget. It was also self-defeating as memory:
  ~30 near-identical rows per second, evicted again by the same cap. Now gated on a changed cue
  set, with a `% 30` floor.
- **LATENCY-07 — a dead Julia was charged at full timeout, forever.** "Degrades when Julia is
  down" was half true: a timeout is indistinguishable from slowness until the budget is spent, so
  a non-answering Julia cost up to 165 ms **per frame** (`CRITICAL_PHYSICS_TIMEOUT_MS` 45 + four
  enrichment calls at 30) to learn nothing. Not hypothetical — BOOT-02 above records that Julia
  never started at all until the launcher pass. `julia_request` now sits behind a circuit breaker
  (3 strikes, 5 s cooldown, one probe on expiry, any success closes it), and the inline critical
  TTC dispatch — which builds its own socket rather than going through `julia_request` — checks
  the same breaker. Three strikes rather than one because `bridge.jl` warms its JIT in ~360 ms and
  a single timeout is normal.

### Live on-device results (2026-09-01, S23 FE attached, `SM_S711B`)

Everything above was first measured against a repeated static image, which turned out to be
**deeply misleading for this codebase**. Re-measured against the live phone stream — bridge up,
`REAL INTRINSICS fx=2873.6`, `dropped=0`, 20 s windows through the whole of
`process_video_frame`:

| backend | fps | proc median | frame age median | frame age p95 |
|---|---|---|---|---|
| C++ core (CPU), live | **1.4 - 5.8** | 48 - 417 ms | 100 ms - 11.3 s | **10.0 - 17.0 s** |
| `gpu_detector` CUDA, live | **26.4 - 29.4** | 22 - 29 ms | 90 - 98 ms | 107 - 131 ms |

The GPU path now runs at the phone's own capture rate, and its frame age matches
`blind app/LATENCY.md`'s measured transport figure (~109 ms median) — i.e. the pipeline adds
essentially nothing to staleness. The CPU path was **7 to 17 seconds behind reality**.

- **LATENCY-08 — the reported 3-5 fps is MOG2 foveation on a moving camera, and a static test
  image cannot see it.** `HybridVisionEngine::DetectFrame` (`:395-419`) is Feature 23, foveated
  inference: `findContours` over the MOG2 foreground mask, then **`RunYoloOnRegion` per contour**,
  each a full `blobFromImage(..., Size(416,416))` + `forward()`. Against a static scene MOG2 learns
  the background, yields almost no contours, and the core benchmarks at ~19 fps. Against a
  **handheld camera every pixel is apparent motion**, so the contour count explodes and the frame
  pays N CPU YOLO forwards instead of one. Measured live that is 1.4-5.8 fps — exactly the range
  originally reported. `gpu_detector` is immune by construction: one whole-frame inference at
  416x416 (9.7 ms) regardless of how much of the scene is moving. **Never benchmark this vision
  core on a still image or a looped frame; the foveation path makes that number meaningless.**
- **LATENCY-06 revised — a change-only gate was the wrong gate.** The first version of the
  episodic-memory gate fired on "the cue set changed", which is hardest exactly while the user is
  walking. Measured live, one `process_scene` write costs **~836 ms** of background CPU:
  `_embed_documents` for a single document is **760.2 ms** (SentenceTransformer on CPU) and
  `_enforce_capacity` at the 1000-row cap is **75.6 ms**, of which 28.4 ms is `collection.get()`
  pulling every document *and its embedding* into Python. It runs in a daemon thread, but
  sentence-transformers holds the GIL for most of it, and the observed effect was the pipeline
  intermittently collapsing from 26 fps to 8 fps with frame age p95 jumping 114 ms -> 1693 ms.
  Fixed with a wall-clock floor (`RAG_SCENE_MIN_INTERVAL_S`) on top of the change check.
  Separately, `_enforce_capacity` evicted only the overflow — at `count == limit + 1` it deleted
  exactly one row, so every subsequent write paid the full sweep again. It now evicts to
  `CAPACITY_EVICT_TO` (90%) so the sweep amortises over ~100 writes.
- **LATENCY-05 in perspective.** The blocking BFT vote is real and was worth removing — it is an
  unbounded multi-second stall sitting in the frame path with no cadence gate. But it was **not**
  what produced the reported 3-5 fps: across every live run here `urgency > 2` never fired,
  `agents._llama_model` stayed `None`, and Mistral was never loaded. Treat LATENCY-05 as a latent
  landmine that was defused, and LATENCY-08 as the fault that was actually being hit.

### Found only by the user booting the real stack (2026-09-01, later the same day)

Everything above was measured with the orchestrator driven directly from a script. Running it the
way `Boot-System.bat` actually does exposed one more launcher defect of the same family as
BOOT-01..05, plus a contention problem created by the LATENCY-05 fix itself.

- **BOOT-06 — `python -m uvicorn main:app` made main.py's event-loop policy dead code, and the
  physics tier failed at runtime while the server looked healthy.** `main.py` sets
  `WindowsSelectorEventLoopPolicy` at import because `zmq.asyncio` cannot run on Windows'
  ProactorEventLoop (no `add_reader`). But uvicorn's CLI **builds the loop before importing the
  app module**, so that line never took effect under the real launcher. Verified directly with a
  minimal FastAPI app:

  ```
  python -m uvicorn app:app          ->  ProactorEventLoop
  policy set, then uvicorn.run(...)  ->  _WindowsSelectorEventLoop
  ```

  HTTP served fine; every `zmq.asyncio` call raised
  `RuntimeError: Proactor event loop does not implement add_reader family of methods required for
  zmq`, taking out the Julia dispatch (:5555) and `zmq_hub_loop` (:5554) behind a window that
  looked alive — the same shape as BOOT-01/02. Fixed with `python_engine/run_server.py`, which
  sets the policy before importing anything and is what `Boot-System.bat:239` now launches; it
  prints the live loop type at boot and warns loudly if a Proactor loop is somehow active.
  Installing `tornado>=6.1` is pyzmq's other documented remedy and also works. **`reload=True` is
  deliberately not used** — the reloader spawns a child whose policy this module no longer sets.
- **LATENCY-09 — making the BFT vote asynchronous moved it from blocking to competing.** Once the
  vote no longer stops the pipeline, its CPU cost overlaps the frame path instead of replacing it,
  and two things then mattered that did not before. It was submitted to `run_in_executor(None,
  ...)` — the *same* default pool the detector uses — and `llama.cpp` defaults `n_threads` to every
  physical core, so three sequential 7B generations saturated all 6. Observed in the user's live
  session as `perception` inflating to 106 ms and spiking past 900 ms with votes in flight. The
  vote now runs on a dedicated single-worker executor (`_bft_executor`, which also serialises
  votes by construction) and Mistral is loaded with `n_threads` capped to half the physical cores
  (`LLAMA_THREADS` overrides).
- **A log line that sent debugging in the wrong direction.** `zero_shot_fallback_agent` printed
  `"Primary vision failed. Falling back to zero-shot query"` unconditionally, but its only caller
  is the final `else` of `main.py`'s voice-query intent router — it means "this spoken query
  matched no known intent", not that the detector failed. In the observed case the real content
  was that ASR returned unclassifiable text. Reworded. Worth noting as a pattern: this repo has
  now produced three separate messages that make unrelated failures indistinguishable (BUILD-01's
  triple-meaning "Vision engine offline", BOOT-02's `[Julia: timeout]`, and this one).

**Method note, worth generalising:** three of this pass's four findings were invisible to both the
test suite and a static-image benchmark, and only appeared with a real phone streaming a real
moving scene. The suite is green throughout. A recorded `walk.bin` (`--record`, 677 MB for ~9
minutes) makes this repeatable without the handset — `--replay` it.

Tests: `python_engine/tests/test_latency_cuts.py`, 15 cases — the C++ contract constants
(mass table, `ThreatLevel` scale, pinhole formula, substring matching), that `_bft_consult`
returns in <50 ms against a 2 s vote and never votes twice concurrently on one action, and that an
open breaker returns in microseconds rather than paying the timeout. Full suite after the change:
**600 passed, 3 skipped**.

Two corrections to statements made earlier in this same pass, recorded because both are the kind
of thing that gets repeated:
- **The system was never blind.** A bare `import blind_vision` fails with `DLL load failed`, which
  looks exactly like the mock path being active — but `main.py` calls `os.add_dll_directory` at
  module scope (BUG-62) before importing it, so under the real entrypoint the C++ core loads fine.
  Confirm with `python -c "import main; print(type(main.manager.c_vision))"`, never with a bare
  import.
- **CPU YOLO was not the 3-5 fps.** Measured, the C++ CPU detector is ~52 ms/frame — about 19 fps,
  not the single digits reported. The single digits came from the LATENCY-05 stall.

### UX and depth pass (2026-09-01, from live head-mounted use)

Reported after wearing the phone as a headset mount: constant repeated speech with no threat
present, speech too fast to follow, no way to tell which frame a log line described, no visual
confirmation of what the detector saw, and near objects not registering as threats.

- **DEPTH-01 — the GPU detector was using a guessed focal length, and the error pointed the wrong
  way.** `gpu_detector` fell back to `SafetyConstants.h`'s `DEFAULT_FOCAL_LENGTH_PX = 520`, but the
  S23 FE reports fx 2873.58 on its 4080x3060 array, which is **450.76** at 640x480. Depth is
  linear in focal length, so every distance was ~15% too large — measured, a person at 3.14 m was
  reported at 3.63 m. That is the dangerous direction: `evaluate_threat` promotes to MEDIUM below
  2.2 m, so a real 2.0 m obstacle read as 2.3 m and never entered the warning path, which is
  exactly the reported "doesn't recognise the object near me". `CameraIntrinsics`' own docstring
  and the "**No fx, no distance**" rule in the VisionSource section both say this outright; the
  detector simply was not wired to them. `poll_phone_streams` now feeds the session header's real
  intrinsics in (fy for depth, fx and cx for lateral — the C++ collapses both to one focal, which
  is only correct for square pixels), and every detection carries
  `depth_from_real_intrinsics` so a fallback-derived distance is never mistaken for a measurement.
  **Do not re-scale what `source.intrinsics()` returns** — it has already applied the header's
  `intrinsics_output` model.
- **COCO cannot name a single common navigation hazard, and no threshold tuning changes that.**
  Checked against the 80 classes: of `wall, door, doorway, stairs, step, kerb, pole, lamppost,
  signpost, pothole, branch, overhang, glass door, ledge, drop-off, gate, fence, escalator,
  handrail, puddle, barrier, bollard` and six more — **zero** are COCO classes. The model names
  furniture, vehicles, animals and people; it cannot name the things a white cane is for. The C++
  core at least had MOG2/HOG as a *class-agnostic* obstacle signal, and `gpu_detector` does not
  reproduce it, so on unnamed near obstacles the GPU path is a capability regression against a
  path that was itself too slow to use. Closing this needs a class-agnostic signal — monocular
  depth is the obvious one — not tuning. Recorded here so it is not rediscovered as a bug.
- **UX-01 — speech rate.** pyttsx3's 200 wpm default is too fast for actionable content. Now
  `SPEECH_RATE_WPM`, default 150. Urgency prosody still scales up from the new base.
- **UX-02 — routine guidance repeated every 8 s forever.** The dedup had a flat `reconfirm_interval
  = 8.0` for all urgencies, so a calm scene re-spoke "Appliances appear safe ... 0 hazards" every
  8 seconds. A reconfirmation exists so a *persisting hazard* is not forgotten; that rationale does
  not apply to "everything is fine", which needs saying once. Now urgency-scaled: >= 3 keeps 8 s,
  below that uses `ROUTINE_RECONFIRM_S` (default 0 = never). Urgency >= 4 still bypasses dedup
  entirely. An assistant that talks constantly when nothing is happening trains the user to tune
  it out, which is the one reflex this system must not build.
- **UX-03 — guidance was spoken about frames of any age.** The source conflates to the newest
  frame, but "newest available" is not "fresh" — on the CPU backend it was measured at up to 17 s
  old. Speech now skips frames older than `SPEECH_MAX_FRAME_AGE_MS` (600 ms, about a metre of
  walking); text and telemetry still flow so the dashboard and viewer stay live, and urgency >= 5
  is exempt because a stale HALT is still worth hearing.
- **UX-04 — latency warnings named no frame and no backend.** They now read
  `[frame #812 age=97ms backend=gpu-cuda] Laptop pipeline latency ...`. `backend` is one of
  `cpp-cpu | gpu-cuda | gpu-cpu | mock-blind`, which matters because those differ by an order of
  magnitude and the choice comes from an env var. **A large `age` next to a small `total` means the
  pipeline is behind, not slow** — a different fault with a different fix.
- **UX-05 — `tools/detection_viewer.py`.** Draws boxes, labels, distances and ThreatLevel colours
  live. Independent of the orchestrator like `phone_viewer.py`, so it works while the orchestrator
  is restarting. It exists because "the detector found nothing" and "the detector found something
  and the logic above it discarded it" produced identical output before. Off by default in
  `Boot-System.bat` (`SHOW_DETECTION_VIEWER=1`) because it runs a second copy of YOLO — close it
  before measuring the orchestrator's frame budget.

### DEPTH-02 and the second UX round (2026-09-01, evening)

- **UX-06 — nothing ever drew a bounding box.** "The boxes are not appearing" was exactly right
  and had nothing to do with detection quality: measured on the user's own recording, **100% of
  frames had detections**. `main.py` hands `blurred_bytes` to `broadcast_frame`, and both the C++
  wrapper and `gpu_detector` returned the *input bytes untouched* — neither ever drew anything.
  `gpu_detector.draw_detections` now renders boxes, labels, confidence, distance and ThreatLevel
  colour into the returned frame (one JPEG re-encode, ~2-4 ms, `DRAW_DETECTION_BOXES=0` to
  disable). The colour table and the draw function are **shared** with
  `tools/detection_viewer.py` by import, so the operator's window and the dashboard cannot come
  to disagree about what amber means.
- **UX-07 — the voice kept talking after UX-02.** Removing the periodic reconfirm left the other
  door open: `text_changed`. The routine decision string is rebuilt from live detections every
  frame, so it flickers as boxes jitter by a few pixels or a borderline detection crosses the
  confidence threshold — and every flicker read as new information. That is estimator noise being
  narrated. Routine speech (urgency < 3) now also waits `ROUTINE_MIN_GAP_S` (6 s) since it last
  spoke, regardless of text change. Hazards at urgency >= 3 are exempt, and >= 4 still bypasses
  the whole block.
- **DEPTH-02 — class-agnostic near-obstacle detection.** Depth Anything V2 Small (ONNX, 94 MB) on
  CUDA, 11 ms at 252x252, every `DEPTH_EVERY_N` frames. It answers "is something solid close in
  front of me", which is the question COCO cannot answer. Output is **relative inverse depth**
  (verified, not assumed: road strip 4.12, sky strip 0.81 — larger is nearer) and is
  affine-invariant, so metres are only produced when a YOLO detection whose depth came from REAL
  intrinsics supplies the scale `k` in `Z = k / disparity`. With no such reference it reports
  `depth_m: None, depth_is_relative: True` rather than inventing a plausible number, and it
  refuses to calibrate against a distance that was itself derived from a guessed focal length.
  - **The selection criterion is a RATIO, not a percentile, and both failure modes are real.**
    Selecting "the nearest 15% of the corridor" always selects something — measured, **1108
    obstacles across 1107 frames**, an alarm that never stops. It also cannot see a *small* object,
    because the percentile only lands inside the near region once that region exceeds 15% of the
    corridor: a pole or doorframe edge a metre ahead is a few percent, precisely the hazard this
    exists for. Selecting by `disparity >= corridor_median * DEPTH_NEAR_RATIO` is independent of
    how much area the obstacle occupies. On the same footage that took obstacle-bearing frames
    from 100% to **3%**, with YOLO still naming everything it did before.

- **CFG-01 — a comment in `.env` stopped the whole system booting.** The tunables added in these
  passes were read as `float(os.environ.get("KEY", "default"))`. `python-dotenv` keeps everything
  after the `=` verbatim, so `ROUTINE_RECONFIRM_S=0      # 0 = never repeat` parses to the *string*
  `'0      # 0 = never repeat'` and `float()` raises at module import — the orchestrator died
  inside `from main import app`, before any logging could say why. A blank value has the same
  problem: `LLAMA_THREADS=` is the natural way to write "use the default", and `int('')` raises
  too. **I introduced this** by writing inline comments into `.env`; the rest of the file has
  always put them on their own lines.
  Fixed in both directions: the `.env`/`.env.example` entries now follow the file's own
  convention, and `python_engine/env_config.py` (`env_float`/`env_int`/`env_bool`/`env_str`)
  strips inline comments, treats blank as unset, and on garbage logs what it saw and uses the
  default instead of raising. Every tunable in `main.py`, `gpu_detector.py`, `depth_estimator.py`,
  `audio.py` and `agents.py` goes through it — including the pre-existing `LAP_BUDGET_MS`, which
  carried the identical latent trap. A misconfigured tunable must never be able to stop a safety
  system from starting; that is the same principle as the vision fallback chain and the Julia
  circuit breaker, applied to configuration.

Live on the recorded walk with all of the above on: median **29.3 ms**, p95 43.0 ms per frame,
inside the 50 ms budget with the depth pass included.

### ADMIN-01 — the guardian admin panel (2026-09-01)

A read-only location view for a sighted guardian, served from the orchestrator at **`/admin`**.
Scope is deliberately narrow: see where the assisted person is, and be told if an emergency
fires. It sends no commands, so a mistaken or compromised operator session cannot steer the
person it is watching.

- **A sixth process was not added, and neither was a second build.** `admin_panel/` is plain
  HTML/CSS/JS mounted with `StaticFiles`, not a second Vite app beside `ui_dashboard`. The panel
  has to open on a phone, and on a phone what matters is: no build step, no second port, no CORS,
  one URL. Same-origin with the WebSocket it consumes means it inherits the existing
  `DASHBOARD_API_KEY` auth for free. Reachable at `http://<laptop-LAN-IP>:8000/admin` because
  uvicorn already binds 0.0.0.0.
- **The heartbeat forwarded only `latitude`/`longitude`.** A map drawn from a bare coordinate pair
  lies twice over: it renders a 3-5 m consumer GNSS fix as a precise dot, and it renders a fix
  from forty seconds ago identically to one from this second. `rust_heartbeat_loop` now also
  carries the whole `gps_telemetry()` object under a **nested** `gps` key — accuracy, altitude,
  bearing, speed, `fix_type`, `is_rtk_fixed` — preserving that method's "absent means not
  reported" contract rather than defaulting anything here.
- **The flat `latitude`/`longitude` keys were left exactly as they were.** `rust_governance` reads
  them with `json.get("latitude")` (`main.rs:303`) for SOS dispatch. Nesting is what keeps the new
  fields from colliding in a packet another tier parses; Rust uses `serde_json::Value` + `.get()`,
  so an unknown nested object is ignored — **verified before adding it**, and confirmed live with
  Rust running and zero parse errors.
- **Fix age is the panel's lead metric, ahead of the coordinates**, and it is derived from when
  the COORDINATES last changed, not from when a packet arrived. The heartbeat republishes the last
  known fix every ~2 s whether or not the phone produced a new one, so stamping on arrival would
  make a frozen GNSS look permanently fresh — the one lie this panel exists to avoid. Past 30 s
  the marker dims but is never removed: last-known-position is exactly what an operator needs when
  a link drops.

Verified end to end against a real recording rather than a fixture — phone `.bin` -> bridge ->
orchestrator -> `/ws/telemetry` -> client, delivering a genuine fix
(`20.2503042, 85.8000942`, `accuracy_m 100.0`, `fix_type "phone GNSS"`, with `bearing_deg` and
`speed_mps` correctly **absent**). Panel assets serve 200; Rust ran throughout with no parse
errors. Suite: **538 passed, 3 skipped**.

**The Flutter app is the deliverable; the web panel at `/admin` is a fallback.** `admin_app/` (a
third sibling beside `Brand_New_Day-main/` and `blind app/`) is a Flutter project targeting
Android and web from one codebase — `flutter build apk --release` (47.8 MB) and
`flutter build web --release`, 7 unit tests, clean `flutter analyze`. It consumes exactly the same
`/ws/telemetry` socket and the same ADMIN-01 payload, so the two clients cannot drift apart in
what they believe a fix means. The static panel is kept because it needs no install and no
toolchain, which is useful for a quick check from any browser on the LAN.

Two Android manifest entries are load-bearing and easy to lose in a regenerate: `INTERNET`, and
`usesCleartextTraffic="true"` — the engine is plain `ws://` on a LAN IP, and Android has blocked
cleartext by default since API 28, so without it every connection is refused with no useful error.

**The topology is LAN-only, and that is a real limit rather than a setting.** The position
originates on the assisted person's phone but is fetched from the LAPTOP: phone -> USB
(`adb forward`) -> bridge -> orchestrator -> `/ws/telemetry` -> guardian. If the laptop is off, or
the phone is unplugged from it, or the guardian is not on the same network, there is no location
at all. A guardian in another building needs a relay server, accounts and TLS — a different
architecture, not a config change.

**Verified on an emulator, and it found two bugs nothing else did.** Both were in the fix-age
tile, both were render failures, and `flutter analyze` plus 7 unit tests passed through both: a
non-uniform border under a `borderRadius` silently does not paint, and the first fix
(`Row(crossAxisAlignment: stretch)` inside a Column) is a circular constraint that laid out to
nothing and blanked the WHOLE panel — a worse bug than the one it replaced. `IntrinsicHeight`
fixes it, and `test/widget_test.dart` now pins it: removing `IntrinsicHeight` fails the suite,
restoring it passes 13/13. The lesson generalises past Flutter — the analyser and unit tests
cannot see layout, so a UI change is not verified until something has rendered it.

**The map is 3D (MapLibre GL, vector tiles, 55-degree tilt).** It started on `flutter_map` with
raster tiles, which cannot do this at all: a raster tile is a flat picture with the building
outlines painted into it, carrying no height, so no camera tilt makes them stand up. 3D needs
VECTOR tiles plus a GL renderer that can extrude them. Style is OpenFreeMap Liberty — no API key,
no account, no billing, which matters for something a guardian installs on their own phone.
Buildings only render above roughly zoom 17.5, which is why the follow camera sets that zoom
explicitly rather than keeping whatever it had.

Two things there are easy to get wrong and are pinned by tests:
- **The accuracy circle is a geographic polygon, not maplibre's `CircleLayer`**, whose radius is
  in PIXELS — a 100 m fix would shrink to a dot as the operator zoomed out, exactly when the
  uncertainty matters most. `admin_app/lib/geo.dart` builds a real ring in metres, dividing the
  longitude step by cos(latitude); omit that and it draws an ellipse whose error grows with
  latitude — invisible near the equator, obvious in Europe.
- **Follow releases on `CameraChangeReason.apiGesture` only.** The camera-move event also fires
  for our own programmatic moves, so reacting to it generally makes follow switch itself off the
  instant it moves the camera.

**`tools/fake_gps_publisher.py` is how this is tested without a handset.** It publishes real
PROTOCOL.md type-2 packets onto the bridge's own ZMQ endpoint, so the whole chain runs — not just
the map widget. It is also the only way to exercise the follow camera and the breadcrumb trail,
which both need a position that MOVES: `walk.bin` has ~17 fixes across nine minutes from a
stationary desk, and a stationary fix makes "following" indistinguishable from doing nothing.
Stop the real bridge first; both bind :5560.

**Android build note:** `maplibre_android` 0.3.6 applies `org.jlleitschuh.gradle.ktlint` in its
own Gradle file with no version, which Gradle cannot resolve — the build dies before compiling any
of ours. `admin_app/android/settings.gradle.kts` supplies the version via a `resolutionStrategy`
rather than patching the pub cache, which would be machine-local and lost on the next clean.

**Not built, deliberately:** the voice-destination and turn-by-turn work discussed alongside this.

### SPEECH-01/02 — what the user actually hears (2026-09-01)

- **SPEECH-01 — speech and telemetry were the same string, so diagnostics were spoken aloud.**
  `_process_video_frame_inner` built one `output_text` and used it for the websocket reply, the
  dashboard line AND the TTS engine. Shaped for the first two, what reached the ear was
  `"... MOVEMENT RIGHT. STOP. | [Julia Physics: TTC=1.3s, Lethality=0.42] | [DEFERRED - COGNITIVE
  LOAD 0.42] Vision Detected: 3 hazards"`. Rewording would not have held: every stage in that
  function appends its diagnostics to `action_decision`, so the next one added would leak the same
  way. `speech_composer.py` composes the spoken sentence **from the structured detections**
  instead, following `[immediate safe direction] + [object identification]` — "Move slightly right
  to avoid a chair". `output_text` is untouched, because the dashboard and the tests want the
  detail; only the ear is protected.
  - **No numbers, enforced.** `assert_speakable()` refuses any digit, and a violation degrades to
    `"Stop."` with a logged error rather than speaking the leak. Not a style rule: monocular depth
    here is a heuristic from an assumed object height, was 15% out before DEPTH-01, and for
    depth-model obstacles has no metric scale at all — so "1.2 metres" states precision the system
    does not have and asks a walking user to do arithmetic. A relative-depth obstacle therefore
    gets no proximity word at all, and is called "something" rather than given a name.
  - **One obstacle per utterance**, worst-threat-first; an absent depth sorts as FAR, so an
    unknown distance cannot promote itself to the most urgent thing in the scene.
  - **A side effect worth knowing:** measured over 240 live frames the composer produced **one**
    distinct sentence where the old string changed every frame (TTC ticking). UX-07's repetition
    gate keys on the spoken text, so this is what finally makes that dedup effective.
- **SPEECH-02 — speed and verbosity by voice.** `set_voice_profile(gender, rate, verbosity)`
  already supported all three; only gender was reachable by speech, so the setting a user is most
  likely to want changed mid-walk was not. Adjusted by relative step ("speak slower"), clamped to
  90-260 wpm. **No pitch intent**, deliberately: pyttsx3's SAPI5 driver exposes no pitch property,
  so it could only ever claim to have worked.

**Already built, and verified rather than rebuilt:** phone-side audio output (`AUDIO_OUTPUT_TARGET`
defaults to `both`, AUDIO-01..08) and the non-blocking voice listener (`mic_listener.py` is a
separate OS process on its own ZMQ subscription, started independently by `Boot-System.bat` — the
frame loop cannot be delayed by speech recognition because they do not share a process).

Suite: **564 passed, 3 skipped**.

### BUG-73 — the Doppler estimator reported a vehicle from an empty band (2026-09-01)

Third fix to `doppler_shift_velocity_modeling`, and each previous one closed a *different* way of
reporting a lorry on a quiet desk: BUG-72 (argmax over the whole spectrum -> ~335 m/s, the speed
of sound), then the deep-scan fix (a 1024-sample FFT could only represent "no shift" or "near the
cap"). This one: **both surviving gates are RELATIVE** — a frequency band, and a 3x ratio against
that band's own median. On a buffer whose energy lies entirely OUTSIDE the band (a DC offset, a
rumble, a clipped line), what remains inside it is spectral leakage, and one leakage bin sitting
3x above the median of the other leakage bins passes comfortably. Measured: a constant `1e-4` DC
offset — inaudible, not a sound at all — reported **36.7 m/s**, a lorry at 132 km/h.

Gate 3 converts the peak back to the time-domain amplitude it implies (`2 * peak_mag / N`, since
a coherent tone concentrates into a bin of magnitude ~A*N/2) and requires ~-40 dBFS. That is
absolute and scale-aware, where the other two are neither. Verified it does not over-correct: a
**quiet** 440 Hz horn at 0.05 amplitude still reads 31.2 m/s, and 420 Hz still gives a
proportional 16.3 — the gate rejects non-sounds, not distant ones.

**The pattern is the finding.** Three fixes, three different mechanisms, one shared failure: a
confident velocity produced from a buffer with no tone in it. A guidance system that cries lorry
on silence is one the user learns to ignore, which costs more than the missed detection it was
guarding against. `tests/test_speech_composer.py::TestDopplerFalsePositives` now pins all of it,
including the two directions a future "fix" could break it.

**Not a bug, for the record:** a *steady* `31.2 m/s` in the console means the estimator is doing
its job — `v = 343 * (1 - 400/f)` inverts to **exactly 440 Hz**, so something in the room really
is emitting a 440 Hz tone into the laptop microphone. Check the room before the code.

### HAZARD-01 / LATENCY-10 — the desk that dispatched an SOS (2026-09-01, live S24 FE)

The user, sitting still with the phone pointed at a desk, saw **"CRITICAL SYSTEM FAILURE /
GUARDIAN ANGEL SOS DISPATCHED"** and heard `STOP. TOOTHBRUSH AHEAD.` Nothing had moved. Two
independent defects, one cascade.

- **HAZARD-01 — a guessed object height manufactured a critical collision.** Monocular depth is
  `assumed_height * fy / box_height_px`, and `known_physical_height_m` returns the **1.5 m
  catch-all** for everything not in the C++ table — toothbrush, tv, book, keyboard, bed. Measured
  exactly: a ~60 px toothbrush is read as **11.2 m** away; five pixels of ordinary box jitter on
  the next frame moves it to 10.4 m, an implied closing speed of **-26 m/s** (clamped to 25),
  **TTC 0.45 s**, `hazard_level 3` = CRITICAL. That produced the STOP, collapsed `ai_confidence`,
  and `guardian_angel` (SOS below 0.30) dispatched. The entire chain is arithmetic on a number
  nobody chose for that object, and its time-derivative is worse than the value itself.
  `evaluate_threat` now takes `depth_is_trustworthy`; a detection whose height was assumed is
  capped at MEDIUM — still spoken, still drawn, still on the map, but it cannot trigger a STOP or
  an SOS. Verified it does not over-correct: `person` and `car` keep full escalation, because
  1.5 m **is** the table's person entry.
- **LATENCY-10 — a full LLM generation was dispatched per frame.** `main.py` ran
  `loop.create_task(asyncio.to_thread(evaluate_and_log_scene, ...))` on every frame with
  `urgency >= 3`; that method invokes Ollama llama3. With the HAZARD-01 false-CRITICALs firing at
  25 fps it queued ~25 generations per second onto `asyncio.to_thread`'s **default** executor —
  the same pool the detector's own `run_in_executor(None, ...)` uses. Measured live: `perception`
  inflated from ~20 ms to **6629 ms**, and frame age reached **75 s**. Now guarded by an in-flight
  flag, a `COT_MIN_INTERVAL_S` floor and its own single-worker executor. Dropping the ones that
  arrive mid-generation costs nothing — the CoT is a post-hoc black-box explanation, not a control.

**The pattern, stated plainly, because this is the third time.** LATENCY-05 (blocking), LATENCY-09
(competing), LATENCY-10 (per-frame dispatch): each was expensive model work started from the frame
path with no cadence gate and no in-flight guard. **Before adding any model call to
`_process_video_frame_inner`, gate it on all three: a floor, an in-flight flag, and a dedicated
executor.** The default pool belongs to the detector.

Also visible in that log and NOT bugs: `[RAG MONITOR] Vetoed tag ... rapid teleportation` is the
drift monitor correctly rejecting jittering detections; Rust's `Thermal Overload (88C)` is the
phone genuinely running hot under sustained capture; and the BART consensus fallback
(`Less than 4GB RAM available. Skipping Mistral`) is a text classifier being asked to judge
physical safety — it rejected "Turn around and proceed back to hallway start" as unsafe, and
LATENCY-05's sticky rejection then held that verdict. Worth revisiting; not the cause here.

Suite: **577 passed, 3 skipped**.

### The four feature requests (2026-09-01)

- **AUDIO-10 — `phone` now means phone-FIRST, not phone-only.** The user wears the phone and
  cannot carry the laptop, so `AUDIO_OUTPUT_TARGET=phone` is now the default. But that target used
  to mean a failed send produced a log line and **nothing else**. For a sighted operator an
  unplayed clip is an annoyance; for a blind user walking, **silence is indistinguishable from
  "the path is clear"** — the single most dangerous thing this system can say. A failed phone send
  now falls back to the laptop for that utterance and says so. `laptop` still means laptop only.
- **HAZARD-02 — spoken guidance is perishable.** The TTS queue is FIFO and each utterance takes
  1-2 s, so a burst of hazards built a backlog played out long after the scene changed — the exact
  failure all the forward-prediction and frame-conflation machinery exists to prevent,
  reintroduced at the last hop before the ear. Queue entries now carry their enqueue time and the
  worker **drops anything older than `SPEECH_MAX_QUEUE_AGE_S` unspoken**; a warning at
  `SPEECH_PREEMPT_URGENCY` or above clears everything queued below it. Dropping stale items is
  safe *because* they are stale: if the hazard persists the current frame has already queued a
  fresh warning, and if it does not, speaking it is worse than silence. Profile-change entries are
  never dropped — they are not speech, and losing one desyncs the engine from what the user asked
  for permanently.
- **VOICE-01 — a wake word, and it is not decoration.** `mic_listener` forwarded EVERY successful
  transcription to the intent router, so speech addressed to another person became a command —
  `'Raat se Kanpur'` in the live log is the real instance, and the router answered it.
  `wake_word.py` gates on the transcript with **per-word fuzzy matching**, because short phrases
  are exactly what cloud ASR mangles ("hey assistant" -> "hey assistance", "a assistant"); exact
  matching fails often enough that a user would call the feature broken. A wake phrase carries any
  command in the same utterance, and opens a `WAKE_WINDOW_S` window so follow-ups need not repeat
  it. Bare `"assistant"` is deliberately **not** a default phrase — it fired on
  "the assistant said hello" in testing.
  - **Honest about its cost:** audio still reaches the recogniser before the gate. A dedicated
    on-device engine (Porcupine, openWakeWord) would not, and is the right answer eventually. This
    needs no new model, dependency or licence and works on the existing pipeline today.
- **UX-08 — a spoken introduction at boot.** The system otherwise begins narrating hazards at a
  person who has had no signal it is running and no offer of control. For a user who cannot see a
  screen the spoken channel is the ONLY place it can announce its own existence. Delayed
  `GREETING_DELAY_S` so the TTS worker exists and the phone-link probe has run, and spoken at
  **urgency 2** on purpose: anything at `SPEECH_PREEMPT_URGENCY` or above would clear the queue,
  and a greeting that discards a real hazard warning to introduce itself is precisely the wrong
  trade.

**HAZARD-02 shipped broken and silenced the system completely — worth recording because the
mistake is a conceptual one, not a typo.** The first version dropped a queued utterance on AGE
alone. Synthesis plus playback takes 1-3 s per utterance, so every item that waited its turn
behind another was older than the 2 s threshold by the time the worker reached it, and was
discarded. The user heard **nothing at all**, from either output.

The error was treating "waited in the queue" as "stale". Almost all of that wait is the previous
utterance being spoken — that is the system working, not a backlog. What actually makes guidance
stale is being **superseded**, and the queue already answers that question: `if age > threshold
AND not self._speech_queue.empty()`. An item with nothing behind it is the most current thing
there is and must be spoken however old it looks.

Note what did NOT catch it: 21 unit tests, `py_compile`, and the full 598-case suite all passed
with the system mute, because every test asserted on the *drop* behaviour and none asserted that
anything ever gets spoken. `test_only_SUPERSEDED_utterances_are_dropped` and
`test_a_lone_old_utterance_is_still_spoken` now pin both directions. **When adding a filter to an
output path, test that something still comes out the other end.**

**Repeat of a known trap, second time this session:** `audio.py` had no module-level `import time`
(only inside functions), so HAZARD-02's queue stamping raised `NameError` at runtime — invisible
to `py_compile` and to every unit test, caught only by the integration test that pushes a real
frame. Same shape as the `main.py` instance under CFG-01. When adding a stdlib call to a module
here, check the import is at module scope.

Suite: **600 passed, 3 skipped**.

### FACE-03/04 and MOCK-01..03 — "everyone is Ayush", and the last live mock paths (2026-09-02)

Scope: fix face recognition, prove both apps run on real data, and write the judge-facing doc set
in `docs/project_explanation/` (14 files). Python suite after: **694 passed, 1 skipped**, plus the
pre-existing `hostel_room` failure. Latency gate: **no regression** (process_frame_total P50
30.51 -> 28.69 ms).

- **FACE-03 — the recognition bug was a unit-vector contract violation, not a threshold.**
  `embedder.py` returned InsightFace's raw `f.embedding` (L2 norm ~25) where `gallery.py` compares
  with a bare dot product against `ANNOUNCE_T = 0.6074`, a number that is only a cosine similarity
  for UNIT vectors. Every score was multiplied by roughly `||a||*||b|| = 619`, so the effective
  cosine threshold was **0.00098** — any face not actively anti-correlated with the enrolled one
  matched, the only enrolled identity won every argmax, and `state="unknown"` was **unreachable**,
  which is why the registration dialogue never fired either. Two reported symptoms, one line.
  Confirmed against the real stored gallery: the enrolled embedding's norm was **24.8811**.
  Measured on the RUNNING service, same image and same gallery, before vs after:
  `t1.jpg` (InsightFace's own photo of strangers) -> **known "Ayush" score 83.403** -> **unknown
  score 0.1286**. The arithmetic reconciles exactly (0.1286 x 24.88 x 26.06 = 83.4).
  Fixed at the producer (`normed_embedding`) AND defensively in the gallery — `add`, `observe`,
  `load` and the probe are all normalised, because a `gallery.json` written by the old code is on
  disk and a stale file must not be able to reintroduce the bug. Normalising preserves direction,
  so the existing enrolment survived; `gallery.json.raw-backup` holds the original.
  **The threshold was deliberately not touched** — changing it would have masked the fault.
  `Gallery.match_detail()` and a `[FACE_RECOGNITION]` log block now print per-candidate scores,
  the threshold, the margin and `probe_norm`. The one number that would have identified this on
  sight was being computed and thrown away.
  Verified end to end over real HTTP: three distinct strangers all `unknown`; enrol one ->
  `approved=False` -> returns `seen` not a name; `/approve` -> `known`; a different stranger stays
  `unknown`. Tests: `tests/test_face_gallery_identity.py` (17).
- **FACE-04 — recognition worked and the user still could not hear it.** Three defects downstream
  of the fix. (1) The identity reached `output_text` only — the websocket reply and the caregiver's
  screen — because SPEECH-01 deliberately severed the spoken sentence from the telemetry string.
  A feature for a blind user, delivered exclusively to a screen. Now spoken as
  `"{name} is approaching."` at **INFORMATION**, not INTERACTION: an INTERACTION item survives a
  critical hazard's preemption and would be spoken AHEAD of a collision warning. (2) The name
  overwrote the detection's `label`, which `speech_composer._with_article` declines — producing
  *"Move slightly right to avoid an ayush"*. It is now a separate `person_name` field; the drawing
  code prefers it, the grammar never sees it. (3) The registration question was queued as
  NAVIGATION, which is single-slot, so it could be superseded by the next routine observation while
  the dialogue moved to `AWAITING_CONFIRM` and waited 20 s for the answer to a question the user
  never heard. Dialogue turns are now INTERACTION. `generate_speech` gained a `kind` passthrough.
  Tests: `tests/test_face_announcement.py` (10).
- **MOCK-01/02 — a voice query was answered from a hardcoded scene.** `"describe"` / `"look like"`
  called `generative_aesthetic_description(["modern room", "bright lighting", "furniture"])`
  regardless of what the camera saw, so a blind user asking what a room looks like got a confident
  description of a room they were not in — with no way to check it. Now driven from
  `manager.last_visual_cues` (published each frame), and with no recent scene it says so instead.
- **MOCK-03 — fabricated ADL alerts on a live broadcast path.** `zmq_hub_loop` spliced
  `["stove","hot","on"]` into the scene tags on loop iterations 10-15 and broadcast the result as a
  genuine `adl_alert`. Dormant (only `mock_cpp_publisher.py` feeds :5554 and the launcher never
  starts it) but armed. Now `DEMO_MODE`-gated with a `DEMO-INJECTED` tag. **"Unreachable today" is
  not a safety property.**
- **Audit result** (`docs/project_explanation/MOCK_DATA_AUDIT.md`): the blind app's Kotlin/Flutter
  sources and the admin app's Dart sources contain **zero** mock/fake/dummy data; `Boot-System.bat`
  starts **no** synthetic process (grep-verified over all 343 lines); every remaining non-real path
  is `DEMO_MODE`-gated, flag-gated, or self-labelling in its own output.

**A trap worth recording, because it nearly became a false report.** The latency benchmark showed
`detection_yolo` +23 ms and `depth` +109 ms — three REGRESSIONs — against changes that touched
neither. The cause was the **interpreter**: the system Python here carries the CPU-only
`onnxruntime` 1.28 wheel, the venv carries `onnxruntime-gpu` 1.22 with CUDA, and the baseline was
taken in the venv. Run tools through `python_engine\.venv\Scripts\python.exe`. The giveaway is
one line in the output: `CUDA provider unavailable, running on CPU`.

### VOICE-03/04/05 — the assistant was deaf to its own questions (2026-09-02)

Scope: make the voice interaction real. Suite after: **759 passed, 1 skipped** plus the
pre-existing `hostel_room` failure (+64 tests). Latency: **no regression**, process_frame_total
P50 30.51 -> 29.56 ms.

- **VOICE-03 — the wake gate swallowed every answer to a question the assistant asked.** This is
  the root cause of "it asks *Do you want to register them?* and then ignores YES/NO".
  `mic_listener._recognize_and_forward` dispatches an utterance only if `WakeGate.consider()`
  approves it, and "yes" carries no wake phrase. Unless the reply landed inside the 12-second
  window left open by an earlier "hey assistant", it was dropped with
  `[MIC] Ignored (no wake word, and not inside a command window).` and **never reached
  `/api/voice_query`** — so `FaceRegistrationDialogue.handle_utterance` was never called and the
  dialogue sat in AWAITING_CONFIRM until its 20 s timeout. The user answered; nothing was
  listening. The rule now: **an utterance is addressed to the assistant if it carries the wake
  phrase OR if the assistant just asked a question.** Only the first half had any representation.
  New `python_engine/assistant_state.py` owns the second half (`holds_floor`), exposed at
  `GET /api/voice/state`, which `mic_listener` consults **only** on the path where it would
  otherwise discard the utterance. One HTTP GET per utterance, off the frame path, fails closed to
  the old behaviour if the orchestrator is unreachable.
- **VOICE-04 — two independent ways the VAD went permanently deaf.** (1)
  `noise_floor = max(50.0, mean(calibration_energies))` — `max(50.0, ...)` is a FLOOR, so a quiet
  room has its bar RAISED to 50 (threshold 125) for no measured reason; 50.0 was an arbitrary
  literal. (2) A `mean` is dragged up by any transient in the 1.5 s calibration window, and there
  is a loud one available by construction: **the assistant's own spoken introduction, played out
  of the same phone whose microphone is calibrating.** Calibration ran ONCE and was never
  revisited, so a floor learned from the system's own voice made the user inaudible for the whole
  session. Fixed with a **median** (ignores a transient), a **cap** (`MIC_NOISE_FLOOR_MAX`, so a
  loud window cannot poison the session) and **continuous re-estimation** from packets *not*
  classified as speech (so a bad start self-corrects, and the user's own voice can never raise the
  bar against them). Not a lowered threshold: the VAD's only job is cutting speech out of silence,
  where over-sensitivity costs one wasted ASR call and under-sensitivity costs every command;
  strictness belongs in `wake_word.WAKE_SIMILARITY`, which is where false activations are actually
  prevented.
  - **And the diagnostics lied.** `vad.too_short` and `vad.utterance` both read
    `_speech_s_accum` *two statements after it was reset to 0.0*, so every utterance printed
    `0.00s`. Anyone debugging a wake-word failure saw `0.00s < min 0.30s` on every phrase and
    concluded the VAD was capturing nothing. A diagnostic that lies is worse than none.
- **PART 4 — startup no longer auto-navigates.** `_startup_greeting` now enters
  `STARTUP_LISTENING`, which holds the floor, so "start navigation" is dispatched without a wake
  phrase first. **Routine narration is silent until the user asks for it; urgency >= 4 bypasses
  the gate unconditionally.** `AUTO_START_NAVIGATION=1` restores the old behaviour — worth knowing,
  because in a configuration where the mic or ASR is dead the user now gets no routine guidance
  at all until they set that flag.
- **VOICE-05 — what the TTS backend really supports**, probed rather than assumed
  (`pyttsx3` `SAPI5Driver` on this machine): **rate SUPPORTED** (200), **volume SUPPORTED** (1.0),
  **voice SUPPORTED** (2: David/Zira), **pitch NOT SUPPORTED** — `getProperty('pitch')` raises
  `KeyError: unknown property pitch`. Asking for pitch by name now gets an honest refusal.
  `set_volume()` is new, and `dynamic_emotional_prosody` now scales from `base_volume` instead of
  a hardcoded `0.7` — without that a user-set volume applied once and was silently overwritten by
  the next utterance, which is the exact bug that constant's own docstring records having fixed
  for RATE and left in place for volume.

### FACE-05 / VOICE-06 — consent, multiple people, and settings that reach the engine (2026-09-02)

Suite: **804 passed, 1 skipped** + the pre-existing `hostel_room` failure. Latency: **no
regression**, process_frame_total P50 30.51 -> 27.81 ms.

- **FACE-05 — "no" did not stop the prompting, and the cause was two timeouts that disagreed.**
  Measured on the real state machine at a person simply standing there: prompts at
  **t = 5.0, 30.5, 56.0, 81.5, 107.0, 132.5 s** — every `DIALOGUE_TIMEOUT_S + DWELL_SECONDS`,
  forever. Three separate faults. (1) While the wake gate was swallowing the answer (VOICE-03),
  "no" never reached `handle_utterance`, so the decline was never recorded. (2) `awaiting_answer`
  and `note_face` both time the dialogue out and **only one of them remembered** — a bare
  `_reset()` in `awaiting_answer` cleared the state without recording the lapse, so even an
  answered-nothing prompt repeated on a 25 s cycle. (3) Worse than repetition: `awaiting_answer`
  was the ONLY thing applying the timeout, and it is evaluated only on the voice path — so with no
  voice traffic the dialogue sat in AWAITING_CONFIRM **forever** and nobody could be registered
  again for the rest of the session. The timeout is now driven from `note_face`, which perception
  calls reliably, and an unanswered prompt counts as a soft decline (`UNANSWERED_COOLDOWN_S`,
  shorter than an explicit one — silence is not a "no").
  - **Encounters, not identities.** An unknown face has no identity by definition, so "the same
    person" is approximated by "continuously present": a gap over `ENCOUNTER_GAP_S` (20 s) ends
    the encounter and clears its decline. `PRESENCE_GRACE_S` (1.2 s) is far too short to decide
    somebody has been replaced.
  - **Multiple people pause AUTOMATIC prompting only.** The dwell tracks "a face is present", not
    WHICH one, so with two strangers in shot the prompt would be about whichever was largest and
    the user cannot tell which that is. Asking an unanswerable question is worse than not asking.
    Recognition of known faces is untouched; manual registration stays available. Coming out of
    the pause RESTARTS the dwell — otherwise presence accumulated during the multi-person period
    fired the prompt at t=0.0 the instant the second person walked off.
  - `faces_detected` is new on the sidecar's `/recognize` response, taken from `embed()` (whose
    first element `embed_one()` already was) so the count costs no extra inference.
- **VOICE-06 — settings that actually reach the engine**, verified against the live engine rather
  than asserted: `speak faster` moved the SAPI5 rate 180 -> 210, `speak slower` 210 -> 180;
  `make your voice louder` moved base_volume 0.7 -> 0.85 with the engine reading 0.95 after
  prosody. Voice selection reports the **installed** voices (`getProperty("voices")` -> David,
  Zira), never a hardcoded list. Pitch is refused honestly.
  - **Two bugs found while doing it.** `set_voice_profile` emits an informational gTTS note for
    EVERY gender request, and treating any warning as failure made every voice change report as
    broken — the check is now on `applied`, not `warnings`. And my first `set_volume` called
    `setProperty` from the request thread: pyttsx3 is not thread-safe (which is why
    `set_voice_profile` queues), and measured, `set_volume(0.95)` was overwritten back to 0.8 by
    prosody running for a confirmation utterance already in flight. It now sets `base_volume`
    only, which `dynamic_emotional_prosody` reads on the worker before every utterance.
- **`import re` was missing at module scope in `main.py`** — third instance of this exact trap in
  this repo (after `audio.py`'s `import time` and CFG-01). Invisible to `py_compile` and to any
  test that does not hit the branch.

**Admin guidance (admin -> backend -> phone) is NOT IMPLEMENTED, and that is deliberate.**
Verified by grep: `admin_app/lib/*.dart` contains no `post`, no `sink.add`, no command path of any
kind — it opens a WebSocket and reads. ADMIN-01 records the reason: "It sends no commands, so a
mistaken or compromised operator session cannot steer the person it is watching." Building it
means a new command channel plus safety arbitration for remote instructions, and should be a
deliberate decision rather than a side effect.

### ADMIN-05 / ADMIN-06 — the operator's aerial view, and safety-arbitrated remote guidance (2026-09-02)

Suite: **862 passed, 1 skipped** + the pre-existing `hostel_room` failure. Flutter: **45 passed**,
`flutter analyze` clean. Latency: **no regression** vs the saved baseline (P50 30.51 -> 28.89 ms).

- **ADMIN-05 — the aerial view needed no new sensing; the data was already being discarded.**
  Every tracked detection carries `depth_m` (forward) and `lateral_m` (sideways) in metres in the
  USER's frame — a bird's-eye position. `python_engine/spatial_state.py` reshapes them into a
  versioned `spatial` block on the existing telemetry. No new model, no second pipeline, no
  SLAM, no LiDAR claim. It is a pure function with no I/O and no image access, measured at
  **<1 ms for 40 objects** against a 28 ms frame budget, and pinned by a test that fails if it
  ever grows an import that blocks.
  - **The honesty rules are the point.** A clean diagram is far more persuasive than a sentence,
    so anything unmeasured must LOOK unmeasured: a depth-model obstacle has no range at all and is
    drawn as a bearing wedge on the rim, never a point; an assumed-height distance is drawn hollow
    (the class of number that turned a toothbrush into an 11 m closing hazard); and `heading_deg`
    is None unless the phone's fused rotation vector actually supplied it, because an invented
    heading rotates the operator's entire scene.
- **ADMIN-06 — remote guidance exists now, and the operator is NOT in charge.** ADMIN-01 made
  `admin_app` read-only on purpose: "a mistaken or compromised operator session cannot steer the
  person it is watching." Adding a command channel removes that guarantee, so the guarantee is
  replaced by an inversion: **the operator makes a REQUEST and local perception decides.** An
  operator sees a feed at best ~100 ms old over a link that may be far worse and cannot see what
  the depth model sees on this frame, so "is it safe to step right" is not their question to
  answer. `MOVE_FORWARD` into a near obstacle returns `safety_override`, and the user is told
  **"Stop."** rather than merely left uninformed. There is deliberately **no force flag** and
  **no free-text field** — arbitrary operator text reaching a TTS engine pointed at a blind
  pedestrian is a remote code execution problem wearing a different hat; a test asserts both
  absences, because the absence of a feature is exactly what a later "helpful" change adds back.
  `STOP` and `CANCEL` are never refused: STOP can only reduce exposure.

## Documentation Map

**To run it: `SETUP_GUIDE_1.md`** (repo root) — the only setup guide, updated 2026-08-30.
**To know what actually works: `docs/FEATURE_VERIFICATION_REPORT.md`** — all 135 blueprint
features with status, verification level and evidence, generated from `docs/feature_matrix.json`
and enforced by `python_engine/tests/test_feature_matrix.py`. **Before quoting any latency
figure: `docs/LATENCY_BUDGET.md`** — the <50 ms end-to-end requirement is not met and cannot be
met by laptop-side code.

Then `docs/progress.md` — the handover note: current state, what is broken, what to do next. Then
`docs/` — the v2.0 set written 2026-08-15 after a full-codebase audit, verified
against source. `docs/README.md` is the index. It covers: Hackathon Strategy (the 41-defect
register + hardware plan), PRD, TRD, App Flow, UI/UX Brief, Backend Schema, Implementation Plan.

Root files `00`–`13` are the historical audit trail from three earlier review passes and are no
longer maintained. Trust order when docs disagree with code: source > `docs/` >
`MVP_SCOPE.md` (accurate) > `01_VERIFIED_TECH_STACK_AND_ARCHITECTURE.md` > everything else.
`README.md`, `docs/master_feature_blueprint.md`, `implemented_features.md`, and
`codebase_scan_report.md` all overstate what's built — README describes a "7-Tier" architecture
and 76 implemented features, neither of which matches the five processes that exist. For a
per-feature answer, `docs/FEATURE_VERIFICATION_REPORT.md` outranks all four of them and outranks
`features.json`, which is a comment grep and says so about itself.
`05_ANTIGRAVITY_WORKFLOW_GUIDE.md` defines the working discipline this repo expects: one tracked
item per session, verify the finding is still real before changing anything, check the box and
add a dated note in the same edit as the code change, and don't touch anything the item doesn't
require.
