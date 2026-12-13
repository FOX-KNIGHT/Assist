# `python_engine/tests/` — the orchestrator test suite

25 files, ~9,000 lines, **587 passed / 1 skipped** at the last documented full run (not re-measured
in this documentation pass).

```powershell
cd python_engine
pytest tests/ -q
pytest tests/ test_phase1.py test_phase0_websocket.py     # exactly what CI runs
pytest tests/test_critical_paths.py -v
pytest tests/test_feature_matrix.py -s -k report          # the 135-feature matrix report
```

`pytest.ini` sets `asyncio_mode = auto`. **Do not remove it** — without it every
`@pytest.mark.asyncio` emits `PytestUnknownMarkWarning`, the coroutine is collected but never
awaited, and the test "passes" without executing a single line.

---

## What each file covers

### Perception, latency, transport

| File | Lines | Covers |
|---|---|---|
| `test_phone_bridge.py` | 1447 | The largest file. `PROTOCOL.md` decoding for all eight packet types, `DeviceClock` offset estimation, intrinsics parsing and rescaling, distortion, IMU batching, GPS/baro/devstate decode, quaternion slerp, stall detection, `VisionSourceManager` exclusivity. |
| `test_latency_cuts.py` | 759 | Every latency finding that has a code fix, asserted as a regression test. |
| `test_video_and_latency.py` | 249 | Frame-age arithmetic, forward prediction, per-stage timing dict. |
| `test_gyro_observability.py` | — | GYRO-01: that the gyroscope actually reaches the orchestrator and is observable in telemetry. |
| `test_native_build.py` | 120 | That the pybind11 module loads, or that its absence degrades loudly rather than silently. |

### Speech, audio, voice

| File | Lines | Covers |
|---|---|---|
| `test_speech_composer.py` | 317 | The `[direction] + [object]` shape, hazard ranking, and — critically — that `assert_speakable()` rejects digits. Also asserts `COT_MIN_INTERVAL_S >= 5.0`. |
| `test_speech_arbiter.py` | 207 | Supersession by generation and state token, urgency preemption, queue-age expiry, `drop_for()`. |
| `test_current_state_supersession.py` | 197 | That the system cannot narrate a scene that no longer exists. |
| `test_assistant_state.py` | 260 | Every transition of the floor-holding state machine. |
| `test_voice_gate.py` | 164 | `WakeGate` fuzzy matching, the 12 s follow-up window, and that bare "assistant" does **not** trigger. |
| `test_voice_settings.py` | 167 | Voice profile, rate, gender, verbosity, and that settings changes actually reach the engine (VOICE-06). |
| `test_voice_and_audio.py` | 194 | End-to-end voice query handling. |
| `test_mic_listener.py` | 103 | `UtteranceSegmenter` endpointing. |
| `test_mic_calibration.py` | 167 | Ambient-noise calibration thresholds. |
| `test_hrtf_spatialization.py` | 190 | That the real MIT KEMAR set is loaded and the nearest-source lookup is correct over azimuth and elevation. |
| `test_phone_audio_client.py` | 223 | `_verify_peer_held()` — the fix for the silent-phone incident. Validated against real `adb` behaviour. |
| `test_phone_audio_pipeline.py` | 348 | The whole laptop → :9101 → phone → `MediaPlayer` chain. |
| `test_audio_freshness_integration.py` | 121 | That a stale clip is dropped rather than spoken. |

### Faces and consent

| File | Lines | Covers |
|---|---|---|
| `test_face_consent.py` | 196 | FACE-05: consent-first enrolment, and the auto-pause when multiple people are present. |
| `test_face_registration.py` | 169 | The dialogue: affirmative/negative parsing, name extraction, lapse expiry. |
| `test_face_gallery_identity.py` | 223 | FACE-03/04 — the "everyone is Ayush" failure class. |
| `test_face_announcement.py` | 123 | That `"seen"` never reveals a name, and `known` requires caregiver approval. |

### Reasoning, routing, memory

| File | Lines | Covers |
|---|---|---|
| `test_agents.py` | — | The Byzantine 2/3 vote, the Shadow veto ordering, HITL, uncertainty, cognitive load. |
| `test_guidance.py` | 216 | ADMIN-06: operator command parsing, and that **local perception arbitrates** — a `safetyOverride` is a correct outcome, not an error. |
| `test_spatial_state.py` | 200 | ADMIN-05: the aerial-view payload, and that `measured` / `assumed` / `relative` depth kinds are carried honestly. |
| `test_motion_state.py` | 363 | `ActivityClassifier` — walking/still/vehicle plus posture, across synthetic accelerometer traces. |
| `test_rag.py` | — | Chunking, capacity enforcement, forgetting curve, and the lexical degraded mode. |
| `test_critical_paths.py` | 170 | The non-negotiables, including the **honesty-pattern strings** (`[OFFLINE …]`, `[DEMO MODE …]`). |
| `test_safety_regressions.py` | 126 | Regression tests for safety defects that have been fixed once. |
| `test_blueprint_features.py` | 1224 | Broad coverage of the 135-item blueprint's implemented features. |
| `test_feature_matrix.py` | 341 | Enforces `docs/feature_matrix.json` against reality, and generates `docs/FEATURE_VERIFICATION_REPORT.md`. |
| `test_system_log_hub.py` | 140 | `SystemLogHub` tailing, severity classification, broadcast. |
| `test_log_severity.py` | — | LOG-01/02: that a line's severity is classified correctly. |

### Fixtures

`fixtures/real_session_header.json` — **a real type-6 packet captured from an S23 FE.** Prefer it
over any hand-built fixture: the session header's key names are not what `PROTOCOL.md`'s prose
implies (`session.id`, `active_array_size`, `pre_correction_active_array_size` — BUG-56/57).

---

## The limitation these tests cannot cover, stated plainly

**598 tests passed during a session in which the phone was completely mute.**

Tests that inspect source text prove the code *says* the right thing, not that the device does it.
The APK installed on the phone was older than the source and contained no audio server at all;
every laptop-side check passed because `adb forward` accepts a connection locally before checking
that anything is listening on the phone.

So: **every phone-side claim in the project's documentation is backed by a device log or an
artifact inspection, never by a test in this directory.** When you add a feature that touches the
phone, grep the installed APK and read logcat — do not add a test here and call it verified.

---

## Upgrade notes

- **Add hardware-in-the-loop replay to CI.** `phone_bridge_process.py --replay walk.bin` reproduces
  a whole recorded session with no phone attached, and downstream code cannot tell it from live.
  That is a CI job waiting to be written, and it would have caught all three transport faults
  (BUG-50/51/52) that unit tests could not see.
- **Add MOT metrics.** There is currently no test that measures tracking quality on real data.
  `HOTA` / `MOTA` / `IDF1` via **TrackEval** against hand-annotated `walk.bin` recordings would give
  the tracker upgrades in the master README §5.2 something to be measured against.
- **Assert every honesty-pattern string**, not just some of them, so a future refactor cannot
  quietly restore a confident lie.
