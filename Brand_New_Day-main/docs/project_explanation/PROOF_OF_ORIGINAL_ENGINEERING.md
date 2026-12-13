# Proof of original engineering

**The question this answers:** *"Isn't this just calling some pre-trained models?"*

The answer is no, and this document is designed so a sceptical judge can check it rather than take
our word. Every path is real and was verified on **2026-09-02**. Every entry says how to
demonstrate it live.

---

## The framing that makes this credible

Start by conceding the true part, because it is what earns the rest:

> *"The models are not ours. YOLO11s, Depth Anything V2 and InsightFace are public and pre-trained,
> and we did not train, fine-tune or distil any of them. What we built is everything that turns a
> box with a label on it into a sentence a blind person can act on safely — and everything that
> decides not to say it."*

**A useful test to offer:** *"Ask me about any failure in this system and I'll tell you what we
measured, not what we assumed."* Then be able to do it.

---

## 1. Architecture — the split is a decision, not an accident

| | |
|---|---|
| **Component** | Multi-process, multi-language topology |
| **What it does** | Eight cooperating processes across Python, Kotlin, Rust, Julia, C++, TypeScript and Dart |
| **Why it exists** | Each boundary stops one thing stalling another. The phone bridge is a **separate process** so a slow vision engine cannot back-pressure the *phone's capture*. Rust is a separate language and process so a Python crash cannot take the watchdog with it. The face sidecar is separate because InsightFace needs Python ≥3.13 / numpy 2.5, which conflict with the pybind11 ABI the orchestrator is pinned to |
| **Where** | `python_engine/bridges/phone_bridge_process.py`, `rust_governance/src/main.rs`, `face_recognition_service/service.py` |
| **Our contribution** | The topology and every boundary contract |
| **Demonstrate** | Kill the face sidecar mid-demo. Navigation keeps running and never mentions it. Then kill Julia and show the circuit breaker in the log |

## 2. The wire protocol and transport

| | |
|---|---|
| **What it does** | 13-byte header `<BQI` (type, phone timestamp, length) + payload, 8 packet types, over TCP through two `adb forward` mappings in opposite directions |
| **Why it exists** | The phone must stamp its own capture time. Stamping on arrival puts head pose ~100 ms ahead of the scene it describes |
| **Where** | `blind app/.../wire/Protocol.kt`, `PROTOCOL.md`, `python_engine/vision_source.py` |
| **Our contribution** | The whole protocol, both ends, and the republishing bridge that keeps the header **intact** so the decoder works straight against the spec |
| **Demonstrate** | `python bridges/phone_bridge_process.py --replay walk.bin --realtime` |

**Three transport traps we found by running against a real recording, none of which a unit test
would see:** `ZMQ_CONFLATE` silently discards *every* multipart message (so the obvious "keep the
newest frame" option delivers zero frames with all counters reading zero); SUB subscriptions are
**prefix** matches, so `b"frame"` also receives `framemeta`, which then displaces the image it was
describing; and a PUB-side session header published once is lost to ZMQ's slow joiner, after which
the orchestrator reports a fully calibrated camera as having no intrinsics.

## 3. Clock-domain correction

| | |
|---|---|
| **What it does** | Converts the phone's `elapsedRealtimeNanos` (counting from *its* boot) into the laptop's epoch |
| **Why it exists** | Subtracting `capture_ns` from `time.monotonic_ns()` subtracts two **unrelated epochs**. The result looks like a plausible latency and is meaningless |
| **Where** | `vision_source.DeviceClock`, `Frame.clock_offset_ns` |
| **Our contribution** | The offset estimator, and keeping the original stamp **untouched** alongside it |
| **Demonstrate** | `python tools/clock_domain_probe.py` — it disproved both the mixed-domain and the drift hypotheses (all topics within 79 ms; drift ±0.6 ms over 25 s) |

## 4. Depth validity — the most important safety idea here

| | |
|---|---|
| **What it does** | Every distance carries `depth_from_real_intrinsics`; `evaluate_threat` takes `depth_is_trustworthy` and **caps an untrustworthy detection at MEDIUM** |
| **Why it exists** | A toothbrush, absent from the height table, got the 1.5 m catch-all → computed at 11.2 m → five pixels of normal box jitter → 10.4 m → implied −26 m/s → **TTC 0.45 s → "STOP. TOOTHBRUSH AHEAD." → emergency SOS dispatched.** Nothing had moved |
| **Where** | `python_engine/gpu_detector.py`, `main.py evaluate_threat` |
| **Our contribution** | The entire concept. No model tells you whether its own output can be trusted |
| **Demonstrate** | Point the camera at a small object not in the height table. It is named and drawn; it **cannot** produce a STOP. Contrast with a person, where 1.5 m *is* the real table entry and full escalation is allowed |

**Related, and measurable:** the GPU detector was using a guessed focal length of 520 px where the
S23 FE reports fx 2873.58 (450.76 at 640×480). Depth is linear in focal length, so every distance
was ~15% too large — measured, a person at 3.14 m reported at 3.63 m. That is the dangerous
direction: the warning threshold is 2.2 m, so a real 2.0 m obstacle read as 2.3 m and never entered
the warning path. **That is the "it doesn't notice the object right next to me" complaint, fully
explained by one number.**

## 5. Class-agnostic obstacle detection

| | |
|---|---|
| **What it does** | Turns Depth Anything's relative inverse depth into "something solid is close ahead", selected by **ratio** against the corridor median |
| **Why it exists** | Of 28 common navigation hazards, **zero** are COCO classes. YOLO cannot name a kerb |
| **Where** | `python_engine/depth_estimator.py` |
| **Our contribution** | The selection criterion, the calibration rule, and the refusal to invent metres |
| **Demonstrate** | Show `depth_m: None, depth_is_relative: True` on an unnamed obstacle, and hear it spoken as *"something"* with no proximity word |

**Both failure modes are measured, not theorised.** A percentile criterion ("the nearest 15% of the
corridor") always selects *something* — 1108 obstacles across 1107 frames, an alarm that never
stops — and it cannot see a *small* object, because the percentile only lands inside the near
region once that region exceeds 15% of the frame, which a pole a metre ahead never does. The ratio
criterion took obstacle-bearing frames from **100% to 3%** on the same footage with YOLO still
naming everything it did before.

## 6. Current-state supersession — the centrepiece

| | |
|---|---|
| **What it does** | Discards a queued utterance only when a newer perception cycle exists **AND** it concluded something different |
| **Why it exists** | Speech takes 1–3 s; the camera runs at 25–30 fps. A warning about a world that has changed is a *wrong* warning, delivered in the same confident voice as a right one |
| **Where** | `python_engine/speech_arbiter.py`, `audio.py`, `main.py observe_perception` |
| **Our contribution** | All of it |
| **Demonstrate** | Walk an obstacle into and out of view; show the log dropping the pending warning the moment the path clears — then show a *steady* scene still speaking, proving it is not simply mute |

**The strongest evidence that this is real engineering is that we got it wrong first, in both
directions.** Version one dropped on **age** alone; since almost all of an utterance's age is the
previous utterance being spoken, everything was discarded and the system went **completely
silent** — through 598 passing tests, because every test asserted the drop behaviour and none
asserted that anything ever comes out. Version two, discarding anything not from the newest frame,
would have done the same. The rule that ships is a conjunction, and
`test_a_steady_world_does_NOT_silence_the_system` exists specifically to stop anyone re-introducing
either failure.

## 7. Speech composition

| | |
|---|---|
| **What it does** | Builds the spoken sentence from **structured detections**, not the telemetry string; `assert_speakable()` refuses any digit |
| **Why it exists** | What reached the ear was *"... MOVEMENT RIGHT. STOP. \| [Julia Physics: TTC=1.3s, Lethality=0.42] \| [DEFERRED — COGNITIVE LOAD 0.42] Vision Detected: 3 hazards"* |
| **Where** | `python_engine/speech_composer.py` |
| **Our contribution** | The whole module and the no-numbers guarantee |
| **Demonstrate** | Show `output_text` on the dashboard beside what the phone actually says |

Rewording would not have held: every stage appends its diagnostics to `action_decision`, so the
next stage added would leak the same way. Splitting the audiences was the only durable fix. A side
effect worth quoting: over 240 live frames the composer produced **one** distinct sentence where
the old string changed every frame as the TTC ticked — which is what finally made the repetition
gate effective.

## 8. Face identity workflow

| | |
|---|---|
| **What it does** | Two thresholds (announcing is reversible; writing to a template is not), a caregiver approval gate, a 5 s presence dwell, and a spoken consent dialogue |
| **Why it exists** | Enrolment previously needed a laptop and an HTTP client — so the one person who needed names was the one person who could not add them |
| **Where** | `face_recognition_service/gallery.py`, `python_engine/face_registration.py`, `main.py _enrol_face` |
| **Our contribution** | Everything except the embedding model |
| **Demonstrate** | The full cycle: unknown → 5 s → offer → "yes" → name → registered → recognised on return |

**And the bug, which is the better story.** Every person was recognised as the single enrolled
identity, and no unknown face ever triggered registration. The cause was one line: the embedder
returned InsightFace's **raw** vector (‖v‖≈25) where the gallery compares with a bare dot product
against a threshold that is only a cosine for **unit** vectors — multiplying every score by ~619 and
making the effective threshold 0.00098 instead of 0.6074. Both symptoms, one cause, because
`unknown` had become unreachable.

Measured on the running service, same image, same gallery:

| | before | after |
|---|---|---|
| photo of strangers | **known → "Ayush", score 83.403** | **unknown, score 0.1286** |

**The threshold was never touched** — changing it would have masked the fault. And every
recognition now logs `probe_norm`, every candidate score, the threshold and the margin, because the
one number that would have identified this on sight was computed and thrown away.

## 9. Governance and fault handling

| | |
|---|---|
| **What it does** | Independent watchdog; circuit breakers; announced fallback chains; config that cannot stop the system starting |
| **Why it exists** | A dead Julia cost the **full timeout on every frame, forever**, because a timeout is indistinguishable from slowness until the budget is spent |
| **Where** | `rust_governance/src/main.rs`, `main.py julia_request`, `python_engine/env_config.py` |
| **Our contribution** | All of it |
| **Demonstrate** | Kill Julia; show three strikes then microsecond skips. Put a stray comment in `.env`; show it logged and defaulted instead of crashing |

Two principles worth stating: **a misconfigured tunable must never stop a safety system from
starting**, and **a component that is unavailable must say so rather than look healthy** — which is
why the blind fallback announces *"THE SYSTEM IS BLIND"* rather than quietly returning no
detections.

## 10. Latency engineering

| | |
|---|---|
| **What it does** | P50/P95/P99 per stage, median-of-3, non-zero exit on regression |
| **Why it exists** | A mean hides exactly the tail that misses hazards |
| **Where** | `tools/latency_benchmark.py`, `tools/latency_baseline_v2.json` |
| **Our contribution** | The harness, the baselines and the standing zero-regression rule |
| **Demonstrate** | Run it live in front of the judge |

```
process_frame_total   P50 28.69   P95 42.31   P99 44.40      (2026-09-02)
```

**Four latency defects, all the same shape, all found by measuring:** a blocking consensus vote in
the frame path; the same vote *competing* for CPU once made asynchronous; a full LLM generation
dispatched **per frame** at 25 fps (perception 20 ms → **6,629 ms**, frame age → **75 s**); and
episodic memory starting a new thread every frame. The rule that came out of it is written into
`CLAUDE.md`: **before adding any model call to the frame path, gate it on all three — a floor, an
in-flight flag, and a dedicated executor. The default pool belongs to the detector.**

**And one we got wrong and retracted.** We confidently blamed a 6.844 s frame age on the
publisher's `SNDHWM = 200` (200 ÷ 30 fps ≈ 6.7 s — a suspiciously good match) and wrote it into the
project docs. Sweeping the depth from 1 to 1000 produced lags of 58–112 frames **with no trend**.
The match was coincidence, the change was reverted, and the document was corrected. That is in this
repository's history on purpose.

## 11. Tests as engineering evidence

| Suite | Count | What it pins |
|---|---|---|
| `python_engine/tests/` | **694 passed, 1 skipped** | The whole engine |
| `tests/test_speech_arbiter.py` | 21 | Supersession, expiry, priority |
| `tests/test_current_state_supersession.py` | 14 | The six scenarios **+ the anti-muteness guard** |
| `tests/test_face_gallery_identity.py` | 17 | The scale bug, both directions |
| `tests/test_face_registration.py` | 30 | The dialogue state machine |
| `tests/test_face_announcement.py` | 10 | What the user actually hears |
| `tests/test_latency_cuts.py` | 15 | C++ contract constants, breaker behaviour |
| `admin_app/test/` | **24 passed** | Freshness, geo maths, layout |
| `ui_dashboard/src/lib/telemetry.test.ts` | 21 | WebSocket lifecycle |

**One known failure, not hidden:** `test_default_destination_is_reachable_from_every_room` — a
hand-edited indoor map has an unroutable `hostel_room` node. It is a data error in a fixture and it
fails openly rather than being deleted.

Several tests exist specifically to stop a past mistake returning, and those are the interesting
ones: `test_a_steady_world_does_NOT_silence_the_system`, `test_a_lone_old_utterance_is_still_spoken`,
`test_the_old_raw_scale_would_have_matched_and_now_does_not`, and a test asserting the gyro probe
and the engine use an identical struct format — because a wrong probe format once produced a false
"gyro not arriving" report.

## 12. Honesty infrastructure

This is a contribution, and it is what makes everything above checkable.

- **The `DEMO_MODE` pattern.** Anything not fully real sits behind a default-off flag **and labels
  itself in its own output** — `[DEMO MODE — NOT A REAL VERIFICATION]`, `[Rust-BLE][MOCK]`,
  `(single-camera placeholder — not an independent multi-camera vote yet)`. Regression tests assert
  those strings exist.
- **Absent means absent.** `gps_telemetry()` drops NaN and null components rather than zeroing
  them, because `bearing_deg: 0.0` is a claim of due north the phone never made. `variance` is
  omitted unless measured — Rust once read a fabricated `0.0` as "stationary" and put the vision
  models to sleep on a machine with no IMU at all.
- **`scan_features.py` says about itself** that it proves a comment exists, not that a feature
  works.
- **`docs/LATENCY_BUDGET.md` records that the <50 ms end-to-end target is not met and cannot be met
  laptop-side**, rather than quietly dropping the requirement.

## 13. The five-minute live proof

If a judge gives you five minutes, do these in order:

1. `latency_benchmark.py --compare` — real P50/P95/P99, live, with a pass/fail gate.
2. Kill the face sidecar. Navigation does not blink. **Advisory means advisory.**
3. Point the camera at an object not in the height table. It is named and drawn and **cannot**
   trigger a STOP.
4. Walk an obstacle out of view mid-sentence. The pending warning is dropped — then stand still and
   show the system still speaking, proving it is not mute.
5. Stop the backend. The carer's app says **DISCONNECTED**, not a frozen dot labelled *Connected*.
   Restart it: **CONNECTING** first, **LIVE** only once telemetry actually arrives.

Steps 2 to 5 are all **failure** demonstrations. That is deliberate: anyone can show a system
working. Showing exactly how it fails, and that the failure was designed for, is the part that is
hard to fake.
