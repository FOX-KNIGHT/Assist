# 06 — Backend Schema
**BlindAssistant — Doc set v2.1 — 2026-08-15 (verification pass 2)**

> Exact wire formats for every IPC channel and the FastAPI surface. Field names and types below
> are taken directly from current source, not inferred — cross-reference `03_TRD.md` §3 for the
> port summary table this expands on.

## 1. `:9000` — Rust governance heartbeat (TCP, line-delimited, `AUTH`-gated)

**As of this pass, owned exclusively by `rust_heartbeat_loop()` in `main.py`** (previously by a
branch inside `zmq_hub_loop`; see BUG-44 in `01_HACKATHON_STRATEGY.md`). One connection, opened
once at startup, held open for the process lifetime.

**Handshake (once, at connect):**
```
Python → Rust:  AUTH <IPC_SECRET>\n
```
Rust gives the client 5 seconds to send this line (`Duration::from_secs(5)` in
`rust_governance/src/main.rs`) or logs `[Rust-IPC] Authentication timeout from <addr>.` and drops
the connection.

**Heartbeat (every 2 seconds, Python → Rust):**
```json
{
  "thermal": 42.3,
  "ai_confidence": 0.95,
  "privacy_mode": false,
  "fps": 30,
  "latency": 33,
  "battery": 87.0,
  "latitude": 12.9716,
  "longitude": 77.5946
}
```
- `thermal` — `psutil.cpu_percent(interval=None)`, used as a proxy for thermal load; falls back
  to `40.0` if psutil returns a falsy value.
- `ai_confidence` — `manager.last_ai_confidence`, kept current by `_process_video_frame_inner` on
  every real frame the pybind `/ws/stream` path processes; defaults to `0.95` (matching Rust's
  own `TelemetryState` default) until the first real frame lands.
- `battery` — `psutil.sensors_battery().percent` when available, else `87.0` (see `03_TRD.md`
  debt #9 — most SBCs report `None` here; a real fuel-gauge IC is on the H2 hardware tier).
- `latitude`/`longitude` — present only when `manager.last_gps_fix` is populated (i.e. a GPS
  bridge message has been received via `UDPProtocol.datagram_received`).

**Response (Rust → Python, read with a 0.5s timeout per cycle):**
Plain text lines containing one of:
- `PRIVACY_LOCKDOWN` — triggers Python to send `AUTH <secret>|PRIVACY_ON` to the C++ core over
  `:5557` and sets `g_privacy_notified` to avoid re-triggering every cycle.
- `SOS_DISPATCH` — logged to the XAI reasoning buffer, broadcast to the dashboard as
  `{"type": "governance_alert", "action": "SOS_DISPATCH"}`.
- `THROTTLE` — same pattern, `"action": "THROTTLE"`.

## 2. `:5558` — C++ standalone exe → Python scene telemetry (UDP)

Sent every 200ms by both `BlindAssistant_VC.cpp` (Windows) and `BlindAssistant_Headless.cpp`
(Linux/ARM — as of this pass's BUG-42 fix, both now build this payload from real tracked
detections rather than one of them sending a permanently empty stub):

```json
{
  "type": "scene",
  "labels": ["Person Ahead", "car"],
  "pedestrians": [
    { "x": 0.8, "y": 3.2 }
  ]
}
```
- `labels` — the label of every currently active tracked obstacle.
- `pedestrians` — `{x, y}` in metres for every track labeled `"Person Ahead"`/`"person"`; `x` is
  derived from horizontal frame position relative to center (`((center_x/640) - 0.5) * 5.0`), `y`
  from the kinematics engine's estimated depth. Feeds Julia's social-force model (FR-8).

## 3. `:5557` — Python → C++ command channel (UDP)

```
AUTH <IPC_SECRET>|<COMMAND>
```
Commands observed in source: `PRIVACY_ON` (privacy lockdown), and audio-alert trigger commands
routed from `_send_audio_alert_to_cpp`. The C++ side validates the `AUTH` prefix and secret before
acting on anything (BUG-35's allowlist fix, unchanged this pass).

## 4. `:5554` — dev-only mock feed (ZMQ PULL)

**Not a production data path** — the only publisher anywhere in this repo is
`mock_cpp_publisher.py`. As of this pass, this channel is fully decoupled from the safety-critical
heartbeat (that now lives independently on `:9000` via `rust_heartbeat_loop`) and is used purely
by `zmq_hub_loop` for two demo/dev purposes: the mock ADL "stove left on" scene-tag sequence, and
the `cognitive_agents` status broadcast to the dashboard's agent panel. Message shape is whatever
`mock_cpp_publisher.py` sends — informally, a superset of the `:5558` scene schema plus an
optional `confidence` field historically used (before this pass) to drive the heartbeat; that
field is now unused by anything safety-critical.

## 5. `:5555` — Python ↔ Julia (ZMQ REQ/REP)

Request shape varies by physics function; the two currently load-bearing ones:
```json
// TTC request
{ "type": "ttc", "closing_velocity_ms": 2.1, "distance_m": 4.5 }
// → { "ttc_seconds": 2.14 }  (Inf if closing_velocity_ms <= 0.0)

// Social force request
{ "type": "social_force", "user_pos": [0,0], "destination": [10,0], "pedestrians": [[2,1],[3,-1]] }
// → { "force_x": ..., "force_y": ... }
```
See `03_TRD.md` §1.4 for the several additional physics functions implemented in `kalman_physics.jl`
and `social_force.jl` but not yet wired into `bridge.jl`'s dispatch table.

## 6. `:5559` — EEG panic-spike listener (UDP, Rust)

Currently fed by a labeled random-walk simulator, not real hardware
(`01_HACKATHON_STRATEGY.md` §4.3). On a detected spike pattern, dispatches SOS directly via
Twilio using the same `emergency_contact_number()` helper as `guardian_angel` (BUG-48 fix — both
Rust dispatch sites now share this helper rather than duplicating the env-var lookup).

## 7. FastAPI HTTP/WebSocket surface (`main.py`)

| Route | Method | Purpose |
|---|---|---|
| `/ws/stream` | WebSocket | Primary vision input — client posts frames, receives detection/alert events. Backed by the `blind_vision` pybind bridge. |
| `/ws/telemetry` | WebSocket | Dashboard's read-only telemetry/log/alert stream, token-gated by `DASHBOARD_API_KEY`. |
| `/honesty_status` | GET | Machine-readable version of the dashboard's honesty banner content. |
| `/trigger_vqa` | POST | Ask a free-form question about the current scene. |
| `/emergency_dispatch` | POST | Manual/direct SOS trigger (dispatch point 1 of 4 — see `04_APP_FLOW.md` §4). |
| `/end_trip` | POST | Session teardown. |
| `/memory_cleanup` | POST | Manual RAG forgetting-curve cleanup (also runs automatically every 24h via `memory_cleanup_loop`). |
| `/set_language` | POST | Change TTS/UI language. |
| `/voice_query` | POST | Voice-driven free-form query, alternate path to VQA. |

## 8. RAG / ChromaDB schema
- Client: `chromadb.PersistentClient(path=db_path, settings=chromadb.Settings(anonymized_telemetry=False))`
  — the `anonymized_telemetry=False` setting is new this pass (measured cold-start improvement:
  13.3s → 2.3s in this pass's sandbox; see `01_HACKATHON_STRATEGY.md` §1 hygiene item).
- Embeddings: `sentence-transformers` when installed, ChromaDB's default embedding function
  (logged, not silent) otherwise.
- Forgetting-curve cleanup runs both on a 24h background timer and on-demand via
  `/memory_cleanup`.

## 9. Environment variables — full reference

| Variable | Required by | Notes |
|---|---|---|
| `IPC_SECRET` | Rust `:9000`/EEG dispatch, Python heartbeat + `:5557` commands | Shared secret; both sides fail loud if unset |
| `DASHBOARD_API_KEY` | Dashboard WebSocket auth | |
| `EMERGENCY_CONTACT_NUMBER` | All four SOS dispatch points | Canonical as of BUG-18 (Python) + BUG-48 (Rust, this pass) |
| `TWILIO_TO_NUMBER` | All four SOS dispatch points | Legacy fallback, checked only if `EMERGENCY_CONTACT_NUMBER` is unset/empty |
| `TWILIO_ACCOUNT_SID` / `TWILIO_AUTH_TOKEN` / `TWILIO_FROM_NUMBER` | All Twilio dispatch | Absence logs "Mock Mode" clearly rather than failing silently |
| `GOOGLE_API_KEY` | Python LLM factory | Absence triggers documented degraded chain-of-thought mode |
| `OPENCV_INCLUDE_DIR` / `OPENCV_LIB_DIR` / `BLIND_ASSISTANT_SOURCE_DIR` | `python_engine/setup.py` build only | Override the hardcoded `d:\DRDO\...` defaults |
| `MUSE_LSL_ENABLED` | Rust EEG listener | Toggles the simulator; real LSL integration is H3-tier future work |

