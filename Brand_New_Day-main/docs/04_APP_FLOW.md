# 04 — App Flow
**BlindAssistant — Doc set v2.1 — 2026-08-15 (verification pass 2)**

> Event-level walkthroughs of what actually happens across the five processes for each core
> scenario. Written against verified current source; see `03_TRD.md` §2 for the architecture
> diagram these flows move through.

## 1. Cold boot
1. `Boot-System.bat` starts, in order: Rust governance (`cargo run --release`), Julia bridge,
   Python backend (`uvicorn main:app`), the dashboard dev server. The C++ vision step is
   currently commented out in this script — see the note in `01_HACKATHON_STRATEGY.md` §2 step 4;
   in practice the pybind `/ws/stream` path (loaded in-process by Python) is what actually serves
   vision during a typical dashboard-driven demo, not the standalone exe.
2. Rust binds its `:9000` TCP heartbeat listener and its `:5559` EEG UDP listener, and starts its
   5-second `guardian_angel` poll loop immediately — it does not wait for Python to connect.
3. Python's module-level initialization runs (ChromaDB client, audio DSP model loads, TTS engine
   probe, hardware bridge simulators) — this is synchronous and, before this pass's chromadb
   telemetry fix, was the dominant cost of a ~13-second cold start; it's ~2.3 seconds now.
4. FastAPI's `startup_event` fires, spawning five background tasks:
   `zmq_hub_loop`, **`rust_heartbeat_loop`** (new this pass — previously the heartbeat only
   existed as a branch inside `zmq_hub_loop`), `udp_telemetry_loop`, `audio_ingestion_loop`,
   `memory_cleanup_loop`.
5. `rust_heartbeat_loop` opens and authenticates its `:9000` connection to Rust immediately, and
   begins sending real telemetry (thermal/battery from `psutil`, confidence defaulting to 0.95
   until the first real frame) every 2 seconds — **this now happens unconditionally**, not only
   when a dev-mock message happens to arrive on `:5554`.
6. The dashboard connects over WebSocket, authenticates with `DASHBOARD_API_KEY`, and starts
   rendering the honesty banner and telemetry grid from whatever `rust_heartbeat_loop` and
   `zmq_hub_loop` are broadcasting.

## 2. Live obstacle detection → alert (the core loop)
1. A frame arrives — either pushed to `/ws/stream` (pybind path, browser or client camera) or
   captured directly by a running standalone exe.
2. **Pybind path:** `_process_video_frame_inner` in `main.py` calls into the C++ core via
   `blind_vision`, gets back raw detections, runs them through the OOD shift detector, and — as of
   this pass — stashes the resulting `avg_confidence` onto `manager.last_ai_confidence` so it's
   available to the independent Rust heartbeat (previously this number only reached Rust when the
   dev mock happened to be running; see BUG-44).
3. **Standalone exe path:** the C++ core runs its own detect → track → kinematics → occupancy-grid
   loop natively, dispatches a spoken alert directly via `VoiceGuidance.cpp` for anything above the
   urgency threshold, and separately pushes scene telemetry over UDP `:5558` to Python (now
   carrying real labels and pedestrian positions on the Linux/ARM headless build too — BUG-42).
4. Either way, a qualifying detection triggers: a spatially-panned TTS alert (`audio.py`'s
   `play_spatial_audio`, queued rather than blocking — BUG-8/BUG-9's fix, unchanged this pass),
   an XAI reasoning log entry, and a telemetry broadcast to the dashboard.
5. If the detection is a `bus`/`car`/`truck`-class object with a closing trajectory, a TTC request
   goes to Julia (`:5555`) and the result feeds back into the urgency grading.
6. If tracked pedestrians are present, their positions feed Julia's social-force model (`:5555`)
   for crowd-navigation steering guidance (FR-8) — on both vision paths now, as of BUG-42.

## 3. Governance override (the "deliberately adversarial" path)
This is the flow worth rehearsing for a demo (see `01_HACKATHON_STRATEGY.md` §3.3 step 3) because
it's the most distinctive architectural decision in the project: Rust does not trust Python's
self-report, it independently evaluates and can override it.

1. Every 2 seconds, `rust_heartbeat_loop` sends Rust real thermal, confidence, privacy-mode, and
   (when available) GPS state.
2. Rust's own `guardian_angel` (5s poll, independent of the heartbeat's 2s cadence) evaluates
   confidence against a 0.30 SOS threshold; `sanity.rs` independently checks for out-of-distribution
   sensor shift (e.g. ambient light); `energy.rs` checks accelerometer variance to decide whether
   to force the vision pipeline into a low-power sleep state.
3. If any of these fire, Rust's response to the *next* heartbeat carries `SOS_DISPATCH`,
   `THROTTLE`, or `PRIVACY_LOCKDOWN` — read by `rust_heartbeat_loop`, which logs it via the XAI
   reasoning buffer and broadcasts a `governance_alert` to the dashboard. Python does not get a
   vote on whether to comply.
4. **This entire flow was structurally unreachable in the documented boot sequence before this
   pass** (BUG-44) — worth knowing precisely because it means this is the one flow in this
   document where "verified in source" and "was actually reachable in your specific boot script"
   were two different claims until now. Both are true as of this pass.

## 4. Emergency SOS dispatch
Four independent triggers, all now converging on the same destination number
(`EMERGENCY_CONTACT_NUMBER`, BUG-48):
1. **Python SOS client** (`main.py`'s `emergency_dispatch` endpoint) — direct user- or
   system-triggered SOS.
2. **Python caregiver webhook** (moved this pass from `zmq_hub_loop` into `rust_heartbeat_loop`,
   §1 above) — fires after 10 consecutive real low-confidence heartbeat cycles, not mock cycles.
3. **Rust `guardian_angel`** — fires on its own independent confidence evaluation.
4. **Rust EEG listener** — fires on a detected panic-spike pattern (currently simulator-fed, real
   dispatch logic; see `01_HACKATHON_STRATEGY.md` §4.3 and §5).

All four now check `EMERGENCY_CONTACT_NUMBER` first, `TWILIO_TO_NUMBER` as fallback, and all four
log clearly (not silently) when Twilio credentials are absent ("Mock Mode").

## 5. ADL (activities-of-daily-living) hazard flow
This flow is intentionally decoupled from the safety-critical path — it's demo/dev-sequence
driven via the mock scene-tag sequence in `zmq_hub_loop` (still legitimately fed by `:5554`,
which is fine — this is not a safety-critical channel, unlike the Rust heartbeat it used to be
entangled with). A "stove left on" scene tag sequence triggers `ADLMonitor.check_appliance_state`,
which broadcasts an `adl_alert` (warning or critical) to the dashboard and logs to the XAI buffer.

## 6. Privacy lockdown
1. Triggered either by Rust's `privacy.rs` (governance decision) or directly by the user/caregiver
   via the dashboard.
2. `g_privacy_mode` flips; `rust_heartbeat_loop` (previously `zmq_hub_loop`) sends the UDP
   `PRIVACY_ON` signal to the C++ core over `:5557`.
3. `blind_vision.cpp`'s pybind path always blurs faces regardless of this flag (known, accepted
   divergence — `03_TRD.md` debt #7); the standalone exe respects the flag directly. Cloud-dependent
   features (Gemini calls) are disabled for the duration.

## 7. Dashboard session (caregiver view)
1. Caregiver opens the dashboard, authenticates with `DASHBOARD_API_KEY`.
2. Honesty banner renders first, before any live data — see `05_UI_UX_BRIEF.md` for why this
   ordering is a deliberate product decision, not a loading-state accident.
3. Telemetry grid, agent-status panel, and log terminal populate from the `/ws/telemetry`
   broadcast stream. The log terminal's screen-reader announcements are now `polite` rather than
   `assertive` for routine lines (P1-5) — `governance_alert` and `adl_alert` events use their own
   dedicated, appropriately urgent broadcast, unaffected by that change.
4. A `governance_alert` (SOS/throttle) renders as a distinct, high-visibility banner state, not
   just another log line.
