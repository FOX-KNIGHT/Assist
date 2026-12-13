# Verification table — what is proven, and what is not

**The rule for this table: a cell says PASS only if it was actually run.** "The code looks correct"
is not verification. Source inspection is never converted into a claim of runtime verification.

Compiled **2026-09-02**. Evidence for every row is named.

---

## Legend

| | |
|---|---|
| **PASS** | Executed and observed to work |
| **PARTIAL** | Some of it executed; the remainder named explicitly |
| **NOT RUN** | Not attempted in a verified session. **Not** a claim that it fails |
| **FAIL** | Executed and did not work |

---

## Master table

| Feature | Implementation | Tests | Real device | Evidence |
|---|---|---|---|---|
| Object detection (YOLO11s) | PASS | PASS | PASS | 26.4–29.4 fps live on S23 FE (2026-09-01); 11.87 ms P50 benchmark (2026-09-02) |
| Depth / near-obstacle (Depth Anything V2) | PASS | PASS | PASS | 12.79 ms P50 on CUDA; obstacle-bearing frames 100% → 3% on recorded walk |
| Tracking + closing speed | PASS | PASS | PASS | Live walk recording |
| TTC / lethality (Julia) | PASS | PASS | PARTIAL | Julia bound :5555 this session. **Not exercised against a real closing vehicle** |
| Threat evaluation | PASS | PASS | PASS | Toothbrush case reproduced, then capped |
| Depth trustworthiness cap | PASS | PASS | PARTIAL | Unit-tested; observed on the case that produced it. Not re-run live this session |
| Current-frame audio supersession | PASS | PASS | **NOT RUN** | 14/14 deterministic tests. **Frame age at playback carried and logged but never measured live** |
| Speech composition (no numbers) | PASS | PASS | PASS | Live session; one distinct sentence over 240 frames |
| **Face recognition** | **PASS** | **PASS** | **PARTIAL** | See §1 — proven through the real service with real photos; **not with live people** |
| **Face registration** | **PASS** | **PASS** | **PARTIAL** | Full enrol→approve→recognise cycle over real HTTP; **spoken dialogue not run with real ASR** |
| Blind app real data | PASS | PASS | PASS | Zero mock hits in Kotlin/Flutter; live telemetry carries real GNSS |
| Admin app real telemetry | PASS | PASS | PASS | See §2 — live socket sampled this session |
| Admin app LIVE/STALE/NO DATA/DISCONNECTED | PASS | PASS | **NOT RUN** | 24 Dart tests. **Backend stop/start against the installed app not performed this session** |
| Rust governance | PASS | PASS | PARTIAL | Bound and listening on :9000 this session. **SOS dispatch not triggered** |
| Phone transport / protocol | PASS | PASS | PASS | Live GNSS through the full chain |
| Guidance audio to phone | PASS | PASS | PASS | Verified on hardware 2026-09-01 via `AudioPlaybackServer` logcat |
| Wake word | PASS | PASS | **NOT RUN** | Instrumented; **blocked on a live speaker.** See §4 |
| Gyroscope → navigation | **N/A** | — | — | **Decoded at a verified 200.3 Hz and published as telemetry. NOTHING in navigation consumes it.** Claiming otherwise would be false |
| Latency ≤ 50 ms end-to-end | **NOT MET** | — | — | Frame path 28.69 ms. Glass-to-glass ~105 ms. **Cannot be met laptop-side** — `docs/LATENCY_BUDGET.md` |

---

## §1 Face recognition — exactly what was proven

**Proven, 2026-09-02, through the real HTTP service on :8001 with the real InsightFace model:**

| Test | Result |
|---|---|
| Reproduce the bug on the running service | `t1.jpg` (strangers) → **known, "Ayush", score 83.403** vs threshold 0.6074 |
| Same image after the fix | **unknown, score 0.1286** |
| Arithmetic reconciles | 0.1286 × (24.88 × 26.06) = 83.4 ✓ |
| Three distinct strangers | all `unknown` — scores −0.0078, 0.1005, −0.1042 |
| Enrol one as `TEST_Rahul` | `approved=False` → returns **`seen`, not a name** |
| Approve | same face → **`known`, `TEST_Rahul`** |
| A different stranger, same moment | still `unknown` — **not** TEST_Rahul, **not** Ayush |
| Cleanup | test identity deleted; gallery restored to one entry |
| Stored gallery repaired | embedding L2 norm 24.8811 → 1.0, enrolment preserved |

**NOT proven — requires a camera and real people:**

- Recognition of the same person across **pose, lighting and distance**. The cycle above re-used
  the identical image, so it scores 1.0: that proves the plumbing, not robustness.
- Whether `ANNOUNCE_T = 0.6074` is right for this camera. It was calibrated at 0.1% FAR on a
  preliminary five-person set, which is conservative. **This is the most likely remaining problem**,
  and the new diagnostic log makes it a one-session measurement.
- The five-second dwell against a real moving person.
- The spoken dialogue with real ASR.

Procedure to close it is in `FACE_RECOGNITION_FLOW.md` §7.

## §2 Admin app — what was measured this session

Sampled from `ws://127.0.0.1:8000/ws/telemetry` for 12 s on 2026-09-02:

| message type | count |
|---|---|
| `system_log` | 628 |
| `audio_spectrogram` | 48 |
| **`telemetry`** | **6** |

One real payload carried `fps`, `battery: 79.0` (with `battery_source`), `thermal: 35.0` (with
`thermal_source`), `ai_confidence`, `motion_state`, `variance`, `gyro`, `phone_audio` and:

```json
"gps": { "latitude": 20.2502887, "longitude": 85.8000865,
         "accuracy_m": 100.0, "fix_type": "phone GNSS", "is_rtk_fixed": false }
```

**`bearing_deg` and `speed_mps` are correctly ABSENT** — the phone did not report them, and the
engine drops rather than zeroes unreported components.

**Not done this session:** stopping and restarting the backend while watching the installed carer
app. The four freshness states are covered by 24 passing Dart tests and `flutter analyze` is clean,
but the live stop/start was not performed — the full stack was in use.

## §3 Test counts, as run on 2026-09-02

| Suite | Command | Result |
|---|---|---|
| Python engine | `.venv/Scripts/python.exe -m pytest tests/ -q` | **694 passed, 1 skipped, 1 failed** |
| Python engine (system interpreter) | `python -m pytest tests/ -q` | **695 passed, 1 failed** |
| Admin app | `flutter test` | **24 passed** |
| Admin app | `flutter analyze` | **No issues found** |
| Latency gate | `latency_benchmark.py --compare … --runs 3` | **No regression detected** |

New this session: `test_face_gallery_identity.py` (17), `test_face_announcement.py` (10).

**The one failure**, unchanged and not hidden:

```
FAILED tests/test_safety_regressions.py::test_default_destination_is_reachable_from_every_room
   AssertionError: front_door unreachable from hostel_room
```

A hand-edited `indoor_layout.json` has an unroutable `hostel_room` node. It is a data error in a
fixture. It predates this session and fails openly rather than being deleted.

## §4 Blocked on a human

| Item | Blocked on | What exists |
|---|---|---|
| Wake word live diagnosis | Someone speaking to the microphone | Instrumented across all nine stages. Already found that calibration pins the noise floor to a hard-coded `max(50.0, …)` → threshold 125 RMS, never recalibrated |
| Face recognition with real people | Persons A, B and C in front of the camera | Full procedure written; diagnostic log ready |
| Frame age at playback | A capture session with speech firing | Fields carried, computed and logged; counters increment |
| Admin stop/start | Taking the backend down | 24 Dart tests cover the state machine |

## §5 Known open issues

| Issue | Impact | Status |
|---|---|---|
| `hostel_room` unroutable | One failing test | Data error in a hand-edited fixture |
| 1.5 m height fallback for unlisted COCO classes | Wrong distances for small objects | **Mitigated** by the trustworthiness cap, not solved |
| Spurious SOS below 0.30 confidence | Emergency from a confidence collapse | Root cause (toothbrush) fixed; the threshold itself is unchanged |
| `ANNOUNCE_T` calibration | May reject a genuinely known person | Now measurable in one session |
| Registration dwell does not identify *which* unknown face | An offer could be made about the wrong person | Documented; needs per-face tracking identity |
| Gyroscope unused by navigation | A capability that looks present and is not | **Stated everywhere rather than fixed** |
| LAN-only carer app | No remote monitoring | Architectural |
| `<50 ms` end-to-end | Requirement not met | Documented in `LATENCY_BUDGET.md` |
| `tools/fake_gps_publisher.py` indistinguishable from real | If a human starts it with the bridge down | Human-started by construction; recorded in `MOCK_DATA_AUDIT.md` |

## §6 How to re-verify all of it

```bash
# tests
python_engine\.venv\Scripts\python.exe -m pytest tests\ -q
cd admin_app && flutter test && flutter analyze

# latency (USE THE VENV INTERPRETER — see below)
python_engine\.venv\Scripts\python.exe tools\latency_benchmark.py ^
    --compare tools\latency_baseline_v2.json --runs 3

# face recognition, end to end
curl http://127.0.0.1:8001/health
# then POST a face to /recognize and read logs/face_recognition.log

# live telemetry
# connect to ws://<laptop>:8000/ws/telemetry?token=$DASHBOARD_API_KEY

# mock audit
grep -niE "mock|fake|demo|--mock|.*_bridge" Boot-System.bat    # expect zero
grep "^DEMO_MODE" .env                                         # expect false
```

> **The venv interpreter is not optional for the benchmark.** The system Python on this machine has
> the CPU-only `onnxruntime` 1.28 wheel; the venv has `onnxruntime-gpu` 1.22 with CUDA. Running it
> on the wrong one reports `detection_yolo` and `depth` as 3–8× regressions that are entirely an
> interpreter mismatch. This was done once while compiling this table and very nearly written up as
> a real regression.
