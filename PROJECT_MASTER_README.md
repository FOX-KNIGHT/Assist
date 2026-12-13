# BLIND / Assistive Navigation System — Master Project README

**One document, whole system.** Every folder, every process, every model, every agent, every
algorithm, every notable function, what state each one is in (working / partly working / broken /
mock / unverified), and — in Part 5 — a detailed, component-by-component upgrade plan naming the
specific replacement for each model and algorithm currently in use.

- Written against the source in this checkout, not against the older aspirational docs.
- Where a claim is inherited from a document rather than re-measured here, it says so.
- Per-folder detail lives in each folder's own `README.md`; this file is the index and the
  cross-cutting view.

> **Trust order when documents disagree:** source code > this file and the per-folder READMEs >
> `Brand_New_Day-main/CLAUDE.md` > `Brand_New_Day-main/PROJECT_OVERVIEW.md` >
> `Brand_New_Day-main/docs/` > everything else. The original
> `Brand_New_Day-main/README.md` (pre-rewrite), `docs/master_feature_blueprint.md` and
> `features.json` overstate what is built; `features.json` is a grep for `# Feature N:` comments
> and says so about itself.

---

## Table of contents

- [Part 0 — What this is, in one page](#part-0--what-this-is-in-one-page)
- [Part 1 — Repository map, folder by folder](#part-1--repository-map-folder-by-folder)
- [Part 2 — Runtime architecture: processes, ports, data flow](#part-2--runtime-architecture-processes-ports-data-flow)
- [Part 3 — Everything that exists](#part-3--everything-that-exists)
  - [3.1 Models](#31-models)
  - [3.2 Algorithms](#32-algorithms)
  - [3.3 Agents](#33-agents)
  - [3.4 Notable functions and where they live](#34-notable-functions-and-where-they-live)
  - [3.5 HTTP / WebSocket API surface](#35-http--websocket-api-surface)
  - [3.6 Configuration (all 45 environment variables)](#36-configuration-all-45-environment-variables)
- [Part 4 — State of everything: working, degraded, broken](#part-4--state-of-everything-working-degraded-broken)
- [Part 5 — Upgrade plan](#part-5--upgrade-plan)
  - [5.1 Object detection: YOLO11s → what](#51-object-detection-yolo11s--what)
  - [5.2 Tracking: the three "Kalman" trackers → what](#52-tracking-the-three-kalman-trackers--what)
  - [5.3 Depth: Depth Anything V2 Small → what](#53-depth-depth-anything-v2-small--what)
  - [5.4 Physics: Social Force + TTC → what](#54-physics-social-force--ttc--what)
  - [5.5 Language and vision-language models](#55-language-and-vision-language-models)
  - [5.6 Speech in: ASR, wake word, VAD](#56-speech-in-asr-wake-word-vad)
  - [5.7 Speech out: TTS and spatial audio](#57-speech-out-tts-and-spatial-audio)
  - [5.8 Face recognition](#58-face-recognition)
  - [5.9 Memory / RAG](#59-memory--rag)
  - [5.10 Runtime, latency and deployment architecture](#510-runtime-latency-and-deployment-architecture)
  - [5.11 Safety, security and governance](#511-safety-security-and-governance)
  - [5.12 Prioritised roadmap](#512-prioritised-roadmap)
- [Part 6 — Build, boot, test](#part-6--build-boot-test)

---

## Part 0 — What this is, in one page

A worn Android phone streams **camera, IMU, GPS, barometer, microphone and device state** over USB
to a laptop. The laptop runs **YOLO11s on CUDA** plus **Depth Anything V2** to find obstacles,
estimates their distance from a single lens using the phone's **factory camera intrinsics**, ranks
them by **time-to-collision**, and speaks **one short sentence** — a direction, then a name, never
a number — back into the user's ear over a second, independent channel. An independent **Rust**
process watches the whole thing and can raise an SOS. A **caregiver** watches the person's position
on a 3D map in a read-only Flutter app, and is told how old that position is.

Six languages, eight sensor packet types, ~600 automated tests.

**The three design constraints that explain almost every decision in the code:**

1. **Latency is a safety property.** Walking pace is ~1.4 m/s; every second of delay is 1.4 m of
   ground a warning did not cover. There is a standing *zero-regression latency rule* in
   `Brand_New_Day-main/CLAUDE.md` and a benchmark gate in `tools/latency_benchmark.py`.
2. **The output is speech, and speech is slow.** A sentence takes 2–3 s. So the system says very
   little, and `speech_composer.assert_speakable()` **refuses to emit any string containing a
   digit**.
3. **The user cannot see an error message.** Every failure must either degrade into something
   still useful or announce itself out loud. Hence the repo-wide *honesty pattern*: anything not
   fully real sits behind a default-off env flag and labels itself in its own output
   (`[OFFLINE — VLM model not loaded]`, `[DEMO MODE — NOT A REAL VERIFICATION]`, `n/r` instead of
   `0`, `depth_is_relative: true` instead of a plausible metre value).

---

## Part 1 — Repository map, folder by folder

This checkout is the **combined** layout: two sibling repos under one parent.

```
assistive-navigation-system_combined/
├── viewer_smoke.png                 smoke-test screenshot from tools/detection_viewer.py
└── assistive-navigation-system/     <- the combined checkout
    ├── README.md                    index for the combined checkout
    ├── PROJECT_MASTER_README.md     THIS FILE
    ├── fake_gps.log                 output of tools/fake_gps_publisher.py
    ├── BlindAssistantAdmin.apk      built caregiver app (85 MB)
    ├── graphify-out/                knowledge-graph index of the whole corpus
    │
    ├── Brand_New_Day-main/          the main multi-process engine repo
    │   ├── BlindAssistant/          C++ vision core (MSVC/CMake) + pybind11 module
    │   ├── python_engine/           FastAPI orchestrator — the only always-on hub
    │   │   ├── bridges/             out-of-process sensor bridges (phone, IMU, GPS, LiDAR, EEG)
    │   │   ├── tests/               25 pytest files
    │   │   └── scenarios/           indoor floor-plan graph JSON
    │   ├── rust_governance/         safety watchdog daemon (Cargo)
    │   ├── julia_engine/            physics microservice (ZMQ REP :5555)
    │   ├── ui_dashboard/            React 19 + Vite engineer dashboard (:3000)
    │   ├── admin_panel/             zero-build Leaflet caregiver panel served at :8000/admin
    │   ├── face_recognition_service/ InsightFace sidecar in its own venv (:8001)
    │   ├── mobile_app/              prebuilt sensor-bridge APK + install notes
    │   ├── models/                  ~9 GB of weights (YOLO, depth, LLaVA, Mistral, Haar)
    │   ├── tools/                   9 diagnostics: preflight, latency, thermal, gyro, viewers
    │   ├── docs/                    v2.x doc set + per-feature verification report
    │   ├── logs/  runs/  systemd/   last boot's logs, thermal CSVs, a systemd unit
    │   ├── opencv/                  OpenCV 4.12.0 Windows SDK (complete in this checkout)
    │   └── .github/workflows/ci.yml five CI jobs
    │
    ├── blind app/                   Android sensor-bridge repo (Flutter shell + Kotlin capture)
    │   ├── android/.../blind_sensor_bridge/  all capture, wire, IO, net, audio Kotlin
    │   ├── lib/                     Flutter control shell (4 files)
    │   ├── receiver.py              authoritative laptop-side protocol parser
    │   ├── tools/latency.py         glass-to-glass latency harness
    │   ├── tests/                   receiver + latency unit tests
    │   ├── verification/            non-Android Kotlin compile check with stubs
    │   ├── PROTOCOL.md              THE authoritative wire format
    │   ├── LATENCY.md  INTEGRATION.md
    │   └── README.md                hardware-verified status table
    │
    └── admin_app/                   Flutter caregiver app (Android + web)
        ├── lib/                     main, telemetry, spatial, guidance, geo
        └── test/                    17 tests
```

Every folder listed above has its own `README.md` with the file-by-file detail. Start there for
anything specific; this file is the whole-system view.

---

## Part 2 — Runtime architecture: processes, ports, data flow

### 2.1 The processes

| # | Process | Language | Directory | Entry point | Owns |
|---|---|---|---|---|---|
| 1 | **Orchestrator** | Python 3.11/3.12 | `python_engine/` | `run_server.py` → `main.py` (FastAPI, 4922 lines) | REST/WS API, GPU vision, fusion, agents, RAG, audio DSP, speech, routing. The only always-on hub. |
| 2 | **Governance** | Rust 2021 | `rust_governance/` | `src/main.rs` | Heartbeat watchdog on TCP :9000, SOS dispatch (Twilio), thermal/energy throttle, black box, XAI buffer |
| 3 | **Physics** | Julia 1.12 | `julia_engine/` | `bridge.jl` | ZMQ REP :5555 — lethality, TTC, dynamic mass, social-force crowd nav, 12 request types |
| 4 | **Vision core (C++)** | C++17 / MSVC | `BlindAssistant/` | `BlindAssistant_VC.cpp` (`wWinMain`), or the `blind_vision` pybind11 module | Camera, MOG2 + foveated YOLO, 7-state Kalman tracking, occupancy grid, SAPI voice, Haar face blur |
| 5 | **Phone bridge** | Python | `python_engine/bridges/` | `phone_bridge_process.py` | Owns the phone TCP socket, republishes 8 streams on ZMQ PUB :5560 with wire headers intact |
| 6 | **Face sidecar** | Python 3.13 (own venv) | `face_recognition_service/` | `service.py` | InsightFace `buffalo_s` + caregiver-approval gallery on :8001 |
| 7 | **Dashboard** | React 19 + TS | `ui_dashboard/` | `src/App.tsx` | Engineer-facing live view on :3000 |
| 8 | **Sensor bridge (phone)** | Kotlin + Flutter | `blind app/` | `MainActivity.kt`, `CaptureService.kt` | Camera2, IMU, GPS, baro, audio, device state → TCP :9000 on device; guidance audio playback on :9001 |
| 9 | **Caregiver app** | Dart / Flutter | `admin_app/` | `lib/main.dart` | Read-only 3D map, fix age, spatial view, arbitrated guidance requests |

**Why separate processes and not modules:** the Rust tier's job is to notice that the Python tier
has failed. A watchdog inside the process it watches is not a watchdog. The face service is
isolated because sharing a venv breaks the C++/pybind11 ABI (see `blind app/INTEGRATION.md`). The
phone bridge is a separate process so that a slow vision engine can never apply backpressure to
*capture*.

### 2.2 Ports (all loopback unless noted)

| Port | Protocol | Owner | Purpose |
|---|---|---|---|
| 9000 | TCP, newline-framed JSON | Rust | Python → Rust heartbeat. First line must be `AUTH {IPC_SECRET}` |
| 5554 | ZMQ PULL | Python | Dev-only feed from `mock_cpp_publisher.py` |
| 5555 | ZMQ REQ/REP | Julia | Physics microservice |
| 5557 | UDP | C++ (recv) | Command allowlist (`AUTH {secret}\|CMD`), rate-limited 1/500 ms; prose needs a `SAY:` prefix |
| 5558 | UDP | Python (recv) | C++ standalone-exe telemetry broadcast |
| 5559 | UDP | Rust (recv) | EEG P300 listener |
| 5560 | ZMQ PUB | Phone bridge | 8 sensor streams → orchestrator |
| 8000 | HTTP + WS | Python | FastAPI. Every route `Depends(verify_api_key)`; WS closes 1008 without a token |
| 8001 | HTTP | Face sidecar | Bearer `IPC_SECRET` |
| 3000 | HTTP | Vite | Dashboard — **not guaranteed**, `strictPort:false` silently moves to 3001 (BOOT-05) |

Two `adb forward` mappings, deliberately in the 91xx range on the laptop side:

| Mapping | Direction | Carries |
|---|---|---|
| `tcp:9100 → tcp:9000` | phone → laptop | the eight sensor streams |
| `tcp:9101 → tcp:9001` | **laptop → phone** | guidance audio clips |

**Never `adb forward tcp:9000 tcp:9000`** — Rust owns laptop :9000 and whichever starts second loses.

### 2.3 The wire protocol (authoritative: `blind app/PROTOCOL.md`)

13-byte little-endian header `<BQI` = `u8 type`, `u64 timestamp_ns`, `u32 payload_length`, then the
payload. Eight packet types:

| type | stream | payload |
|---|---|---|
| 0 | camera frame | complete JPEG, or tightly packed I420 |
| 1 | IMU batch | `u16 count` then per sample: `u8 sensor_id` (0 gyro, 1 accel, 2 rotvec), `u64 ts`, `f32 x y z`, `f32 w` for rotvec |
| 2 | GPS fix | lat/lon/alt/accuracy/bearing/speed, NaN for fields the fix does not carry |
| 3 | barometer | `f32` hPa |
| 4 | audio | int16 PCM mono 16 kHz, ~20 ms/packet, 640 bytes |
| 5 | device state | battery, thermal status, cpu temp (NaN on the S23 FE) |
| 6 | session header | UTF-8 JSON, once on connect: intrinsics, distortion, sensor inventory, clock check |
| 7 | frame metadata | UTF-8 JSON, immediately before each type-0 |

**`timestamp_ns` is always the phone's `SystemClock.elapsedRealtimeNanos()` at the moment the data
was produced.** The laptop never stamps on arrival, because that would fold network jitter into the
one number fusion depends on. `DeviceClock` in `vision_source.py` estimates the epoch offset.

### 2.4 End-to-end data path

```
phone camera ──JPEG──▶ TCP :9000 (device) ──adb :9100──▶ phone_bridge_process.py
                                                                  │ ZMQ PUB :5560
                                                                  ▼
                                                        PhoneBridgeSource.read()
                                                                  │
   ┌──────────────────────────────────────────────────────────────┘
   ▼
main.py  _process_video_frame_inner()
   1.  frame age = now − capture_ns − clock_offset          (never re-stamped)
   2.  poll_phone_streams()  → IMU / GPS / baro / audio / devstate
   3.  update_motion_state() → ActivityClassifier (walking/still/vehicle, posture)
   1b. PeripheralVisionOverride  (sub-ms full-frame motion check, runs first, every frame)
   1.  GpuVisionEngine.process_frame()  ← YOLO11s ONNX/CUDA + greedy IoU tracker
                                        + DepthEstimator (Depth Anything V2) every Nth frame
   2b. IndicClassAdapter               (COCO → autorickshaw / two-wheeler etc.)
   §3  forward_predict()               (extrapolate every depth_m by the frame age)
   2c. EpistemicUncertaintyQuantifier + ActivationWatchdog
   3.  SocialDynamicsAgent, CognitiveLoadMonitor, ADLMonitor, RoutingEngine
   3b. cadence-gated classical CV (tactile paving, wet floor, glare, weather, OCR…) 1-of-6 frames
   3c. SymbioticHITLAgent               (ask the user to wipe the lens)
   §5  ShadowEvaluatorAgent (rigid veto) → multi_prompt_consistency_agent (2/3 BFT vote)
   §1  Julia dispatch for TOP high-hazard vehicle  (ZMQ REQ :5555, 45 ms budget)
       face recognition dispatched OFF-path, result read from last completed lookup
   4.  speech_composer.compose() → assert_speakable() → SpeechArbiter → TTSMixer
                                                                  │
                     ┌────────────────────────────────────────────┤
                     ▼                                            ▼
        laptop speakers (pyttsx3/SAPI)              PhoneAudioClient → :9101 → phone :9001
                                                     AudioPlaybackServer → GuidanceAudioPlayer

  in parallel:  rust_heartbeat_loop ──TCP :9000──▶ Rust governance ──▶ ACTION: OK | VETO_HALLUCINATION
                                                                     | THROTTLE | PRIVACY_LOCKDOWN
                                                                     | SOS_DISPATCH
                broadcast_telemetry() ──WS /ws/telemetry──▶ dashboard :3000, admin panel, admin_app
```

### 2.5 The four rules that produce *silently wrong* behaviour if broken

1. **Never re-stamp on arrival.** IMU arrives ~1 ms old, frames ~100 ms old; fusing by arrival
   order puts head pose ~100 ms ahead of the scene.
2. **Forward-predict before reasoning.** Stale depth always reports hazards *further away than
   they are* — the error is directional and in the dangerous direction.
3. **No fx, no distance.** A guessed focal length makes every TTC wrong in a way that still looks
   plausible. `derived: true` is surfaced; `source: "unavailable"` is refused outright.
4. **The device clock is not this machine's clock.** `capture_ns` counts from the *phone's* boot.

---

## Part 3 — Everything that exists

### 3.1 Models

| Model | File / source | Size | Where it runs | What for | State |
|---|---|---|---|---|---|
| **YOLO11s** (Ultralytics 8.4.123, ONNX opset 12, `imgsz 416`, 80 COCO classes) | `models/yolo11s.onnx` | 37,954,621 B | ONNX Runtime, `CUDAExecutionProvider` on an RTX 3050 | Object detection, the reflex path | **Working**, GPU-proven with a real probe inference |
| YOLO11s (PyTorch) | `models/yolo11s.pt` | 19.3 MB | — | source for re-export | present |
| **Depth Anything V2 Small** (ONNX) | `models/depth_anything_v2_small.onnx`, also `models/onnx/model.onnx` | 99 MB | ONNX Runtime GPU, 252×252 | Class-agnostic near-obstacle detection (walls, doors, steps, kerbs — none of which is a COCO class) | **Working**, but emits *affine-invariant relative inverse depth*, not metres |
| **Haar cascade, frontal face** | `models/haarcascade_frontalface_default.xml` and `BlindAssistant/models/` | 930 KB | OpenCV, C++ | Privacy blur of bystanders | Working in C++; the C++ exe is not built in this checkout |
| **LLaVA-1.5 7B** (GGUF Q4_K + `mmproj` f16) | `models/ggml-model-q4_k.gguf` + `mmproj-model-f16.gguf` | 4.08 GB + 624 MB | `llama-cpp-python` | Medication integrity, currency authentication, poetic scene description | **Weights present here.** Off the frame path by rule |
| **Mistral-7B-Instruct v0.2** (GGUF Q4_K_M) | `models/mistral-7b-instruct-v0.2.Q4_K_M.gguf` | 4.37 GB | `llama-cpp-python`, `n_ctx=2048` | The 3-prompt Byzantine consistency vote | Working, but was the cause of the 3–5 fps regression when it ran inline |
| **facebook/bart-large-mnli** | HuggingFace, downloaded on demand | ~1.6 GB | `transformers` pipeline | Zero-shot fallback when Mistral is skipped for RAM | **Working but the wrong tool** — a text NLI classifier asked about physical safety |
| **Ollama `llama3`** | external Ollama daemon | — | local | Chain-of-thought scene reasoning, ≥ `COT_MIN_INTERVAL_S` (10 s) apart | Working; **known to hallucinate** ("crowds", "a person with scissors" in scenes containing neither) |
| **Google Gemini** via `langchain-google-genai` | remote | — | cloud | Preferred LLM when `GOOGLE_API_KEY` is set | Optional |
| **SentenceTransformer** (`all-MiniLM`-class) | HF | ~90 MB | CPU | RAG embeddings | Optional; without it RAG degrades to a **lexical hashing** embedder and says so (GAP-7) |
| **InsightFace `buffalo_s`** | `~/.insightface/models/`, ~125 MB, first call | — | face sidecar venv | Face detect (SCRFD) + ArcFace embedding | **Working**, newly enabled, identity-announcement path not yet exercised on a live walk |
| **MIT KEMAR HRTF set** (710 source positions) | bundled in `slab==1.8.2` | — | CPU | Real HRTF spatialisation (front/back + elevation, not just L/R panning) | Working |
| **HOG + SVM people detector, MOG2** | OpenCV built-ins | — | C++ | Fallback detection path when YOLO fails to load | Present; **mutually exclusive** with YOLO, never layered |

### 3.2 Algorithms

**Perception**

- **Letterboxed YOLO decode** (`gpu_detector._letterbox`, `_infer`) — aspect-preserving resize into
  416×416 with 114-grey pad, then exact inverse mapping. A plain `blobFromImage` resize distorts a
  4:3 frame and shifts every box; the pinhole depth needs boxes in original-frame pixels.
  Confidence gate `YOLO_CONF_THRESHOLD` (default 0.50), then `cv2.dnn.NMSBoxes` at IoU 0.45.
  Boxes are **clamped to the frame**, because a truncated 3 px sliver at the edge reads as a car
  240 m away.
- **Monocular pinhole depth** (`_measure`) — `depth = assumed_height_m × fy / box_height_px`,
  `lateral = (box_centre_x − cx) × depth / fx`. `fx` and `fy` are tracked **separately** (depth is
  a height ratio so it wants `fy`; lateral is horizontal so it wants `fx`), unlike the C++, which
  uses one focal for both.
- **Assumed-height table** (`known_physical_height_m`) — car 1.4, truck 2.8, bus 3.2,
  motorcycle/bike 1.1, dog/animal 0.6, overhang/branch 0.3, drop-off/pothole 0.1, default 1.5
  (which *is* the person entry). Substring matching, reproducing the C++ `find() != npos`.
- **HAZARD-01 trust gate** (`height_is_known`, `evaluate_threat(..., depth_is_trustworthy)`) — a
  detection whose height was the catch-all cannot escalate past MEDIUM. This exists because a
  60 px toothbrush assumed 1.5 m read as 11.2 m; five pixels of box jitter next frame implied
  26 m/s closing, TTC 0.45 s, CRITICAL → *"STOP. TOOTHBRUSH AHEAD."* → confidence collapse →
  Rust dispatched a real SOS. Nothing had moved.
- **Threat thresholds** (`evaluate_threat`, verbatim from `KalmanTracker.cpp:20-31`) —
  CRITICAL if `ttc ≤ 1.5 ∧ |lat| ≤ 0.6`; HIGH if `ttc ≤ 3.0 ∧ |lat| ≤ 0.85`;
  MEDIUM if `depth ≤ 2.2 ∧ |lat| ≤ 0.75`; else LOW. `99.9` is the "not closing" sentinel.
- **Speed cap** `MAX_SPEED_CAP_MPS = 25.0` on both velocity components, or Julia gets handed a
  900 m/s pedestrian and returns a TTC of nearly zero.
- **Relative-depth obstacle finder** (`depth_estimator.find_obstacles`) — the model emits
  disparity-like inverse depth (larger = nearer; verified empirically: road 4.12, sky 0.81).
  Selection is a **ratio against the corridor median** (`NEAR_RATIO = 1.35`), *not* a percentile.
  A percentile selector was wrong in both directions: it always selects something (an obstacle in
  1108 of 1107 real frames), and it cannot see a thin pole, because the percentile only lands
  inside the near region once that region exceeds the percentile's own share of the corridor.
  Corridor = x ∈ [0.25, 0.75], y ∈ [0.35, 0.92] of the frame.
- **Affine scale recovery** (`depth_estimator.calibrate`) — fits `Z = k / disparity` from YOLO boxes
  whose depth came from *real* intrinsics only, median over objects. With no reference it reports
  proximity with `depth_is_relative: True, depth_m: None` rather than inventing a distance.
- **Foveated inference / MOG2 motion crop** (C++ `HybridVisionEngine::DetectFrame`) — background
  subtraction crops the region YOLO runs on, with a full-frame safety scan every
  `FULL_FRAME_SAFETY_SCAN_INTERVAL_FRAMES = 45` (~1.5 s at 30 fps) so a hazard that stopped moving
  does not become permanently invisible.
- **Classical CV passes** (`perception.py`, cadence-gated 1-of-6 frames) — Hough-based staircase
  metronome and tactile-paving detection, foothold trajectory over the depth grid, crowd fluidity
  by dense optical flow, door-hinge tracking, glare reduction (CLAHE), weather-artifact removal,
  lens-distortion correction, wet-floor detection, bus-number and shelf OCR, pill counting.
- **Solar heading** (`perception.solar_position`, `solar_shadow_heading`) — real solar
  declination / hour-angle astronomy, used to derive a compass heading from cast shadows.

**Tracking** — see §5.2 for why this is the weakest part of the stack.

- **C++ `KalmanTracker`** — a genuine 7-state constant-velocity linear KF over `[cx, cy, area,
  aspect, vx, vy, v_area]` with a 4-D measurement, `processNoiseCov = 1e-2·I`,
  `measurementNoiseCov = 1e-1·I`. Association is **sorted-greedy IoU** (`IOU_THRESHOLD = 0.25`)
  with an *aspect-ratio delta* used as a stand-in for a Deep-SORT appearance distance.
  `MAX_MISSED_FRAMES = 5`, `MIN_HITS_TO_CONFIRM = 2` (a track must be matched on a *second* frame
  before anything downstream treats it as real).
- **Python `GpuVisionEngine._associate`** — **not** a Kalman filter. Greedy IoU with a same-label
  constraint, same constants. Tracks coast for 5 missed frames, but their bbox is not predicted
  forward, so a coasting track holds a stale box. Velocity is a raw finite difference of the
  unfiltered pinhole depth, clipped at ±25 m/s.
- **Julia `SimpleStateSmoother`** — an exponential moving average, `alpha = 0.3`, in a file called
  `kalman_physics.jl`. It is not a Kalman filter.

**Physics (Julia)**

- `calculate_semantic_lethality(m, v, p) = 0.5·m·v²·p` — kinetic energy × intercept probability.
- `estimate_dynamic_mass(w, h, d, ρ=300)` — bbox volume × density. Python deliberately sends
  `mass: 0.0` as "estimate it"; the sentinel is `<= 0.0`, **not** `== 0.0 || == 1500.0` (1500 is a
  car's real mass).
- `calculate_ttc(d, v_close)`, `is_critical_threat(ttc, human_ttr = 1.2)` — TTC against
  time-to-react plus a 0.5 s margin.
- `predict_bounce_trajectory` — elastic-collision kinematics with a restitution coefficient.
- `calculate_trailer_swing` — centrifugal swept-path for large vehicles.
- `predict_hidden_threats` — a rolling ball above 1.5 m/s inflates a threat radius behind it
  ("a child is probably following it").
- `predict_gap_exploitation`, `calculate_erratism_score`, `find_safest_grid_center`,
  `estimate_slipperiness`, `track_limb_extension`, `adjust_bounding_box_flexibility`,
  `project_linear_trajectory`.
- **Social Force Model** (`social_force.jl`) — Helbing-style
  `F = A·exp((r_ij − d_ij)/B)·n_ij` with `A = 2000`, `B = 0.08`, plus a goal-attraction term of
  1000, thresholded into three verbal instructions.
- **Velocity sign flips at the Python↔Julia boundary.** C++ reports `velocityZ < 0` for closing;
  Julia needs a positive closing speed; `main.py` negates. Do not "fix" it.

**Audio DSP (`audio.py`, 1796 lines)**

- Doppler-shift velocity modelling with an explicitly widened FFT window — the original
  1024-sample window resolved roughly two bins across the physically valid search band, i.e. it
  could not measure any realistic vehicle speed at all.
- Acoustic SLAM by pulse/echo time-of-flight — unit-tested, but **its one call site is deliberately
  disabled**: no pulse-emission hardware exists to feed it a reference.
- Honk band-pass filtering (300–600 Hz), verbal-aggression text detection, bio-vocal panic
  detection, medical-distress detection, MFCC footprint biometrics, whisper detection, acoustic
  material spectrogram, speaker-diarization lock, wind-noise cancellation, delay-and-sum
  beamforming, energy+ZCR VAD, deceptive-proxemics tracking from stereo.
- **HRTF spatialisation** with the real MIT KEMAR set (nearest-source lookup over azimuth and
  elevation) — genuine front/back and elevation cues, not just L/R panning.
- Bone-conduction EQ, military-style verbal compression, dynamic emotional prosody, dual-track
  mixer override, colour-to-pitch mapping.

**Speech and dialogue**

- **`speech_composer.compose()`** — every utterance is `[immediate safe direction] + [object
  identification]`, ranked by `_hazard_rank`, with `_clearer_side` choosing the escape direction.
  `assert_speakable()` refuses any string containing a digit.
- **`speech_arbiter.Arbiter`** — supersession by perception *generation* and state token, urgency
  preemption, queue-age expiry, and `drop_for()`, which purges queued items below an incoming
  urgency. Prevents the system narrating a scene that no longer exists.
- **`assistant_state.AssistantStateMachine`** — who holds the floor: greeting, navigating, awake,
  settings, registration, safety override. `may_speak(category)` gates every routine utterance.
- **`wake_word.WakeGate`** — **per-word similarity ratio**, not exact phrase matching, because
  "hey assistant" comes back from an ASR as "hey assistance" / "a assistant" / "he assistant"
  often enough that exact matching reads as a broken feature. Bare "assistant" is deliberately not
  a trigger — it fired on any sentence merely mentioning the assistant. A 12 s window then accepts
  follow-ups without repeating the phrase.
- **`mic_listener.UtteranceSegmenter`** — RMS-based endpointing over the phone's 20 ms PCM packets.
- **`face_registration.FaceRegistrationDialogue`** — consent-first enrolment: it asks, waits, parses
  affirmative / negative / name, and pauses automatically when multiple people are present.

**Routing and memory**

- **`RoutingEngine`** — NetworkX graph over `scenarios/indoor_layout.json`, multi-objective
  (`SAFEST` / shortest), micro-branch replanning around a blocked edge, semantic landmark
  narration, NMEA and RTK-NMEA parsing, map-matching, waypoint drop + bearing, platoon step,
  calendar-driven workspace orchestration, safe-haven emergency routing, progressive-independence
  mode (says less on familiar routes), serendipitous detour generation, wardrobe matching,
  chair/seating finder.
- **`RAGOrchestrator`** — ChromaDB collections with a syntactic chunker, **capacity enforcement**,
  a **forgetting curve** (temporal decay + dynamic pruning), proactive self-querying, temporal
  consistency monitoring, cross-lingual query with language detection and LLM translation,
  emotionally-aligned recall, OCR-based indoor localisation, floor-plan loading.
- **`memory_consolidation`** — daily consolidation, post-trip spatial debriefing, semantic pruning.

**Governance (Rust)**

- Newline-framed TCP :9000 with `AUTH {IPC_SECRET}` as line 1, per-field-optional heartbeat JSON,
  replying `ACTION: OK | VETO_HALLUCINATION | THROTTLE | PRIVACY_LOCKDOWN | SOS_DISPATCH`.
- An **independent** 5-second poll loop over shared `TelemetryState` that drives `guardian_angel`
  (SOS below 0.30 AI confidence, 3 HTTP retries → local UDP fallback to :5558), the quantization
  watchdog, and the black box. Both halves can fire for the same condition.
- `vet_yolo_inference(old_pos, new_pos, dt)` — temporal consistency: an object that teleports is
  rejected.
- `detect_ood_shift(history, current)` — ambient-light distribution shift.
- `arbitrate_camera_swarm(c1, c2, c3)` — 2-of-3 Byzantine majority.
- De-duplicated SOS via two separate atomics, so a confidence-critical alert and an EEG
  neural-panic alert cannot suppress each other.

### 3.3 Agents

All in `python_engine/agents.py` unless noted.

| Agent | What it does | State |
|---|---|---|
| **ShadowEvaluatorAgent** | A *rigid, deterministic* veto run **before** the probabilistic vote. Rejects an action that contradicts the sensor context. | Working |
| **multi_prompt_consistency_agent** (Byzantine Fault Tolerance) | Asks Mistral-7B the same question three ways; needs 2/3 agreement before a consequential action executes. | Working; **must stay off the frame path** — running it inline was the 3–5 fps regression |
| **SymbioticHITLAgent** | Detects that the camera cannot see and asks the user for the one physical fix that restores it ("wipe the lens"). | Working |
| **SocialDynamicsAgent** | Reads group / queue / approach structure out of the detection list. | Working |
| **TemporalPlanningAgent** | Multi-step goal plans; `observe()` advances a step on visual tags; `suspend` / `resume`. | Working |
| **DevilsAdvocateAgent** | Critiques a proposed route (`/api/route_critique`), hour-of-day aware. | Working |
| **EpistemicUncertaintyQuantifier** | Per-track confidence variance over a 12-frame window → "I am not sure about that". | Working |
| **ActivationWatchdog** | Attention check on a bbox region. | Working |
| **GeographicDriftMonitor** | Grid-cell confidence heat map → `/api/drift_heatmap`. | Working |
| **CognitiveLoadMonitor** | 0..1 scene-demand score; raises the minimum urgency floor and defers routine speech when the scene is busy. | Working |
| **OODDataShiftDetector** | Confidence + weather condition → distribution-shift flag. | Working |
| **object_permanence_agent** | Reasons about an object that left the frame. | Working |
| **zero_shot_fallback_agent** | BART-MNLI zero-shot when no better model is loaded. | Working, **wrong tool for safety questions** |
| **ExplainableAI** | Reasoning log + `query_why()` → the dashboard's Reasoning Trail. | Working |
| **ADLMonitor** (`routing.py`) | Appliance-state monitoring, abandoned-appliance check. | Working |
| **IndicClassAdapter** (`perception.py`) | Rewrites COCO labels to an Indian road taxonomy (autorickshaw, two-wheeler). | Working — but "two-wheeler" matches nothing in the height table and takes the 1.5 m default |
| **PeripheralVisionOverride** (`perception.py`) | Sub-millisecond full-frame motion check that runs **first, on every frame**, before anything else. | Working |

### 3.4 Notable functions and where they live

| Function | File | Why it matters |
|---|---|---|
| `ConnectionManager._process_video_frame_inner` | `main.py:1412` | The whole frame pipeline, ~1200 lines. Read it before changing anything on the frame path. |
| `GpuVisionEngine.process_frame` | `gpu_detector.py:563` | The `(detections, jpeg_bytes)` 2-tuple contract every consumer unpacks |
| `evaluate_threat` | `gpu_detector.py:162` | The one place a hazard level is decided |
| `height_is_known` | `gpu_detector.py:136` | The HAZARD-01 trust gate |
| `DepthEstimator.find_obstacles` | `depth_estimator.py:207` | The only class-agnostic obstacle path |
| `forward_predict` | `vision_source.py:1420` | Extrapolates depth by frame age |
| `DeviceClock.offset_ns` | `vision_source.py:135` | The phone-epoch correction |
| `PhoneBridgeSource.unpack_packet` | `vision_source.py:605` | Decodes straight against `PROTOCOL.md` |
| `VisionSourceManager.check_exclusive` | `vision_source.py:1362` | AR-01: loudly refuses two live camera sources |
| `compose` / `assert_speakable` | `speech_composer.py:150,198` | The no-numbers rule |
| `Arbiter.superseded` / `drop_for` | `speech_arbiter.py:156,209` | Stops the system narrating a dead scene |
| `WakeGate.consider` | `wake_word.py:107` | Fuzzy wake matching |
| `PhoneAudioClient._verify_peer_held` | `phone_audio_client.py:122` | The fix for the silent-phone incident: `adb forward` accepts a connection locally *before* checking that anything is listening on the phone. A held connection is the only proof. |
| `julia_request` | `main.py:3517` | ZMQ REQ with a timeout and a circuit breaker |
| `SystemLogHub` | `main.py:126` | Tails every process log into `/ws/telemetry` |
| `KalmanTracker::UpdateTracks` | `BlindAssistant/KalmanTracker.cpp` | The C++ predict → associate → correct → prune → confirm loop |
| `guardian_angel` / `dispatch_emergency` | `rust_governance/src/main.rs` | SOS with 3 retries then a local UDP fallback |
| `ringForRadius` | `admin_app/lib/geo.dart` | The accuracy circle as a real geographic polygon, longitude step divided by `cos(lat)` |

### 3.5 HTTP / WebSocket API surface

All REST routes are `Depends(verify_api_key)` (HTTP Bearer, `DASHBOARD_API_KEY`); both WS routes
close with `WS_1008_POLICY_VIOLATION` without a matching token.

**WebSocket** — `/ws/stream` (client pushes JPEG frames, receives result + annotated frame),
`/ws/telemetry` (server pushes the full telemetry object ~2 Hz).

**Status / control** — `/api/audio/status`, `/api/honesty_status`, `/api/voice/state`,
`/api/spatial`, `/api/guidance` + `/api/guidance/status`, `/api/set_language`,
`/api/set_voice_profile`, `/api/emergency_dispatch`, `/api/end_trip`, `/api/memory_cleanup`,
`/trigger_vqa`.

**Reasoning / scene** — `/api/voice_query`, `/api/analyze_frame`, `/api/describe_scene`,
`/api/manual`, `/api/cross_lingual_query`, `/api/mood_recall`, `/api/physics`.

**Navigation** — `/api/plan_goal`, `/api/plan_status`, `/api/waypoint`, `/api/waypoint/bearing`,
`/api/record_traversal`, `/api/route_critique`, `/api/micro_branch`, `/api/platoon_step`,
`/api/workspace_schedule`, `/api/solar_heading`.

**Memory** — `/api/temporal_changes`, `/api/temporal_observation`, `/api/drift_heatmap`.

**Face** — `/api/face/enroll`, `/api/face/approve/{pid}`, `/api/face/gallery` (proxied to :8001).

**Static** — `/admin` serves `admin_panel/`.

### 3.6 Configuration (all 45 environment variables)

From `Brand_New_Day-main/.env.example`. Two are **fatal if unset or left at the sample value**.

| Group | Variables |
|---|---|
| **Security (fatal)** | `IPC_SECRET`, `DASHBOARD_API_KEY` |
| Vision source | `VISION_SOURCE`, `VISION_BACKEND`, `CAPTURE_WIDTH`, `CAPTURE_HEIGHT`, `JPEG_QUALITY`, `JPEG_REENCODE_QUALITY`, `DISABLE_CPP_VISION`, `OPENCV_DLL_DIR`, `PHONE_BRIDGE_REPO` |
| Detection | `YOLO_CONF_THRESHOLD`, `DRAW_DETECTION_BOXES`, `ENABLE_DEPTH_OBSTACLES`, `DEPTH_EVERY_N`, `DEPTH_NEAR_RATIO`, `DEPTH_MAX_OBSTACLE_M` |
| Acceleration | `ENABLE_TENSORRT`, `ENABLE_CORAL_TPU`, `LLAMA_THREADS` |
| Speech | `SPEECH_RATE_WPM`, `SPEECH_MAX_FRAME_AGE_MS`, `SPEECH_MAX_QUEUE_AGE_S`, `SPEECH_PREEMPT_URGENCY`, `ROUTINE_MIN_GAP_S`, `ROUTINE_RECONFIRM_S`, `GREETING_ENABLED`, `GREETING_DELAY_S`, `AUDIO_OUTPUT_TARGET` |
| Wake / voice | `WAKE_PHRASES`, `WAKE_WINDOW_S` |
| LLM | `GOOGLE_API_KEY`, `COT_MIN_INTERVAL_S` |
| Memory | `CHROMA_DB_PATH` |
| Face | `FACE_REC_ENABLED`, `FACE_REC_URL`, `FACE_GALLERY_PATH` |
| Emergency | `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_FROM_NUMBER`, `EMERGENCY_CONTACT_NUMBER` |
| Dashboard / net | `DASHBOARD_ORIGINS`, `WIRELESS_SHARED_SECRET` |
| Budget | `LAP_BUDGET_MS` |
| Honesty | `DEMO_MODE` — **never on a real user** |

---

## Part 4 — State of everything: working, degraded, broken

### 4.1 Working, with evidence

| Claim | Evidence |
|---|---|
| Phone → laptop streaming is lossless | 1668 frames plus IMU, GPS, baro, audio, device state, **`dropped=0`** |
| Camera intrinsics are the real ones | `REAL INTRINSICS — fx=2873.6 fy=2870.9 (LENS_INTRINSIC_CALIBRATION)`; rescaled to 640×480 → fx 450.76, fy 450.33 |
| GPU inference is real, not a silent CPU fallback | `[GPU_VISION] YOLO11s on CUDAExecutionProvider` is printed only after a **probe inference succeeds** — ORT lists the CUDA provider even after silently rebuilding on CPU |
| The phone plays guidance audio | Phone logcat: `AudioPlaybackServer: accepted audio connection`, then `MediaPlayer: No video` through to completion (~1.45 s for a 1.2 s clip) |
| The caregiver app gets live position | 13 GPS fixes in 25 s over `/ws/telemetry`, position changing |
| The telemetry channel is authenticated | No token → rejected; wrong token → rejected; correct token → accepted |
| The sensor bridge survives screen-off and unplug | Log grew at ~12.5 KB/s through `DOZE` / `OFF` / `DOZE_SUSPEND`; transport dropped for 10 s, the process survived, the log grew 10.7 MB, and reconnect replayed the header with the same session id |
| Replay is byte-identical to live | 1702 callbacks across all eight streams, identical SHA-256 of the whole callback sequence |
| Engine tests | **587 passed, 1 skipped** across 20 files *(documented figure — not re-run in this pass)* |
| Caregiver app tests | **17 passed** *(documented)* |
| Rust / Julia / dashboard | `cargo test` 2/2 · `test_physics.jl` 12/12 · 21 vitest + `tsc -b` + oxlint green *(documented)* |

Measured perception cost on the RTX 3050 with a real 20 KB phone frame:

| stage | P50 | P95 | P99 |
|---|---|---|---|
| jpeg_decode | 1.72 | 2.22 | 3.07 |
| detection_yolo | 13.22 | 19.06 | 21.25 |
| depth | 16.60 | 20.20 | 20.73 |
| **process_frame_total** | **29.08** | **42.30** | **42.75** |

### 4.2 Assets in **this** checkout

Older docs (`CLAUDE.md` ASSET-01/02/03) describe this as a source-only copy with a 1058-byte stub
model. **That is no longer true here.** Verified in this pass:

| Asset | Status here |
|---|---|
| OpenCV 4.12.0 Windows SDK | **Complete**, including `opencv/build/x64/vc16/bin/opencv_world4120.dll` and `lib/opencv_world4120.lib` |
| `models/yolo11s.onnx` | **Real**, 37,954,621 bytes |
| `BlindAssistant/models/yolo11s.onnx` | **Also real**, same size — the stub is gone |
| `python_engine/blind_vision.cp311-win_amd64.pyd` | **Built**, 227,840 bytes, cp311 |
| LLaVA + Mistral GGUF weights | **Present** (4.08 GB + 624 MB + 4.37 GB) |
| Depth Anything V2 Small ONNX | **Present** (99 MB) |
| `BlindAssistant.exe` | **Not built here** |
| Git history | The inner repo has **no commits yet** — files are staged on `main`, so there is no history to bisect |

### 4.3 Broken, degraded, unverified — the honest list

**Broken**

1. **`BlindAssistant.exe --verify` exits 1.** `VerifyPipeline::RunComprehensiveQA` measures ~51.03 %
   tracking precision against a 95 % F1 gate. `MIN_HITS_TO_CONFIRM = 2` moved it only from 50.00 %
   to 51.03 % — the synthetic clutter recurs every 5 frames and drifts predictably enough to
   re-match its own Kalman prediction, clearing any min-hits bar exactly as a real object would.
   **Do not lower the gate to make it green.** *(That binary is also not built in this checkout, so
   the current source's exit code is unverified.)*
2. **`docker-compose.yml` cannot build.** It names four Dockerfiles; there is not one Dockerfile
   anywhere in the repo. It also predates the dashboard and defaults `IPC_SECRET` to a value that
   is not the `.env` value. Treat it as an unbuilt sketch and do not cite it as evidence the system
   containerises.
3. **`python_engine/setup.py` hardcodes `d:\DRDO\...`** for OpenCV and source paths. `build_ext.bat`
   now overrides them, but a bare `python setup.py build_ext` still fails.
4. **Two vision paths disagree about privacy.** `blind_vision.cpp` (pybind, `/ws/stream`) blurs
   faces *always*; `BlindAssistant_VC.cpp` (standalone exe, UDP :5558) blurs only when
   `m_privacyMode` is on. Same C++ classes, different callers. Known inconsistency (TRD debt #7).
5. **YOLO and HOG/Haar are mutually exclusive, and the fallback is permanent.** If YOLO's
   `forward()` throws once, `m_yoloLoaded` is set false *for the session* and the system silently
   runs HOG/Haar-only — a large capability loss with no announcement. This is the main ARM porting
   hazard.

**Half fixed / open**

6. **Frame backlog.** Perception costs 29.5 ms in isolation but reported a median of **248 ms**
   in-pipeline, and frame *age* climbed 246 ms → 2.5 s → 4.2 s → 6.8 s while compute stayed flat.
   *Cause 1 fixed (LATENCY-11):* the detector ran on `run_in_executor(None, …)`, the shared default
   pool that also runs LLaVA and `/api/describe`; it now has a dedicated single-thread executor.
   *Cause 2 open:* the frame's own age. The ZMQ `SNDHWM = 200` hypothesis was **disproven** —
   sweeping depth 1→1000 gave worst-case lags of 58–112 frames with no trend — and the change built
   on it was reverted rather than shipped. Remaining candidates: phone-side buffering, and clock
   offset. Use `tools/clock_domain_probe.py`.
7. **LATENCY-04 — the Julia budget disagrees with itself.** `main.py` sets
   `CRITICAL_PHYSICS_TIMEOUT_MS = 45`; `bridge.jl` and `test_physics.jl` state 150 ms in six
   places, and `warm_jit()`'s success criterion was tuned against 150. Nothing verifies that the
   warmed first request lands under 45. Compounding it, the dispatch **creates, connects and closes
   a fresh ZMQ REQ socket on every call**, so every high-hazard frame pays a new TCP connect inside
   that 45 ms.
8. **BOOT-05 — the dashboard silently gives up port 3000.** `strictPort: false`, so with 3000 taken
   vite serves :3001, which is not in the CORS allowlist. The dashboard then loads, renders, and
   has every API call rejected by the browser's preflight — alive, blank, no error anywhere.

**Mock, gated or disabled by design (the honesty pattern working correctly)**

9. `bridges/eeg_bridge.py` and `bridges/lidar_bridge.py` fed `random.uniform()` straight into the
   hazard and audio-suppression pipelines with no device behind either. Both are now **gated behind
   `DEMO_MODE`** and refuse to connect otherwise.
10. `audio.acoustic_slam_mapping()` is unit-tested but its one call site is **deliberately
    disabled** — no pulse-emission hardware exists to give it a reference.
11. `rust_governance/src/privacy.rs` — `privacy_mode_passthrough` and `detect_atm_skimmer` are
    coordination stubs with **no call site**, kept deliberately and marked so.
12. `rust_governance/src/telemetry.rs` — the Braille smartwatch BLE GATT server is a **labelled
    MOCK**; there is no bluez/bluer dependency anywhere in `Cargo.toml`.
13. VLM features return `[OFFLINE — VLM model not loaded]` without weights and
    `[DEMO MODE — NOT A REAL VERIFICATION]` under `DEMO_MODE`. (Weights *are* present here.)

**Correct but questionable**

14. **A text classifier judging physical safety.** When Mistral is skipped for RAM,
    `facebook/bart-large-mnli` — a natural-language-inference model — is asked questions about
    physical danger it was never trained for.
15. **Language-model hallucination reaches the ear.** The Ollama chain-of-thought tier has described
    "crowds" and "a person with scissors" in scenes containing neither. It is enrichment-only and
    never on the reflex path, but it can still be spoken.
16. **`features.json` / the dashboard Honesty Banner are a comment grep.** `scan_features.py` proves
    a `# Feature N:` comment exists, not that anything works. It says so about itself.
17. **`audio.py:717`'s comment contradicts `audio.py:747`'s code three lines apart** —
    `AUDIO_OUTPUT_TARGET` defaults to `both`, not `laptop`.

**Not verified**

18. **`Setup-Dependencies.bat` has never been executed end to end.** Written and reviewed; not proven.
19. **Wireless mode for the phone link** is implemented and unverified on device.
20. **Face-recognition identity announcement** has not been exercised on a live walk.
21. **`tools/latency.py auto`** has never been run against the phone from the engine repo's own loop.
22. **`camera_intrinsics.yml`** is missing, so the C++ path falls back to a generic focal length.
    Run `calibrate_camera.py` with a chessboard.
23. **`npm test` is not in CI.** `src/lib/telemetry.test.ts` has 21 passing cases and nothing in CI
    would notice if they stopped.
24. **MapLibre needs R8 disabled** in the caregiver app's release build, or the platform view NPEs
    and the map renders black with no visible error.
25. **The tests cannot see a mute phone.** 598 tests passed during the session in which the system
    was completely silent. Tests that inspect source text prove the code *says* the right thing,
    not that the device does it. Every phone-side claim in §4.1 is backed by a device log or an
    artifact inspection, never by a test.

---

## Part 5 — Upgrade plan

Ordering principle: **this system's bottleneck is not detector mAP.** It is (a) COCO's vocabulary
not containing a single navigation hazard, (b) frame age, and (c) a tracker that produces velocity
by finite-differencing an unfiltered monocular depth. Upgrades are ranked accordingly, and each
entry names what to replace, with what, and why it is right *for this system*.

### 5.1 Object detection: YOLO11s → what

**What is there now.** YOLO11s ONNX at 416×416, opset 12, 80 COCO classes, conf 0.50, NMS IoU 0.45,
via ONNX Runtime `CUDAExecutionProvider` (FP32) on an RTX 3050 6 GB. ~13 ms P50.

**The real problem, stated plainly.** `depth_estimator.py`'s own header records that all 28 common
navigation hazards were checked against the COCO class list — wall, door, doorway, stairs, step,
kerb, pole, lamppost, signpost, pothole, branch, overhang, glass door, ledge, drop-off, gate,
fence, escalator, handrail, puddle, barrier, bollard — and **none of them is a COCO class**. No
confidence threshold fixes that, because there is no class to lower a threshold on. The entire
`depth_estimator` module exists as a workaround for it. Upgrading YOLO11s → YOLO12s would improve
mAP on classes this application does not need.

**Recommended, in order:**

1. **Open-vocabulary detection — the single highest-value model change in the project.**
   Replace or supplement the closed-vocabulary head with **YOLO-World** (CVPR 2024, YOLOv8-based,
   real-time, re-parameterisable) or **YOLOE** (2025, "real-time seeing anything", text and visual
   prompts, plus a prompt-free mode). You then *name* your hazards as text prompts —
   `["kerb", "pothole", "bollard", "stairs", "glass door", "low branch", "open manhole",
   "wet floor sign", "traffic cone", "tactile paving"]` — and get boxes for them directly.
   Consequences that ripple through the codebase, all good:
   - Most obstacles get a real class, so `known_physical_height_m` can carry real heights for them
     and the **HAZARD-01 MEDIUM cap stops firing on things that matter**.
   - `depth_estimator.find_obstacles` becomes a *cross-check* rather than the only way to see a wall.
   - The `IndicClassAdapter` heuristic ("looks like an autorickshaw") can be replaced by an actual
     prompt for `autorickshaw`.
   Cost: YOLO-World-S at 640 is roughly 1.5–2× YOLO11s. Pre-compute and cache the text embeddings
   once at boot (re-parameterised mode) so the text encoder never runs on the frame path.
2. **NMS-free architecture** — `cv2.dnn.NMSBoxes` is a CPU op inside a GPU loop.
   **YOLOv10** (dual-label assignment, NMS-free by construction), **RT-DETRv2/v3**, **D-FINE**
   (ICLR 2025, fine-grained distribution refinement) or **DEIM** (CVPR 2025) all remove it.
   D-FINE-S and DEIM-D-FINE-S are currently the best real-time accuracy/latency points and are
   permissively licensed. **RF-DETR** (2025, Apache-2.0) is also a strong option.
   Expect ~1–3 ms back plus better crowded-scene recall.
3. **TensorRT + FP16, then INT8.** You already have an `ENABLE_TENSORRT` env var and nothing behind
   it. Switch the ORT provider list to
   `["TensorrtExecutionProvider", "CUDAExecutionProvider", "CPUExecutionProvider"]` with an engine
   cache directory, or export a `.engine` offline. On a 3050 expect **2–3× on YOLO and depth**
   at FP16, and roughly another 1.5× at INT8 with per-channel calibration on your own walk
   recordings. Keep the existing probe-inference pattern — TensorRT also falls back silently.
4. **Re-open the 416 decision.** 416 is inherited from `HybridVisionEngine.cpp:296` and was pinned
   because YOLO11's attention block bakes a fixed Reshape for the export resolution (BUG-64). The
   Python path letterboxes anyway and does not share the C++ constraint. **Re-export at 640 with a
   dynamic axis and measure** — small and distant hazards (a kerb edge, a thin pole) are exactly
   what 416 loses, and TensorRT FP16 buys back the cost.
5. **Add instance segmentation or free-space segmentation.** A box is a poor description of a wall,
   a kerb or a doorway. Two options:
   - `yolo11s-seg` (or a segmentation head on whatever detector you pick), giving masks that make
     the depth sampling in `DepthEstimator.calibrate` far more accurate — it currently samples the
     30–70 % centre of a box and hopes that is not background.
   - Better for this application: a small **free-space / drivable-area segmentation** model
     (**PIDNet-S**, **SegFormer-B0**, or a **Mask2Former** tiny variant) fine-tuned on sidewalk
     data. "Where can I walk" is a more directly actionable output than "there is a bench".
     Public datasets: **SideGuide**, **Cityscapes** (sidewalk class), **Mapillary Vistas**.
6. **Fine-tune on egocentric, head-mounted, low-light, motion-blurred frames.** The code comment at
   `YOLO_CONFIDENCE_THRESHOLD` already identifies the failure: an object close enough to walk into
   fills much of the frame, is cut off by the frame edge, and is seen from an angle
   under-represented in COCO — all of which push confidence *down* exactly when the object matters
   most. The right fix is not a lower threshold, it is **training data from the actual rig**. You
   already have `--record walk.bin` and byte-exact replay; that is a labelling pipeline waiting to
   be used.

**Do not bother with:** YOLO11s → YOLO12s/YOLO13s as an end in itself. The class vocabulary, not
the backbone, is what limits you.

### 5.2 Tracking: the three "Kalman" trackers → what

**What is there now — and this is the weakest link in the stack.**

| Where | What it actually is |
|---|---|
| `BlindAssistant/KalmanTracker.cpp` | A genuine 7-state constant-velocity KF over `[cx, cy, area, aspect]` in **pixel space**, with sorted-greedy IoU association and an aspect-ratio delta standing in for appearance. This is essentially **SORT (2016)** with a cosmetic Deep-SORT flavour. |
| `python_engine/gpu_detector.py::_associate` | **No filter at all.** Greedy IoU, same-label constraint. A coasting track keeps a stale box because nothing predicts it forward. Velocity is a raw finite difference of unfiltered depth, hard-clipped at 25 m/s. |
| `julia_engine/kalman_physics.jl::SimpleStateSmoother` | An **exponential moving average**, `alpha = 0.3`, in a file called `kalman_physics.jl`. |

Three different motion models across three languages, one of which is not a filter and one of which
is mislabelled. The `MAX_SPEED_CAP_MPS = 25.0` clip and the HAZARD-01 MEDIUM cap are both *symptom
suppressants* for one root cause: **nothing filters depth, so its time-derivative is noise.**

**Recommended, in order of value per unit of effort:**

1. **ByteTrack (ECCV 2022) — do this first.** Keep your existing filter; add the second association
   pass over *low-confidence* detections that the first pass left unmatched. It costs almost
   nothing, needs no new model, and it directly targets the failure this codebase already
   documented: near, frame-clipped, oddly-angled objects score low precisely when they matter most.
   ByteTrack recovers exactly those. Expect a large drop in ID switches and in "the pole vanished
   for four frames".
2. **Camera-motion compensation — and you can do it better than the reference implementations.**
   BoT-SORT's GMC estimates global camera motion from the *image* (ECC / ORB / sparse optical flow),
   costing several milliseconds. **You have a 200 Hz gyroscope and a rotation-vector quaternion
   already time-aligned to every frame** (`PhoneBridgeSource.rotation_at`, `head_yaw_delta_deg`).
   Feed the gyro-integrated yaw/pitch delta over the frame interval into the Kalman **predict**
   step as a control input. On a head-worn camera the entire scene translates every frame; without
   this, every track's velocity is contaminated by head motion. This is the highest-value tracking
   change available to you and it is nearly free — the data is already there and is currently used
   only to correct the spatial-audio azimuth.
3. **Move the filter into metric space.** Stop filtering pixels and then differentiating depth.
   Run one EKF/UKF per track with state `[X, Y, Z, Vx, Vy, Vz]` (metres, user frame) and the
   **pinhole projection as the measurement model**, with `R` scaled by box-height uncertainty
   (a 5 px error on a 60 px box is an 8 % depth error; on a 300 px box it is 1.7 %). Benefits:
   - Depth and velocity become smoothed and covariance-tracked, which kills the toothbrush class of
     failure at the root instead of capping it.
   - You get a **variance on TTC for free**, so `evaluate_threat` can become probabilistic
     ("P(TTC < 1.5 s) > 0.7") instead of a hard threshold on a noisy scalar.
   - `forward_predict()` in `vision_source.py` becomes the filter's own prediction step rather than
     a separate linear extrapolation.
4. **Hungarian assignment instead of sorted-greedy.** `scipy.optimize.linear_sum_assignment` on the
   cost matrix is a five-line change and is globally optimal; greedy matching produces avoidable ID
   swaps whenever two tracks compete for one detection.
5. **NSA-Kalman (StrongSORT / GIAOTracker)** — scale measurement noise by detection confidence,
   `R_k = (1 − c_k)·R`. Two lines, and it stops a marginal detection yanking a confident track.
6. **OC-SORT** for occlusion and non-linear motion — observation-centric re-update repairs a track
   after a gap instead of trusting an increasingly wrong linear prediction. Relevant for a person
   walking behind a parked car.
7. **Then, if the budget allows:** **BoT-SORT-ReID**, **Deep OC-SORT** or **Hybrid-SORT** with a
   lightweight appearance embedder (**OSNet-x0.25**, or reuse the detector's own neck features to
   avoid a second forward pass). Only worth it if ID persistence across long occlusions turns out
   to matter for the spoken output — for a reflex path it usually does not.
8. **Consolidate.** One tracker, one language, one set of constants. Today, changing
   `SafetyConstants.h` silently does nothing to the Python path that actually runs. Delete
   `SimpleStateSmoother` or rename the Julia file so it stops claiming to be a Kalman filter.
9. **Measure it properly.** Add **HOTA / MOTA / IDF1** evaluation against hand-annotated
   `walk.bin` recordings using **TrackEval**. `VerifyPipeline`'s synthetic-clutter precision test
   is measuring the wrong thing on the wrong data, which is why "fixing" it moved the number by 1 %.

### 5.3 Depth: Depth Anything V2 Small → what

**What is there now.** Depth Anything V2 Small ONNX at 252×252, ~11–17 ms, emitting
*affine-invariant relative inverse depth*. Scale is recovered opportunistically by fitting
`Z = k / disparity` against YOLO boxes that happen to have trustworthy metric depth; with no such
reference the module honestly reports `depth_m: None`.

**Recommended, in order:**

1. **Switch to a metric monocular depth model and delete the affine hack.**
   - **UniDepth / UniDepthV2** (CVPR 2024 / 2025) — predicts metric depth *and* the camera, and can
     be conditioned on known intrinsics, which you **have**
     (`fx 450.76, fy 450.33` at 640×480 from `LENS_INTRINSIC_CALIBRATION`). Best fit for this project.
   - **Metric3D v2** — strong zero-shot metric depth, explicitly intrinsics-conditioned.
   - **Depth Anything V2 metric** variants (Hypersim indoor / VKITTI outdoor fine-tunes) — the
     smallest change: same family, same preprocessing, metric output.
   - **Depth Pro** (Apple, 2024) is excellent and sharp at boundaries but ~0.3 s per image — use it
     offline to auto-label your recordings, never on the frame path.
   The payoff is not just convenience: `NEAR_RATIO`, `NEAR_PERCENTILE`, `MIN_BLOB_FRACTION`,
   `calibrate()`, `scale_k` and the whole `depth_is_relative` caveat exist *only* because the
   current model has no units. A metric model deletes that entire subsystem and makes the
   depth-derived obstacle a first-class citizen of `evaluate_threat`.
2. **Temporal consistency.** `find_obstacles` compensates for frame-to-frame scale drift with a
   ratio-to-median heuristic. **Video Depth Anything** (2025) or **NVDS** produce temporally stable
   depth directly, which removes the flicker at source and makes depth-derived *velocity* usable.
3. **Use the phone's own depth.** Strictly better than any model where available:
   - **ARCore Depth API** (works on the S23 FE — motion stereo, no ToF needed, metric, ~30 Hz).
   - **Camera2 `DEPTH16` / multi-camera stereo** from the main + ultrawide lens.
   Add a type-8 packet to `PROTOCOL.md` for it. This is a phone-side change in
   `blind app/android/.../capture/`, and it is the only path to *sensor-grade* metric depth.
4. **Run depth at a higher input size once TensorRT is in.** The measurements in
   `depth_estimator.py` (126 → 6.2 ms, 252 → 11.0 ms, 364 → 22.1 ms, 518 → 49.5 ms) were FP32 on
   ORT-CUDA. At FP16 on TensorRT, 364 becomes affordable — and thin obstacles (poles, kerb edges,
   railings) are exactly what 252 blurs away.
5. **Cross-check, do not average.** Keep the existing discipline: where assumed-height geometry and
   learned depth disagree beyond the filter's covariance, *say less*. That rule is correct and
   should survive every model change.

### 5.4 Physics: Social Force + TTC → what

**What is there now.** `social_force.jl` implements Helbing's 1995 Social Force Model with
`A = 2000`, `B = 0.08`, a goal attraction of 1000, and hand-tuned thresholds (100 / 500 / 1000)
mapped to three verbal instructions. TTC is `distance / closing_speed` on a **1-D** depth only.
Threat levels are hard thresholds on that scalar.

**Recommended:**

1. **Replace the Social Force Model with ORCA / RVO2.** SFM is a *simulation* model — designed to
   reproduce aggregate crowd statistics, not to plan one agent's next step, and its force constants
   have no natural mapping to "step right". **ORCA** (Optimal Reciprocal Collision Avoidance)
   computes a collision-free *velocity* directly from neighbour positions and velocities, is
   deterministic, runs in microseconds, and its output maps cleanly onto "keep right" / "slow down"
   / "stop". `RVO2` has a small dependency-free C++ core you can bind, or reimplement the half-plane
   intersection in ~150 lines of NumPy. Second choice: **Dynamic Window Approach** over the
   free-space mask from §5.1.5.
2. **Make TTC two-dimensional.** `depth / closing_speed` ignores lateral velocity entirely, so a car
   crossing your path 2 m ahead at 10 m/s has a TTC of ∞. Compute **TCPA/DCPA** (time and distance
   of closest point of approach) from the full relative velocity vector — the standard
   marine/aviation formulation, five lines of algebra, and strictly correct where the current
   formula is a special case.
3. **Make the threat decision probabilistic.** Once §5.2.3 gives you a covariance on `[Z, Vz]`,
   replace `if ttc <= 1.5 and |lat| <= 0.6` with `P(TCPA < t_react ∧ DCPA < r_body) > θ`. This is
   the principled version of what HAZARD-01 currently approximates with a boolean trust flag, and
   it degrades smoothly instead of cliff-edging.
4. **Adopt an RSS-style safe-distance envelope.** Responsibility-Sensitive Safety gives closed-form
   longitudinal and lateral safe distances from relative speed and assumed reaction time — a
   defensible, publishable basis for the 1.5 s / 3.0 s / 2.2 m constants, which are currently just
   numbers.
5. **Add learned pedestrian intent** for the crowd case only: **Trajectron++**, **EqMotion**, or a
   small **Social-LSTM** predicting 1–2 s ahead. Strictly off the reflex path, dispatched like the
   VLM.
6. **Seriously consider deleting the Julia tier.** Count the cost: a whole extra language runtime,
   a JIT warmup that had to be extended to include a real ZMQ round trip, a 45-ms-vs-150-ms budget
   contradiction, a fresh TCP connect per dispatch, `[Julia: timeout]` being indistinguishable from
   "Julia is not running", and a boot-order dependency that silently disabled the whole tier on
   every boot until BOOT-02 was found. The workload is ~200 lines of arithmetic that NumPy does in
   microseconds **in-process, with no IPC**. If you keep it: compile a sysimage with
   **PackageCompiler.jl**, hold **one persistent REQ socket**, and reconcile the two budget numbers
   with a measurement rather than an edit.
7. Delete or rename `SimpleStateSmoother` — an EMA in a file called `kalman_physics.jl` is a trap
   for the next reader.

### 5.5 Language and vision-language models

**What is there now.** LLaVA-1.5-7B GGUF Q4_K (a 2023 model) for VQA; Mistral-7B-Instruct-v0.2
Q4_K_M (early 2024) for the 3-prompt BFT vote; `facebook/bart-large-mnli` as a zero-shot fallback;
Ollama `llama3` for chain-of-thought; Gemini when `GOOGLE_API_KEY` is set.

**Recommended:**

1. **Replace LLaVA-1.5-7B *and* Mistral-7B with one modern small multimodal model.** Running two
   7B models is ~8.5 GB of weights for capabilities a single 3–4B model now exceeds.
   - **Gemma 3 4B-it** — multimodal, long context, quantises comfortably into 6 GB alongside your
     vision models. The single best fit if you want one model for both jobs.
   - **Qwen2.5-VL-3B / 7B-Instruct** — best-in-class OCR and document/label reading, which is
     exactly what "read this pill bottle" and "authenticate this note" need. Strong recommendation
     for the medication and currency features specifically.
   - **InternVL3** or **SmolVLM2** for smaller footprints.
   - **Moondream2** (~1.8B) — built for edge, very fast, good at short grounded answers and
     pointing. Ideal for the on-demand "what is in front of me" path.
   - **Florence-2-base/large** (0.23B / 0.77B) — not a chat model, but unbeatable per-parameter for
     *grounded captioning, OCR and region proposals*, and small enough not to disturb the frame
     budget.
2. **Retire `bart-large-mnli` from safety judgements.** An NLI model answering "is this physically
   dangerous" is a category error. Replace it with the small VLM above, or — better — a
   deterministic rule set. Safety decisions should not be a language model's job at all; the
   `ShadowEvaluatorAgent`'s rigid veto is the right pattern and should be *widened*, with the LLM
   used only for enrichment.
3. **Keep every LLM strictly off the frame path** — this is already the rule and it was learned the
   hard way (the blocking Mistral consensus vote was the entire 3–5 fps regression). Formalise it:
   one `dispatch_offpath()` helper with an in-flight guard, the way LATENCY-14 fixed the face hop.
4. **Constrained decoding for the BFT vote.** The vote needs one token, not a paragraph. Use a
   grammar (`llama.cpp` GBNF) or a logit bias to force a single-token verdict — it cuts the vote
   from hundreds of milliseconds to tens and removes the parse-failure path entirely.
5. **`llama-cpp-python` → offload and batch.** Set `n_gpu_layers` to fill the 3050's spare VRAM and
   keep one persistent context; today `n_ctx=2048` with default CPU offload leaves a lot on the
   table. Or move everything to Ollama and stop maintaining two loaders.
6. **Hallucination containment.** The chain-of-thought tier has spoken about objects that were not
   there. Gate every LLM utterance on *agreement with the detection list*: if the model names an
   object with no corresponding track, drop the sentence. That is a 20-line filter and it closes
   the one documented path by which a hallucination reaches a blind pedestrian's ear.

### 5.6 Speech in: ASR, wake word, VAD

**What is there now.** `SpeechRecognition` (Google Web Speech — a **network** call), RMS-threshold
endpointing in `UtteranceSegmenter`, and a wake gate that does fuzzy *per-word string matching on
the ASR transcript*.

This is the most upgradeable subsystem in the project, and the current design has a structural
problem: **you must complete a cloud ASR round trip before you can know whether the user said the
wake word.** That is latency, a network dependency and a privacy exposure, all on a device that is
supposed to work offline.

**Recommended:**

1. **A real keyword spotter, before the ASR.** **openWakeWord** (open, trainable on synthetic
   speech, ~1 ms per 80 ms frame on CPU) or **Picovoice Porcupine** (proprietary, extremely small
   and accurate). Runs on the raw 16 kHz PCM the phone already streams. The fuzzy transcript
   matching in `wake_word.py` was a clever workaround for not having one — with a real KWS it
   becomes a fallback, not the mechanism.
2. **Offline ASR.** **faster-whisper** (`small` or `distil-small.en`, CTranslate2, INT8) on the
   3050 transcribes a 3 s utterance in well under a second; **whisper.cpp** on CPU is the fallback.
   **NVIDIA Parakeet-TDT** is faster still if its licence suits. This removes the network
   dependency, cuts latency, and keeps the user's speech on their own hardware.
3. **Silero VAD** instead of RMS thresholding. ~1 ms, ONNX, dramatically better in traffic noise —
   which is the exact environment this device is for. RMS gating on a street will either clip the
   user's first syllable or trigger on a bus.
4. **Reuse the existing DSP.** `audio.py` already has wind-noise cancellation, beamforming and a
   speaker-diarization lock. Chain them *ahead* of the VAD and ASR rather than beside them, and
   gate the mic on the diarization lock so the assistant does not transcribe passers-by.
5. **Barge-in.** The state machine already knows when the assistant holds the floor
   (`_assistant_holds_floor`). With a real VAD you can let the user interrupt speech mid-sentence,
   which matters a lot when the system is saying something wrong.

### 5.7 Speech out: TTS and spatial audio

**What is there now.** `pyttsx3` (Windows SAPI) plus `gTTS` (**network**), rendered to WAV and sent
to the phone; a real MIT KEMAR HRTF spatialiser; a priority-gated mixer.

**Recommended:**

1. **Piper** — offline, ONNX, ~50 ms to first audio, genuinely good voices, cross-platform,
   streams. It is the right replacement for both `pyttsx3` and `gTTS`, and it removes the last
   network dependency on the speech path. **Kokoro-82M** (2025) if you want noticeably better
   prosody at a still-tiny size; **XTTS-v2** only if voice cloning matters.
2. **Stream, do not render-then-send.** Today a clip is fully synthesised, written to WAV, then
   pushed over :9101. Streaming PCM chunks as they are generated removes ~200–400 ms from *every*
   utterance — which, on a 2–3 s sentence budget, is a large fraction of the whole speech latency.
3. **Non-speech earcons for the reflex path.** Speech is slow by construction; a 120 ms
   HRTF-panned tone at the hazard's azimuth conveys "something on your left, close" faster than any
   sentence, and can precede the words. You already have the spatialiser and the azimuth. This is
   probably the single biggest *perceived* latency win available.
4. **Haptics.** `physical_hardware_client.trigger_haptic_motor` exists and is unwired. A left/right
   wrist or shoulder buzz is faster than sound and works when the environment is loud. This is a
   listed "future work" item and it is worth promoting.
5. **Bone conduction, properly.** `apply_bone_conduction_eq` exists; pair it with actual
   bone-conduction headphones so the user's ear canals stay open — occluding a blind pedestrian's
   hearing to give them audio guidance is a net safety loss.

### 5.8 Face recognition

**What is there now.** InsightFace `buffalo_s` (small SCRFD detector + a compact ArcFace embedder)
in an isolated venv, with a caregiver-approval gallery, `ENROLL_T > ANNOUNCE_T`, and a `"seen"`
state that never reveals a name.

The *policy* design here is genuinely good and should not change. The model can.

**Recommended:**

1. **`buffalo_l`** (ArcFace R100) if the 3050 has headroom — a large accuracy gain at egocentric
   angles and distances, which is where `buffalo_s` struggles. Or **AdaFace**, which is
   specifically designed for low-quality and blurred faces — i.e. exactly what a walking,
   head-mounted camera produces.
2. **Recalibrate the thresholds on real data.** `ANNOUNCE_T` / `ENROLL_T` are calibrated on a
   5-person synthetic set. The service README already documents the recalibration procedure; run it
   on egocentric captures before any live use.
3. **Add presentation-attack detection** if the gallery ever gates anything more than a spoken name.
4. **Track-level identity, not frame-level.** Bind an identity to a *track id* and require k-of-n
   agreement across frames before announcing. This kills the "everyone is Ayush" failure class at
   the architectural level rather than by threshold tuning.
5. **Keep it advisory forever.** The invariant "face recognition is never on the TTC path" is
   correct and should be written into a test, not just a README.

### 5.9 Memory / RAG

**What is there now.** ChromaDB + SentenceTransformer, with a lexical-hashing fallback that
announces itself. There is already a `chroma_db.incompatible-bak` directory on disk — evidence of a
migration that broke.

**Recommended:**

1. **`sqlite-vec` or LanceDB instead of ChromaDB.** For a single-user, single-process, embedded
   store, Chroma is a server-shaped dependency with a migration history that has already bitten
   this project. `sqlite-vec` is one file, no server, no migrations, and trivially backed up.
   LanceDB if you want versioning and larger scale.
2. **EmbeddingGemma (308M, 2025)** or **bge-m3** for embeddings — both far stronger than
   MiniLM-class models, both multilingual (which `cross_lingual_query` needs), and EmbeddingGemma
   is explicitly designed for on-device use.
3. **Add a reranker** for the voice-manual path: a small cross-encoder (`bge-reranker-v2-m3`) over
   the top-20 makes "did I leave my keys on the table" work far more reliably than raw vector
   similarity.
4. **Keep the forgetting curve.** Temporal decay and capacity enforcement are unusual and correct
   for this application; carry them across to whatever store you move to.

### 5.10 Runtime, latency and deployment architecture

1. **Move detection onto the phone.** This is the largest architectural upgrade available and it
   dissolves the open frame-age problem rather than debugging it. YOLO11n/YOLOv8n INT8 via
   **NNAPI**, the **Qualcomm QNN delegate** or **TFLite GPU** runs at 30+ fps on the S23 FE's
   Snapdragon 8 Gen 1. The phone then sends *detections* (a few hundred bytes) instead of JPEGs
   (108 KB raw, 5.4 KB stripped), and the laptop becomes optional — which also fixes the
   architecture's biggest practical weakness: *the laptop is a mandatory relay for the caregiver's
   location feed.*
2. **Settle the frame-age question with the tool you already wrote.** `tools/clock_domain_probe.py`
   exists for exactly this. A timestamped round-trip probe separates "the phone is buffering" from
   "the two clocks disagree". Do that before any more speculative fixes — one hypothesis has
   already been disproven and reverted, which is the right outcome and an expensive one to repeat.
3. **Newest-frame-wins at the source.** The phone should drop stale frames before they are framed,
   not after they cross the wire. `PacketQueue.kt` already has tiered eviction — make frames the
   most-evictable class and log the drop count into the session stats.
   Note that `ZMQ_CONFLATE` is **not** the answer: it silently discards every multipart message, so
   the obvious fix delivers zero frames with all counters reading zero (BUG-50).
4. **One CUDA stream, IO binding, CUDA graphs.** `ort.IOBinding` with pre-allocated device tensors
   removes a host↔device copy per frame; CUDA graph capture removes per-launch overhead on a fixed
   shape. Together, worth several milliseconds on a 3050.
5. **Stop re-encoding JPEG to draw boxes.** `DRAW_DETECTION_BOXES` costs a full decode-draw-encode
   per frame (~2–4 ms plus quality loss) purely so the dashboard can see boxes. Send the detection
   list over the WebSocket and draw them in the browser on a canvas overlay. Free.
6. **Reduce the process count.** Six languages is defensible for the *watchdog* boundary and the
   *capture* boundary. It is much harder to defend for physics (§5.4.6), or for having two vision
   implementations that drift apart. Fewer processes means fewer boot-order dependencies — and
   three separate boot-layer defects (BOOT-01/02/03) meant `Boot-System.bat` had never actually
   started the system it documents.
7. **Containerise for real, or delete `docker-compose.yml`.** It currently names four Dockerfiles
   that do not exist and gets quoted as evidence the system containerises.
8. **Pin and cache the Python environment.** `requirements.txt` is well split into required and
   optional with documented degradations — that discipline is good. Move to `uv` plus a lockfile
   (`face_recognition_service/` already does this with `uv.lock`) so the orchestrator's environment
   is reproducible too.

### 5.11 Safety, security and governance

1. **`IPC_SECRET` is sent as plaintext on the first line of a loopback TCP socket.** On a
   single-user laptop that is defensible; the moment anything is exposed beyond loopback it is not.
   Move the Rust heartbeat to a **Windows named pipe / Unix domain socket with OS ACLs**, or wrap
   it in mTLS. The UDP command channel on :5557 has the same property with the added problem that
   UDP is trivially spoofable — the allowlist and rate limit mitigate but do not remove it.
2. **The caregiver link is LAN-only with a shared bearer token.** For real deployment this needs a
   relay with TLS, per-device credentials and revocation. Say so explicitly, rather than letting
   the LAN limitation read as a temporary inconvenience — a caregiver app that only works in the
   same building is a very different product from one that does not.
3. **Widen the deterministic veto, narrow the model's authority.** `ShadowEvaluatorAgent` is the
   right shape: rigid, deterministic, runs before the probabilistic vote. Every new safety rule
   should go there, not into a prompt.
4. **Add a watchdog on the watchdog's own inputs.** Rust currently trusts the heartbeat JSON's
   fields; it should also assert *freshness* (a heartbeat with a stale timestamp is worse than no
   heartbeat) and *plausibility* on each field it acts on.
5. **Formalise the honesty pattern as tests.** It is the best thing about this codebase — `n/r`
   instead of `0`, `depth_m: None` instead of a plausible number, `derived: true` surfaced, and a
   banner that says "the phone held the connection open; audible playback is not proven from this
   end". `tests/test_critical_paths.py` already asserts some of these strings. Assert all of them,
   so a future refactor cannot quietly restore a confident lie.
6. **Get the C++ QA gate honest.** Either fix the tracker so `--verify` passes at 95 % F1 on
   *realistic* data (see §5.2.9 — measure HOTA on real recordings, not synthetic recurring clutter),
   or replace the gate with one that measures something meaningful. A permanently red gate trains
   people to ignore it.
7. **User testing.** The largest unaddressed risk is not technical: no blind or low-vision user has
   tested this. Every speech, cadence and threshold decision in the codebase is currently an
   engineer's guess. This should outrank every model upgrade on this list.

### 5.12 Prioritised roadmap

**Tier 1 — highest value, lowest risk (do these first)**

| # | Change | Why |
|---|---|---|
| 1 | **ByteTrack second association pass** | Cheap, no new model, directly fixes the documented low-confidence-when-it-matters failure |
| 2 | **Gyro-driven camera-motion compensation in the tracker predict step** | The data is already streaming and unused; head motion currently contaminates every velocity |
| 3 | **TensorRT FP16 for YOLO + depth** | 2–3× on the whole perception stage; the env var already exists with nothing behind it |
| 4 | **Settle frame age with `clock_domain_probe.py`** | The one open latency cause, and a tool already exists for it |
| 5 | **Draw boxes client-side, drop the JPEG re-encode** | Free milliseconds and free image quality |
| 6 | **Piper TTS + streaming synthesis** | Removes the last network dependency on the speech path and ~300 ms per utterance |

**Tier 2 — high value, moderate effort**

| # | Change | Why |
|---|---|---|
| 7 | **Open-vocabulary detection (YOLO-World / YOLOE)** | The single biggest capability gain; COCO contains no navigation hazards |
| 8 | **Metric depth (UniDepthV2 / Metric3Dv2); delete the affine scale hack** | Removes a whole subsystem of heuristics and makes depth obstacles first-class |
| 9 | **Metric-space EKF per track** | Fixes the root cause that `MAX_SPEED_CAP_MPS` and HAZARD-01 currently paper over |
| 10 | **openWakeWord + faster-whisper + Silero VAD** | Offline, faster, private; removes a cloud round trip from the wake path |
| 11 | **Consolidate the three trackers into one** | Ends the silent drift between `SafetyConstants.h` and the code that actually runs |
| 12 | **HOTA/IDF1 evaluation on annotated real walks** | You cannot improve tracking you cannot measure |

**Tier 3 — architectural**

| # | Change | Why |
|---|---|---|
| 13 | **On-device inference (NNAPI / QNN)** | Dissolves frame age; makes the laptop optional |
| 14 | **ORCA instead of Social Force; 2-D TCPA/DCPA; probabilistic thresholds** | Correct algorithms for the actual question |
| 15 | **One modern small VLM (Gemma 3 4B / Qwen2.5-VL-3B) replacing LLaVA-1.5 + Mistral-7B + BART** | Better, smaller, and removes a text-NLI model from safety judgements |
| 16 | **Delete or in-process the Julia tier** | Its cost in boot fragility and latency exceeds its benefit |
| 17 | **Free-space segmentation + haptics + earcons** | "Where can I walk", and sub-speech-latency cues |
| 18 | **Testing with blind and low-vision users** | Outranks everything else on this list |

---

## Part 6 — Build, boot, test

### 6.1 Prerequisites

Windows 10/11 · Python 3.11 or 3.12 · Rust (rustup) · Julia 1.12+ · Node 18+ ·
MSVC / Visual Studio 2022 Build Tools · Android SDK platform-tools (`adb`) · Flutter SDK ·
NVIDIA driver plus a CUDA-capable GPU (built and measured on an RTX 3050 6 GB Laptop).

### 6.2 First run

```powershell
cd Brand_New_Day-main
copy .env.example .env
#   set IPC_SECRET and DASHBOARD_API_KEY to random strings (openssl rand -hex 24)
#   set OPENCV_DLL_DIR to <repo>\opencv\build\x64\vc16\bin
echo VITE_DASHBOARD_API_KEY=<same as DASHBOARD_API_KEY> > ui_dashboard\.env

Setup-Dependencies.bat        # toolchain + deps + ~9 GB of models  (NEVER RUN END TO END — see §4.3)
python download_models.py     # models only. Exports ONNX at 416 — do NOT change to 640 for the C++ path
build_ext.bat                 # builds python_engine/blind_vision*.pyd (already built in this checkout)
```

### 6.3 Boot

```powershell
Boot-System.bat               # does all of the below, in order, including the adb forwards
```

Manual order — **Rust must be first**, because `zmq_hub_loop` opens its :9000 connection during
Python's startup event:

```powershell
cd rust_governance && cargo run --release          # export IPC_SECRET first if running by hand
julia julia_engine\bridge.jl
adb forward tcp:9100 tcp:9000 ; adb forward tcp:9101 tcp:9001
python python_engine\bridges\phone_bridge_process.py
cd python_engine && uv run python run_server.py    # NOT `python -m uvicorn main:app` — see BOOT-06
cd ui_dashboard && npm run dev
```

| What | Where |
|---|---|
| Engineer dashboard | http://localhost:3000 (**verify the port** — BOOT-05) |
| Caregiver web panel | http://&lt;laptop-LAN-IP&gt;:8000/admin |
| Caregiver Android app | `admin_app/build/app/outputs/flutter-apk/app-release.apk` |

### 6.4 Tests

```powershell
cd python_engine ; pytest tests/ test_phase1.py test_phase0_websocket.py -q
cd rust_governance ; cargo test
julia julia_engine\test_physics.jl
cd ui_dashboard ; npx tsc -b ; npm run lint ; npm test      # npm test is NOT in CI
cd admin_app ; flutter test
cd "blind app" ; flutter test ; py -m unittest discover -s tests
cd "blind app\android" ; .\gradlew :app:testDebugUnitTest
BlindAssistant.exe --verify                                 # currently exits 1 — see §4.3
```

### 6.5 Diagnostics — run these before trusting a session

```powershell
python tools\phone_preflight.py            # both adb forwards + the device
python tools\audio_loopback_check.py       # a real tone through the real wire format — then LISTEN
python tools\clock_domain_probe.py         # is the frame age real, or a clock artefact?
python tools\gyro_probe.py                 # does the gyroscope actually reach the laptop?
python tools\detection_viewer.py           # live boxes, independent of the orchestrator
python tools\fake_gps_publisher.py         # a synthetic walking phone, for testing the map alone
python tools\latency_benchmark.py --compare tools\latency_baseline.json
python tools\thermal_probe.py --minutes 20
```

---

*Everything above was read out of the source in this checkout. Where a number or a status came from
an existing document rather than a re-measurement in this pass, it is labelled. If you change
something here, change the folder README too — the two are meant to agree.*
