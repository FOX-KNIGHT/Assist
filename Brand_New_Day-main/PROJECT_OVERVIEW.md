# Blind Assistant — Project Overview

**A wearable navigation aid for blind and low-vision users, with a live monitoring app for a caregiver.**

This document is written to be presented from. Section 1 is the story; sections 2–6 are the
engineering; section 7 is what is measured and verified; section 8 is what is honestly not
finished. Numbers in this document are measurements taken on the real hardware, not targets — where
something is unverified it says so.

---

## 1. The problem, and the shape of the answer

A white cane finds obstacles roughly one step ahead, at ground level, by touch. It cannot tell you
that the thing ahead is a parked car rather than a wall, that a branch is at head height, or that
the car is *moving toward you*. Guide dogs solve more of this and are scarce and expensive.

The goal here is narrow and physical: **give the user the two facts a sighted person uses to avoid
a collision — which way is clear, and what the obstacle is — soon enough to act on them.**

Three consequences drive every design decision that follows:

1. **Latency is a safety property, not a performance metric.** A correct warning about a scene from
   four seconds ago is a wrong warning. Walking pace is ~1.4 m/s, so every second of delay is 1.4 m
   of ground the warning did not cover.
2. **The output is speech, and speech is slow.** A sentence takes 2–3 seconds to say. The system can
   afford to say very little, so what it says has to be the *most important* thing, expressed in
   words a walking person can act on without thinking.
3. **The user cannot see an error message.** Every failure has to either degrade into something
   still useful or announce itself out loud. A silent failure in this system is the worst kind.

---

## 2. Physical setup

```
   ┌──────────────┐   USB / Wi-Fi   ┌──────────────────┐   Wi-Fi/LAN   ┌─────────────┐
   │  Phone       │ ══════════════▶ │  Laptop          │ ════════════▶ │ Caregiver's │
   │  (worn)      │  camera, IMU,   │  (in a rucksack) │   location,   │ phone       │
   │              │  GPS, baro,     │                  │   alerts      │             │
   │  ◀═══════════╪══ spoken        │  GPU inference   │               │ Blind       │
   │   guidance   │   guidance      │  + reasoning     │               │ Assistant   │
   └──────────────┘                 └──────────────────┘               │ Admin       │
                                                                       └─────────────┘
```

- **The phone is the sensor and the speaker.** It is worn; it sees what the user faces and speaks
  into their ear. It does no intelligence.
- **The laptop is the brain.** It has the GPU. It is carried but never looked at.
- **The caregiver's phone is read-only.** It shows where the person is and raises emergencies. It
  can send no commands — a monitoring app that could steer a blind person's navigation aid is a
  hazard, not a feature.

**Hardware this was built and measured on:** Samsung Galaxy S23 FE (SM-S711B) as the worn phone;
a laptop with an NVIDIA RTX 3050 6 GB (Laptop) as the engine.

---

## 3. What the user actually experiences

1. **Startup.** The system greets them so they know it is alive before they start walking — a blind
   user cannot check a status light.
2. **Walking.** It stays quiet. It speaks only when something matters, and when it does it says one
   short thing: **a direction they can take, then what the obstacle is.** For example
   *"Move right. Car ahead."*
3. **Asking it something.** They say **"Hey Assistant"**, then their question.

### The one rule the speech layer enforces: no numbers

Earlier versions said things like *"Obstacle at 2.4 metres, bearing 15 degrees, TTC 1.8 seconds."*
That is the system describing its own internal state. A walking person cannot convert "bearing 15
degrees" into a foot placement, and by the time they have tried, the situation has changed.

`speech_composer.py` composes every utterance as **`[immediate safe direction] + [object
identification]`** and has a function, `assert_speakable()`, that **refuses to emit any string
containing digits**. The maths still happens — it decides *what* to say. It never reaches the ear.

### Wake word

`wake_word.py` gates the microphone. It matches on the transcript **per word, with a similarity
ratio**, rather than exact-matching a phrase, because short phrases are exactly what speech
recognisers get wrong: "hey assistant" comes back as *"hey assistance"*, *"a assistant"*, *"he
assistant"*. Exact matching fails often enough that a user would conclude the feature is broken.

Bare "assistant" is deliberately **not** a trigger — it fired on any sentence merely mentioning the
assistant during testing. After waking, a 12-second window accepts follow-up speech without
repeating the phrase, because "Hey Assistant" / "take me to the kitchen" is how people actually
talk to devices.

---

## 4. Architecture

Six languages, each where it earns its place.

| Tier | Language | Role | Port |
|---|---|---|---|
| Sensor bridge | **Kotlin / Flutter** | Phone: camera, IMU, GPS, baro, mic, device state → laptop; plays guidance audio | 9000 / 9001 on device |
| Vision + orchestration | **Python** | GPU inference, fusion, speech, HTTP/WebSocket API | 8000 |
| Safety governance | **Rust** | Independent watchdog: SOS, thermal throttle, privacy lockdown | 9000 |
| Physics | **Julia** | Trajectory/kinematics for high-hazard vehicles | 5555 |
| Perception core | **C++** | Alternative CPU vision path (`VISION_BACKEND=auto`) | — |
| Dashboard | **TypeScript / React** | Engineer-facing live view | 3000 |
| Caregiver app | **Dart / Flutter** | Read-only 3D map + alerts | — |
| Face recognition | **Python (isolated venv)** | InsightFace `buffalo_s` identity sidecar | 8001 |

**Why the tiers are separate processes, not modules:** the Rust governance tier's job is to notice
that the Python tier has failed. A watchdog inside the process it watches is not a watchdog. The
face service is isolated for a concrete reason recorded in `INTEGRATION.md` — sharing a venv breaks
the C++/pybind11 ABI.

### Data path, phone → ear

```
phone camera ──JPEG──▶ TCP 9000 ──adb──▶ phone_bridge_process ──ZMQ :5560──▶ orchestrator
                                                                                  │
                                              YOLO11s (CUDA) ─┬─ Depth Anything V2 ┤
                                                              │                    │
                                              threat ranking ─┴─ speech composer ──┤
                                                                                   ▼
                                              phone :9001 ◀──WAV──  TTS  ◀─────────┘
```

**The wire format** (`PROTOCOL.md`) is a 13-byte header — `<BQI`: type, timestamp, length — and
eight packet types: `frame, imu, gps, baro, audio, devstate, header, framemeta`. Timestamps are the
phone's own capture clock; the laptop never stamps a frame on arrival, because that would fold
network jitter into the one number fusion depends on.

**Guidance audio** is a separate, one-way laptop→phone channel on its own port, deliberately kept
out of the sensor protocol: a bug in a new audio feature must not be able to regress the
hardware-verified sensor path.

### Models

| Model | Job | Where |
|---|---|---|
| YOLO11s (ONNX) | Object detection | GPU, CUDAExecutionProvider |
| Depth Anything V2 Small | Monocular depth, 252×252 | GPU |
| LLaVA + CLIP (GGUF) | Scene description on demand | CPU/GPU |
| Ollama `llama3` | Chain-of-thought scene reasoning | Local |
| SentenceTransformer + ChromaDB | Retrieval memory | Local |
| InsightFace `buffalo_s` | Face identity | Sidecar :8001 |

---

## 5. Three engineering decisions worth presenting

### 5.1 Depth without a depth sensor

A phone camera gives no distance. Two independent methods are used and cross-checked:

- **Assumed-height geometry.** For objects whose real-world height is known within useful bounds
  (a car, a person, a dog), the pinhole relation `depth = height_m × fy / box_height_px` gives a
  distance — using the phone's **factory `LENS_INTRINSIC_CALIBRATION`** (fx≈2873.6, fy≈2870.9 on
  the S23 FE), not a guessed focal length.
- **Learned relative depth.** Depth Anything V2 returns *affine-invariant inverse* depth: it knows
  what is nearer than what, but has no metres. Near-obstacle selection is therefore done as a
  **ratio against the corridor median**, never a percentile in metres — a percentile threshold on a
  scale with no units is meaningless.

**Where they disagree, the system says less.** `evaluate_threat()` takes a
`depth_is_trustworthy` flag, and for an object whose height is not in the known-heights list it
refuses to compute a time-to-collision and downgrades to a positional warning. Confident wrong
distances are more dangerous than admitted ignorance.

### 5.2 The failure that made everything else suspect

For a full session the laptop logged **`[TTS] Phone guidance-audio link UP`**, counted clips as
delivered, and the user heard nothing.

The cause was not in the audio code. The **APK installed on the phone was older than the source and
contained no audio server at all**:

```
Installed APK:  AudioPlaybackServer -> 0 matches,  GuidanceAudioPlayer -> 0 matches
                CameraCapture -> 10,               SensorCapture -> 10
```

Every laptop-side check passed because `adb forward` **accepts a connection locally before checking
that anything is listening on the phone**, then drops it. `connect()` succeeded. `sendall()`
succeeded, into a buffer adb discarded.

Two permanent changes came out of it:

1. **`_verify_peer_held()`** — the link counts as up only if the phone *holds* the connection open;
   an adb false-accept yields EOF within milliseconds. Validated against real adb, and the banner
   now reads *"phone held the connection open; audible playback is not proven from this end"* —
   claiming exactly what was established and nothing more.
2. **"Source present is not code running."** Verifying a phone feature now means grepping the
   installed artifact and reading the phone's own logcat, not trusting a laptop-side probe.

### 5.3 Latency: where the seconds actually went

Perception is fast. The pipeline is not, and the two are different numbers.

Measured live on the S23 FE + RTX 3050:

| | Measured |
|---|---|
| Perception stage (YOLO + depth, GPU) | 93–412 ms, **median 248 ms** |
| Full pipeline lap | 106–306 ms |
| **Age of the frame being processed** | **246 ms → 2.5 s → 4.2 s → 6.8 s, climbing** |

The frame age climbing while compute stayed flat is the whole story, and it has two separate
causes — one now fixed, one still open.

**Cause 1, fixed (LATENCY-11): the detector was queueing for a thread.** Called directly on a real
640×480 phone JPEG on this GPU, the perception stage costs:

| Sub-stage | Median |
|---|---|
| JPEG decode | 1.3 ms |
| YOLO11s inference | 10.9 ms |
| Depth Anything V2 | 13.4 ms |
| **whole `process_frame`** | **29.5 ms** (≈34 fps of headroom) |

The same work measured *inside* the running pipeline reported 93–412 ms, median 248. The gap was
not computation: the detector ran on `run_in_executor(None, …)`, Python's shared default thread
pool, which is also where LLaVA VQA generations and the `/api/describe` endpoints run — work that
takes seconds. When any of those were in flight the detector did not run late, it did not run at
all until a worker freed up, while its frame kept ageing. It now has a dedicated single-thread
executor, which is also correct on its own terms: `process_frame` drives one ONNX Runtime session,
so exactly one frame should ever be in flight.

**Cause 2, still open: the frame's own age.** An earlier version of this document blamed the
publisher's ZMQ queue (`SNDHWM = 200` ≈ 6.7 s of frames at 30 fps, against a measured 6.844 s).
That was a numerical coincidence, and testing it did not support it: sweeping the publisher queue
depth from 1 to 1000 across repeated runs of a publisher/consumer pair produced worst-case lags of
58–112 frames with no trend — run-to-run variance larger than any effect of the setting. The
change built on that hypothesis was reverted rather than shipped.

The remaining candidates, in order of how cheaply they can be settled: buffering on the *phone*
before the frames ever reach the laptop (the bridge reports `dropped=0`, meaning it received
everything the phone sent, in order — consistent with a phone-side queue); and clock offset,
since frame age is `laptop_now − phone_capture_timestamp` and the two clocks are never
synchronised. A timestamped round-trip probe would separate the two.

**Status: half fixed.** The thread-pool cause is fixed and measured. The frame-age cause is
still open, and is written up honestly rather than attributed to the first plausible-looking
number.

---

## 6. The caregiver app — *Blind Assistant Admin*

A Flutter app (Android + web from one codebase) showing one thing well: **where the person is,
how fresh that knowledge is, and any emergency.**

- **3D map.** MapLibre with **vector** tiles (OpenFreeMap Liberty) so the style's fill-extrusion
  layer has real OSM building heights to extrude. Raster tiles are flat pictures — no amount of
  camera tilt makes them stand up.
- **Fix age leads the panel, ahead of the coordinates.** A position is only as good as its age, and
  it is the number that says whether to trust the dot at all. It ticks on its own clock, so it
  keeps climbing when the engine goes quiet — exactly when a caregiver needs to see it climbing.
- **The accuracy circle is a real geographic polygon**, not a pixel-radius circle, so it stays true
  to scale at every zoom. Drawn only when the phone reported a radius; a missing value shows as
  `n/r` and is **never drawn as zero**.
- **Nothing is invented.** Bearing, speed and altitude stay nullable end to end — a bearing of 0.0
  is a claim of due north the phone never made. The battery row renders `—` unless the engine
  states the reading came from the *phone*, because the engine falls back to the laptop's battery
  and a mains-powered laptop at 84% beside a nearly-flat phone is the opposite of the truth.
- **Read-only, by design.**

Visually it follows Apple's Find My: full-bleed map under the status bar, translucent blurred
material for every control, a grabber-topped sheet with snap points, selection haptics, and one
motion curve for the whole app.

---

## 7. What is verified, and how

| Claim | Evidence |
|---|---|
| GPU inference is real, not a silent CPU fallback | `[GPU_VISION] YOLO11s on CUDAExecutionProvider` at boot; ORT falls back to CPU **silently** on a version mismatch, so the provider is printed |
| Phone → laptop streaming is lossless | 1668 frames, IMU, GPS, baro, audio, device state, **`dropped=0`** |
| Camera intrinsics are the real ones | `REAL INTRINSICS — fx=2873.6 fy=2870.9 (LENS_INTRINSIC_CALIBRATION)` |
| Phone plays guidance audio | Phone logcat: `AudioPlaybackServer: accepted audio connection`, then `MediaPlayer: No video` through to completion (~1.45 s for a 1.2 s clip) |
| Caregiver app gets live position | 13 GPS fixes in 25 s over `/ws/telemetry`, position changing |
| The telemetry channel is authenticated | No token → rejected; wrong token → rejected; correct token → accepted |
| Engine tests | **587 passed, 1 skipped** (`python_engine/tests/`, 20 files) |
| App tests | **17 passed** (`admin_app/test/`) |

**Two things that cannot be verified from the laptop, and are not claimed:** whether a human
actually heard a clip, and whether the map is showing the person's *true* position rather than a
plausible one. The system reports what it established and no more.

### A note on test suites

598 tests passed during the session in which the system was completely mute. Tests that inspect
source text prove the code says the right thing, not that the device does it. Every phone-side
claim in the table above is backed by a **device log or an artifact inspection**, not by a test.

---

## 8. Known limitations — stated, not buried

1. **Frame backlog (§5.3).** Measured, root-caused, fix designed, **not yet applied**.
2. **Language-model hallucination.** The Ollama chain-of-thought tier has described "crowds" and "a
   person with scissors" in scenes containing neither. It is used for enrichment, never for the
   reflex path — but it can still reach the user's ear.
3. **A text classifier judging physical safety.** When the larger model is skipped for RAM, a BART
   text classifier is asked questions about physical danger it was never trained for.
4. **Release builds needed R8 disabled** for the caregiver app, or MapLibre's platform view NPEs and
   the map renders black with no visible error. Diagnosed by bisecting on build type; the reason is
   recorded in `android/app/build.gradle.kts`.
5. **`Setup-Dependencies.bat` has never been executed end to end.** It is written and reviewed; it
   is not proven.
6. **Face recognition is newly enabled** and its identity-announcement path is not yet exercised on
   a live walk.
7. **Wireless mode for the phone link is implemented and unverified on device.**

---

## 9. Running it

```powershell
Setup-Dependencies.bat     # once, after cloning  (see limitation 5)
Boot-System.bat            # every time
```

| What | Where |
|---|---|
| Engineer dashboard | http://localhost:3000 |
| Admin web panel | http://<laptop-LAN-IP>:8000/admin |
| Caregiver app | `admin_app/build/app/outputs/flutter-apk/app-release.apk` |

**Phone, wired:** `adb forward tcp:9100 tcp:9000` and `adb forward tcp:9101 tcp:9001`, then **start
capture in the app** — the phone binds its ports with the capture session, not with the app being
open.

**Useful checks**

```powershell
python tools\phone_preflight.py          # both forwards + the device
python tools\audio_loopback_check.py     # a real tone through the real wire format — then LISTEN
python tools\fake_gps_publisher.py       # a synthetic walking phone, for testing the map alone
```

---

## 10. One-slide summary

> A worn phone streams camera, IMU and GPS to a laptop GPU that detects obstacles, estimates their
> distance from a single lens, ranks them by time-to-collision, and speaks one short sentence —
> a direction, then a name, never a number — back into the user's ear. An independent Rust watchdog
> can raise an SOS when the intelligence tier stops making sense. A caregiver watches the person's
> position on a 3D map, and is told how old that position is.
>
> Six languages, eight sensor packet types, ~600 automated tests — and the most important lesson
> was that none of them could tell us the phone was silent. Only the phone's own log could.
