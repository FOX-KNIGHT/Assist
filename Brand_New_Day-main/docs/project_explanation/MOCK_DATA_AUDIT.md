# Mock / test / demo data audit

**Question this answers:** can test, demo or fabricated data ever silently become the live data
source for either app?

**Method.** Case-insensitive search for `mock|dummy|fake|placeholder|hardcoded|simulated|sample|
demo` across every `.py`, `.dart`, `.kt`, `.ts`, `.tsx`, `.rs` and `.jl` file, excluding `.venv`,
`node_modules`, `build/` and `.dart_tool/`. Every hit was opened and classified. Performed
**2026-09-02**.

**Categories**

| | |
|---|---|
| **A** | Production runtime — runs in the normal boot path |
| **B** | Unit test |
| **C** | Integration test |
| **D** | Development-only, opt-in |
| **E** | Dead / unused / historical comment |

---

## Headline findings

| Claim | Verified |
|---|---|
| The **blind app** (Kotlin + Flutter) contains **zero** mock/fake/dummy data | ✅ Every hit is the word "sample" in its sensor sense, or a comment stating there is no simulated progress |
| The **admin app** (Dart) contains **zero** mock/fake/dummy data | ✅ Two hits: a comment saying nothing is placeholder, and a UI row label "Last sample" |
| **`Boot-System.bat` starts no mock process** | ✅ `grep -niE "mock\|fake\|demo\|--mock\|eeg_bridge\|gps_bridge\|imu_bridge\|lidar_bridge"` over all 343 lines returns **zero matches** |
| `DEMO_MODE` defaults to **false** in `.env` | ✅ Confirmed live |
| Three **active** production mock paths were found | ⚠️ All three fixed in this pass — see below |

---

## Category A — production runtime

### Fixed in this pass

| # | Location | What it was | Reachable? | Action taken |
|---|---|---|---|---|
| **MOCK-01/02** | `main.py` voice query, `"describe"` intent | Answered from a **hardcoded scene list** `["modern room", "bright lighting", "furniture"]` regardless of what the camera saw | **YES — live, user-facing.** Any voice query containing "describe" or "look like" | Now describes the **real** current detections via `manager.last_visual_cues`. With no recent scene it says *"I cannot describe the scene right now"* rather than inventing one |
| **MOCK-03** | `main.py` `zmq_hub_loop` | Spliced `["stove","hot","on"]` into ADL scene tags on loop iterations 10–15, and the resulting warning was **broadcast to the dashboard and the carer app as a genuine `adl_alert`** | Dormant — only `mock_cpp_publisher.py` feeds :5554 and the launcher never starts it | Gated behind `DEMO_MODE`, and the injected tag now carries `"DEMO-INJECTED"` so even in a demo the alert states its own provenance |

MOCK-01/02 mattered most: a blind user asking *"what does this look like?"* received a confident
description of a room they were not standing in, with no way to check it.

MOCK-03 was dormant rather than harmless. "Unreachable today" is not a safety property — an
operator running the dev publisher would have seen a fabricated hot-stove emergency
indistinguishable from a real one.

### Accepted, with blast radius recorded

| Location | What it is | Why it is acceptable |
|---|---|---|
| `main.py:~1640` — `current_loc_raw` fallback | A hardcoded NMEA sentence (ITER venue) used when no GPS is available | Precedence is **live phone GNSS > file > this**. It feeds only `current_loc_string`, used for route familiarity and the diagnostic `output_text`. **It never reaches either app's map** — telemetry uses `manager.last_gps_fix`, which is populated only from real fixes and is emitted conditionally (`if manager.last_gps_fix`). Verified by tracing every consumer |
| `audio.py:355` `medical_distress_audio_detection` | Docstring says `[MOCK]` | **The label is misleading and the code is not a mock.** It computes real RMS, spectral centroid and zero-crossing rate on real audio. What is absent is an AST/YAMNet classifier; the heuristic that replaces it is genuine signal processing. No fabricated data — it is a *simplified method*, not fake input |
| `rust_governance/src/telemetry.rs` | BLE braille display | Prints `[Rust-BLE][MOCK]` and `placeholder only, not a real BLE advertisement` **in its own log output**. Self-labelling, per the repo's Honesty pattern |
| `rust_governance/src/main.rs:549` | `cam3 = false` in the multi-camera BFT vote | Prints `(single-camera placeholder — not an independent multi-camera vote yet)`. Honest about a hardware absence |
| `ui_dashboard/src/App.tsx:1095` | `Current Location: Living Room (Simulated)` | Labelled `(Simulated)` in the rendered text. Engineer-facing dashboard, not either app. **Left as-is** — it declares itself |
| `ui_dashboard/src/App.tsx:260` | `window.prompt("Speak your query (simulated voice-to-text)")` | "Simulated" refers to typing instead of speaking. The query itself goes to the real API and gets a real answer |

---

## Category D — development-only, opt-in

None of these run unless a human explicitly starts them or sets a flag.

| Tool | Trigger | Could it reach an app? | Guard |
|---|---|---|---|
| `tools/fake_gps_publisher.py` | Manual `python tools/...` | **Yes** — it publishes real PROTOCOL type-2 packets onto :5560, deliberately, so the whole chain is exercised rather than just the map widget | Must be started by hand; **refuses to bind if the real bridge is running** (both use :5560). Its own docstring says it is not a substitute for the handset. **Residual risk: with the real bridge down and this running, the carer app cannot tell the fixes are synthetic.** Recorded rather than engineered around — the tool is explicit and human-started |
| `python_engine/mock_cpp_publisher.py` | Manual | Feeds :5554, which the launcher never starts | Explicit |
| `python_engine/mock_julia_server.py` | Manual | Test double for :5555 | Explicit |
| `python_engine/mock_dashboard_subscriber.py` | Manual | Consumer only | Explicit |
| `bridges/lidar_bridge.py` | `--mock` / `DEMO_MODE` | Would inject a random-walk obstacle distance | **`DEMO_MODE` gated.** Without it, prints *"staying disconnected rather than fabricate obstacle readings"* and returns `False`. Not started by the launcher |
| `bridges/eeg_bridge.py` | `DEMO_MODE` | Would inject a random-walk stress level | **`DEMO_MODE` gated**, same pattern. This one had teeth: its output toggled `audio_processor.is_calibrated`, so real environmental hazard audio could be suppressed by `random.uniform()` |
| `bridges/gps_bridge.py --mock` | Explicit flag | **Yes** — emits fixed New Delhi NMEA to UDP :5558 | Off by default, requires the flag, not started by the launcher |
| `bridges/imu_bridge.py --mock` | Explicit flag | Synthetic IMU | Same |
| `vision.py` `DEMO_MODE` | `DEMO_MODE` | VLM responses | Returns `[DEMO MODE — NOT A REAL VERIFICATION]` / `[OFFLINE — VLM model not loaded]` **in the response text itself**. Regression tests assert these strings |
| `blind app/verification/kotlin_compile_check/stubs/` | Compile check only | No | Not in the APK |

---

## Category B / C — tests

Roughly 40 files under `python_engine/tests/`, `admin_app/test/`, `blind app/test/`,
`ui_dashboard/src/lib/telemetry.test.ts` and `blind app/android/.../ProtocolTest.kt` use fakes and
fixtures.

**None were removed.** A test that uses a fake socket is doing its job. The requirement was that
test data can never become the live data source, and the seam that guarantees it is explicit:
`ui_dashboard/src/hooks/useTelemetry.ts:47` — *"The seam. Real socket in the app, a fake in
tests."*

One fixture is worth naming: `python_engine/tests/fixtures/real_session_header.json` is a **real**
type-6 packet captured from a Galaxy S23 FE, and it is preferred over the hand-built fixture
precisely because prose documentation had the key names wrong.

---

## Category E — historical comments

The large majority of raw hits. This repository keeps `BUG-N` / `GAP-N` comments explaining what a
defect *was* and why the fix is shaped as it is. Comments like *"this used to be a hardcoded
literal"* are the audit trail, not live code, and deleting them would remove the reason the current
code looks the way it does.

---

## How to re-run this audit

```bash
# production sources only
rg -i --glob '!**/.venv/**' --glob '!**/node_modules/**' \
      --glob '!**/build/**' --glob '!**/.dart_tool/**' \
      -e '\b(mock|dummy|fake|placeholder|hardcoded|simulated)\b' \
      --type py --type dart --type kotlin --type ts --type rust

# prove the launcher starts nothing synthetic
grep -niE "mock|fake|demo|--mock|eeg_bridge|gps_bridge|imu_bridge|lidar_bridge" Boot-System.bat

# prove DEMO_MODE is off
grep "^DEMO_MODE" .env
```

## Verdict

> **Neither app can silently display fabricated data.** Every remaining non-real path is either
> `DEMO_MODE`-gated, requires an explicit command-line flag, labels itself in its own output, or
> cannot reach either app. The three that could have — two of them live — were fixed in this pass.
>
> The one residual risk worth stating out loud: `tools/fake_gps_publisher.py`, if a human starts it
> while the real bridge is down, produces fixes the carer app cannot distinguish from real ones.
> That is inherent to a tool designed to exercise the full chain, and it is human-started by
> construction.
