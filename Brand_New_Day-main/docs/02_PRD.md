# 02 — Product Requirements Document
**BlindAssistant — Doc set v2.1 — 2026-08-15 (verification pass 2)**

> Source of truth for *what* this product does and for *whom*. See `03_TRD.md` for *how*, and
> `01_HACKATHON_STRATEGY.md` §0 for what changed in this doc set since the prior pass.

## 1. Problem statement
Independent, safe mobility for blind and low-vision individuals is constrained by three
compounding gaps: real-time hazard awareness (steps, moving vehicles, low-hanging obstacles),
situational context (what kind of space am I in, what's around me), and emergency response when
something goes wrong and no sighted person is present. Existing solutions are typically
single-purpose (a cane, a single hazard app) rather than integrated, and few are honest about
degrading safely when a sensor or model fails.

## 2. Vision
A wearable, privacy-respecting assistant that fuses real-time computer vision, spatial audio
guidance, and an independent safety-governance layer, engineered to fail safely rather than
silently — and to be honest, in its own UI, about which parts are production-grade versus still
in development.

## 3. Personas

| Persona | Context | Primary need |
|---|---|---|
| **Primary user** — blind or low-vision adult, independent commuter | Navigating streets, transit, and indoor spaces alone, often in unfamiliar environments | Hazard alerts fast enough to act on, that don't overwhelm with false positives |
| **Caregiver / family member** | Not physically present, checking in remotely | Confidence the system will reach them if something goes wrong, without being pinged for every non-event |
| **Field technician / hackathon judge (secondary)** | Evaluating or maintaining the system | An honest, inspectable system — logs, telemetry, and a UI that doesn't overclaim capability |

## 4. Functional requirements

| ID | Requirement | Status |
|---|---|---|
| FR-1 | Detect pedestrians, vehicles, and static obstacles in the camera's field of view in real time | Implemented — HOG/Haar always-on, YOLO11s ONNX when available (`HybridVisionEngine.cpp`) |
| FR-2 | Track detected objects across frames with stable identity (no re-labeling a tracked person every frame) | Implemented — 7-state Kalman filter with IoU + aspect-ratio association (`KalmanTracker.cpp`) |
| FR-3 | Estimate time-to-collision and issue urgency-graded audio alerts | Implemented — monocular depth/TTC in `KinematicsEngine.cpp`, spatial TTS in `VoiceGuidance.cpp` / `audio.py` |
| FR-4 | Provide turn-by-turn indoor routing against a known floor plan | Implemented — `routing.py`, graph-based, real floor plan in `scenarios/indoor_layout.json` |
| FR-5 | Answer free-form questions about the surrounding scene (VQA) | Implemented, degrades to explicit "unavailable" status offline rather than failing silently |
| FR-6 | Maintain a retrieval-augmented memory of places and routines the user cares about | Implemented — ChromaDB-backed RAG in `rag.py` |
| FR-7 | Detect appliance-left-on / ADL (activities of daily living) hazards in the home | Implemented — `ADLMonitor` in `routing.py`, exercised via the mock scene-tag sequence in `zmq_hub_loop` |
| FR-8 | Crowd navigation — steer around pedestrian density rather than just avoiding individual collisions | Implemented via Julia's social-force model; **as of this pass, verified fed with real detection data on both vision entry points** (BUG-42 fix closed the gap on the Linux/ARM headless path specifically) |
| FR-9 | Independent emergency SOS dispatch (SMS to a designated contact) on sustained low-confidence or panic signal | Implemented across four dispatch points (Python SOS client, Python caregiver webhook, Rust `guardian_angel`, Rust EEG listener) — **all four now read the same canonical contact-number variable** (BUG-48 fix; previously only two of four did) |
| FR-10 | Independent safety governance that can override/throttle the primary decision path on thermal, confidence, or privacy grounds | Implemented — Rust daemon, deliberately adversarial by design (see `04_APP_FLOW.md` §3). **As of this pass, verified to actually receive live telemetry in the documented boot sequence** (BUG-44 — previously it did not) |
| FR-11 | Caregiver dashboard with live telemetry, alert log, and an explicit "what's real vs. mocked" honesty banner | Implemented — React/TypeScript, `ui_dashboard/` |
| FR-12 | Multi-language voice output | Implemented — language selection wired through `set_language` endpoint and TTS layer |
| FR-13 | On-device privacy lockdown (disable cloud calls, blur faces) triggered by governance or user request | Implemented — `g_privacy_mode`, UDP `PRIVACY_ON` signal to C++, face-blur in `blind_vision.cpp` |

## 5. Non-functional requirements

| ID | Requirement | Status |
|---|---|---|
| NFR-1 | Detection-to-alert latency low enough to act on for a walking pace hazard | Met on desktop-class hardware; on-device (ARM) latency budget not yet measured — see `07_IMPLEMENTATION_PLAN.md` Phase 3 |
| NFR-2 | System remains usable fully offline for all safety-critical functions | Met — verified by design read; cloud dependencies (Gemini, live Twilio) are all optional-path with local fallback |
| NFR-3 | No single dependency's absence should crash the whole process — every tier degrades independently | **Was violated for the audio tier** (BUG-43 — unguarded `pyaudio` import); fixed and verified this pass |
| NFR-4 | The governance tier must observe real system state, not simulator output, during normal operation | **Was violated** (BUG-44); fixed and live-verified this pass |
| NFR-5 | The UI must not claim capabilities that aren't actually implemented | Mostly met; one violation found and fixed this pass (BUG-47, dashboard's hardcoded "Deep-SORT" string) |
| NFR-6 | Test suite must be automatable and fast enough to run on every change | Met — full `pytest` run is 2.3s after this pass's chromadb-telemetry fix (previously 13.3s) |
| NFR-7 | Emergency SOS must reach the caregiver regardless of which internal component detected the emergency | **Was violated for 2 of 4 dispatch points** (BUG-48); fixed this pass |
| NFR-8 | Accessibility: dashboard screen-reader behavior must distinguish routine updates from urgent ones | **Was violated** (log terminal used `aria-live="assertive"` for all updates); fixed this pass (P1-5) |

## 6. Out of scope (explicitly, for this product)
- Multi-user / multi-tenant support — this is a single-user wearable.
- Outdoor GPS-based turn-by-turn for long-distance travel (indoor routing only, today).
- Real-time video recording/storage for later review — this is a live-assist system, not a
  surveillance or logging product, and the privacy-lockdown design intentionally leans away from
  persistent recording.

## 7. Success metrics for a hackathon evaluation
- Live demo completes without a crash across the full detection → alert → governance-override
  beat (§3.3 in `01_HACKATHON_STRATEGY.md`).
- All three testable toolchains (Python, Rust, TypeScript) pass their automated suites live, on
  request, in front of judges if asked.
- No question from a judge about "is X real" gets an evasive answer — the honesty banner and this
  doc set exist specifically so every answer can be direct.
