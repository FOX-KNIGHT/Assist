# Deep-Scan Findings — 2026-08-22

Full detail behind the summary in `progress.md` §1a. Organized by subsystem. Each item says how it
was verified — executed and tested, or (Julia only) reasoned by hand because this sandbox could
not run Julia. Nothing here is claimed fixed without saying which of those two it is.

Environment: Linux sandbox, no Windows/MSVC, no camera/mic/phone, no network path to Julia's
official binaries (github.com only serves Julia's source tarballs; the prebuilt binaries live on
`julialang-s3.julialang.org`, which this sandbox's network allowlist doesn't include). Rust's
system-default toolchain was 2023-era 1.75 and couldn't resolve current crate versions — a modern
1.91 toolchain was installed via apt before any Rust work started.

---

## Rust (`rust_governance/`) — verified: `cargo build`, `cargo build --release`, `cargo test` (2/2), `cargo clippy` (clean)

1. **Heartbeat listener could die silently while looking healthy.** `heartbeat_monitor`'s TCP bind
   failure used to log one line and let the task end; `main()`'s 5s poll loop kept running and
   printing `[Rust-POLL] Checking system health...` forever with nothing actually listening on
   :9000. Now retries 5×2s, then `std::process::exit(1)` rather than run in a falsely-healthy
   state — same fix pattern SEC-05 already established for a bad `IPC_SECRET`.
2. **EEG panic-spike SOS path had no de-dup and no retry/fallback**, unlike the confidence-based
   Guardian Angel trigger next to it. A burst of P300 readings could fire a burst of duplicate
   Twilio SMS; a single failed POST silently dropped the single most safety-critical alert in the
   system with no log line. Both triggers now share one `dispatch_sos_webhook()` helper (3 retries
   + local UDP fallback + a 60s dedup window each keeps separately, since a confidence alert and a
   neural-panic alert are different signals a caregiver should be told apart).
3. **Crash "black box" overwrote its own incident record.** `trigger_crash_dump` wrote to a fixed
   `crash_dump.json` via `File::create` (truncates), called every 5s while confidence stayed below
   0.30 — a flight-data-recorder that erased itself mid-incident. Filenames are now timestamped
   per-incident; a 60s cooldown (matching the SOS dedup window) means one dump per incident onset,
   not one every poll.
4. **Civic hazard reports defaulted to real New York coordinates when GPS was missing.** A
   GPS-less "Negative Obstacle" report used to file at 40.7128, -74.0060 instead of skipping. Now
   skips the report when coordinates are actually absent.
5. **Ambient-light anomaly detector was permanently fed a hardcoded literal.** Feature 106 (OOD
   Data Shift) checked a hardcoded array against a hardcoded "50.0 simulated dark tunnel" value
   every single poll, forever — never real telemetry, even though `SymbioticHITLAgent.frame_stats`
   already computes real per-frame brightness on the Python side. Wired end-to-end: Python caches
   `manager.last_mean_brightness`, sends it as `ambient_light` in the heartbeat JSON, Rust
   maintains a real 5-reading rolling window and checks the newest reading against it.
6. **Every heartbeat field was reset to a hardcoded default, not preserved.** `confidence`,
   `thermal`, `battery`, `variance` were all parsed as `unwrap_or(<literal>)` and then
   unconditionally written into shared state on *every* message — so a field the sender legitimately
   omitted didn't hold its last value, it snapped back to the constructor constant. Invisible for
   `battery` only because 87.0 happens to equal its own default. Not invisible for `variance`,
   which Python never sends at all: state reset to 0.05 every 2s forever, which — chained into
   `energy::manage_yolo_sleep_state`'s variance-of-last-5-readings check — made the system
   permanently believe the user was standing still (though nothing currently *acts* on that
   specific decision; see item 8). Now only updates state for fields actually present in the
   message.
7. **Mock BLE log read as a live integration.** `start_braille_gatt_server`'s printed lines said
   "Starting BLE GATT Server..." / "...initialized..." with no bluer/bluez dependency anywhere in
   `Cargo.toml` and nothing actually listening — the source comment said MOCK, the runtime log
   stream didn't. Log lines now say `[MOCK]` themselves.
8. **Camera-swarm "majority vote" is mathematically degenerate**, documented rather than "fixed"
   since it needs hardware that doesn't exist: `cam1`/`cam2` are two thresholds on the *same*
   `current_confidence` value (cam2 ⟹ cam1 always), and `cam3` is hardcoded false, so the "2-of-3
   majority" can only ever resolve to "is confidence > 0.6" — no independent votes are happening.
   Left the logic (it's the wiring point for real multi-camera hardware later) but the log line now
   says so explicitly instead of "Swarm Arbitration complete" as if three cameras agreed.
9. Clippy nit: `sanity.rs`'s trailing `return false;` → `false`.

## Python (`python_engine/`) — verified: full pytest suite (344 pass / 0 fail / 19 skip, all skips hardware-gated), plus targeted empirical tests for items 1 and 5

1. **The most serious finding this session.** `bridges/lidar_bridge.py` and `bridges/eeg_bridge.py`
   had zero real hardware integration (`self.port`/`self.baudrate` stored, never opened; no serial
   handshake at all) but `is_connected` was set to `True` unconditionally, and their random-walk
   outputs fed straight into the *real* pipelines: `main.py` line ~738 appends
   `f"LiDAR Obstacle {d}m ahead"` to the real hazard list whenever the walk crosses under 1m, and
   line ~2140's EEG `stress_warning` toggles `manager.audio_processor.is_calibrated = False`,
   suppressing real environmental hazard audio for however long the random walk sits high. Neither
   had any way to distinguish "real device responded" from "no device, this is synthetic." Compare
   `bridges/gps_bridge.py` and `bridges/imu_bridge.py`, which already do this correctly (standalone
   scripts, explicit `--mock` flag required, real `serial.Serial()` attempted otherwise) — these
   two were the outliers. Both gated behind `DEMO_MODE` now, the same flag `vision.py`'s BUG-6 fix
   already uses for the identical class of problem; `.env.example` updated to say so.
2. **Silent failure in the single most safety-critical tier.** The C++ fast-reflex vision call
   caught its own exception and returned `(f"C++ Vision Error: {e}", data, {})` — bypassing the
   SC-07 degraded-halt handler above it entirely. No spoken warning (nothing calls
   `play_spatial_audio` on this path), `telemetry_dict={}` is falsy so the caregiver dashboard was
   never told either, and an empty result reads as "confirmed zero obstacles" to anything
   downstream — the one interpretation a fast-reflex-tier failure must never produce. Now
   propagates to the existing SC-07 handler instead of a bespoke silent path.
3. **Two websocket cleanup leaks.** Both `/ws/stream` and `/ws/telemetry` only caught
   `WebSocketDisconnect`; any other exception (protocol errors, resets, timeouts — starlette raises
   several types here) skipped `manager.disconnect()` entirely, leaking the dead connection
   reference forever on a process meant to run for hours. Now `try/except Exception/finally`.
   `disconnect()` itself also got the same `if websocket in ...` guard `disconnect_telemetry`
   already had, so a second call is a no-op instead of `ValueError`.
4. **Wet-floor physics silently used fallback data due to a typo.** The slipperiness call read
   `locals().get("_spill_ratio", 0.9)` — a variable never assigned anywhere in the function under
   that name — so it always sent the hardcoded 0.9 fallback to Julia regardless of the actually
   detected wetness. The real value was one scope up the whole time: `detect_wet_floor` returns
   `wet["spill_ratio"]`. Fixed to read it.
5. **Doppler estimator, re-verified empirically rather than trusted from the code comment.** The
   already-applied BUG-72 fix (false positives on quiet-desk noise) was confirmed genuinely fixed
   by feeding it synthetic noise and silence. But re-testing with a realistic shifted tone (400→430
   Hz, a real ~20 m/s approach) surfaced a second, different bug the comment didn't mention: 1024
   samples at 44.1kHz gives ~43 Hz FFT resolution, but the entire physically-valid Doppler search
   band (±40 m/s around a 400 Hz baseline) is only ~95 Hz wide — about 2 bins. One bin already
   corresponds to ~33 m/s, so no bin exists for a real, moderate approach speed — it would silently
   read as 0.0, indistinguishable from silence. Fixed by keeping a rolling ~0.25s buffer internally
   (resolution = 1/window-seconds, independent of the caller's chunk size) instead of analysing
   each 1024-sample chunk alone. Re-verified empirically after the fix: quiet noise still reads
   0.0, a real shifted tone now reads a real nonzero value, a near-max-speed shift still reads
   correctly. The stale comment at the call site (claiming it still reports ~335 m/s) is corrected.
6. **Dead Gemini model string, confirmed via web search, not assumed.** `llm_factory.py` requested
   `gemini-1.5-flash` — the entire 1.5 family is fully shut down; every call returns HTTP 404.
   Because `ChatGoogleGenerativeAI` doesn't validate the model name at construction, `get_llm()`
   still returned what looked like a working LLM; the failure only surfaced on first real use.
   Updated to `gemini-3.5-flash` (current, stable, no announced shutdown as of this fix — Gemini
   model strings get reassigned periodically, worth re-checking against
   `https://ai.google.dev/gemini-api/docs/deprecations` if this ever starts failing again).
7. **One bad LLM call permanently downgraded an unrelated feature.** `consolidate_daily_memories`
   set the module-global `HAS_LLM = False` on any exception — including one transient failure —
   which also silently downgraded `post_trip_spatial_debriefing` (checks the same global) for the
   rest of the process's uptime, with no relationship to why consolidation failed once. `HAS_LLM`
   now only ever reflects whether the import succeeded; each call degrades to its own fallback
   independently, same as every other optional-LLM call site in this codebase already does.
8. **RAG capacity-sort would crash on non-numeric IDs.** `_enforce_capacity`'s sort assumed every
   ID ends in a numeric timestamp; currently true for its only two callers
   (`spatial_collection`/`memory_collection`) but not for `floor_plan_collection`'s
   `fp_{building_name}_{node_id}` IDs (node_id is a semantic string like "kitchen"). Not reachable
   today, but a landmine for a natural future extension. Now falls back gracefully instead of
   raising `ValueError`.
9. **`mic_listener.py` could never authenticate to its own backend.** Never sent the
   `DASHBOARD_API_KEY` bearer token `/api/voice_query` requires — every request was rejected with
   401 before reaching the handler. Now loads `.env` the same way `main.py`/`rag.py` do and sends
   the header, with a clear warning if the key isn't set.
10. **`process_social_force` silently discarded Julia's own steering judgment** — see Julia
    finding below; this is the Python-side half of that fix.

## C++ (`BlindAssistant/`) — verified: real `cmake`/OpenCV 4.6 build of both actual CMake targets, 150+ synthetic frames through the real `process_frame()` pybind call, `VerifyPipeline` run for real numbers (not read), an actual injection-attempt payload for the security fix

1. **Genuine undefined behavior, confirmed by cppcheck at `error` severity and by hand.**
   `KalmanTracker.cpp`'s new-track spawn pushed `TrackedObstacle obs` with `.kinematics` and
   `.threatLevel` completely uninitialized (neither struct had default member initializers).
   Harmless *today* only because Step 4 a few lines later happens to overwrite both before
   `UpdateTracks` returns — exactly the kind of ordering one future refactor (an early return, a
   log line) breaks silently, and exactly what a sanitizer/Valgrind run in CI would flag. Both
   structs now have safe default member initializers; `ThreatLevel` defaults to `CRITICAL`
   (deliberately, as a "not yet classified" sentinel matching this codebase's fail-cautious
   pattern elsewhere) rather than a falsely-reassuring `LOW`.
2. **Stationary obstacles are invisible to semantic detection in the production configuration.**
   MOG2 background subtraction can only ever flag *moving* foreground; a stationary hazard already
   in view when the background model converges (history=500 frames, ~16s at 30fps) — a pole, a
   parked car, a closed door — stops registering as motion. The HOG/Haar fallback is the only
   other detector in `DetectFrame`, and it's coupled to the *same* `enableMOG2Motion` flag the
   motion-gated YOLO path uses, so it's unreachable in production (both real call sites always
   pass `true`). Fixed with a periodic full-frame (not motion-cropped) YOLO pass every
   `Safety::FULL_FRAME_SAFETY_SCAN_INTERVAL_FRAMES` (45, ~1.5s at 30fps) frames as a bounded-cost
   safety net. The YOLO tensor-decode logic (previously duplicated if I'd copy-pasted it for the
   second call site) is now a single shared `RunYoloOnRegion()` method both paths call.
3. **Tracker precision (`--verify`), fixed partially and documented honestly where it wasn't.**
   Implemented `Safety::MIN_HITS_TO_CONFIRM` (a track needs a second matching frame, not just its
   spawn frame, before being reported downstream) — the standard technique real trackers
   (SORT/DeepSORT/ByteTrack) use for exactly this. This was previously an explicitly-open "team
   decision" in `progress.md`; implementing it seemed warranted given the ask to make this project
   actually work, verified by actually re-running `VerifyPipeline`, and documented with the
   tradeoff spelled out rather than silently flipped. Result: precision 50.00% → 51.03% — real, but
   modest, because (traced by hand after the first fix under-delivered) the test's injected noise
   recurs every 5 frames and drifts predictably enough to re-match its own Kalman prediction, so it
   clears *any* min-hits bar the same way a real object would. Applying this fix also broke the
   adversarial "failure path" probe, which only ever called `UpdateTracks` once — caught by
   re-running `VerifyPipeline` after the change (not assumed safe), fixed by feeding the probe two
   matching frames like a real confirmed threat would need. Both are now internally kept in
   `m_activeTracks` (a track's Kalman state keeps updating every frame regardless of confirmation
   status — nothing is "lost" while waiting to confirm), only the copy `UpdateTracks` *returns* is
   filtered.
4. **Shell command injection in the Linux voice-guidance fallback.** `espeak-ng` was invoked via
   `std::system()` on a string built by concatenating the spoken message directly into it, no
   escaping. Fixed with `fork()`+`execlp()` (message passed as a single argv element, no shell ever
   parses it) plus `SIGCHLD, SIG_IGN` so a process meant to run for hours doesn't accumulate zombie
   processes one per spoken alert. Verified with an actual exploit payload
   (`hello"; touch /tmp/INJECTION_PROOF; echo "pwned`) — confirmed it did nothing before the fix
   would have worked, confirmed normal speech still works after.
5. **Windows build sent crowd-navigation telemetry 25× less often than the edge build**, with no
   comment explaining why. `BlindAssistant_VC.cpp`'s UDP scene-telemetry interval was 5000ms vs.
   `BlindAssistant_Headless.cpp`'s identical block at 200ms ("5Hz, to save power" — explicitly
   framed as a *Pi/Jetson* concern). The flagship, normally mains-powered platform was updating
   Julia's social-force pedestrian positions 25× less often than the power-constrained target.
   Matched to the same 200ms cadence.
6. **Worth knowing, not changed:** two independent, duplicated "real-world height by object class"
   lookup tables exist — one local to `HybridVisionEngine.cpp::DetectFrame` (used only to decide
   Feature 28's overhang relabeling, then discarded — `HybridDetection` has no depth field, so this
   estimate never reaches the tracker), and a separate one in
   `KinematicsEngine::EstimateMonocularHeuristicKinematics` (the one that actually reaches Python/
   Julia). They disagree on some categories (e.g. "car": 1.5m vs 1.4m). Not a crash, not
   safety-critical today, but worth unifying — flagged rather than rushed, given the remaining time
   budget and that this touches depth-estimation code I'd want more room to verify a refactor of.

## TypeScript (`ui_dashboard/`) — verified: `tsc -b --noEmit`, `oxlint`, `vite build`, all clean

Already in very strong shape (extensive prior fixes: BUG-37 through BUG-40, BUG-47). One thing
worth knowing, not fixed given it's cosmetic and time was tight by this point: "Episodic Logs:
2,419" and "Cull Threshold: 7 Days" in the RAG panel are hardcoded static JSX, not connected to any
real state — unlike "Current Location: Living Room *(Simulated)*" a few lines away in the same
file, which is honestly labeled. Would need a small new backend endpoint (return
`memory_collection.count()` etc.) plus wiring; flagged for whoever picks this up next rather than
rushed.

## Julia (`julia_engine/`) — NOT executed; fixed by hand-verification against the real function
## signatures only. Confirm with a real `julia bridge.jl` run before trusting this section.

1. **`warm_jit()` — the function BUG-59 added specifically to prevent a documented 224ms cold-start
   timeout — was itself silently broken**, almost defeating its own purpose. Its calls into
   `kalman_physics.jl`/`social_force.jl` used argument counts/types that don't match the real
   function signatures (e.g. `calculate_semantic_lethality` needs 3 args, was called with 2;
   `predict_bounce_trajectory` needs `(Float64, Vector{Float64}, Float64, Float64)`, was called
   with 7 bare floats; `calculate_erratism_score` needs a `String`, was called with a
   `Vector{Float64}`). The first mismatch throws `MethodError`, the surrounding `try/catch` logs
   one line and swallows it, and Julia stops at the first exception — so everything after that
   point in the same `try` block never ran. In practice this warmed at most 1-2 of the ~16 paths it
   was meant to cover; the rest kept paying the exact 100-200+ ms cold-compile cost `warm_jit()`
   exists to move off the first real request. Every call was checked by hand against the real
   signatures in `kalman_physics.jl`/`social_force.jl` (both fully read) and corrected. Importantly:
   **the actual request-dispatch logic in `start_bridge()`'s main loop was separately, fully
   verified correct** — every one of the 10 dispatch branches calls its function with the right
   signature. This bug was isolated to the warmup path, not live request handling — real requests
   were never broken by this, they just wouldn't have been pre-warmed.
2. **`crowd_nav` dispatch silently discarded Julia's own computed steering instruction.**
   `calculate_optimal_path` returns `(force_x, force_y, instruction::String)` — a human-readable
   judgment ("Path clear.", "Step right to pass crowd gap.", "Stop. Dense crowd ahead.") that
   already accounts for a `steering_mag < 100.0` "not worth mentioning" threshold neither Python nor
   any caller can reconstruct from the raw force numbers alone. The dispatch branch destructured it
   as `fx, fy = calculate_optimal_path(...)` — Julia's tuple assignment doesn't check arity the way
   Python's does, so unpacking 2 names from a 3-tuple isn't an error, it silently drops the third.
   `main.py`'s `process_social_force` then re-derived its own weaker approximation independently:
   only ever checked `fx` (never `fy`, so it could never produce the "Stop, dense crowd ahead."
   warning at all, regardless of how dense the crowd was), with its own `>200`/`<-200` thresholds
   that don't match Julia's own `>500`/`<-500`/`<100`. Both ends fixed: Julia's response now
   includes `"instruction"`; Python now prefers it over the old fx-only heuristic (verified: full
   pytest suite still 344/0/19 after this change — Julia's own side could not be executed to verify).
3. **Not attempted:** actually calling `warm_jit()` from `test_physics.jl` to prove it runs without
   throwing — the existing "BUG-59 cold-start warmup" test only does a text search
   (`occursin(...)`) over `bridge.jl`'s source for certain strings, which is exactly why signature
   drift like this went undetected. `bridge.jl` calls `start_bridge()` unconditionally at module
   scope (an infinite `while true` serving loop), so `include()`-ing it from a test would hang —
   testing this properly needs `bridge.jl` refactored so `start_bridge()` is gated behind something
   like `if abspath(PROGRAM_FILE) == @__FILE__`. Didn't make this change: it touches the service's
   own entry point, in a language this sandbox cannot execute at all, this late in the session.
   Flagged as a recommendation, not attempted as a fix.
