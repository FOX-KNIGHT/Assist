# Technical Dossier — Algorithms, Data Requirements, and Positioning

Companion to `PROJECT_OVERVIEW.md`. That document is the narrative; this one is the defensible
technical detail: what in this system is original, what is not, what data each original component
would need, and how the whole thing sits against what already exists.

---

## 0. Provenance — read this before presenting

Six of the models here are **downloaded, pre-trained, third-party weights**. Nobody trained them
on this project, and a presentation that implies otherwise fails on the first question from anyone
who knows the field ("which GPU did you train YOLO on, and on what?").

| Component | Origin | Licence | Trained here? |
|---|---|---|---|
| YOLO11s (ONNX) | Ultralytics | **AGPL-3.0** | No — pre-trained COCO weights |
| Depth Anything V2 Small | TikTok/ByteDance research | Apache-2.0 | No |
| InsightFace `buffalo_s` | InsightFace project | MIT (models: non-commercial) | No |
| LLaVA + CLIP (GGUF) | LLaVA / OpenAI CLIP | Apache-2.0 / MIT | No |
| `llama3` via Ollama | Meta | Llama 3 Community Licence | No |
| SentenceTransformers, BART | HuggingFace | Apache-2.0 / MIT | No |
| MIT KEMAR HRTF | MIT Media Lab | Research use | No |

**The AGPL point is not pedantry.** Ultralytics YOLO is AGPL-3.0: distributing a system that
includes it obliges you to release the *entire* work under AGPL, including everything in this
repository. If this is ever shown as a product, demonstrated to a company, or submitted where
distribution is implied, either honour the AGPL or swap YOLO for a permissively-licensed detector
(RT-DETR under Apache-2.0, or a YOLOX/NanoDet variant). InsightFace's *models* are additionally
non-commercial.

**What is genuinely yours to claim** is everything in §1 below: the multi-tier architecture, the
fusion and safety logic, the speech contract, the failure-handling design, and the integration
that makes seven processes in six languages behave as one instrument. That is the harder and more
interesting half of the work, and it is not diminished by using off-the-shelf perception weights —
using strong pre-trained models is what any competent engineer would do. The honest framing is
*"I built a real-time assistive navigation system integrating state-of-the-art perception models,
with original fusion, safety-arbitration and human-factors layers"*. That claim is strong, it is
true, and it survives scrutiny.

---

## 1. Original algorithms

Each entry: the problem, the method, why it is built that way, and where it lives.

### 1.1 Trustworthiness-gated threat evaluation
`python_engine/gpu_detector.py` — `evaluate_threat`, `height_is_known`

Threat level 0–3 from time-to-collision, depth and lateral offset. The original part is the
**gate**: the function takes a `depth_is_trustworthy` flag, and when the object's real-world height
is not in a known-class table it refuses to compute TTC at all and downgrades to a purely
positional warning.

Why: monocular depth here is `assumed_height × f_y / box_height_px`. For a class in the table
that is an estimate; for anything else it is arithmetic on a number nobody chose for that object,
and its time-derivative — velocity, hence TTC — is worse than useless. Measured on a real desk
scene: a toothbrush ~60 px tall, assumed 1.5 m, read as 11.2 m away; five pixels of ordinary box
jitter on the next frame moved it to 10.4 m, implying a closing speed of 26 m/s, TTC 0.45 s,
hazard level CRITICAL. The user was told **"STOP. TOOTHBRUSH AHEAD."**, AI confidence collapsed,
and the Rust guardian dispatched an SOS. Nothing had moved.

The principle generalises and is the spine of the whole system: **a confident wrong distance is
more dangerous than an admitted unknown.**

### 1.2 Monocular metric depth from class priors + real intrinsics
`gpu_detector.py` — `known_physical_height_m`, `_measure`

Pinhole recovery of metric depth from a bounding box, using a per-class height table and the
phone's **factory `LENS_INTRINSIC_CALIBRATION`** (measured `fx≈2873.6, fy≈2870.9` on the S23 FE)
rather than a guessed focal length. Lateral offset uses the measured principal point `cx`, not the
frame centre, because on a real lens the optical axis is not exactly central.

Substring class matching is deliberate and reproduces the C++ engine's `find() != npos` semantics
exactly, so the two vision backends agree on labels a downstream adapter invents ("motorbike"
matches the "bike" arm; a rewritten "two-wheeler" matches nothing and takes the default).

**Rescaling: verified correct.** A reasonable suspicion is that the sensor's full-resolution
intrinsics (`fx≈2873.6`) are applied to 640×480 boxes, which would inflate every distance by the
resolution ratio. They are not. The phone's header carries its own `intrinsics_output`, the loader
prefers it over any width-ratio rescale (which would be wrong whenever the aspect ratios differ),
and the value the detector actually adopts is logged: `fx=450.76 fy=450.33 cx=319.19 at 640px
wide`. Sanity check: a 1.5 m person filling 300 px of a 480-px frame gives `1.5 × 450.33 / 300 =
2.25 m`.

**Known open issue — the real one: the 1.5 m default.** `known_physical_height_m` has entries for
about ten classes (car 1.4, truck 2.8, bus 3.2, two-wheeler 1.1, dog 0.6, overhang 0.3, pothole
0.1) and returns **1.5 m for everything else**. COCO detects 80 classes. So a bottle, a laptop, a
chair or a potted plant is treated as 1.5 m tall, and its reported distance is arithmetic on a
number that has nothing to do with it — a laptop 40 cm away on a desk reads as several metres.
§1.1 stops that reaching TTC and the hazard ranking, but the *distance itself* is still computed
and can still be surfaced. Fixes, in order of cost: extend the table to the COCO classes that
plausibly appear at ground level; or return `None` for unlisted classes and let every consumer
render "unknown" instead of a number.

### 1.3 Ratio-based near-obstacle selection on affine-invariant depth
`python_engine/depth_estimator.py`

Depth Anything V2 returns *relative inverse* depth: it knows what is nearer than what and has no
metres. The original logic selects near obstacles by **ratio against the corridor median**, never
by a percentile in metres:

```
nearest = percentile(corridor, NEAR_PERCENTILE)
if (nearest / corridor_median) < NEAR_RATIO: return []      # nothing stands out
threshold = corridor_median * NEAR_RATIO
```

A metre-valued threshold on a scale with no units is meaningless; a ratio is scale-free and
survives the affine ambiguity the model is defined up to.

### 1.4 IoU tracking with velocity and TTC
`gpu_detector.py` — `_Track`, `_iou`, `_measure`; C++ `KalmanTracker.cpp`

Greedy IoU association across frames giving persistent identities, then per-track depth and
lateral history differentiated to velocity, with a speed cap to reject association errors. TTC is
`depth / |closing speed|`, computed only when closing and only for trustworthy depth (§1.1). The
C++ tier carries a Kalman variant for the same job.

### 1.5 Speech composition with a machine-checked contract
`python_engine/speech_composer.py`

Every utterance is composed as **`[immediate safe direction] + [object identification]`** from
*structured detections*, not by concatenating stage outputs. `assert_speakable()` then **refuses
any string containing a digit**, and the caller degrades to `"Stop."` and logs loudly if it fires.

The bug this closes is structural, not cosmetic. Every stage in the frame function appended its
diagnostics to one string, and that string was spoken — so a blind user heard *"[Julia Physics:
TTC=1.3s, Lethality=0.42]"* and *"[DEFERRED - COGNITIVE LOAD 0.42]"*. Rewording would have fixed
those two instances; composing from data closes the entire class, and the digit assertion makes
any regression fail loudly instead of reaching a person's ear.

### 1.6 Fuzzy per-word wake gating
`python_engine/wake_word.py`

Wake detection on the ASR transcript, matched **per word by similarity ratio** rather than exact
string match, with a state machine holding a 12-second follow-up window.

Short phrases are exactly what recognisers get wrong: "hey assistant" returns as "hey assistance",
"a assistant", "he assistant". Exact matching fails often enough that a user concludes the feature
is broken. Bare "assistant" is deliberately excluded from the defaults — in testing it fired on any
sentence merely *mentioning* the assistant.

### 1.7 Conversational face enrolment
`python_engine/face_registration.py` (30 unit tests)

A dwell-and-dialogue state machine: an unfamiliar face held in view for 5 s of *continuous*
presence triggers a spoken offer; an explicit yes plus a spoken name enrols and approves.

Design points that are not arbitrary: a short detection gap is forgiven (detectors drop a face
every few frames, so a naive reset means the threshold is never reached on real footage); the
service reports `face_detected` *separately* from `state` so an empty room and an unknown person
are distinguishable (both were `state="unknown"` before, and a dwell timer on that would offer to
register an empty corridor); nothing enrols without both consent and a name; declines are
remembered for 5 minutes; the dialogue times out so an unanswered question cannot capture the
user's next unrelated sentence as somebody's name.

### 1.8 Peer-hold link verification
`python_engine/phone_audio_client.py` — `_verify_peer_held`

`adb forward` accepts a connection on the laptop *before* checking that anything is listening on
the phone, then drops it; `sendall()` into that socket also succeeds. So `connect()` proved
nothing, and the system reported "guidance-audio link UP" and counted clips as delivered through
an entire session in which the installed APK contained no audio server at all.

The channel is one-way, so there is no acknowledgement to wait for. The check instead distinguishes
the two cases by what happens *next*: a real listener holds the connection open and a short read
times out; an adb false-accept yields EOF within milliseconds. Validated against real `adb`, not
only a fake.

### 1.9 Latency budget shedding, circuit breaking, in-flight guards
`python_engine/main.py`

A per-frame budget with an enrichment reserve; optional stages shed under pressure while hazard
detection, TTC and alert dispatch never wait behind them. A three-strike circuit breaker on the
Julia physics tier. Cadence gates and in-flight guards on every expensive optional call.

This exists because the same failure recurred four times: expensive optional work started per
frame with no gate, landing on the thread pool the safety path depends on (see §3.1).

### 1.10 Cross-tier governance and clock-domain handling
`rust_governance/src/main.rs`, `python_engine/vision_source.py` — `DeviceClock`

An independent Rust process watches the Python tier and can raise SOS, throttle or lock down
privacy; because it is a separate process in a separate language, it survives faults in the tier it
watches. Device timestamps stay in the device's clock domain and are never re-stamped on arrival —
re-stamping folds network jitter into the one number fusion depends on — with an NTP-style
minimum-offset estimator for age arithmetic only.

---

## 2. What data each component would need

Split by what actually applies: most of the original work is deterministic logic, which is
**calibrated and validated** rather than trained. Being precise about this is a strength — knowing
which problems need learning and which do not is an engineering judgement worth defending.

### 2.1 Components that need no training (calibrate + validate)

| Component | What it needs | Scale | How to obtain |
|---|---|---|---|
| Class height table (§1.2) | Anthropometric and vehicle dimension statistics | ~20 classes | Published anthropometric tables; national vehicle dimension registries. Record the *distribution*, not one number, so the depth error bar is honest |
| Camera intrinsics (§1.2) | Per-device `fx, fy, cx, cy` | 1 per phone model | Android `LENS_INTRINSIC_CALIBRATION`, or a 30-image chessboard calibration with OpenCV `calibrateCamera` |
| Threat thresholds (§1.1) | Labelled near-miss clips with ground-truth range | 200–500 encounters | Walk recordings with a synchronised range reference (LiDAR phone, or a tape-measured course). Label: time of first *actionable* warning vs collision |
| Depth ratio threshold (§1.3) | RGB-D pairs in the deployment environment | 2–5k frames | Public: NYU Depth V2, DIODE, ETH3D. Better: a LiDAR-equipped phone recording your actual corridors |
| Wake phrases (§1.6) | ASR transcripts of the phrase in real noise | 300–1000 utterances | Self-recorded across speakers, distances and street noise. The label is the *transcript*, not audio — this tunes a similarity threshold |

### 2.2 Components that would need real training

| If you wanted to… | Dataset required | Realistic scale | Notes |
|---|---|---|---|
| Fine-tune the detector for Indic street objects (autorickshaw, hand-cart, street cattle, open drain) | Bounding-box labelled street imagery from the deployment geography | 5–20k images, 10–30k instances | This is the single highest-value training you could actually do — COCO has no autorickshaw class. Collect with the existing phone bridge; label in CVAT/Label Studio. Also removes the AGPL problem if you fine-tune a permissive backbone |
| Replace transcript wake-matching with a real wake-word model | Keyword spotting corpus: positives + hard negatives | 5–10k positives, 50k+ negatives | Google Speech Commands as a base; your phrase recorded by 20+ speakers. On-device inference also removes the privacy cost of sending pre-wake audio to a recogniser |
| Learn hazard ranking instead of hand-tuning it | Walk sequences labelled with the action a sighted guide would call | 50–200 hours | Expensive and the weakest candidate: hand-tuned thresholds are auditable and a learned ranker is not, which matters when the output is a safety instruction |
| Metric monocular depth for your camera | RGB + metric depth pairs from the deployment phone | 20–50k frames | Fine-tunes Depth Anything's affine ambiguity into metric scale, removing §1.2's dependence on class priors entirely |

### 2.3 Data you already generate

The phone bridge writes a local packet log per session (`PROTOCOL.md`, 8 packet types, device
timestamps). That is already a labelled-by-construction multimodal dataset: synchronised camera,
IMU, GPS, barometer, audio and device state. Sessions recorded now are the corpus for §2.2 later,
and being able to say *"the capture and replay pipeline is mine, and here is the data it produced"*
is a much stronger claim than one about model training.

---

## 3. Competitive positioning

### 3.1 What exists

| System | Approach | Gap this system addresses |
|---|---|---|
| **Microsoft Soundscape** | 3D audio beacons over map data | No camera at all — cannot see an obstacle |
| **Seeing AI / Envision / Be My AI** | Photo → scene description | Turn-taking and seconds-slow; describes a *photo*, not a moving hazard |
| **Google Lookout** | On-device recognition, quick reads | Recognition, not collision avoidance; no TTC, no direction |
| **OrCam MyEye** | Wearable camera, on-device, ~$4,500 | Reading and faces; not obstacle navigation. Closed and costly |
| **WeWalk cane** | Ultrasonic + app | Detects presence, not identity; head-height only via cane geometry |
| **Sunu Band / BuzzClip** | Ultrasonic → haptic | Range only. No class, no direction, no reasoning |
| **NavCog, ISANA (academic)** | BLE beacons / RGB-D indoor nav | Needs instrumented buildings or a depth camera |

The consistent gap: systems either **describe** (slow, rich) or **detect proximity** (fast, dumb).
Very few do fast *and* semantic *and* directional, and almost none treat the failure modes as
first-class.

### 3.2 What genuinely differentiates this

1. **Fault isolation across process and language boundaries.** The watchdog is a different process
   in a different language, so it survives faults in what it watches. Guidance audio is a separate
   one-way channel on its own port so a new feature cannot regress the hardware-verified sensor
   path. The face service has an isolated venv for a concrete ABI reason.
2. **Honest uncertainty as a design rule.** Ratio-based depth on a unitless scale; TTC refused for
   unknown-height classes; `n/r` never rendered as zero; a bearing of 0.0 never invented; battery
   readings carrying provenance so a laptop's charge cannot masquerade as the phone's; a link
   reported up only when a peer *held* it. Most assistive demos do the opposite — they present a
   confident number because it looks better.
3. **A speech contract, enforced by an assertion.** Not "we tried to phrase it nicely" — a function
   that refuses to emit digits and a fallback that says "Stop." if it fires.
4. **Read-only caregiver channel by construction.** The monitoring app can send no commands. A
   remote-controllable navigation aid for a blind person is a hazard, not a feature.
5. **Voice-first enrolment.** The person who needs names is the one who cannot use a laptop
   enrolment UI. §1.7 closes that loop, with a consent gate that keeps the impersonation
   protection intact.
6. **Measured, not asserted.** Perception profiled sub-stage by sub-stage; a latency hypothesis
   tested and *discarded* when the data disagreed (§3.3); phone-side claims verified in device
   logcat and by inspecting the installed artifact rather than trusting an installer.

### 3.3 The methodological point worth making explicitly

A frame-age hypothesis in an earlier draft attributed a 6.8 s lag to a ZMQ publisher queue, on the
strength of `200 frames ÷ 30 fps = 6.7 s` matching the measurement. Sweeping that queue depth from
1 to 1000 produced worst-case lags of 58–112 frames **with no trend** — variance larger than any
effect. The hypothesis was wrong, the change built on it was reverted before shipping, and the
document was corrected.

Being able to show a discarded hypothesis is worth more in a viva than a system with no recorded
mistakes, because it demonstrates the measurements are real.

---

## 4. Enhancements

### Implemented this pass

- **LATENCY-11 — dedicated vision executor.** The detector ran on Python's shared default thread
  pool alongside LLaVA generations taking seconds; it now has a single dedicated thread. Isolated
  perception is 29.5 ms (JPEG 1.3, YOLO 10.9, depth 13.4); the same work in-pipeline reported a
  median of 248 ms. One ONNX session should have exactly one frame in flight anyway.
- **LATENCY-13 — `tools/clock_domain_probe.py`.** Measures the device→host offset *per topic*.
  `DeviceClock` takes a running minimum across every packet type and never re-bases it, so a single
  stream in a different clock domain silently sets the offset for everything, and a drifting clock
  inflates every reported age without bound. The probe distinguishes mixed domains, drift, and a
  genuine backlog — and prints which fix each result implies.

### Proposed next, in value order

1. **Make the 1.5 m height default explicit (§1.2).** Every COCO class outside the ~10-entry table
   is assumed 1.5 m tall, so its distance is meaningless. Return `None` for unlisted classes and
   render "unknown" rather than a confident wrong number — the same principle §1.1 already applies
   to TTC. (The intrinsic rescaling, a plausible-looking alternative suspect, was checked and is
   correct: `fx=450.76` at 640 px, not the factory 2873.6.)
2. **Stop treating low AI confidence as an emergency.** Rust dispatches SOS when confidence < 0.30;
   in testing this fired 9 times because the camera faced a desk. A caregiver who learns to ignore
   the alert is worse off than one who never had it. Gate on confidence low *while the user is
   moving and obstacles were previously present*.
3. **Fine-tune the detector on local street classes (§2.2).** The single change that most improves
   real-world usefulness, and it doubles as the training story.
4. **Windowed clock-offset estimate.** Whatever the probe shows, a minimum that never re-bases is a
   latent bug.
