# `rust_governance/src/` — module map

Seven files, 898 lines. Full detail — the two halves of the daemon, the SOS dispatch path, the
design notes, and the upgrade plan — is in [`../README.md`](../README.md).

| File | Lines | Owns | Features |
|---|---|---|---|
| `main.rs` | 593 | `TelemetryState`, the TCP :9000 heartbeat listener, the EEG UDP :5559 listener, the 5-second poll loop, `guardian_angel`, `dispatch_emergency`, `emergency_contact_number`, the latency watchdog, and the crate's two unit tests | 105, 107, 110, 7 |
| `sanity.rs` | 52 | `vet_yolo_inference` (teleport rejection at >100 m/s), `detect_ood_shift` (ambient-light distribution shift), `arbitrate_camera_swarm` (2-of-3 Byzantine majority) | 99, 102, 106 |
| `blackbox.rs` | 66 | `TelemetryFrame`, `BlackBox` — a ring buffer sized `max_history_seconds × frames_per_second`, flushed to a crash dump on a critical event | 101 |
| `energy.rs` | 57 | `manage_yolo_sleep_state` (variance < 0.1 → sleep), `manage_quantization` (battery < `LOW_BATTERY_QUANTIZE_PCT = 20.0` → FP16→INT8) | 111, 112 |
| `xai.rs` | 51 | `XAIBuffer`, `DecisionLog{timestamp, subsystem, action, reason}` — the "why did it do that" trail the dashboard renders | 108 |
| `telemetry.rs` | 49 | Civic accessibility auditor; a Braille smartwatch BLE GATT server that is a **labelled MOCK** — no bluez/bluer dependency exists in `Cargo.toml`, and the log lines say `MOCK` themselves | 129, 20 |
| `privacy.rs` | 30 | `privacy_mode_passthrough`, `detect_atm_skimmer` — coordination stubs with **no call site**, kept deliberately for the hardware roadmap and marked so they do not emit `dead_code` warnings that would mask real ones. The real Gaussian face blur is the C++ Haar cascade's job | 98, 127 |

---

## Two things to know before editing

**The reply path and the poll path can fire for the same condition.** `main.rs` runs a TCP listener
that answers each heartbeat with `ACTION: OK | VETO_HALLUCINATION | THROTTLE | PRIVACY_LOCKDOWN |
SOS_DISPATCH`, *and* an independent 5-second loop over the shared `TelemetryState` that drives
`guardian_angel`, quantization and the black box on its own initiative. Do not reason about one
without the other.

**`XAIBuffer`'s field is public and named `logs`.** It was private and named `buffer` while
`main.rs`'s tests index `lock.logs[0].action` — so `cargo test` failed to **compile**, meaning the
`test-rust` CI job had never produced a passing result and the two governance tests had never run
(BUG-27). "The CI is green" and "the tests ran" are not the same claim.

---

## Constants that must agree with their caller

`LOW_BATTERY_QUANTIZE_PCT = 20.0` in `energy.rs` is shared with `main.rs`'s call site. It used to be
called only when `battery < 20.0` while the function returned `"INT8"` only below `15.0` — so
between 15 % and 20 % the call happened, logged nothing and produced no throttle. A silent dead band
(BUG-29). One constant now, referenced by both sides. Keep it that way.
