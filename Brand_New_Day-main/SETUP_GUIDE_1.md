# Setup & Run Guide — Windows

**This is the only setup guide in this repo.** `docs/SETUP_GUIDE.md` was an older, diverged copy of
this same file and has been deleted rather than left to contradict it.

**Updated 2026-08-30, after the audio/video/latency/motion pass.** Changes that affect what you
type, all detailed below:

- **`AUDIO_OUTPUT_TARGET` now defaults to `both`, not `laptop`** (§2, §11.2). That old default was
  the entire "there is no sound on the phone" problem: the phone channel was fully implemented on
  both sides and simply never invoked.
- **The guidance-audio `adb forward` is now automatic** (§8, §11.2). `Boot-System.bat` and
  `tools/phone_preflight.py` set up `tcp:9101 → tcp:9001` themselves. You no longer run it by hand,
  and its absence was the second cause of the same silence.
- **New diagnostic: `tools/audio_loopback_check.py`** (§11.6) sends a real tone through the real
  wire format. It replaces the one-liner that used to live in §11.6.
- **New env vars** for video quality and the latency budget (§2).
- **Motion sensing (walking/stopping/standing/sitting) now exists** (§11.7). It did not before.
- **Test counts moved**: 458 Python tests, all passing (§9).
- **Read `docs/LATENCY_BUDGET.md` before quoting any latency figure.** The <50 ms end-to-end
  requirement is not met and cannot be met by laptop-side code.

Per-feature status of all 135 blueprint items: `docs/FEATURE_VERIFICATION_REPORT.md`.

**This guide was executed end to end on 2026-08-30** — Rust, Julia, the orchestrator and the
dashboard were all booted by following it, on Windows, with no phone and no C++ build. Three
defects surfaced that reading the code had not, and all three are fixed: see §9's `-u` note,
and LOG-01/LOG-02/MOTION-04 in `CLAUDE.md`. What could NOT be exercised, and remains unverified
by anyone: the phone (no device/adb here) and the C++ vision core (not built here).

**Previously updated 2026-08-22, after the deep-scan pass** (`docs/DEEP_SCAN_FINDINGS.md`) — that
pass fixed the dashboard port, stale test counts, and the fact that neither "boot everything"
script actually built or launched the real standalone C++ vision executable. Both
are called out and fixed below.

Everything here is checked against your actual source files, not assumed. Where I couldn't verify
something myself (this was written from a Linux sandbox with no Windows, no camera, no Julia
install — see `DEEP_SCAN_FINDINGS.md` for exactly what that means per subsystem), it says so.

---

## 0. The shape of this system, in 30 seconds

Five separate OS processes, five different languages, talking over local sockets — there's no
single "run" button:

| # | Process | Language | Port | Job |
|---|---|---|---|---|
| 1 | Governance daemon | Rust | :9000 (TCP) | Watches heartbeats, fires SOS/throttle, kills the run if unsafe |
| 2 | Physics engine | Julia | :5555 (ZMQ) | Time-to-collision, crowd navigation, slipperiness |
| 3 | Orchestrator | Python (FastAPI) | :8000 | Everything else — agents, RAG, routing, the REST API |
| 4 | Vision core | C++ | n/a (talks to Rust/Julia directly) | 120fps YOLO detection + tracking, SAPI voice |
| 5 | Caregiver dashboard | React/TypeScript | :3000 | Live telemetry, not :5173 — that number is stale everywhere else it appears |

**Boot order matters**: Rust first, then Julia (it needs ~20s to JIT-warm before it's fast), then
Python, then the dashboard. The C++ vision core can start any time after Rust/Julia are up — start
it last so its first heartbeat has something to talk to.

---

## Quick start (fresh clone)

```powershell
Setup-Dependencies.bat     # checks toolchains, installs deps, downloads the ~9 GB of models
notepad .env               # set IPC_SECRET and DASHBOARD_API_KEY to real values - both are fatal if not
Boot-System.bat            # starts everything, in the right order
```

`Setup-Dependencies.bat` is safe to re-run: every step checks before it acts, so a second run is
a health check rather than a reinstall, and it never overwrites a `.env` you have edited. It does
not install the toolchains themselves — it tells you which are missing and where to get them.

Then:

| | |
|---|---|
| Caregiver dashboard | `http://localhost:3000` |
| Guardian admin panel | `http://<this-machine's-LAN-IP>:8000/admin` |
| Guardian admin app | `admin_app/` — `flutter build apk --release`, or `flutter run -d chrome` |
| No phone to hand? | `python tools/fake_gps_publisher.py` |
| See what the detector sees | `python tools/detection_viewer.py` |

**Only one orchestrator at a time.** A second one binds nothing, boots for ~30 seconds anyway, and
then dies on `WinError 10048` — which reads as a crash but is not. `Boot-System.bat` now refuses
to start if `:8000` is taken (BOOT-07).

---

## 1. Install toolchains

| Tool | Get it | Why |
|---|---|---|
| **Visual Studio Build Tools** (or full VS) | [visualstudio.microsoft.com](https://visualstudio.microsoft.com/downloads/) → **"Desktop development with C++"** workload | Compiles both the C++ vision core and its Python bridge |
| **OpenCV for Windows — the SDK**, not `pip install opencv-python` | [opencv.org/releases](https://opencv.org/releases/) → Windows package → extract (e.g. to `C:\opencv`) | `opencv-python` only ships Python bindings — no `.lib`/headers for the C++ build to link against |
| **Rust**, via rustup | [rustup.rs](https://rustup.rs) | Governance daemon. Get a current stable toolchain, not whatever your OS package manager ships — an old one can fail to even resolve current crate versions (this bit the sandboxed verification pass hard; see `DEEP_SCAN_FINDINGS.md`) |
| **Julia** | [julialang.org/downloads](https://julialang.org/downloads/) (or the `Julia.appinstaller` in the repo root, if present) | Physics engine |
| **Node.js LTS** | [nodejs.org](https://nodejs.org) | Dashboard |
| **Python 3.11+** | [python.org](https://python.org) | Everything else |
| **uv** | [docs.astral.sh/uv](https://docs.astral.sh/uv/) | This repo's Python venv is uv-managed; `Boot-System.bat` calls `uv run`. pip works as a fallback |
| **Flutter** *(optional)* | [docs.flutter.dev](https://docs.flutter.dev/get-started/install/windows) | Only for the guardian admin app in `admin_app/`. The engine runs without it |
| **NVIDIA driver + an NVIDIA GPU** *(optional)* | already installed if you have the card | `VISION_BACKEND=gpu`. No CUDA *toolkit* needed — the wheels ship their own runtime. Without a GPU the C++ core is CPU-only and collapses to 1-6 fps on a moving camera (§2b) |

---

## 2. Configure environment

```powershell
copy .env.example .env
```

Two values are **required** — the app fatally refuses to start without them, on purpose (a real
safety fix, not a bug):
- `IPC_SECRET=` — any long random string (`openssl rand -hex 32`, or a password generator)
- `DASHBOARD_API_KEY=` — same idea, a different long random string

Also create `ui_dashboard\.env` with:
```
VITE_DASHBOARD_API_KEY=<the exact same value you put in DASHBOARD_API_KEY above>
```
The dashboard sends this as a websocket query param and a REST bearer token — it must match
exactly or every request gets rejected.

**One flag worth understanding before you flip it — `DEMO_MODE`.** As of this pass it controls
more than it used to:
- Mock VLM responses for currency/medication verification (unchanged)
- **New**: simulated readings for the LiDAR and EEG hardware bridges. Neither bridge has any real
  hardware integration behind it at all — before this pass they reported themselves "connected"
  unconditionally and fed randomly-generated data straight into the real hazard-alert and
  audio-suppression pipelines regardless of this flag. That's fixed: both now sit idle unless
  `DEMO_MODE=true`. Leave it `false` for real use; only set it `true` for a controlled demo, and
  never on a device a blind user is actually relying on.

Everything else in `.env` (Twilio, Google API key, face recognition) is optional — leave blank and
those features degrade to a logged "mock"/"offline" state instead of failing.

### Audio routing — the one default that changed

```ini
AUDIO_OUTPUT_TARGET=both        # laptop | phone | both
```

**This defaulted to `laptop` until 2026-08-30, and that was the whole "no sound on the phone"
report.** Not a broken pipeline — an unreached one. Both halves of the phone audio channel were
written, tested and shipped, and nothing ever invoked them because the default said not to.

It is now `both`, and `both` rather than `phone` is deliberate. The Kotlin/Android half is no
longer unproven — it was built, installed and verified on a real device on 2026-09-01 (§11.2) —
but that verification is a statement about one build on one phone on one day. What actually
caused the silence was a **stale APK**: the audio classes were in the source and absent from the
installed app, and every laptop-side check still said the link was healthy. With `both`, a stale
build, an unplugged phone or an app that is not capturing all degrade to the laptop still
speaking instead of to silence.

Set `phone` once you have confirmed audio on the real device with §11.6, to stop the laptop
echoing.

### The rest of the new settings

> **Put comments on their own line, never after a value.** `python-dotenv` keeps
> everything after the `=`, so `ROUTINE_RECONFIRM_S=0  # never repeat` becomes the
> string `'0  # never repeat'`. `env_config.py` now strips these and falls back to the
> default with a `[CONFIG]` warning rather than crashing, but a value that silently
> reverts to its default is still not the value you thought you set. A blank value
> (`LLAMA_THREADS=`) correctly means "use the default".


```ini
# Wireless guidance audio only. Leave unset for the USB/adb path this guide covers.
# In wireless mode the phone binds all interfaces and there is no adb forward at all, so the
# port is the PHONE's 9001, not the laptop-local 9101.
# PHONE_AUDIO_HOST=192.168.1.42
# PHONE_AUDIO_PORT=9001

# --- Video quality ---
JPEG_QUALITY=92            # orchestrator-side encode. Every imencode used to omit this and
                           # silently inherit OpenCV's default, so nothing declared a target.
JPEG_REENCODE_QUALITY=95   # the C++ re-encode, deliberately ABOVE the phone's capture quality
                           # of 85 — see the note below.
CAPTURE_WIDTH=1280         # LOCAL WEBCAM ONLY. The phone's resolution comes from the app's
CAPTURE_HEIGHT=720         # CaptureConfig (still 640x480); see §11.8.

# --- Latency ---
LAP_BUDGET_MS=50           # laptop COMPUTE budget, NOT glass-to-glass. See §11.8.

# --- Detector backend (2026-09-01) ---
VISION_BACKEND=gpu         # auto | gpu | cpp. See §2b. `auto` uses the C++ core, which is
                           # CPU-only here and collapses to 1-6 fps on a moving camera.
YOLO_CONF_THRESHOLD=0.50   # lower (0.35) to surface close/partial objects; more false positives

# --- Speech (2026-09-01) ---
SPEECH_RATE_WPM=150        # pyttsx3 default is 200, which is too fast to parse as an instruction
ROUTINE_RECONFIRM_S=0      # 0 = never repeat routine "all clear" guidance. Hazards (urgency>=3)
                           # still reconfirm every 8 s regardless of this.
SPEECH_MAX_FRAME_AGE_MS=600  # don't speak about a frame older than this; critical alerts exempt
LLAMA_THREADS=             # blank = half your physical cores, so a consensus vote cannot starve
                           # the frame pipeline

# --- Wireless sensor link (unchanged) ---
WIRELESS_SHARED_SECRET=    # only for a phone in wireless mode; blank for the wired setup here
```

> **Why the re-encode quality is *higher* than the capture quality.** The phone encodes JPEG at
> quality 85; the orchestrator decodes it, the C++ engine draws boxes on it, and re-encodes.
> Re-encoding an already-lossy image at the *same* number compounds the loss on every pass — the
> first encoder's quantisation artefacts become signal the second must spend bits preserving.
> That is where the visible 8×8 blocking on the dashboard came from. Bytes are cheap on a
> loopback hop; a second generation of loss is not.

---

## 2b. The detector backend, and what it can and cannot see

**Read this before concluding the system is broken.** Two things surprise everyone here.

### Which detector you get

| `VISION_BACKEND` | what runs | measured live, phone attached |
|---|---|---|
| `auto` / `cpp` | the C++ `HybridVisionEngine` | **1.4 - 5.8 fps**, frame age up to 17 s |
| `gpu` | `python_engine/gpu_detector.py` on CUDA | **26 - 29 fps**, frame age 90-98 ms |

The C++ core is not slow because C++ is slow. It is Feature 23, *foveated* inference: it runs
YOLO once **per MOG2 motion contour**. Against a tripod that is a clever optimisation. Against a
head-mounted phone, where the whole frame is apparent motion, the contour count explodes and one
frame costs dozens of CPU inferences. It also cannot use the GPU on this machine at all — the pip
`opencv-python` wheel is built without CUDA (`cv2.cuda.getCudaEnabledDeviceCount()` returns 0), so
its `DNN_BACKEND_CUDA` branch is unreachable no matter how it is configured.

`VISION_BACKEND=gpu` runs one whole-frame inference (9.7 ms on an RTX 3050) regardless of motion.
The trade: it does **not** reproduce MOG2, the HOG/Haar sweep, the Kalman filter or the occupancy
grid. It needs the GPU wheels in `python_engine/requirements.txt` — note the sharp version
coupling documented there, and that ONNX Runtime **falls back to CPU silently** on a mismatch,
which is why the detector proves the GPU with a probe inference and prints which one it got.

### What the model can actually name

`yolo11s.onnx` is trained on **COCO's 80 classes**, and that list was assembled for photo
captioning, not for mobility. Of 28 common navigation hazards, COCO contains **none**:

> wall, door, doorway, stairs, step, kerb, pole, lamppost, signpost, pothole, branch, overhang,
> glass door, ledge, drop-off, gate, fence, escalator, handrail, puddle, barrier, bollard, ...

What it *can* name indoors: `person, chair, couch, bench, bed, dining table, potted plant, tv,
sink, refrigerator, oven, microwave, toilet`. Outdoors it is good at `person, car, bus, truck,
motorcycle, bicycle, dog, traffic light, stop sign`.

So "it doesn't see the wall / door / step in front of me" is **not a bug and no amount of
threshold tuning will fix it** — which is why `depth_estimator.py` exists (see below). It — the model has no such class. Detecting unnamed obstacles needs a
class-agnostic signal: monocular depth estimation, or the MOG2/HOG generic-obstacle path the C++
core has. Treat the current detector as "names the things it knows about", and keep the white
cane as the primary near-field sense, which is what the spoken guidance already tells the user.

### Near obstacles COCO cannot name — the depth pass

`python_engine/depth_estimator.py` runs Depth Anything V2 Small on the GPU (~11 ms at 252x252,
every `DEPTH_EVERY_N` frames) and reports **class-agnostic** obstacles as ordinary detections
labelled `obstacle`, so the spoken warning, the Julia dispatch and the box overlay consume them
with no special casing.

It emits **relative** depth unless something in frame supplies scale. When YOLO has detected an
object whose distance came from real camera intrinsics, that fixes the scale and you get metres;
otherwise the detection carries `depth_m: None` and `depth_is_relative: True` rather than a
fabricated number. Tune with:

```ini
DEPTH_NEAR_RATIO=1.35      # raise to quieten false positives, lower to catch more
DEPTH_EVERY_N=2            # raise if you need the frame budget back
ENABLE_DEPTH_OBSTACLES=0   # turn the whole pass off
```

Get the model with `python download_models.py` (it is step 6 of 6, ~94 MB).

### Seeing what the detector sees

```bash
uv run python tools/detection_viewer.py            # boxes, distances, hazard colours
uv run python tools/detection_viewer.py --conf 0.35  # catch more close/partial objects
uv run python tools/detection_viewer.py --no-detect  # plain feed, zero GPU cost
```

Independent of the orchestrator, so it works while the orchestrator is down. A `!` after a
distance means it was computed from the fallback focal length rather than the phone's real
intrinsics — those numbers are not measurements. `Boot-System.bat` starts it when
`SHOW_DETECTION_VIEWER=1`.


---

## 2c. The guardian admin panel

A read-only live-location view for a sighted guardian, on a phone or a desktop browser.

```
http://<this-laptop's-LAN-IP>:8000/admin
```

Find the IP with `ipconfig` (the Wi-Fi adapter's IPv4 address). The phone must be on the same
network. It asks once for `DASHBOARD_API_KEY` from your `.env` and keeps it in that browser.

No build step and no extra process — it is static files served by the orchestrator itself, so it
is live whenever `run_server.py` is. It shows the assisted user's position with its reported
accuracy circle, a breadcrumb trail, fix age, speed and heading, and raises a banner when the
governance tier dispatches an emergency.

**Read the fix age before the dot.** A phone GNSS fix is 3-5 m at best and much worse indoors —
the recording used to test this reported 100 m accuracy. The age counts from the last time the
coordinates actually *changed*, so a phone that has stopped producing fixes shows an age that
climbs even while the link stays green. Past 30 seconds the marker dims: it is then a record of
where the person was, not where they are.

The panel is deliberately read-only. It cannot command the engine.


---

## 3. Point the C++ build at OpenCV

Set as real Windows environment variables (System Properties → Environment Variables, or `setx` in
an **admin** terminal so they persist), pointing at wherever you extracted OpenCV:

```
OPENCV_INCLUDE_DIR = C:\opencv\build\include
OPENCV_LIB_DIR      = C:\opencv\build\x64\vc16\lib
OPENCV_DLL_DIR      = C:\opencv\build\x64\vc16\bin
```

Adjust `vc16` to whatever's actually in `C:\opencv\build\x64\` on your machine (`vc16`, `vc17`,
etc. — check the folder). `OPENCV_DLL_DIR` is also read at runtime by the Python side to locate the
OpenCV DLLs, not just at build time — this is the same variable name already in `.env.example`, so
setting it as a real environment variable (not just inside `.env`) covers both.

---

## 4. Install per-language dependencies

**Python** — a virtual environment is strongly recommended so this doesn't collide with anything
else on your machine:
```powershell
cd python_engine
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
```
That's the minimum install — enough for the core loop (detection → alert → governance) with no
GPU/LLM weight. For VLM currency/medication verification, live mic input, and the model-download
script below, add the optional layer too:
```powershell
pip install -r requirements-optional.txt
```
(`ultralytics`, `pyaudio`, and `llama-cpp-python` all live in that second file specifically so a
lean install doesn't pull ~3GB of ML dependencies it doesn't need — `requirements.txt`'s own header
comment explains exactly what degrades gracefully without each one.) `pybind11` doesn't need a
manual install — the build step in §6 installs it automatically if missing.

> **The CUDA wheel versions in `requirements.txt` are pinned, and the pins are not cosmetic.**
> `onnxruntime-gpu` 1.29 links CUDA **13** DLLs that the `nvidia-*-cu12` wheels do not provide,
> and cuDNN 9.25 fails ONNX Runtime 1.22's frontend with `CUDNN_BACKEND_API_FAILED`. On either
> mismatch **ORT falls back to CPU silently** while still reporting `CUDAExecutionProvider` from
> `get_providers()`. The verified combination is `onnxruntime-gpu==1.22.0` with
> `nvidia-cudnn-cu12==9.8.0.87`. You do **not** need a CUDA toolkit installed. The engine proves
> the GPU with a probe inference at startup and says which it got — check the boot log for
> `[GPU_VISION] YOLO11s on CUDAExecutionProvider`.

**Flutter** — only for the guardian admin app:
```powershell
cd ..dmin_app
flutter pub get
flutter test                    # 17 tests
flutter build apk --release     # -> buildpp\outputslutter-apkpp-release.apk
flutter build web --release     # -> build\web
```

**Node:**
```powershell
cd ..\ui_dashboard
npm install
```

**Julia** — `bridge.jl` itself needs two packages (confirmed by reading its `using` statements
directly); a third is only needed if you run the separate memory benchmark script:
```powershell
julia -e "using Pkg; Pkg.add([\"ZMQ\", \"JSON\"])"
julia -e "using Pkg; Pkg.add(\"BenchmarkTools\")"   # optional, only for benchmark_memory.jl
```

**Rust** fetches its own dependencies on first `cargo build` — nothing to do here manually.

**If `pip install` chokes on `pyaudio` or `llama-cpp-python`:** these two are the most likely to
need a prebuilt wheel rather than compiling from source on Windows. If it happens, the exact error
text usually points straight at a known fix (a specific wheel, or a version pin).

---

## 5. Get the models

```powershell
cd ..
python download_models.py
```
Downloads, in order: a small Haar cascade (~900KB), the YOLO11s detector (~18MB, auto-exported to
`.onnx` via `ultralytics`), then three large VLM/LLM weight files (~9GB total combined) for the
"ask questions about the scene" features.

**You don't need the last three for the core loop.** There's no flag to skip them — just watch the
console and hit **Ctrl+C** once the small ones are done. Re-running the script later resumes where
it left off; it skips anything already downloaded. Without them, those specific features degrade to
a logged "[OFFLINE — VLM model not loaded]" response rather than failing — verified during this
pass by actually running the C++ engine with no models present at all (see
`DEEP_SCAN_FINDINGS.md`, C++ §2): it fell back correctly and loudly, no crash, no silent wrong
answer.

---

## 6. Build the C++ side — two different things, pick based on what you want

This is the one place the two existing "just run this" scripts in the repo
(`compile_and_run.py`, `Boot-System.bat`) both fall short: **neither one builds or starts the
actual standalone vision executable.** They only build the Python-embedded module. These are two
genuinely different paths into the same underlying detection code:

- **Path A — the real 5-process architecture.** `BlindAssistant.exe`, a standalone Windows program
  with its own DirectShow webcam capture, its own SAPI voice output, and its own direct
  connections to Rust (:9000) and Julia (:5555). This is what "five processes" in §0 refers to, and
  what actually ships to a real user.
- **Path B — Python-mediated, simpler to get running first.** `blind_vision.pyd`, the same
  detection engine compiled as a Python extension module. `python_engine/physical_hardware_client.py`
  opens your webcam *from Python* and streams frames to `main.py`'s own `/ws/stream` endpoint,
  which calls into this module directly — no standalone C++ process at all, effectively four
  processes instead of five.

You can run either independently, or both (they don't conflict — path B doesn't touch Rust/Julia
directly, only path A does).

**Path B first, since it's the quicker way to see it work:**
```powershell
python compile_and_run.py
```
This compiles `blind_vision.pyd` (the step most likely to need troubleshooting — almost always a
Visual Studio or OpenCV path issue if it fails) and then boots Rust, Julia, Python, and the
dashboard, each in its own console window. **Ignore the "Dashboard available at :5173" line it
prints at the end** — that's stale in the script itself; the real port is :3000 (§0).

**Path A, for the real thing**, once you want it — open the **x64 Native Tools Command Prompt for
VS** (Start menu, search for it — this is a Developer prompt with the compiler on `PATH`, a plain
terminal won't have `msbuild`) and:
```
cd BlindAssistant
msbuild BlindAssistant.vcxproj /p:Configuration=Release /p:Platform=x64
```
The `.exe` lands in `BlindAssistant\x64\Release\`. Run it from a normal terminal after Rust and
Julia are already up (§0's boot order) — it connects out to both on startup.

---

## 7. (Optional but worth doing) Calibrate your camera

Without this, the vision core uses a generic 520px focal-length assumption, which is close enough
for most laptop webcams but not exact — it affects the accuracy of every distance/TTC estimate.
```powershell
cd python_engine
python calibrate_camera.py
```
Print a standard OpenCV chessboard pattern, hold it in view at a few different angles, and follow
the on-screen prompts. Produces `camera_intrinsics.yml`, which the C++ core picks up automatically
if present.

---

## 8. Boot order, spelled out (if you're not using `compile_and_run.py`/`Boot-System.bat`)

Four terminals, in this order, each left running:
```powershell
# 1
cd rust_governance
cargo run

# 2 — wait for Rust's "listener bound successfully" line first
cd julia_engine
julia bridge.jl
# wait for a line like "[Julia ZMQ] JIT warm in ... ms" before moving on —
# see the note in section 9 about confirming this actually prints

# 3
cd python_engine
venv\Scripts\activate
python -u -m uvicorn main:app --host 0.0.0.0 --port 8000
# NOTE the -u. See section 9 -- without it, redirecting this process's output to a file hides
# the startup diagnostics (including whether the phone audio link came up) behind an 8 KB
# stdout buffer.

# 4
cd ui_dashboard
npm run dev
```
Then, separately, whichever camera path you built in §6 (`BlindAssistant.exe`, or
`python physical_hardware_client.py` for path B).

**Optional 5th piece, feature-request addition — voice commands from the phone's own mic:**
```powershell
# 5 (optional) — needs the phone bridge (path B) already running; see §11.3
cd python_engine
python mic_listener.py
# or, to test without a phone connected:
python mic_listener.py --local-mic
```

**Both `adb forward` mappings are now set up for you** by `Boot-System.bat` and by
`python tools/phone_preflight.py`. If you are booting by hand, run them yourself — the second one
is the one everybody forgets, and its absence is silent:

```powershell
adb forward tcp:9100 tcp:9000   # phone -> laptop: the eight sensor streams
adb forward tcp:9101 tcp:9001   # laptop -> phone: GUIDANCE AUDIO
```

They are separate mappings in opposite directions. The sensor forward does nothing for audio.
And note the phone binds `:9001` only **while a capture session is running**, not merely while the
app is open — a refused connection here almost always means capture has not been started in the
app yet.

If you'd rather use the bundled scripts: `Boot-System.bat` does this same boot (now 6 steps,
including the mic listener above as an optional `[4b]`) using `uv run` for the Python step —
install [uv](https://docs.astral.sh/uv/) first, or swap that line for the `uvicorn` command above
if you'd rather stick with the plain venv from §4. Either way, it doesn't start the C++ vision
core (§6, path A) — that's commented out in the script itself. Start it yourself, separately, if
you want the real 5-process setup.

---

## 9. Verify each piece independently

```powershell
# Python backend
cd python_engine && python -m pytest -q
# -> 458 passed, 1 skipped as of 2026-08-30, with slab installed and the phone-bridge
#    companion repo a sibling directory (or PHONE_BRIDGE_REPO set). Run standalone without
#    those and more tests skip, for the reason named in each skip message (missing companion
#    repo, no live server, or models/yolo11s.onnx not downloaded -- run download_models.py).
#    None of them are failures either way.
#
#    If you see 10 failures in tests/test_hrtf_spatialization.py, `slab` is not installed.
#    That is an environment gap, not a code defect -- it is already pinned in requirements.txt.
#    `pip install slab` fixes it. See §11.5.

# The 135-feature verification matrix (new 2026-08-30)
python -m pytest tests/test_feature_matrix.py -s -k report
# -> prints every blueprint feature with its status, verification level and tier.
#    23 assertions fail the build if any claim in docs/feature_matrix.json cites a file that
#    doesn't exist, names a test that won't collect, or asserts a dishonest combination.

# Rust governance
cd rust_governance && cargo test
# -> 2 passed

# C++ tracker/safety self-test
cd BlindAssistant\x64\Release
BlindAssistant.exe --verify
# -> will print real numbers and then exit 1 -- this is EXPECTED, not a broken build.
#    Tracking precision is genuinely 51%, not 95%+, and the tool says so honestly rather
#    than pretending. Full explanation of exactly why in DEEP_SCAN_FINDINGS.md (C++ #3) --
#    short version: a track needs to survive a second matching frame before it's trusted,
#    which filters one-off false detections but not recurring/patterned clutter.

# Julia link specifically (needs bridge.jl already running in its own window)
python test_ipc_smoke.py
# -> "IPC Boundary: HEALTHY" if Julia's reachable
```

If a piece fails in isolation, you know exactly where to look instead of guessing across five
processes at once.

### Redirecting output? Use `python -u` and expect Julia to be quiet for a minute

Two buffering traps, both found by actually booting this on Windows, both of which look exactly
like a broken process:

- **Python block-buffers stdout when it is redirected to a file.** `python -m uvicorn ... > log`
  shows the early startup prints (they fill the 8 KB buffer and flush) and then appears to stop —
  the `[TTS] Phone guidance-audio link UP/DOWN` probe, the HRTF load line and
  `[Rust Heartbeat] AUTH sent` all sit in the buffer indefinitely. Nothing is wrong; you just
  cannot see it. Use `python -u`. `Boot-System.bat` gives Python its own console, so this only
  bites a hand-rolled redirect like the one in §8.
- **Julia's bridge takes 60-90 s to say anything** on a cold start, because it JIT-compiles the
  physics, the JSON round trip and a real ZMQ socket round trip *before* binding `:5555`. An empty
  `logs/julia.log` for the first minute is normal. `netstat -an | findstr 5555` tells you whether
  it is up before the log does.

`bridge.jl` itself no longer has this problem (LOG-01 — it now flushes after every line; it
previously never flushed at all, so `logs/julia.log` stayed 0 bytes for the entire run and the
dashboard's Julia pane was permanently empty on a perfectly healthy bridge).

**Julia's warmup line is now confirmed to print**, which an earlier pass could not verify:

```
[Julia ZMQ] JIT warm in 279.0 ms. First real request now answers well inside Python's 150 ms budget.
[Julia ZMQ] Physics Bridge Active on port 5555. Awaiting connections...
```

If you see `JIT warmup incomplete` instead, that is the first place to look.

### What a healthy boot with no phone and no C++ build looks like

Measured on this machine, following this guide:

| Check | Result |
|---|---|
| `python test_ipc_smoke.py` | `IPC Boundary: HEALTHY`, reply in **9.57 ms** |
| Rust `:9000` + Julia `:5555` | both LISTENING |
| `/api/audio/status` | `connected: false`, with a diagnosis naming all three possible causes |
| Rust poll | `Motion state: no accelerometer reading received yet — energy management stays awake.` |
| Dashboard log stream | all five sources present (rust, python, julia, phone_bridge, mic_listener) |

These are all **correct** for a laptop-only boot, not failures:

```
Vision engine offline! C++ core unavailable: NameError: name 'blind_vision' is not defined
[COGNITIVE_VISION] VLM not loaded. Operating in OFFLINE.
[RAG] WARNING: No LLM available
Vision source 'phone_bridge' has produced no frame for 5 s (stalled=False).
[TTS] *** Phone guidance-audio link DOWN at 127.0.0.1:9101 ***
```

The last one is the honest report of "no phone attached", and it prints the exact commands to fix
it. The `fps` and `latency` tiles stay blank rather than showing a number, because with no frames
arriving nothing has been measured — that is LATENCY-02 working, not a broken dashboard.

---

## 10. What "working" looks like

- Dashboard (**:3000**, not :5173) shows live thermal/confidence/battery numbers updating every
  couple of seconds
- Moving something in front of the camera triggers a spoken alert
- Covering the camera, or otherwise forcing a bad reading, visibly triggers a governance alert
  banner on the dashboard — that's Rust overriding Python, the most interesting thing this system
  does
- All the checks in §9 pass (or fail in the specific, expected way `--verify` does)

Come back with whatever breaks, and the exact error text — most of the likely failure points here
(the C++ build in particular) have a specific, known fix rather than needing to be debugged from
scratch.

---

## 11. Optional subsystems and this pass's additions

Verification status is called out honestly per item — some of this is tested, some genuinely is
not, for the reasons stated.

**One of these is no longer opt-in.** §11.2's phone audio now defaults to on (`both`), because
defaulting it off was the bug. Everything else here still defaults to the pre-existing behaviour
if you change nothing.

### 11.1 Wireless connectivity

The phone app's default (everything in §1-§10 above) is USB + `adb forward` — deliberately, for
both latency and security reasons the app's own README documents. Wireless is a real, separate
mode, not a replacement:

1. On the phone, wireless mode and a shared secret need to be set (currently no settings-screen UI
   for this — it's a `WirelessConfig.configure(...)` call in the Kotlin source; wiring an actual
   UI toggle is still open work).
2. On the laptop, point `--host` at the phone's real Wi-Fi IP instead of `127.0.0.1`, and pass the
   same secret:
   ```powershell
   python bridges\phone_bridge_process.py --host 192.168.1.XX --wireless-secret "your-shared-secret"
   ```
3. Wired mode (nothing set) is completely unaffected — no secret, no handshake, identical to §8.

**Verified:** the authentication handshake, on the Python side, against a real socket — correct
secret accepted, wrong secret rejected, wired mode confirmed to skip it entirely. **Not
verified:** the Kotlin/Android half of the handshake, or wireless mode at all on a real device —
no Android SDK anywhere in this pipeline's development.

### 11.2 Phone audio output — ON by default as of 2026-08-30

`AUDIO_OUTPUT_TARGET` sends generated speech to the phone alongside (`both`, the default) or
instead of (`phone`) this machine's own speakers.

The required `adb forward` is now run for you by `Boot-System.bat` and `tools/phone_preflight.py`:

```powershell
adb forward tcp:9101 tcp:9001
```

(`9101`, not `9001` — a different local port than the phone's own, same reason the phone-bridge
video port uses `9100` instead of `9000`: `rust_governance` already owns `9000`.)

**Four independent things had to be wrong for this to be silent, and all four were:**

| | Cause | Fixed by |
|---|---|---|
| 1 | `AUDIO_OUTPUT_TARGET` defaulted to `laptop` — the channel was never invoked | default is now `both` |
| 2 | Nothing ever ran `adb forward tcp:9101 tcp:9001` | now automatic (§8) |
| 3 | The non-English path exported **MP3**, which shells out to ffmpeg. No ffmpeg on this machine → the export raised → a bare `except` swallowed it into one log line → the phone got nothing | the phone always receives **WAV**, which pydub writes with no external binary and MediaPlayer decodes natively |
| 4 | A laptop playback failure could abort the utterance before the phone send | both outputs independently guarded |

The startup banner now tells you which state you are in:

```
[TTS] Phone guidance-audio link UP at 127.0.0.1:9101.
```

If it says `DOWN`, it prints the exact commands to fix it, and guidance keeps playing on the
laptop meanwhile — it starts reaching the phone automatically as soon as the link comes up.

**Verified:** the Python side, end-to-end, against a real socket standing in for the phone —
including via the actual `generate_speech()` entry point, not just in isolation. 16 tests in
`tests/test_phone_audio_pipeline.py` cover the routing default, the WAV container the phone
receives, the link-status reporting, and the independence of the two outputs.

**Now also verified — on hardware, 2026-09-01 (Galaxy S23 FE, SM-S711B):** the Kotlin
`AudioPlaybackServer`/`GuidanceAudioPlayer` half. Built with `flutter build apk --release`,
installed, and driven from the laptop by `tools/audio_loopback_check.py`. Phone logcat:

```
AudioPlaybackServer: accepted audio connection from /127.0.0.1:39629
MediaPlayer:         No video                       <- audio-only source prepared
GuidanceAudioPlayer: audio connection closed: null  <- after playing to completion
```

**What made this take so long is worth reading before you trust any green light here.** The
audio classes had existed in source for days, and the laptop reported the link UP the whole
time — but the APK actually *installed on the phone* was older than the source and contained no
copy of them:

```
Installed APK:  AudioPlaybackServer -> 0 matches,  GuidanceAudioPlayer -> 0 matches
                CameraCapture -> 10,               SensorCapture -> 10
```

Two lessons are now baked into the code. First: **source present is not code running** — after
touching anything under `blind app/`, rebuild and reinstall, or the phone keeps running the old
one. Second: `adb forward` accepts a connection on the laptop *before* checking that anything is
listening on the phone, then drops it — so `connect()` succeeding, and even `sendall()`
succeeding, proved nothing. `PhoneAudioClient` now requires the phone to **hold** the connection
open before reporting the link up (AUDIO-11), which is why the banner reads:

```
[TTS] Phone guidance-audio link UP at 127.0.0.1:9101 (phone held the connection open;
      audible playback is not proven from this end).
```

That wording is exact. The phone accepting and decoding a clip is verified from here; whether
the volume is up and a person heard it is not, and never can be. Do §11.6 with your ears.

The default stays `both` regardless, because the failure above was never in the Kotlin — it was
a stale build, and the next stale build is one skipped `flutter build apk` away. With `both`, a
phone that is stale, unplugged or not capturing degrades to the laptop still speaking rather
than to silence. Switch to `phone` when you want the laptop echo gone, not as a reward for a
passing check.

### 11.3 Voice commands from the phone's own microphone

`python mic_listener.py` (§8) now subscribes to the phone bridge's real audio stream instead of
this machine's own microphone — matching what `vision_source.py` always intended
(`ingest_audio`'s own comment: "the microphone consumer (mic_listener.py) owns audio"), which
wasn't actually true until this pass. Needs the phone bridge (§6 path B) already running; no new
`adb forward` — mic audio already rides the existing one from §8. `--local-mic` gets you the old
behaviour back for testing without a phone attached.

**Verified:** the voice-activity segmentation logic, with real tests against synthetic audio, and
the ZMQ subscription against a real (simulated) publisher using the real packet-framing code.
**Not verified:** recognition quality against a real phone's real microphone in a real, noisy
environment — that needs the actual hardware this pipeline has never had.

### 11.4 GPU acceleration for vision inference (if you have an NVIDIA GPU)

The C++ vision core now tries a CUDA backend first, before the existing NPU/CPU logic, if
`cv::cuda::getCudaEnabledDeviceCount() > 0` — i.e., only if this machine's OpenCV was actually
built with CUDA support and a compatible GPU is present. This matters because a real benchmark
this pass (ONNX Runtime, the actual bundled model, this exact input size) measured **~74ms median
CPU-only inference** for a single frame — already over this system's entire 50ms target by
itself, before anything else runs. GPU inference on a compatible card is commonly 5-20x faster for
a model this size, making this the single largest available lever for that specific number.

Nothing to configure — it's automatic, and falls back cleanly (confirmed by actually building and
running this exact code on a machine with no GPU at all: it correctly logs "No CUDA-capable
device found" and proceeds to the existing NPU/CPU path) if CUDA isn't usable. Watch the
`[VISION INIT]` startup line: `"Successfully loaded YOLO11s ONNX model (CUDA GPU)"` means it's
using your GPU; anything else means it isn't. **Not verified:** the actual speedup on real GPU
hardware — there is no GPU anywhere in this sandbox to measure it against; what's verified is
that the code compiles, and that it fails safely into the existing behaviour when CUDA isn't
available, including a real bug caught and fixed in that fallback path (a version that trusted a
successful probe forward-pass without checking the device count first would have logged false
GPU-success while silently running on CPU — OpenCV itself can self-correct to CPU internally
without throwing).

### 11.5 Real 3D spatial audio

Automatic — `pip install -r requirements.txt` now includes `slab` (a real, measured MIT KEMAR
HRTF dataset bundled as package data, no separate download). Both speech paths use it
automatically when available, falling back to the pre-existing left/right-only panning if it
isn't installed for some reason. Fully verified on the Python side (12 tests, including a
safety-critical check that left/right sidedness matches this codebase's existing convention, not
the raw dataset's — those two conventions are mirror images of each other, found and fixed this
pass). **Not yet ported:** the C++ real-time obstacle-beep path (`PlaySonarWarning`) still uses
simple pitch/pan — real, separate work for a Windows-only build this pipeline can't compile.

### 11.6 Quick diagnostics for the two new audio channels

Before trusting either in a real session — these confirm bytes are actually flowing, not that
the phone plays them correctly (only real hardware confirms that; see 11.2/11.3's verification
notes):

**Phone audio OUT — use the real tool now**, not the old one-liner. It sends an actual 1.2 s
rising 440→880 Hz tone through the real wire format, and tells you to listen:

```powershell
python tools\audio_loopback_check.py --self-test   # no phone needed; verifies the tool itself
python tools\audio_loopback_check.py               # the real check -- TURN THE VOLUME UP
```

Exit code is non-zero if the channel is unusable, so it can gate a launch script. It also asks
the orchestrator what *it* believes, which catches the case where the two disagree:

```powershell
curl -H "Authorization: Bearer %DASHBOARD_API_KEY%" http://127.0.0.1:8000/api/audio/status
```

Delivery to the socket is all any of this can verify. Whether MediaPlayer decoded it, and whether
the phone's media volume is above zero, only a person in the room can confirm — which is why the
tone is unmistakable rather than a silent buffer.

```powershell

# Phone mic IN (11.3): confirms the phone bridge's audio topic actually has traffic on it.
# Waits up to 5s -- "nothing" means either the phone bridge (§6 path B) isn't running, or it's
# running but not yet receiving RECORD_AUDIO-permitted mic data (video alone won't satisfy this).
python -c "import zmq; c = zmq.Context(); s = c.socket(zmq.SUB); \
s.setsockopt(zmq.SUBSCRIBE, b'audio'); s.RCVTIMEO = 5000; \
s.connect('tcp://127.0.0.1:5560'); \
print('received a real audio packet') if s.poll(5000) else print('nothing')"
```

### 11.7 Motion sensing — walking / stopping / standing / sitting

**New 2026-08-30. This did not exist before.** Automatic, nothing to configure — it runs whenever
the phone bridge is supplying accelerometer data.

`python_engine/motion_state.py` classifies the user's activity from the phone's 200 Hz
accelerometer and publishes it to the dashboard and to Rust's energy manager:

| State | Decided by | Trust it? |
|---|---|---|
| `walking` | step cadence in the 1.2–2.6 Hz band **and** accel spread above threshold | yes — solved problem |
| `moving` | spread high, no gait (shuffling, turning, jostled in a crowd) | yes |
| `stopping` | the walking→still transition edge, held 2 s | yes |
| `standing` | still, gravity within 25° of the walking baseline | mostly |
| `sitting` | still, gravity pitched >25° since walking | **only with the barometer agreeing** |

The sitting/standing split is genuinely uncertain and labels itself as such — a phone in a chest
lanyard barely rotates when its wearer sits, while one in a trouser pocket swings through most of
a right angle. So `sitting` is detected from the *transition*, never from an absolute orientation,
and when the evidence is ambiguous the answer is `standing` on purpose: standing keeps the vision
models awake, and mistaking a standing user for a seated one is what would sleep obstacle
detection for someone waiting at a kerb. The dashboard shows `inferred · low confidence` when it
is a guess.

If the tile reads `unknown`, there is no accelerometer — you are on the local-webcam path, or the
phone bridge is not running.

**Known limit:** blueprint Feature 111 now *decides* correctly that YOLO should sleep when the
user sits, and still cannot *enact* it — the C++ command port is a fixed allowlist (SEC-06) with
no sleep token. Adding one is a C++ change.

### 11.8 Latency and video quality — read before quoting a number

**The <50 ms end-to-end requirement is not met, and no laptop-side change can meet it.** Measured
on a real Galaxy S23 FE: median 102–109 ms glass-to-display, p99 130–160 ms. About 53 ms of that
is phone auto-exposure (~20 ms) plus frame-cadence quantisation at 30 fps (33.3 ms), before a
single byte reaches this machine. The link itself is nearly free — IMU packets arrive 0.5–2.4 ms
after the sample, and stripping JPEG padding cut frame size 20× while moving latency not at all.

`LAP_BUDGET_MS` (default 50) is the **laptop compute budget** — how long the frame pipeline may
take from receiving JPEG bytes to having an action decided. That part does meet 50 ms.
Over-budget frames shed their enrichment stages and are counted into telemetry; the dashboard
shows the count beside the latency tile and reveals a per-stage breakdown only while over budget.

Full analysis, including the four things that would actually close the gap:
**`docs/LATENCY_BUDGET.md`**.

**A caveat on video quality that is easy to get wrong:** `CAPTURE_WIDTH`/`CAPTURE_HEIGHT` apply to
a **locally attached webcam only**. The phone still captures at 640×480/30 fps from the app's own
`CaptureConfig`, which is exactly the configuration the latency figures above were measured at. If
you raise the phone's capture resolution for image quality, encode time and payload both grow and
**those latency numbers stop applying** — re-run the latency harness on your own handset. Note
it lives in the **companion phone repo** (`blind app/tools/latency.py`), not this one. That is a
real trade between image quality and latency, not a free win.

### 11.9 Reading the dashboard

| Tile | Watch for |
|---|---|
| **Guidance audio** | `phone ✕` means the user is walking without spoken guidance and cannot tell you |
| **Pipeline latency** | shown against the budget as `47 / 50 ms`; stage breakdown appears only when over |
| **Motion state** | with `inferred · low confidence` when the posture is a guess (§11.7) |
| **Active threats** | red on any non-zero count |
| **Cognitive load** | above 0.75 the system defers routine speech — a quiet screen is deliberate, not broken |

**Process Console** aggregates stdout from Rust, Julia, Python, the in-process C++ module, the
face-recognition sidecar and the mic listener. Source and severity filters combine (they do not
replace each other), free-text search, and a live count per tab so an empty view is never
ambiguous between "nothing logged" and "not running". It follows the tail only while you are
already scrolled to the bottom.

Severity colouring only started working on 2026-08-30: the backend had always sent `level`, and
the dashboard's WebSocket handler dropped it before storing, so every line rendered grey at INFO
and the WARN/ERROR filters always matched zero rows.

---

## 12. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| No sound on the phone | `AUDIO_OUTPUT_TARGET=laptop`, the `:9101` forward is missing, or capture is not running in the app | `python tools\audio_loopback_check.py` names which (§11.6) |
| Phone audio works, laptop is silent | no ffmpeg and no simpleaudio | install ffmpeg; `/api/audio/status` reports `laptop_playback_available` |
| Video soft or blocky | camera negotiated 640×480, or the C++ re-encode is below capture quality | §2; check the webcam actually returned 720p |
| Video feed black, telemetry fine | dashboard predates the binary frame transport | rebuild the dashboard |
| `Vision engine offline` | `blind_vision.pyd` not built, **or** built and missing its DLL directory | `build_ext.bat`; set `OPENCV_BIN_DIR` |
| Rust heartbeat fails forever | `adb forward tcp:9000 tcp:9000` stole the port | use `tcp:9100 tcp:9000` |
| Julia TTC times out on the first hazard | bridge not warm | warmup runs before `:5555` binds; check `logs\julia.log` |
| Every distance plausible but wrong | derived or absent intrinsics | the bridge banner must say `REAL INTRINSICS` |
| Motion state stuck on `unknown` | no accelerometer — webcam path, or phone bridge not running | §11.7 |
| RAG answers poor | `sentence-transformers` missing; degraded lexical mode | §4 |
| Front/back audio cues indistinguishable | `slab` missing; ILD/ITD fallback | §11.5 |
| 10 HRTF test failures | same — `slab` not installed | `pip install slab` |
