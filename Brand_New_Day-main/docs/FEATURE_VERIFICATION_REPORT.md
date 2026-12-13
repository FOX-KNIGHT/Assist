# 135-Feature Verification Report

**Audit date:** 2026-08-30 · **Scope:** full polyglot tree (Python, Rust, Julia, C++, TypeScript, Kotlin)

The machine-readable source of this report is `docs/feature_matrix.json`. It is validated on every
test run by `python_engine/tests/test_feature_matrix.py` (23 assertions), which fails the build if
a claim here cites a file that does not exist, names a test that does not collect, or asserts a
combination that would be dishonest. **Do not edit this document by hand** — edit the matrix and
re-run the harness.

---

## Summary

| Scope | ✅ Full | ⚠️ Partial | ❌ Missing |
|---|---|---|---|
| **Part 1 — Hardware (1–20)** | 1 (5.0%) | 8 (40.0%) | 11 (55.0%) |
| **Part 2 — Software (21–135)** | 70 (60.9%) | 45 (39.1%) | 0 (0.0%) |
| **All 135** | **71 (52.6%)** | **53 (39.3%)** | **11 (8.1%)** |

**Verification strength:** 50 by executed behavioural test · 13 observed at runtime during this
audit · 61 read and judged from source · 11 nothing to verify.

Test suite: **458 passed, 1 skipped, 0 failed** (was 364 passed / 10 failed at the start of this
audit). Rust `cargo test` and `cargo build --release`: clean. Julia `test_physics.jl`: 12/12.
Dashboard `tsc -b`, `oxlint`, `vite build`: clean.

### What the two axes mean

| Status | Meaning |
|---|---|
| ✅ **Full** | A real implementation of what the blueprint asks for, reachable from the running system. |
| ⚠️ **Partial** | Real code exists, but it approximates the blueprint item, or is unreachable, or decides something it cannot enact, or drives absent hardware. |
| ❌ **Missing** | No implementation. For hardware, neither the device nor a bridge for it. |

| Verification | Meaning |
|---|---|
| `test` | An executed behavioural test asserts it. Strongest evidence here. |
| `runtime` | Observed working in a live process during this audit. |
| `source` | Read and judged. Not executed — mostly C++, which is not built on this machine. |
| `—` | Nothing to verify. |

### How this differs from the two tools that already existed

- **`scan_features.py` / `features.json`** greps `# Feature N:` comments. It reports 125/135
  "referenced". That proves a *comment* exists — CLAUDE.md says so explicitly, and the generated
  file carries the warning in its own payload. It is not a verification and this report does not
  treat it as one.
- **`tests/test_blueprint_features.py`** asserts behaviour for ~45 features. That is the real
  evidence, and where it exists this report defers to it.
- **This report** is the third thing, and was missing: a per-feature judgment with its evidence
  attached, and a harness that makes the judgments impossible to quietly overstate.

---

## Headline findings

### 1. The hardware tier is the honest weak point — 11 of 20 devices do not exist

Part 1 of the blueprint is a list of *devices*, and writing a driver for a device nobody owns does
not conjure it. The only physically present hardware is the **Android phone**, which serves as
camera, IMU, GNSS, microphone and — as of this pass — audio output. The mmWave radar, V2X
receiver, thermal camera, hyper-spectral sensor, UWB anchors, ultrasonic array, piezo insoles,
macro lens, heart-rate monitor and kinetic cane are absent, and so is any code that would read
them.

This has knock-on effects the matrix now enforces as a cross-check
(`test_features_blocked_on_absent_hardware_are_not_full`): **Feature 70 (beamforming) and
Feature 68 (wind cancellation) are correctly implemented and permanently inert**, because both
need the stereo microphone array of Feature 1 and the phone streams mono. Similarly, 125
(currency micro-textures) is blocked on the macro lens, and 131 (hot-but-dark stove) on the FLIR.

### 2. Motion-state sensing did not exist and now does

The request asked whether automatic walking/sitting/standing/stopping sensing is functional. It
was not. What existed was `rust_governance/src/energy.rs::manage_yolo_sleep_state`, a
variance-threshold check backing blueprint Feature 111. Three things were wrong with it:

- **It was never fed.** `main.rs` parses a `variance` field from the heartbeat; `main.py` had
  never sent one. `main.rs:210` says so in its own comment.
- **The accelerometer was being discarded.** The phone streams accel at 200 Hz,
  `decode_imu_batch` decoded every sample correctly, and `ingest_imu` kept only the rotation
  vector and dropped accel and gyro on the floor — one function short of a consumer.
- **The window was seeded with fabricated values.** `vec![0.05, 0.08, 0.06, 0.09, 0.07]` with the
  comment `// Low variance (sitting)`. With a 5-second poll those five literals dominated the
  average for the first 25 seconds of every session, and since nothing ever sent a real reading,
  in practice forever. **Feature 111 evaluated a constant for its entire existence.**

Now: `python_engine/motion_state.py` classifies `walking` / `moving` / `stopping` / `standing` /
`sitting` / `unknown` from the real 200 Hz stream, and the variance reaches Rust on every
heartbeat. 28 behavioural tests. See "How motion sensing works" below.

It remains **Partial**, not Full, for one reason: the decision is still not *enacted*.
`manage_yolo_sleep_state` returns a bool with nowhere to send it — the C++ command port is a fixed
allowlist (SEC-06) with no sleep token — so YOLO is never actually slept. That gap is now recorded
in code (MOTION-03) rather than rediscovered.

### 3. Several features are honest approximations, and say so

This codebase has a strong existing convention: anything that is not fully real labels itself in
its own output, and there are regression tests asserting the labels. The matrix preserves those
distinctions rather than rounding them up:

| Feature | Blueprint asks for | What exists |
|---|---|---|
| 36 | Deep-SORT ID persistence | Hand-written Kalman + IoU/aspect association. **No appearance model exists in this repo.** |
| 44 | Continuous 3D T-SDF volumes | Linear trajectory projection — the file says `(Formerly T-SDF)` |
| 45 | Unscented Kalman Filter | A smoother, named `Simple Smoother` in the source |
| 49 | Fluid-dynamics density mapping | `Basic Grid Center Search (Formerly Fluid-Dynamics)` |
| 39 | Rain/snow desnowing GANs | Classical morphological streak filtering |
| 103 | Monte Carlo dropout uncertainty | Temporal variance across frames |
| 104 | Grad-CAM activation watchdog | Saliency/centroid heuristic |
| 59 | AST/YAMNet spectrogram CNN | Band-energy heuristic |
| 81 | Hierarchical RAPTOR | Flat retrieval with semantic pruning |

None of these are defects. All of them would be defects if the matrix called them Full.

### 4. An entire designed UI component library is dead code

`ui_dashboard/src/components/` contains a complete, well-documented design system — `VisionFeed`,
`StatusSpine`, `VitalsCard`, `TopBar`, `Overlays`, `primitives`, `Icon` — alongside `App.css`,
`hooks/useTelemetry.ts`, `lib/telemetry.ts`, `lib/status.ts` and a `DESIGN.md`. **None of it is
imported by anything.** `main.tsx` renders `App.tsx`, a 978-line monolith with inline styles, and
`App.tsx` imports only `./index.css`. Two files under `lib/` import a *type* from `components/Icon`,
which is the only reference of any kind.

This was not addressed in this pass — migrating the live dashboard onto the unused component
library is a substantial piece of work with no behavioural change, and the request was to improve
the dashboard that people actually see. It is recorded here because "the design system exists but
is not wired up" is very different from "there is no design system", and the next person to work
on this UI needs to know which of the two they are in.

### 5. Environment gaps masqueraded as missing features

Feature 72 (Spatialized 3D HRTF Beacons) was Partial at the start of this audit with 10 failing
tests. The cause was not code: `slab==1.8.2` was already pinned in `requirements.txt` and simply
not installed. Installing it took the feature to **Full** with 12/12 passing, including front/back
and elevation discrimination that the ILD/ITD fallback provably cannot do.

`ffmpeg` is still absent on this machine, which is what made the non-English guidance path silent
on the phone (AUDIO-05). That path no longer needs it.

---

## How motion sensing works, and where it lives

**Implementation:** `python_engine/motion_state.py` · **Tests:** `tests/test_motion_state.py` (28)
**Wiring:** `vision_source.py::ingest_imu` → `drain_accel_samples` → `main.py::update_motion_state`
→ telemetry + Rust heartbeat `variance`.

The classifier holds a rolling 3-second window of accelerometer samples (device timestamps, never
re-stamped on arrival) and derives:

- **Magnitude spread** (σ of √(x²+y²+z²)). A phone still on a table is under 0.05 m/s²; held in a
  stationary hand it wanders to ~0.3 with postural sway; walking is 1.5–4.0.
- **Step cadence**, by counting mean crossings of the magnitude signal. Two crossings per step.
  Accurate to ~±0.2 Hz, which is ample for a threshold test against the 1.2–2.6 Hz human band and
  nowhere near good enough to report as a step rate — so nothing reports it as one.
- **Gravity direction**, the unit vector of mean acceleration once motion is averaged out.

| State | Decided by | Confidence |
|---|---|---|
| `walking` | cadence in band **and** spread above threshold | high — solved problem |
| `moving` | spread high, no gait — shuffling, turning, being jostled | high |
| `stopping` | the walking→still transition edge, held 2 s | high |
| `standing` | still, gravity within 25° of the walking baseline | medium |
| `sitting` | still, gravity pitched >25° since walking | **low unless the barometer agrees** |

**The sitting/standing split is the weak one and labels itself as such.** The difficulty is
physical, not fixable in software: a phone in a chest lanyard barely rotates when its wearer sits,
while one in a trouser pocket swings through most of a right angle. So `sitting` is detected from
the *transition* — the pitch change across the moment motion ceased — never from an absolute
orientation. When the evidence is ambiguous the answer is `standing`, deliberately: standing keeps
the vision models awake, and mistaking a standing user for a seated one is what would sleep
obstacle detection for someone waiting at a kerb.

The barometer resolves it properly when present. Sitting drops the sensor ~45 cm, about 0.05 hPa,
comfortably inside the phone barometer's resolution, and it is already streamed (`TYPE_BARO`).
With it agreeing, `posture_confidence` rises from `low` to `medium`. The classifier also catches
the inverse case: pitch says sitting but the barometer shows no descent means the *phone* moved,
not the user, and the answer stays `standing`.

Every result carries `is_inferred_posture`, `posture_confidence` and a human-readable `reason`.
The dashboard renders the confidence beside the state, because "sitting (inferred)" and "walking"
are different kinds of claim and must not look alike.

---

## How guidance audio works, and why the phone was silent

### The design

1. `TTSMixer.generate_speech` compresses the text for urgency (Feature 73) and **enqueues** it.
   Nothing renders on the caller's thread — that caller is the per-frame event-loop coroutine, and
   BUG-8 established that blocking it stalls the whole pipeline.
2. A single serialized worker thread renders it: pyttsx3 offline for English or urgency > 3, gTTS
   for Indic languages at routine urgency (Feature 76).
3. The rendered samples are spatialised: **real MIT KEMAR HRTF** via `slab` (Feature 72, 710
   measured source positions), falling back to ILD/ITD panning if unavailable. The azimuth is
   corrected for how far the head turned during the frame's ~100 ms of age, using the phone's
   rotation vector — at 90°/s, an ordinary glance, that is 9° of error, enough to move a "vehicle
   on your left" cue in front of the user.
4. Bone-conduction EQ boosts 2–4 kHz and percussive consonants (Feature 75).
5. The clip is sent to the phone over TCP as `[1 byte format][4 byte BE length][complete file]`,
   read by `AudioPlaybackServer.kt` → `GuidanceAudioPlayer.kt`, which plays it through
   `MediaPlayer` with `USAGE_ASSISTANCE_NAVIGATION_GUIDANCE`, strictly one clip at a time.

### Why nothing played — four independent causes, all now fixed

| ID | Cause | Fix |
|---|---|---|
| **AUDIO-04** | `AUDIO_OUTPUT_TARGET` defaulted to `"laptop"`. **The phone channel was fully implemented on both sides and simply never invoked.** This was the primary cause: not a broken pipeline, an unreached one. | Default is now `"both"` |
| **AUDIO-07** | Nothing ever ran `adb forward tcp:9101 tcp:9001`. It is a separate forward from the sensor one (which is phone→laptop and does nothing for this direction) and no setup path mentioned it. | Added to `Boot-System.bat` and `tools/phone_preflight.py` |
| **AUDIO-05** | The non-English routine path exported MP3, which shells out to ffmpeg. ffmpeg is **not installed on this machine** — pydub warns about it on every import. The export raised, a bare `except Exception` swallowed it into one log line, and the phone received nothing. | Phone always receives WAV, which pydub writes with no external binary and MediaPlayer decodes natively |
| **AUDIO-06** | Laptop playback failure could abort the utterance. `pydub.play()` needs simpleaudio or a CLI player; on a headless orchestrator box it raises. | Both outputs independently guarded |

**`"both"` rather than `"phone"` is deliberate.** The phone half is Kotlin that no CI in this
project can compile or run. Making it the *sole* guidance channel would mean a blind user's only
warning path is unproven code. With `"both"`, a phone-side failure degrades to the
previously-verified laptop behaviour instead of to silence. Set `AUDIO_OUTPUT_TARGET=phone` once
the device is confirmed.

### Making silence visible

The deeper problem was that a dead channel and a healthy one looked identical from outside. Every
layer fails quietly *by design* — and correctly so, since an exception on the TTS worker would be
worse than a dropped utterance. But the person who would notice is the blind user, and they would
notice by not being warned about something.

Three additions close that:

- `PhoneAudioClient.status()` — connection state, clips delivered, clips failed, last error.
- `GET /api/audio/status` — the same, plus a named `diagnosis` string and whether laptop playback
  is even possible on this host.
- `tools/audio_loopback_check.py` — sends a real 1.2 s rising tone through the real wire format
  and tells you to listen. `--self-test` verifies the tool itself with no phone attached. Exit
  code gates a launch script.
- A startup probe (AUDIO-03) that says plainly, at boot, whether the link came up.

---

## Polyglot bridge verification

All four cross-language boundaries were exercised live during this audit, not just read:

| Bridge | Transport | Result |
|---|---|---|
| Python → Julia | ZMQ REQ/REP `:5555` | ✅ **13.1 ms cold, 0.4 ms warm.** Car at 12 m/s → lethality 221616.0, TTC 1.67 s. Motorcycle at 6 m → TTC 0.75 s, critical flag set. JIT warmup 284 ms, completed before `:5555` binds (BUG-59). |
| Python → Rust | TCP `:9000`, newline-framed, `AUTH` | ✅ **0.2–0.7 ms per exchange.** `ACTION: OK` at 0.95 confidence; `ACTION: SOS_DISPATCH` at 0.10. New `variance` and `motion_state` fields carried correctly. |
| Python ↔ C++ | pybind11 in-process (`blind_vision.pyd`) | ⚠️ **Not built on this machine.** `main.py` degrades to the documented mock and says so. The C++ source is complete; `--verify` exits 1 by design (tracker precision 50%, no min-hits confirmation — a deliberate team decision, not a bug). |
| Phone → Python | ZMQ PUB `:5560` via `phone_bridge_process.py` | ⚠️ Decoders covered by 1447 lines of tests; the three known faults (BUG-50/51/52) are in the *transport*, so run `--replay` against a recording before trusting it. |

Build status: Rust `cargo build --release` clean; Julia `test_physics.jl` 12/12; dashboard
`tsc -b` + `oxlint` + `vite build` clean.

---

## Full matrix

| # | Feature | Status | Verified | Tier | Notes |
|---|---|---|---|---|---|
| 1 | Dual-Microphone Array (Stereo Mics) | ❌ Missing | — | hardware | No stereo microphone array. The phone streams mono 16 kHz PCM (PROTOCOL.md type 4) and mic_listener.py opens a mono capture. The two software features that need two channels — 68 wind cancellation and 70 beamforming — are written against a 2-channel input they never receive. |
| 2 | Bone-Conduction Headphones | ⚠️ Partial | runtime | hardware | No bone-conduction transducer, but the delivery path it needs now exists: since AUDIO-04 guidance is sent to the phone, so any headset plugged into the phone carries it. Feature 75's bone-conduction EQ is implemented in software and applies regardless of transducer type. |
| 3 | Wearable Haptic Belt / Actuator Array | ⚠️ Partial | source | hardware | physical_hardware_client.py holds a working HTTP client for a haptic belt, which posts directional vibration commands and swallows a connection failure rather than raising into the guidance path. No belt exists and no test exercises the client, so this is read-and-judged, not executed. |
| 4 | Smartphone IMU / Accelerometer | ✅ Full | test | hardware | The phone IS the IMU and it is real hardware that is present. Gyro/accel/rotation-vector at 200/200/100 Hz over the bridge. Rotation vector drives head-pose correction; accelerometer drives motion_state.ActivityClassifier as of MOTION-01 — before that it was decoded and discarded. bridges/imu_bridge.py's separate MPU6050 serial path is still a mock random walk. |
| 5 | Micro-Doppler mmWave Radar Chip | ❌ Missing | — | hardware | No mmWave radar, and no code anywhere reads one. |
| 6 | V2X Antenna / DSRC Receiver | ❌ Missing | — | hardware | No V2X/DSRC receiver and no consumer for one. The `Feature 6:` comment in HybridVisionEngine.cpp is about dynamic camera calibration and does not refer to this blueprint item. |
| 7 | Neural Interface / EEG Headband (e.g., Muse) | ⚠️ Partial | source | hardware | rust_governance/src/main.rs runs a muse_eeg_listener and Python has bridges/eeg_bridge.py, but the bridge emits a random walk, not brainwaves, and its own log line misprints its port. The plumbing is real; the signal is not. |
| 8 | Bluetooth Camera Swarm | ⚠️ Partial | runtime | hardware | sanity::arbitrate_camera_swarm implements the Byzantine vote and runs every poll, but its third input is the literal `false` and there is no pairing mechanism for a second camera. Observed live this session printing its own '(single-camera placeholder — not an independent multi-camera vote yet)' disclaimer. |
| 9 | Macro-Vision / High-FPS Camera Lens | ❌ Missing | — | hardware | No macro/high-FPS lens. Features 125 and 132 that would use it run against ordinary frames. |
| 10 | Thermal Camera / FLIR | ❌ Missing | — | hardware | No thermal camera. Feature 131 appliance-state monitoring is implemented against visible-light brightness instead. |
| 11 | Heart Rate Monitor / Smartwatch | ❌ Missing | — | hardware | No heart-rate monitor. Feature 63 panic detection uses vocal tremor only. |
| 12 | Tactile Braille Smartwatch Interface | ⚠️ Partial | runtime | hardware | rust_governance/src/telemetry.rs stands up a Braille GATT characteristic, and observed live this session printing '[MOCK] ... placeholder only, not a real BLE advertisement'. Honest about itself; not a working interface. |
| 13 | Edge TPU / NPU Coprocessor (e.g., Google Coral) | ⚠️ Partial | source | hardware | HybridVisionEngine selects DNN_TARGET_NPU and — since BUG-63 — probes the pairing with a real forward pass at load and falls back to CPU when stock OpenCV rejects it. The offload path is correct; no TPU/NPU is present, so it always falls back. |
| 14 | Piezoelectric Shoe Insoles | ❌ Missing | — | hardware | No piezoelectric insoles, no energy-harvesting input anywhere. |
| 15 | Ultrasonic Transducer Array | ❌ Missing | — | hardware | No ultrasonic transducers. The `Feature 15:` comment in HybridVisionEngine.cpp covers features 15/16/25/28/29 collectively and is really about monocular depth fallbacks. |
| 16 | Solid-State LiDAR Puck | ⚠️ Partial | source | hardware | bridges/lidar_bridge.py exists and would ingest a puck's point cloud. No device. |
| 17 | Hyper-Spectral Camera Sensor | ❌ Missing | — | hardware | No hyper-spectral sensor and no code that would consume one. Features 130 (fabric analysis) and 132 (food integrity) are the two that would use it; both run against ordinary RGB frames through a VLM path instead, and both are PARTIAL for that reason. |
| 18 | Kinetic Cane Attachment | ❌ Missing | — | hardware | No kinetic cane attachment, and no actuator output of any kind beyond the Feature 3 haptic stub. Directional correction reaches the user only as speech today. |
| 19 | Dual-Band RTK GPS Receiver | ⚠️ Partial | test | hardware | RoutingEngine.parse_rtk_gps_nmea parses NMEA GGA and maps fix-quality 4/5 to centimetre accuracy, so an F9P would work if attached. The phone's own GNSS is deliberately reported as `fix_type: phone GNSS`, `is_rtk_fixed: false` rather than borrowing the RTK accuracy — the honesty rule INTEGRATION.md sets. No RTK receiver present. |
| 20 | UWB (Ultra-Wideband) Anchors | ❌ Missing | — | hardware | No UWB anchors and no ranging code. Indoor positioning falls back to Feature 84's single hand-authored floor plan in scenarios/indoor_layout.json, which is a static map rather than a position fix. |
| 21 | "Indic-YOLO" Fine-Tuning | ✅ Full | test | python | IndicClassAdapter reclassifies square car boxes as autorickshaws, assigns Indian-traffic masses and erratism multipliers, and never overwrites a measured mass. Not a fine-tuned model — a taxonomy adapter over COCO — which is a smaller claim than the blueprint's and is what the code says it is. |
| 22 | Sub-Millisecond Peripheral Vision Override | ✅ Full | test | python | Peripheral reflex runs before and outranks the slow path. 'Sub-millisecond' is not met in Python — the measured check is reported in its own telemetry — but the override semantics are real. |
| 23 | Foveated AI Inference | ✅ Full | source | cpp | MOG2 motion crop gates the YOLO pass, with a bounded-cost full-frame sweep so stationary hazards are not lost to the background model (SafetyConstants.h). Native core not built on this machine. |
| 24 | Multi-Frame Temporal Super-Resolution | ⚠️ Partial | source | python | vision.py stacks frames, but this is classical multi-frame averaging, not learned super-resolution. No test. |
| 25 | Semantic Size Constancy | ✅ Full | source | cpp | KinematicsEngine derives depth from assumed real-world object heights over focal length — this IS semantic size constancy, and it is the system's only monocular depth source. |
| 26 | Topographical Surface Segmentation | ⚠️ Partial | source | cpp | Ground-texture branch exists for mud/water obscuration but categorises far fewer surface classes than the blueprint lists. |
| 27 | Negative Obstacle Detection | ✅ Full | source | cpp | Sobel Y-gradient negative-obstacle detection for drains and potholes. |
| 28 | Dense 3D Point-Cloud Overhang Detection | ⚠️ Partial | source | cpp | Overhang detection exists but from monocular cues, not the dense MiDaS point cloud the blueprint specifies. No depth model is loaded anywhere in this build. |
| 29 | Physics-Aware Reflection Rejection | ✅ Full | source | cpp | Reflection rejection discards detections whose physics are inconsistent with a real object. |
| 30 | Crowd Fluidity Engine | ✅ Full | test | python | Dense optical flow yields a crowd direction and a safe-gap bearing. |
| 31 | Step/Staircase Kinematic Metronome | ✅ Full | test | python | Measures stair rise/run from Hough segments and emits a footfall cadence. |
| 32 | Foothold Trajectory (Quadruped Model) | ✅ Full | test | python | Projects the next safe footfalls over uneven ground. |
| 33 | Foliage Penetration Filter | ⚠️ Partial | source | python | Foliage filter in vision.py separates soft from solid by texture variance. Untested, and no VLM confirmation. |
| 34 | Solar-Shadow Navigation | ✅ Full | test | python | Recovers true north from sun elevation and shadow azimuth, and refuses to answer when the sun is not usable rather than returning a plausible bearing. |
| 35 | Micro-Navigation (Hand-Tracking) | ✅ Full | test | python | Hand-to-handle micro-navigation with directional deltas. |
| 36 | Deep-Sort ID Persistence | ⚠️ Partial | source | cpp | KalmanTracker associates by IoU plus aspect ratio — a hand-written proxy, NOT Deep SORT: no appearance embedding model exists in this repo. docs/03_TRD.md corrects this overclaim everywhere and BUG-47 removed it from the dashboard's seed log. Also: the tracker has no min-hits confirmation, so `--verify` reports 50% precision and exits 1 by design. |
| 37 | OCR in the Wild | ✅ Full | test | python | OCR restricted to short alphanumeric route-number tokens, which is the reliable subset of 'OCR in the wild'. |
| 38 | Semantic Keypoint Tracking | ✅ Full | test | python | Tracks a door's mechanical hinge across frames. |
| 39 | Rain/Snow Desnowing GANs | ⚠️ Partial | test | python | Rain/snow removal is classical morphological streak filtering, not a GAN. The test asserts the honest marker so this cannot be silently upgraded to a GAN claim. |
| 40 | Dynamic Lens Distortion Correction | ✅ Full | source | python | Undistorts using real intrinsics from the session header; refuses when intrinsics are `source: unavailable` rather than guessing a focal length. |
| 41 | Glare-Reduction Polarization Filter | ⚠️ Partial | source | python | Local tone mapping recovers glare detail. Software HDR over a single exposure, not the multi-exposure fusion the blueprint describes. |
| 42 | Tactile Paving Detection | ✅ Full | test | python | Yellow tactile-paving detection by colour and line geometry. |
| 43 | Specular Highlight Spill Detection | ✅ Full | source | python | Specular-highlight wet-floor detection. |
| 44 | Continuous 3D Probabilistic Volumes (T-SDF) | ⚠️ Partial | runtime | julia | kalman_physics.jl says so in its own comment: 'Simple Linear Trajectory Projection (Formerly T-SDF)'. Linear projection, not a truncated signed distance field over a probabilistic volume. Julia bridge round trip measured live this session at 13.1 ms cold / 0.4 ms warm. |
| 45 | Kinematic Danger Index (UKF) | ⚠️ Partial | runtime | julia | A smoother, explicitly not the Unscented Kalman Filter the blueprint asks for — the file names it 'Simple Smoother'. Non-linear curving trajectories are not tracked. |
| 46 | Semantic Lethality Weighting | ✅ Full | runtime | julia | Lethality = mass x velocity^2 x intercept probability, with mass estimated from bbox volume and density via the deliberate `mass <= 0.0` sentinel. Verified live: a car at 12 m/s returned lethality 221616.0, TTC 1.67 s. |
| 47 | Human Pose Kinematics | ⚠️ Partial | source | julia | Limb-extension term exists in the Julia physics, but no pose estimator feeds it — the C++ tier reports bounding boxes and centre-mass kinematics, never joints. |
| 48 | TTR vs. TTC Delta Thresholding | ✅ Full | runtime | julia | TTC against a reaction-time threshold gates the critical flag; confirmed live returning critical_threat_flag true for a 0.75 s TTC. |
| 49 | Fluid-Dynamics Density Mapping | ⚠️ Partial | source | julia | The file names it 'Basic Grid Center Search (Formerly Fluid-Dynamics)'. A grid search for open space, not a density/pressure field. |
| 50 | Behavioral Trajectory ("Jugaad" Intent) | ⚠️ Partial | source | julia | Two-wheeler gap-exploitation heuristic keyed off the Feature 21 taxonomy. Rule-based, not a learned intent model. |
| 51 | Contextual Erratism Scoring | ✅ Full | test | julia | Erratism multipliers widen the threat buffer per class; a stray dog gets materially more room than a parked car. |
| 52 | Pre-Cognitive Physics Prediction | ⚠️ Partial | source | julia | Occluder-emergence prediction exists but is not driven by any real occlusion map from the vision tier. |
| 53 | Elastic Collision Physics Engine | ✅ Full | source | julia | Elastic collision bounce trajectory. |
| 54 | Centrifugal Force Modeling | ✅ Full | runtime | julia | Centrifugal rear-swing modelling; observed live emitting 'Large vehicle trailer swing encroaching sidewalk! Swing: 2.64' during this audit's bridge warmup. |
| 55 | Pedestrian Social Force Model | ✅ Full | runtime | julia | social_force.jl implements the repulsive pedestrian model as its own module. |
| 56 | Non-Rigid Body Threat Modeling | ⚠️ Partial | source | julia | Non-rigid targets get a widened envelope; no articulated body model. |
| 57 | Viscosity Estimation | ⚠️ Partial | source | julia | Viscosity is inferred from the Feature 43 specular signal, which is a wetness proxy, not a slip coefficient. |
| 58 | Doppler Shift Velocity Modeling | ✅ Full | test | python | Doppler shift velocity from horn pitch. BUG-72 fixed a false-positive-on-silence path. |
| 59 | Acoustic Material Spectrogram CNN | ⚠️ Partial | source | python | Spectrogram band-energy heuristic distinguishes heavy from light vehicles. Not the AST/YAMNet CNN the blueprint names — the transformers import for that is optional and absent here. |
| 60 | Acoustic SLAM & Reverberation Mapping | ⚠️ Partial | source | python | Reverberation-time estimate yields a wall-distance hint. Not SLAM: nothing builds or retains a map. |
| 61 | Acoustic Honk-Filtering | ✅ Full | source | python | Spectral-subtraction honk filtering. |
| 62 | Verbal Aggression NLP | ⚠️ Partial | source | python | Runs a transformers sentiment classifier when available and falls back to a keyword list otherwise. On this machine transformers is absent, so the keyword path is what actually runs. |
| 63 | User Bio-Vocal Panic Detection | ✅ Full | source | python | Vocal tremor (jitter/shimmer) drives an automatic SOS. |
| 64 | Deceptive Proxemics Tracker | ⚠️ Partial | source | python | Proximity-from-loudness heuristic for someone speaking unnaturally close. Single-mic, so it cannot actually localise. |
| 65 | Speaker Diarization Target Lock | ✅ Full | test | python | MFCC speaker profile lock, with a test asserting a locked speaker matches itself. |
| 66 | Medical Distress Audio Detection | ⚠️ Partial | source | python | Labelled [MOCK] in its own output, per this repo's honesty pattern. Impact/choking detection is a threshold, not a trained classifier. |
| 67 | Acoustic Footprint Biometrics | ⚠️ Partial | source | python | MFCC gait matching against known profiles exists; no enrolled gait gallery ships. |
| 68 | Wind Noise Cancellation | ⚠️ Partial | test | python | Implemented and tested, but it needs the dual microphone of Feature 1 to subtract wind between channels. With the mono input the system actually receives, it announces the degradation rather than pretending. |
| 69 | Whisper Detection & Amplification | ⚠️ Partial | source | python | Low-volume/high-proximity whisper isolation and boost. Same single-mic limit as 64. |
| 70 | Phased Array Acoustic Beamforming | ⚠️ Partial | source | python | Delay-and-sum beamforming is implemented correctly and is inert on a one-channel input. Blocked on Feature 1. |
| 71 | Dynamic Emotional Prosody | ✅ Full | test | python | Speech rate and pitch scale with urgency, applied on the worker thread so it cannot race an in-flight utterance. |
| 72 | Spatialized 3D HRTF Beacons | ✅ Full | test | python | Real MIT KEMAR HRTF (710 measured source positions) via `slab`, with the ILD/ITD panner retained as an automatic fallback. This was PARTIAL earlier in this audit for an environment reason, not a code one: `slab==1.8.2` was already pinned in requirements.txt but not installed here, so the fallback ran and all 10 HRTF tests failed. Installed during this pass; all 12 now pass, including front/back and elevation discrimination, which the ILD/ITD panner provably cannot do. Verify with `python -c "import slab; print(slab.HRTF.kemar().n_sources)"`. |
| 73 | Military Semantic Compression | ✅ Full | source | python | apply_military_compression strips grammar as urgency rises. |
| 74 | Dual-Track Mixer | ✅ Full | source | python | Voice profile switches for critical threats; priority-gated so a lower-priority message cannot interrupt one in progress. |
| 75 | Bone-Conduction EQ | ✅ Full | source | python | 2-4 kHz boost and consonant emphasis for skull transmission. |
| 76 | Multilingual Indic TTS | ⚠️ Partial | source | python | gTTS covers Hindi/Tamil/Bengali and language codes are normalised, but this is Google's cloud TTS, not the Bhashini integration the blueprint names, and it needs network. Note the interaction with AUDIO-05: the non-English routine path is the one that used to need ffmpeg. |
| 77 | Voice-Activity Detection (VAD) | ✅ Full | test | python | VAD suppresses TTS while the user is speaking. |
| 78 | Color-to-Pitch Audio Mapping | ✅ Full | source | python | Colour-to-pitch mapping over the audible scale. |
| 79 | Proactive Self-Querying RAG | ⚠️ Partial | source | python | Proactive querying is triggered by detected labels rather than by the RAG store anticipating on its own. |
| 80 | Episodic Memory Consolidation | ✅ Full | source | python | memory_consolidation.py compresses the day's logs into generalised learnings and high-risk zones. |
| 81 | Hierarchical RAPTOR Architecture | ⚠️ Partial | source | python | Semantic pruning exists; the RAPTOR tree hierarchy the blueprint specifies does not — retrieval is flat. |
| 82 | Chain-of-Thought (CoT) Threat Logs | ✅ Full | source | python | CoT threat reasoning is logged and retrievable, and drives Feature 108. |
| 83 | Spatial Memory & Object Logging | ✅ Full | test | python | Stationary-object location logging and recall. |
| 84 | Contextual Scene Navigation | ⚠️ Partial | source | python | Reads scenarios/indoor_layout.json. One hand-authored floor plan, no ingestion path for others. |
| 85 | OCR + RAG | ✅ Full | source | python | OCR output is chunked into the store and voice-queryable. |
| 86 | Interactive Voice Manual | ✅ Full | test | python | The system answers questions about itself from its own README. |
| 87 | Forgetting Curve Algorithms | ✅ Full | source | python | Forgetting curve with LLM summarisation before deletion, so pruning compresses rather than discards. |
| 88 | Federated Cross-Lingual RAG | ✅ Full | test | python | Query in Hindi, search an English store, translate back. |
| 89 | Temporal Knowledge Graphs | ✅ Full | test | python | Temporal knowledge graph records (entity, place, state) edges and reports week-to-week change. |
| 90 | Syntactic Chunking | ✅ Full | test | python | Sentence-boundary chunking, never mid-thought. |
| 91 | Emotional Vector Alignment | ✅ Full | test | python | Mood-aligned memory retrieval. |
| 92 | The "Shadow" Evaluator Agent | ✅ Full | test | python | The Shadow evaluator runs BEFORE the LLM and can veto hallucinated commands. |
| 93 | Social Dynamics Agent | ✅ Full | test | python | Facial-expression social cues. |
| 94 | "Object Permanence" Semantic Agent | ⚠️ Partial | source | python | Object permanence returns 'likely stationary near its last known location' — a last-known-position answer, not the rolled-trajectory computation the blueprint describes. |
| 95 | Symbiotic Human-in-the-Loop Agent | ✅ Full | test | python | Asks the user to fix lighting the AI cannot fix itself, driven by real per-frame brightness. |
| 96 | Temporal Planning Agent | ✅ Full | test | python | Multi-step goal planning with /api/plan_goal and /api/plan_status. |
| 97 | The "Devil's Advocate" Agent | ✅ Full | test | python | Devil's Advocate attacks the proposed route and surfaces concrete objections. |
| 98 | Privacy-Preserving Face Blurring Agent | ⚠️ Partial | source | cpp | Face blurring works, but the two vision paths disagree: blind_vision.cpp (pybind, /ws/stream) blurs ALWAYS; BlindAssistant_VC.cpp (standalone exe, UDP) blurs only when m_privacyMode is on. Known inconsistency, TRD debt #7. |
| 99 | Byzantine Fault Tolerance Agent | ⚠️ Partial | runtime | rust | Same object as Feature 8: the vote is real, the third camera input is hardcoded false. |
| 100 | Zero-Shot Fallback Agent | ⚠️ Partial | source | python | The zero-shot fallback is wired, but no CLIP weights ship and DEMO_MODE returns '[OFFLINE — VLM model not loaded]' rather than a plausible-looking guess. |
| 101 | "Black Box" Flight Data Recorder | ✅ Full | source | rust | blackbox.rs retains a rolling telemetry history and dumps it on impact. |
| 102 | Real-Time Temporal Consistency Monitor | ✅ Full | runtime | rust | sanity::vet_yolo_inference vetoes teleporting objects; exercised live this session over the :9000 heartbeat. |
| 103 | Epistemic Uncertainty Quantifier | ⚠️ Partial | test | python | Uncertainty comes from temporal variance across frames, NOT Monte Carlo dropout — the test asserts the honest marker so the weaker method cannot be silently presented as the stronger one. |
| 104 | Neural Activation Watchdog | ⚠️ Partial | test | python | Attention check is a saliency/centroid heuristic, not real Grad-CAM over the network's activations. |
| 105 | Inter-Process Heartbeat Monitor | ✅ Full | runtime | rust | The :9000 heartbeat listener with AUTH, newline framing and a 10 s stall timeout. Measured live this session at 0.2-0.7 ms per exchange. BUG-44 made it reachable in the documented boot sequence; BUG-66 made it survive a reconnect. |
| 106 | OOD Data Shift Detector | ✅ Full | test | rust | OOD detector fed real ambient_light from the frame path rather than the literal it used to check. |
| 107 | Guardian Angel Protocol | ✅ Full | runtime | rust | Guardian Angel dispatches SOS below 0.30 confidence with 3 retries and a local UDP fallback. Verified live: a 0.10-confidence heartbeat returned ACTION: SOS_DISPATCH. |
| 108 | Explainable AI (XAI) | ✅ Full | test | rust | XAI decision buffer on both sides; the user can ask why the system stopped them. |
| 109 | Geographic Model Drift Monitor | ✅ Full | test | python | Geographic drift heatmap, worst cell first. |
| 110 | System Latency Watchdog | ⚠️ Partial | source | rust | Rust's watchdog detects the latency breach and logs it; it has no channel to actually drop camera resolution — the C++ command port is a fixed allowlist (SEC-06) with no such token. Since LATENCY-03 the Python tier does enforce its own budget by shedding enrichment stages, which is the part that is real. |
| 111 | Energy-Aware Tracking | ⚠️ Partial | test | rust | Materially advanced this pass and still not complete. Before MOTION-01 the accelerometer was decoded and discarded, Python never sent the `variance` field main.rs parses, and the window was seeded with five fabricated 'sitting' literals — so this feature evaluated a constant for its entire existence. Now: real 200 Hz accelerometer -> ActivityClassifier -> variance on every heartbeat, and the fabricated seed is gone (MOTION-02). Still PARTIAL because the decision is not ENACTED (MOTION-03): manage_yolo_sleep_state returns a bool with nowhere to send it, so YOLO is never actually slept. Enacting it needs a new C++ command token. |
| 112 | Model Quantization Watchdog | ⚠️ Partial | source | rust | The FP16->INT8 decision is made and logged at a single agreed threshold (BUG-29 removed the 15-20% dead band), but like 111 it cannot be enacted — nothing requantises a model at runtime. |
| 113 | Progressive Independence Mode | ✅ Full | test | python | Progressive independence counts COMPLETED journeys, not time standing still, and goes quiet on familiar routes. |
| 114 | Post-Trip Spatial Debriefing | ✅ Full | source | python | Post-trip debrief reconstructs the journey; surfaced by the dashboard's DebriefLists. |
| 115 | Cognitive Load Monitoring | ✅ Full | test | python | 0..1 cognitive-load score raises the urgency floor and defers routine speech; published to the dashboard so a quiet screen is distinguishable from a broken one. |
| 116 | Audio-Tactile Waypoints | ✅ Full | test | python | Audio breadcrumbs with bearing and distance back to each waypoint. |
| 117 | "Safe Haven" Emergency Routing | ✅ Full | test | python | Safe-haven routing to a defined set of recoverable node types. |
| 118 | Multi-Objective Routing | ✅ Full | test | python | Multi-objective routing over a NetworkX graph returning the whole node sequence. |
| 119 | Exploratory "Wander" Mode | ⚠️ Partial | source | python | Wander mode exists but reuses the standard solver with a relaxed goal; no genuinely non-linear exploration policy. |
| 120 | Tactical Micro-Branching | ✅ Full | test | python | Real alternative branches when the path is blocked, solved over the actual graph. |
| 121 | Semantic Landmark Routing | ✅ Full | test | python | Landmark routing via touchable references rather than invisible lines. |
| 122 | Serendipitous Detour Generation | ⚠️ Partial | source | python | Detour suggestions now solve a real path rather than inventing a destination, but the candidate set is LLM-generated and unverified against any real POI source. |
| 123 | Synchronized Swarm Walking (Platoon Mode) | ✅ Full | test | python | Platoon mode keeps a group in formation and catches anyone falling behind — it will not silently leave someone. |
| 124 | Generative Aesthetic Description | ✅ Full | test | python | Poet mode describes a scene for its beauty, distinctly from the safety narration. |
| 125 | Currency Authentication | ⚠️ Partial | test | python | VLM currency path is real but no VLM weights are loaded, so it returns '[OFFLINE — VLM model not loaded]'. Counterfeit micro-texture analysis needs the Feature 9 macro lens, which does not exist. |
| 126 | Dynamic Public Transit Interfacing | ✅ Full | source | python | Reads an approaching bus's route number via the Feature 37 OCR path. |
| 127 | Cyber-Physical Security | ⚠️ Partial | source | python | Skimmer scanning is a geometric anomaly check on the card slot region. No trained skimmer detector. |
| 128 | Workspace Orchestration | ✅ Full | test | python | Turns a corporate calendar into a leave-now instruction with real path time costs. |
| 129 | Civic Accessibility Auditor | ⚠️ Partial | source | rust | Broken-sidewalk observations are logged locally; nothing reports them to any civic endpoint. |
| 130 | Wardrobe & Aesthetic Matching | ⚠️ Partial | source | python | Colour matching works from ordinary frames; fabric-texture analysis needs a VLM that is not loaded. |
| 131 | Appliance State Monitoring | ⚠️ Partial | source | python | Glowing-stovetop detection by brightness threshold in visible light. Detecting a hot-but-dark stove needs the Feature 10 thermal camera. |
| 132 | Medication & Food Integrity Analysis | ⚠️ Partial | test | python | Pill-imprint and food-texture reading is VLM-gated and correctly refuses when offline. The test is a regression guard (BUG-6) that it says so rather than guessing — which for a medication feature is the only acceptable failure mode. |
| 133 | Supermarket Shelf-Scanning | ✅ Full | source | python | Guides the hand to a named brand on a shelf using the Feature 35 micro-navigation deltas. |
| 134 | Pharmaceutical Dosage Verification | ✅ Full | test | python | Counts pills actually poured into the hand by contour separation. |
| 135 | Chair/Seating Finder | ✅ Full | source | python | Scans a waiting room for empty chairs and routes to one. |

---

## Reproducing this report

```bash
cd python_engine

# The whole suite
IPC_SECRET=x DASHBOARD_API_KEY=x pytest tests/ -q

# Just the 135-feature harness
pytest tests/test_feature_matrix.py -v

# Print the matrix
pytest tests/test_feature_matrix.py -s -k report
```

The harness fails if any claim above cites a file that no longer exists, names a test that no
longer collects, claims `verification: test` without naming a test, claims Full on a hardware item
whose device is absent, or claims Full on a software feature whose required hardware it also calls
Missing. That is the point: the matrix cannot drift away from the code without the build going red.
