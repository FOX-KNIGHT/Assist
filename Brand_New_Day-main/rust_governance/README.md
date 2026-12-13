# `rust_governance/` — the safety watchdog daemon

An independent process whose job is to notice that the Python tier has failed. It is separate for
exactly that reason: **a watchdog inside the process it watches is not a watchdog.**

```powershell
cargo run --release        # export IPC_SECRET first — this crate has no dotenv dependency
cargo test                 # 2 tests
cargo clippy
```

**It must start before Python.** `zmq_hub_loop` opens its :9000 connection during the
orchestrator's startup event, so Rust has to already be listening. `Boot-System.bat` handles the
order and loads `.env` into the environment; a bare shell does not, and this daemon `exit(1)`s
without `IPC_SECRET` (SEC-05).

---

## Modules

| File | Lines | What it owns |
|---|---|---|
| **`src/main.rs`** | 593 | Everything wired together: `TelemetryState`, the TCP :9000 heartbeat listener, the EEG UDP :5559 listener, the 5-second poll loop, `guardian_angel`, `dispatch_emergency`, the latency watchdog, and the crate's two unit tests. |
| `src/sanity.rs` | 52 | `vet_yolo_inference(old_pos, new_pos, dt)` — an object that moves faster than 100 m/s is a hallucination, not a detection. `detect_ood_shift(history, current)` — ambient-light distribution shift. `arbitrate_camera_swarm(c1, c2, c3)` — 2-of-3 Byzantine majority. |
| `src/energy.rs` | 57 | `manage_yolo_sleep_state()` — accelerometer variance below 0.1 puts the detector to sleep. `manage_quantization()` — battery below `LOW_BATTERY_QUANTIZE_PCT = 20.0` forces FP16 → INT8. |
| `src/blackbox.rs` | 66 | `BlackBox` — a ring buffer of `TelemetryFrame{timestamp, camera_fps, active_threats, user_speed_ms, battery_level}`, sized `max_history_seconds × frames_per_second`, flushed to a crash dump on a critical event. |
| `src/xai.rs` | 51 | `XAIBuffer` holding `DecisionLog{timestamp, subsystem, action, reason}` — the "why did it do that" trail the dashboard's Reasoning Trail renders. |
| `src/telemetry.rs` | 49 | Civic accessibility auditor, and a Braille smartwatch BLE GATT server that is a **labelled MOCK** — there is no bluez/bluer dependency anywhere in `Cargo.toml`, and the log lines say `MOCK` themselves rather than only the source comment saying so. |
| `src/privacy.rs` | 30 | `privacy_mode_passthrough()` and `detect_atm_skimmer()` — coordination stubs with **no call site**, kept deliberately for the hardware roadmap and marked so they do not emit `dead_code` warnings that would mask real ones. The actual Gaussian face blur is done by the C++ Haar cascade. |

**Dependencies** (`Cargo.toml`): `serde`, `serde_json`, `tokio` (full), `reqwest` (json).
`zmq = "0.10.0"` was declared and used by nothing — governance speaks **raw TCP on :9000 and raw
UDP on :5559, never ZeroMQ** — and the crate links against native libzmq, so the ubuntu CI job had
to install `libzmq-dev` purely to satisfy a dependency nothing used. Removed (BUG-28).

---

## The two halves, which must be understood together

### 1. The reply path — TCP :9000

Newline-framed JSON, one object per line. The **first line must be `AUTH {IPC_SECRET}`**.

Read with `BufReader::read_line`, not raw `read()`, because raw reads break on TCP coalescing
(BUG-30).

The heartbeat body is per-field optional: `ai_confidence`, `thermal`, `battery`, `variance`,
`prev_pos_m` / `curr_pos_m` / `dt_s`, `hazard_type`, `latitude` / `longitude`, `motion_state`.

The reply is exactly one of:

```
ACTION: OK | VETO_HALLUCINATION | THROTTLE | PRIVACY_LOCKDOWN | SOS_DISPATCH
```

### 2. The poll path — an independent 5-second loop

Reads the shared `TelemetryState` and drives, on its own initiative:

- **`guardian_angel`** — SOS below **0.30** AI confidence.
- **`manage_quantization`** — INT8 below 20 % battery.
- **`manage_yolo_sleep_state`** — sleep below 0.1 accelerometer variance.
- **the black box** — writes `crash_dump_confidence_critical_<epoch>.json`.

**Both halves can fire for the same condition.** Do not reason about one without the other.

---

## SOS dispatch

`dispatch_emergency()` is shared by both trigger paths — the confidence-critical Guardian Angel and
the EEG P300 neural-panic listener. It does **3 Twilio retries, then falls back to a local UDP cue
on :5558**.

Before this was unified, the EEG path built its own one-off `client.post(...).send().await` with the
result discarded via `let _ =`: no retry, no local fallback, and no log line on failure. That made
the single most safety-critical trigger in the system the *least* reliable of the two — if that one
POST failed, the user got no SMS and no local cue, and nothing in the log said so (BUG-72).

**Two separate de-duplication atomics**, `LAST_SOS_DISPATCH` and `LAST_EEG_SOS_DISPATCH`, on
purpose: a confidence-critical alert and a neural-panic alert are different signals a caregiver
should be able to tell apart, so one type firing must not silently suppress the other.

**One recipient variable.** `emergency_contact_number()` reads `EMERGENCY_CONTACT_NUMBER` first,
then the legacy `TWILIO_TO_NUMBER`. Both Rust dispatchers previously read only the legacy name, so
a caregiver who set only the newer variable got three of four dispatchers correctly and silently no
SMS at all from these two (BUG-18 follow-up).

---

## Design notes worth preserving

**`motion_state` is held as a label, not re-derived.** Rust sees a single scalar; the classifier
that produced the label saw the 200 Hz sample stream, gait cadence and the barometer. Two tiers
independently deciding what "stationary" means from different amounts of evidence is how they end up
disagreeing in the black box — which is the one place a post-incident reader needs them to agree
(MOTION-01).

**`has_variance` exists because zeroing a history is only half a fix.** `TelemetryState.variance`
defaults to `0.05` — the same fabricated "sitting" value — so emptying `variance_history` let it
refill with invented readings within one poll cycle, and the energy manager went back to asserting
the user was sitting before a single accelerometer sample had crossed the wire (MOTION-02).

**A bind failure must not leave a healthy-looking process.** `heartbeat_monitor` used to log one
line and let its task quietly end while the 5-second poll loop kept printing
`[Rust-POLL] Checking system health...` forever — up, apparently alive, never listening again
(BUG-71). Same shape as SEC-05, same treatment.

**`XAIBuffer.logs` is public and named `logs`.** It was private and named `buffer`, while the unit
tests in `main.rs` index `lock.logs[0].action` — so `cargo test` failed to *compile*, meaning the
entire `test-rust` CI job had never produced a passing result and the two governance tests had never
run (BUG-27).

---

## Crash dumps

30 `crash_dump_confidence_critical_*.json` files in this directory (plus 7 more at the repo root)
are real black-box flushes from sessions where AI confidence fell below the SOS threshold. Several
correspond to the HAZARD-01 incident, where a toothbrush at a guessed 1.5 m height produced a
26 m/s implied closing speed, a 0.45 s TTC, a CRITICAL hazard, a confidence collapse and a genuine
SOS dispatch — with nothing having moved. They are kept as evidence, not as clutter.

---

## Upgrade notes

1. **`IPC_SECRET` travels as plaintext on the first line of a loopback TCP socket.** Defensible on
   a single-user laptop; not defensible the moment anything is exposed beyond loopback. Move to a
   **Windows named pipe / Unix domain socket with OS ACLs**, or wrap it in mTLS. The UDP command
   channel has the same property plus trivial spoofability — the allowlist and 1/500 ms rate limit
   mitigate but do not remove it.
2. **Assert heartbeat *freshness*, not just field presence.** A heartbeat carrying a stale timestamp
   is worse than no heartbeat, because it looks like liveness. Rust should reject one whose
   timestamp has not advanced.
3. **Assert plausibility per field.** `sanity.rs` does this for position; do the same for battery,
   thermal and confidence before acting on them.
4. **Add a real BLE backend or delete the Braille mock.** It is honestly labelled today, which is
   correct, but a permanently mocked module invites someone to eventually believe it.
5. **Wire `privacy.rs` or remove it.** Two functions with no call sites are documentation, not code.
6. **This tier is the right home for widening the deterministic safety envelope.** As the master
   README §5.11 argues: every new safety rule should be a rigid check here or in
   `ShadowEvaluatorAgent`, never a prompt.
