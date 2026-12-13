# `logs/` — per-process logs from the last boot

`Boot-System.bat` redirects each process's stdout here. `SystemLogHub` in `main.py` tails these
files and streams them to `/ws/telemetry`, which is what fills the dashboard's unified log view.

**These are runtime artefacts, not source.** They are kept because reading them is how three
separate boot-layer defects were found, at a moment when every test suite in the repo was green.

| File | Source | Notes |
|---|---|---|
| `orchestrator.log` | `python_engine/run_server.py` | The main log. 4.0 MB here. |
| `orchestrator_prev.log` | — | The previous run, rotated. 3.3 MB. |
| `orchestrator_phone.log`, `orchestrator_webcam.log` | — | Runs pinned to a specific `VISION_SOURCE`. |
| `python.log` | legacy name | Older orchestrator log. |
| `rust.log` | `cargo run --release` | 1.8 KB. |
| `julia.log` | `julia bridge.jl` | 274 bytes. See the buffering note below. |
| `phone_bridge.log` | `bridges/phone_bridge_process.py` | |
| `face_recognition.log` | `face_recognition_service/service.py` | |
| `mic_listener.log`, `mic_wake.log` | `mic_listener.py` | |
| `dashboard.log` | — | **Stale artefact of an older launcher.** The dashboard window is deliberately *not* redirected any more — vite's first three lines are the only place its real port appears, and `SystemLogHub` does not tail it. 14.7 MB of history. |

---

## What reading these files found

Every one of the following left a `cmd /k` window open looking like a healthy process, and every
test suite in the repo was green at the same moment.

**BOOT-01 — Rust governance never started, on any boot.** `logs/rust.log` contained exactly:

```
CRITICAL: IPC_SECRET environment variable is missing or insecure. Refusing to start.
exit code: 1
```

`Boot-System.bat` never put `.env` into the environment, and `rust_governance` has no dotenv
dependency and reads nothing else. Because `zmq_hub_loop` opens its :9000 connection during
Python's startup event, the consequence was not one dead window — the **entire safety-governance
tier was structurally absent** (watchdog, SOS dispatch, energy management, black box) while the
other four processes came up healthy and the dashboard reported a running system.

**BOOT-02 — Julia never started either.** `logs/julia.log` was 44 bytes:
*"The system cannot find the path specified."* The launcher hardcoded a juliaup path pinned to one
patch release. Every TTC and lethality dispatch fell through to `[Julia: timeout]`, which `main.py`
cannot tell apart from Julia merely being slow.

**BOOT-03 — the sensor `adb forward` was documented as automatic and was never run.** Only
`tcp:9101` (audio) was set up; `tcp:9100 → tcp:9000` was a comment. `logs/python.log` filled with
`Vision source 'phone_bridge' has produced no frame for 5 s` on a five-second loop, forever.

**LOG-01 — Julia's log was empty on a bridge that was working perfectly.** Julia **block-buffers
stdout when it is not a TTY**, and `bridge.jl` is a server that never exits — so a redirected
stdout is never flushed and the file stays 0 bytes for the whole life of the run. The dashboard's
unified log view showed zero Julia lines, ever. Every `println` in `bridge.jl` now goes through
`log_line()`, which prints *and* flushes. Rust does not have this problem (its stdout is
line-buffered even when redirected), which is exactly what made the empty file look like a Julia
fault.

---

## The lesson

**A green test run says nothing about whether the system boots.** Read the logs from the last boot
before believing a "running" system is running.

---

## Housekeeping

Nothing rotates these automatically except the orchestrator's single `_prev` copy. `dashboard.log`
at 14.7 MB is dead weight and can be deleted. If you add a process, add it to
`SystemLogHub.TAIL_SOURCES` in `main.py` as well as to the launcher's redirect, or its output will
exist on disk and never reach the dashboard.
