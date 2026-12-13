# Progress & Handover

**Last updated: 2026-08-22 (deep-scan pass — see §1a below for what changed).** Read this first if
you are picking the project up.

---

## 1a. Deep-scan pass, 2026-08-22 — read this before the rest of the file

A full read-through of every subsystem beyond the docs, with fixes applied directly and verified
the same way this file already insists on: by actually building and running things, not just
reading them. Full list of what changed is in `docs/DEEP_SCAN_FINDINGS.md` (new). Summary here;
details there.

**Environment note:** done in a Linux sandbox with no Windows/MSVC, no camera, and no network path
to Julia's official binaries (only source tarballs are reachable from it — building from source
was not practical in one session). So: Rust, Python, and TypeScript were fixed and verified by
actually building/running/testing them (a modern Rust toolchain was installed first — the
system-default one was 2023-era and could not even resolve current crate versions). C++ was
verified for real too, just differently: it turns out `CMakeLists.txt` already has a portable
Linux path (`BlindAssistant_Headless` + the `blind_vision` pybind11 module used by
`manager.c_vision` in Python) alongside the Windows one, so the actual engine — not a
cross-compile guess — was built with real OpenCV, exercised through 150+ synthetic frames with no
crash, and the tracker fixes below were confirmed against real numbers from
`VerifyPipeline::RunComprehensiveQA()`, not just read. Julia could not be executed at all; those
fixes are correct by careful hand-verification against the real function signatures, not by
running `julia bridge.jl` — that's flagged explicitly below and needs a real run to confirm.

**The most important individual finding:** `bridges/lidar_bridge.py` and `bridges/eeg_bridge.py`
reported themselves connected and fed randomly-generated data straight into the real hazard and
audio-suppression pipelines, unconditionally, with no real device behind either — meaning anyone
without that exact hardware (i.e. everyone right now) could get phantom "LiDAR Obstacle ahead"
warnings and random suppression of real hazard audio, sourced from nothing but `random.uniform()`.
Neither bridge had any real serial/device handshake to begin with. Both are now gated behind
`DEMO_MODE`, the same flag `vision.py` already uses for the identical class of problem (BUG-6).

**Other things worth knowing before you read the old sections below, because they change what's
still true:**
- The `--verify` tracker-precision gate mentioned in §2's old table is no longer failing for the
  reason stated there. It now has `Safety::MIN_HITS_TO_CONFIRM` (a track needs a second matching
  frame before being reported, not just its spawn frame) — a real, standard, verified improvement,
  but honestly it only moved precision from 50.00% to 51.03%. Traced by hand why: the test's
  injected noise reappears every 5 frames and drifts predictably enough to keep re-matching its
  own Kalman prediction, so it clears any min-hits bar the same way a real object would. This is a
  genuinely harder problem than a constant — min-hits filters one-off spurious detections, not
  recurring/patterned clutter. Still exits 1. Still should — see
  `VerifyPipeline.cpp`'s own updated output for the honest reason why, and don't lower the 95% F1
  gate to close this out.
- The Doppler "reports the speed of sound" symptom in the old table below is fixed for the case
  described (verified with synthetic audio, not just read) — but re-testing it surfaced a second,
  different problem in the same function: the 1024-sample analysis window is too short to resolve
  any realistic vehicle speed at all (FFT resolution vs. the physically-valid search band works out
  to ~2 bins total). Also fixed, also verified empirically. See `audio.py`'s
  `doppler_shift_velocity_modeling` docstring.
- `camera_intrinsics.yml` and `tools/latency.py auto` are unchanged — still need a real camera and
  a real phone, which this sandbox doesn't have. Not attempted, not claimed fixed.
- Acoustic SLAM ("wall at 0.01 m" from desk noise) was already correctly handled before this pass —
  `acoustic_slam_mapping()` is unit-tested but its one call site is deliberately disabled with an
  honest comment (no real pulse-emission hardware exists to feed it a genuine reference), not
  actively producing wrong numbers. Confirmed still true; not touched.

---

## 1. What this is, in one paragraph

BlindAssistant is an assistive navigation system for blind and low-vision users. It is **five
processes in five languages** talking over local sockets — there is no single app to run. A C++
core does the vision (YOLO11s + Kalman tracking), a Python FastAPI service orchestrates everything,
Rust watches for faults and dispatches SOS, Julia does the physics (time-to-collision, crowd
navigation), and a React dashboard shows a caregiver what is happening. An Android phone can act as
the camera instead of a webcam, over USB.

---

## 2. Where the project stands right now

### Works, and has been verified by running it

| Thing | Evidence |
|---|---|
| All four native tiers **build** | Rust `cargo build --release` clean · Julia loads · `BlindAssistant.exe` builds · `blind_vision.pyd` builds and imports |
| Rust governance | `cargo test` 2/2 · `cargo clippy` clean · runs on :9000 · Python authenticates and heartbeats with 0 errors |
| Julia physics | `test_physics.jl` 8/8 · all **12 ZMQ request types answer** on :5555 |
| C++ vision | Loads YOLO11s and **detects real objects** (`laptop`, `tv`) in real phone frames. Also (2026-08-22, this sandbox's Linux path): `cmake` + real OpenCV 4.6 builds `BlindAssistant_Headless` and the `blind_vision` pybind11 module clean with zero warnings; 150 synthetic frames through the real `process_frame()` call with no crash; the shell-injection fix in `VoiceGuidance.cpp` was proven closed with an actual injection-attempt payload, not just read (see §1a). |
| Python orchestrator | 361 tests pass · runs on :8000 · full pipeline processes frames end to end. (2026-08-22: 344 pass / 19 skip in this sandbox — the 17-fewer are hardware-gated skips: no mic/camera/phone-bridge-repo here, not new failures.) |
| Android phone bridge | Real device streams 30 fps, 0 drops, live video reaches the dashboard socket |
| Dashboard | Serves on **:3000** (not :5173 — that note in CLAUDE.md is stale). (2026-08-22: `tsc -b`, `oxlint`, and `vite build` all clean.) |

### Does not work / not done

| Thing | Detail |
|---|---|
| `BlindAssistant.exe --verify` **exits 1** | Improved but still failing, honestly. `Safety::MIN_HITS_TO_CONFIRM` (2026-08-22) fixed the "one spurious detection becomes a confirmed track" mechanism, but only moved precision 50.00% → 51.03% — the test's clutter recurs and re-matches its own Kalman prediction often enough to clear any min-hits bar the same way a real object would. See §1a. Do not just lower the 95% F1 gate to make it green. |
| `tools/latency.py auto` never run | Needs the phone aimed at the laptop screen while the harness flashes it. Until then the only latency figures are the phone repo's `LATENCY.md`. |
| VLM / LLM features | LLaVA and Mistral weights (~5 GB) not downloaded. These degrade honestly and say so. |
| `camera_intrinsics.yml` | Missing, so the C++ core uses a generic 502.299 px focal length. Run `calibrate_camera.py` with a chessboard to fix. |
| Julia `warm_jit()` fixes unconfirmed by execution | 2026-08-22 fixed every call in `warm_jit()` to match the real function signatures (most were wrong — see §1a and `DEEP_SCAN_FINDINGS.md`), by hand, without a Julia install to run it against. Run `julia bridge.jl` and confirm the "[Julia ZMQ] JIT warm in ... ms" line prints with no "warmup incomplete" message before trusting this. |

---

## 3. How to run it

### One-time setup

```bash
# 1. Secrets. The system refuses to start without these — that is intentional (SEC-01).
cp .env.example .env
#    then set IPC_SECRET and DASHBOARD_API_KEY to random strings, e.g. openssl rand -hex 24
#    and set OPENCV_DLL_DIR to <repo>/opencv/build/x64/vc16/bin

# 2. Dashboard needs the same key, or it silently shows nothing
echo "VITE_DASHBOARD_API_KEY=<same value as DASHBOARD_API_KEY>" > ui_dashboard/.env

# 3. Models
python download_models.py        # Haar + YOLO. Exports ONNX at 416 — do not change to 640.

# 4. OpenCV 4.12 Windows SDK, extracted so this path exists:
#    opencv/build/x64/vc16/lib/opencv_world4120.lib
#    https://github.com/opencv/opencv/releases/download/4.12.0/opencv-4.12.0-windows.exe
```

### Build the native tiers

```bash
msbuild BlindAssistant.sln /p:Configuration=Release /p:Platform=x64   # C++ exe
build_ext.bat                                                        # blind_vision.pyd
cd rust_governance && cargo build --release
```

`build_ext.bat` needs the MSVC environment — run it from a Developer prompt, or call
`vcvars64.bat` first, otherwise `cl.exe` is not on PATH.

### Boot order matters — Rust must be up before Python

```bash
cd rust_governance && cargo run --release          # :9000
cd julia_engine    && julia bridge.jl              # :5555  (takes ~20 s to warm up)
cd python_engine   && py -3 -m uvicorn main:app --host 127.0.0.1 --port 8000
cd ui_dashboard    && npm run dev                  # :3000
```

`Boot-System.bat` exists but is **stale**: it hardcodes a Julia path that will not match your
install, uses `uv` (not installed here), and its C++ step is commented out.

### Using the phone as the camera

```bash
py -3 tools/phone_preflight.py --install     # checks adb, installs the APK, sets up the forward
# the prebuilt APK ships in mobile_app/ — see mobile_app/README.md for compatibility
# start capture in the app; the banner must read REAL INTRINSICS (green)
cd python_engine && py -3 bridges/phone_bridge_process.py --port 9100
# set VISION_SOURCE=phone_bridge in .env, then restart the orchestrator
```

**Use `adb forward tcp:9100 tcp:9000`, not 9000:9000** — Rust owns :9000 on the laptop.

Record a session with `--record walk.bin`, then replay it forever with
`--replay walk.bin --realtime` and no phone attached. This is the single most useful thing you can
do; every change after that is testable without hardware.

---

## 4. What was fixed, and why it mattered

22 defects, BUG-49 to BUG-70. Grouped by what they have in common rather than listed flat, because
the pattern is more useful than the list.

### They announced success and then failed

- **BUG-63** — Windows asked for an NPU inference target that stock OpenCV rejects. The rejection
  happens inside `forward()`, not `setPreferableTarget()`, so the try/catch caught nothing. The log
  said *"Successfully loaded YOLO11s"*, the first frame threw, and the engine ran the weaker
  HOG/Haar path for the rest of the session. Now probed with a real forward pass at load.
- **BUG-64** — `download_models.py` exported the model at 640 px while the C++ code feeds 416 px.
  YOLO11 bakes a fixed reshape for the export size, so following the repo's own instructions
  produced a model the C++ core structurally could not run. Same silent fallback.
- **BUG-62** — the C++ Python extension could not find its OpenCV DLL, because Python 3.8+ ignores
  PATH for extension dependencies. The error was swallowed and logged as *"Vision engine offline"* —
  the identical message you get when the extension was never built at all.

### They were structurally unreachable

- **BUG-53** — the entire vision-source abstraction was never started. Nothing called `select()`,
  `start()` or `read()` anywhere, so `VISION_SOURCE=phone_bridge` renamed a telemetry field and did
  nothing else. Every frame this system ever processed arrived over the WebSocket.
- **BUG-54** — the guard against running two cameras at once could never fire: it was called once,
  in a constructor, before anything had started.
- **BUG-60/61** — the C++ QA suite's safety gate passed by **running zero assertions**. The
  simulated pedestrian never got close enough to enter the danger zone (it stopped 0.385 m short,
  by arithmetic), and the probe written to prove the failure path worked incremented the very
  counter the pass criterion required to be zero. It printed "ALL SAFETY CONSTRAINTS PASSED".

### Timing and clocks

- **BUG-49** — frame age was computed by subtracting the phone's clock from the laptop's clock. Two
  unrelated epochs. The result was either clamped to zero (disabling the forward-prediction that
  corrects for latency) or hours wrong. Never approximately right, and never said so.
- **BUG-59** — Julia's first request took 224 ms against Python's 150 ms budget, so **the first
  hazard of every session got no physics** — and a timeout there looks exactly like Julia not
  running. Now warmed at startup: 91 ms.

### Transport

- **BUG-50/51/52** — ZMQ specifics that no unit test can see: `CONFLATE` silently drops multipart
  messages (so the frame lane delivered nothing, with all counters reading zero); subscriptions are
  *prefix* matches so `frame` also caught `framemeta` and the metadata displaced the image; and a
  session header published once is lost to the slow-joiner problem.
- **BUG-69** — ZMQ sockets were created on a worker thread and polled from the event loop. Sockets
  have thread affinity; it does not raise, it just never delivers. This is why the live feed showed
  nothing at first.
- **BUG-66** — the Rust governance link had **no reconnect**. One drop ended governance permanently
  while logging an error every 2 seconds forever (220 times in one run, 24,000 log lines).

### Data shape and config

- **BUG-56/57/58** — the phone's session header uses `session.id` and `active_array_size`, not the
  names the spec prose implies. Session identity read as `None` for every real session. The array
  fallback would have applied a 6.4× wrong focal length on a device that omits output intrinsics.
- **BUG-65** — `.env.example` ships `CHROMA_DB_PATH=` empty, and an empty variable is *present*, so
  `os.environ.get(key, default)` returns `""` instead of the default. Database failed to open.
- **BUG-68** — the C++ core returns `velocity` as a 3-tuple; the cognitive-load monitor called
  `float()` on it. TypeError on **every frame with a real detection**, degrading the whole pipeline
  to *"stop and rely on your white cane"*. It had never fired because the C++ tier had never loaded.
- **BUG-70** — the audio loop broadcast a spectrogram 43 times a second on the same socket as the
  video feed, and printed the same two sentences ~24,000 times in ten minutes.

---

## 5. What to do next

In the order I would do it.

1. **Commit and push regularly.** This session accumulated 22 fixes before anything was committed.
2. **Decide the `KalmanTracker` min-hits question.** It is the only thing keeping the C++ QA suite
   red, and it is a real safety trade-off, not a bug to squash quietly.
3. **Run `tools/latency.py auto --samples 200`** on the real hardware. Every latency number quoted
   anywhere in this project currently comes from the phone repo's measurements, not from this build.
4. **Fix or remove the audio DSP.** It reports the speed of sound as a moving object. Right now it
   is noise wearing the costume of a feature.
5. **Record a `walk.bin` outdoors** and replay it. Everything so far has been tested on a desk
   indoors, where GPS accuracy is 100 m and the only objects are a laptop and a TV.
6. **`camera_intrinsics.yml`** — without it the C++ core guesses a focal length, and every distance
   depends on it.

---

## 6. Things that will waste your time

- **The C++ core has two independent copies.** `BlindAssistant.exe` and `blind_vision.pyd` compile
  the same sources separately. Rebuilding one does not rebuild the other — I shipped a fix to one
  and not the other in this very session.
- **A green test suite proves less than you think here.** BUG-60 was a safety gate that passed by
  never running. When you add a test, reintroduce the bug once and confirm it fails.
- **Two vision paths blur faces differently.** The in-process one always blurs; the standalone exe
  only blurs in privacy mode. Known, tracked as TRD debt #7.
- **`scan_features.py` proves a comment exists, not that a feature works.** `features.json` and the
  dashboard's honesty banner are built from grepping `# Feature N:` comments.
- **`.env.example` ships `IPC_SECRET=default_secret` on purpose** so the system fails loudly rather
  than running insecurely.

---

## 7. Where the documents are

| File | What it is |
|---|---|
| `docs/progress.md` | This file — start here |
| `CLAUDE.md` | Architecture map and the full gotcha list. Kept at the repo root by convention |
| `README.md` | Project overview. Overstates what is built; trust `CLAUDE.md` and source first |
| `docs/01_HACKATHON_STRATEGY.md` | The 48-defect register from earlier audits |
| `docs/03_TRD.md` | Engineering-level trace of those defects |
| `docs/implementation_plan.md` | Long-form execution log, newest entries at the bottom |
| `docs/master_feature_blueprint.md` | The 135-feature list the `# Feature N:` comments map to |
| `SETUP_GUIDE_1.md` (repo root) | **The** setup guide. `docs/SETUP_GUIDE.md` was an older, diverged copy of it and was deleted 2026-08-30. |
| `mobile_app/README.md` | The Android app: compatibility, install, and what varies by handset |

Trust order when they disagree: **source > `CLAUDE.md` > `docs/` > `README.md`**.
