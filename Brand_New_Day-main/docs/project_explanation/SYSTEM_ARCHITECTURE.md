# System architecture

Verified against source on **2026-09-02**. Ports and file paths in this document were read out of
the code, not from older documentation.

---

## 1. The shape of the system

```
                    ┌──────────────────────────────────────┐
                    │  ANDROID PHONE (worn, chest mount)   │
                    │  blind app/  — Kotlin + Flutter      │
                    │                                      │
                    │  camera · IMU · GPS · barometer      │
                    │  microphone · speaker                │
                    └───────────────┬──────────────────────┘
                                    │
              TCP over USB, via two adb forwards, opposite directions
              sensors  phone:9000 ──► laptop:9100
              audio    laptop:9101 ──► phone:9001
                                    │
                    ┌───────────────▼──────────────────────┐
                    │  PHONE BRIDGE — separate process     │
                    │  python_engine/bridges/              │
                    │       phone_bridge_process.py        │
                    │  republishes on ZMQ PUB :5560        │
                    └───────────────┬──────────────────────┘
                                    │
   ┌────────────────────────────────▼───────────────────────────────────┐
   │  PYTHON ORCHESTRATOR  —  python_engine/main.py  —  :8000 HTTP/WS   │
   │                                                                    │
   │   vision_source.py ──► the single seam all frames enter through    │
   │        │                                                           │
   │        ├── gpu_detector.py      YOLO11s, ONNX Runtime CUDA         │
   │        ├── depth_estimator.py   Depth Anything V2 Small            │
   │        ├── gpu_detector.py      tracking + kinematics              │
   │        ├── (Julia :5555)        TTC + lethality physics            │
   │        ├── evaluate_threat()    hazard level                       │
   │        ├── speech_composer.py   the spoken sentence                │
   │        ├── speech_arbiter.py    what may still be said             │
   │        └── (face sidecar :8001) identity, advisory only            │
   └───┬──────────────────────────┬──────────────────────┬──────────────┘
       │                          │                      │
       │ audio :9001              │ /ws/telemetry        │ TCP :9000
       ▼                          ▼                      ▼
  USER'S PHONE            admin_app (Flutter)      RUST GOVERNANCE
  spoken guidance         ui_dashboard (:3000)     watchdog / SOS
```

## 2. The processes, and why there are this many

Five languages is not a stunt. Each boundary exists because something on one side must not be able
to stall the other.

| Process | Directory | Entry point | Owns | Why separate |
|---|---|---|---|---|
| Orchestrator | `python_engine/` | `run_server.py` → `main.py` | The frame loop, all decisions, REST/WS API | The always-on hub |
| Phone bridge | `python_engine/bridges/` | `phone_bridge_process.py` | Decoding the phone's wire protocol | **A slow vision engine must not throttle capture.** In-process, back-pressure would reach the phone |
| Governance | `rust_governance/` | `src/main.rs` | Watchdog, SOS, energy, black box | It must survive Python dying. That is its entire job |
| Physics | `julia_engine/` | `bridge.jl` | Time-to-collision, lethality, dynamic mass | Numerical work, and a hard timeout that Python enforces |
| Face recognition | `face_recognition_service/` | `service.py` (:8001) | Identity | **Dependency isolation.** Needs Python ≥3.13 / numpy 2.5, which conflict with the pybind11 ABI the orchestrator is pinned to |
| Vision core (C++) | `BlindAssistant/` | `BlindAssistant_VC.cpp` | MOG2, HOG/Haar, Kalman, occupancy grid | Legacy/alternate path, see §5 |
| Voice listener | `python_engine/` | `mic_listener.py` | Wake word + speech recognition | **The frame loop must never wait on speech recognition.** Separate OS process, own ZMQ subscription |
| Dashboard | `ui_dashboard/` | `src/App.tsx` (:3000) | Engineer-facing telemetry | Browser |
| Carer app | `admin_app/` | `lib/main.dart` | Location + health, read-only | Runs on someone else's phone |

**Boot order is a hard dependency**, because the orchestrator opens its :9000 connection to Rust
during startup: `rust` → `julia` → `run_server.py` → (C++ exe) → dashboard. `Boot-System.bat` does
this in order.

## 3. The frame pipeline, stage by stage

Everything below happens inside `_process_video_frame_inner` in `python_engine/main.py`, in this
order. Measured cost on this machine (RTX 3050, real 20 KB phone frame, venv + CUDA, median of 3
runs, **2026-09-02**):

| Stage | What it does | P50 | P95 | P99 |
|---|---|---|---|---|
| `jpeg_decode` | Bytes → pixels | 1.79 | 2.12 | 3.09 |
| `detection_yolo` | YOLO11s names objects | 11.87 | 15.85 | 16.12 |
| `depth` | Depth Anything V2 — near obstacles that YOLO cannot name | 12.79 | 19.47 | 21.66 |
| **`process_frame_total`** | The whole frame | **28.69** | **42.31** | **44.40** |
| `speech_compose` | Structured detections → one sentence | 0.00 | 0.00 | 0.00 |

Reproduce with:

```bash
python_engine/.venv/Scripts/python.exe tools/latency_benchmark.py \
    --compare tools/latency_baseline_v2.json --runs 3
```

> **Use the venv interpreter.** The system Python on this machine has the CPU-only `onnxruntime`
> 1.28 wheel; the venv has `onnxruntime-gpu` 1.22 with CUDA. Running the benchmark on the wrong
> one reports a 5× "regression" that is entirely an interpreter mismatch. This is easy to do and
> was done once while writing this document.

**What the benchmark does not measure**, and must never be quoted as if it did: queueing,
thread-pool contention, IPC round trips, and frame age. Those need the full system with a phone
attached. The gap is not academic — isolated perception measured 29.5 ms while the same work
in-pipeline once reported a median of 248 ms.

### 3.1 Detection — YOLO11s

`python_engine/gpu_detector.py`, one whole-frame inference at 416×416 through ONNX Runtime on
CUDA. It returns COCO's 80 classes.

### 3.2 Depth — and why there are two depth systems

There are two, answering different questions, and this is deliberate:

- **Per-object distance** comes from the pinhole formula: `distance = assumed_real_height × fy ÷
  box_height_px`. It needs the camera's true focal length from the phone's session header. A
  guessed focal length makes every distance wrong in a way that still looks plausible.
- **Class-agnostic near-obstacle depth** comes from Depth Anything V2. It answers *"is something
  solid close in front of me"* without needing a name.

The second exists because of a fact worth stating plainly: **of 28 common navigation hazards —
wall, door, stairs, step, kerb, pole, lamppost, pothole, bollard, drop-off and the rest — exactly
zero are COCO classes.** No threshold tuning fixes that. YOLO names furniture, vehicles, animals
and people; it cannot name the things a white cane is for.

Depth Anything outputs *relative inverse depth*, which is affine-invariant. Metres are produced
only when a YOLO detection whose distance came from **real** intrinsics supplies the scale. With
no such reference the obstacle is reported as `depth_m: None, depth_is_relative: True` and is
described aloud as *"something"* with no proximity word — rather than being given a plausible
invented number.

### 3.3 Tracking and motion

One frame cannot distinguish a parked car from an approaching one. Detections are associated
across frames, and the change in distance over time gives closing speed.

### 3.4 Time-to-collision and lethality — Julia

High-hazard vehicles are dispatched to `julia_engine/bridge.jl` over ZMQ REQ :5555 with a **45 ms**
budget on the critical path. Julia estimates mass from bounding-box volume × density (Python
deliberately sends `mass: 0.0` as an "estimate it" sentinel) and returns TTC and lethality.

A dead Julia used to cost the full timeout on every frame forever, so `julia_request` now sits
behind a circuit breaker: 3 strikes, 5 s cooldown, one probe on expiry.

### 3.5 Threat evaluation

`evaluate_threat` maps distance, closing speed and TTC onto a hazard level.

One rule in it is worth reading the code for. A detection whose distance came from an **assumed**
object height is capped at MEDIUM and can never trigger a STOP or an SOS. This exists because of a
real incident: a toothbrush on a desk, whose height is not in the object table and so fell back to
a 1.5 m catch-all, was computed at 11.2 m; five pixels of ordinary box jitter on the next frame
moved it to 10.4 m, implying a closing speed of −26 m/s and a TTC of 0.45 s. The system said
**"STOP. TOOTHBRUSH AHEAD."** and dispatched an emergency SOS. Nothing had moved. Every number in
that chain was arithmetic on a height nobody had chosen for that object.

### 3.6 Speech composition

`python_engine/speech_composer.py` builds the spoken sentence **from the structured detections**,
not from the telemetry string. Before this split, what reached the user's ear was:

> *"... MOVEMENT RIGHT. STOP. | [Julia Physics: TTC=1.3s, Lethality=0.42] | [DEFERRED — COGNITIVE
> LOAD 0.42] Vision Detected: 3 hazards"*

`assert_speakable()` refuses any digit in a spoken sentence, and a violation degrades to `"Stop."`
with a logged error rather than speaking the leak. That is not a style rule — see
`AUDIO_AND_SAFETY.md` §"Why no numbers".

### 3.7 Speech arbitration

`python_engine/speech_arbiter.py` decides whether a sentence that has been composed may still be
spoken by the time the speaker is free. Fully described in `AUDIO_AND_SAFETY.md`.

### 3.8 Face recognition — off the critical path

Advisory. Dispatched, never awaited; rate-limited to once per 2 s; skipped entirely if the frame
is already more than 450 ms old. Described in `FACE_RECOGNITION_FLOW.md`.

## 4. The governance tier (Rust)

`rust_governance/src/main.rs` binds TCP **:9000** and requires `AUTH {IPC_SECRET}\n` as the first
line. It parses a per-field-optional heartbeat JSON and replies with exactly one of:

```
ACTION: OK | VETO_HALLUCINATION | THROTTLE | PRIVACY_LOCKDOWN | SOS_DISPATCH
```

A **separate 5-second poll loop** independently drives SOS dispatch below 0.30 confidence,
quantisation and the black box. Both halves must be understood together — the reply path and the
poll path can fire for the same condition.

Rust holds its own state and trusts nothing: it refuses to start without a real `IPC_SECRET`, and
it refuses to file a civic report for a detected hazard when there is no GPS fix rather than
attaching a fabricated location.

Two things it does that are honestly labelled as not-yet-real, in their own log output: the BLE
braille display server (`[Rust-BLE][MOCK]`) and the multi-camera BFT vote, which prints
`(single-camera placeholder — not an independent multi-camera vote yet)` because no second camera
exists.

## 5. Two vision paths exist, and they behave differently

Worth knowing before reading the code:

1. **In-process (pybind11)** — `main.py` calls `blind_vision.BlindVisionWrapper.process_frame`,
   which runs detection and tracking in C++. This path **always** blurs faces.
2. **GPU path** — `VISION_BACKEND=gpu` runs the same `models/yolo11s.onnx` through ONNX Runtime
   with CUDA, and reimplements the C++ kinematics/threat/mass contract line for line.

The GPU path is what the live system runs, and the reason is measured: on a handheld camera the
C++ core's MOG2 foveation treats every pixel as apparent motion, so the contour count explodes and
the frame pays N CPU YOLO forwards instead of one — **1.4–5.8 fps live**, against 26.4–29.4 fps for
the GPU path. The trade is real and is recorded rather than hidden: the GPU path does **not**
reproduce MOG2, the HOG/Haar scan, the Kalman filter or the occupancy grid.

## 6. Configuration that changes behaviour

| Variable | Effect |
|---|---|
| `VISION_SOURCE` | `phone_bridge` / `webcam` / `standalone_exe` |
| `VISION_BACKEND` | `auto` (C++ core) / `gpu` (CUDA) |
| `AUDIO_OUTPUT_TARGET` | `phone` (default; falls back to laptop on a failed send) / `laptop` / `both` |
| `FACE_REC_ENABLED` | Face sidecar on/off |
| `DEMO_MODE` | Gates every non-real code path. **Default false.** See `MOCK_DATA_AUDIT.md` |
| `SPEECH_MAX_FRAME_AGE_MS` | Guidance is not spoken about frames older than this (600 ms) |

All tunables are read through `python_engine/env_config.py`, which strips inline comments, treats
blank as unset, and on garbage logs what it saw and uses the default. A misconfigured tunable must
never be able to stop a safety system from starting — the same principle as the vision fallback
chain and the Julia circuit breaker, applied to configuration.
