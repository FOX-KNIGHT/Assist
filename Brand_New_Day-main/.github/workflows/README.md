# `.github/workflows/` — CI

One file, `ci.yml`, named **BlindAssistant CI/CD**. **Five** jobs.

| Job | Runner | What it does |
|---|---|---|
| `build-cpp` | `windows-latest` | Adds MSBuild to PATH, builds `BlindAssistant.sln` |
| `test-python` | `windows-latest` | Installs `python_engine/requirements.txt`, runs `pytest tests/ test_phase1.py test_phase0_websocket.py` |
| `test-rust` | `ubuntu-latest` | Installs Rust, caches cargo, `cargo fmt --check` + `clippy`, `cargo test` |
| `test-julia` | `ubuntu-latest` | Sets up Julia, installs ZMQ + JSON, runs `julia_engine/test_physics.jl` |
| `test-ui` | `ubuntu-latest` | `npm ci`, `npx tsc -b`, `npm run lint`, `npm run build` |

**When adding a check, extend these rather than introducing a new runner.**

## Two known gaps

**`test-ui` does not run `npm test`.** `ui_dashboard/src/lib/telemetry.test.ts` has 21 cases
covering the WebSocket lifecycle and they all pass — and nothing in CI would notice if they stopped.
One line to fix.

**Nothing here exercises the phone path.** Every phone-bridge fault found so far
(BUG-50/51/52 — `ZMQ_CONFLATE` discarding multipart messages, SUB prefix matching swallowing
`framemeta` into `frame`, the slow-joiner losing the session header) was found by running the bridge
against a **recording**, not by any unit test. `phone_bridge_process.py --replay walk.bin` reproduces
a whole session with no hardware attached and downstream code cannot tell it from live. That is a
sixth job waiting to be written, and it would be the highest-value addition to this file.

## A note on the Rust job's history

`Cargo.toml` used to declare `zmq = "0.10.0"`, which no Rust source imports — governance speaks raw
TCP and raw UDP, never ZeroMQ. The crate links against native libzmq, so this ubuntu job had to
install `libzmq-dev` (it does not) or fail at link time, purely to satisfy an unused dependency. It
was removed (BUG-28).

Separately, `XAIBuffer`'s field was private and named `buffer` while `main.rs`'s tests index
`lock.logs[0].action` — so `cargo test` failed to **compile**, meaning this job had never produced a
passing result and the two governance tests had never actually run (BUG-27). Both are fixed; the
history is worth knowing because "the CI is green" and "the tests ran" are not the same claim.

## Local equivalents

```powershell
msbuild BlindAssistant.sln /p:Configuration=Release /p:Platform=x64
cd python_engine ; pytest tests/ test_phase1.py test_phase0_websocket.py -q
cd rust_governance ; cargo fmt --check ; cargo clippy ; cargo test
julia julia_engine\test_physics.jl
cd ui_dashboard ; npm ci ; npx tsc -b ; npm run lint ; npm run build ; npm test
```
