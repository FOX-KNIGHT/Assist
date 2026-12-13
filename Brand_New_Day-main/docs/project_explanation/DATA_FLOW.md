# Data flow — the real ports, the real protocols

Every port here was read out of the source. Nothing is invented, and where something is dev-only
or dormant it says so.

---

## 1. Port map

| Port | Protocol | Direction | Carries | Status |
|---|---|---|---|---|
| **8000** | HTTP + WebSocket | laptop, bound `0.0.0.0` | REST API, `/ws/stream`, `/ws/telemetry`, `/admin` | live |
| **8001** | HTTP | laptop, loopback | Face recognition sidecar | live, optional |
| **9000** | TCP, newline-framed | Python → Rust | Governance heartbeat, `AUTH {IPC_SECRET}` first | live |
| **5555** | ZMQ REQ/REP | Python → Julia | TTC, lethality, dynamic mass | live |
| **5560** | ZMQ PUB/SUB | bridge → orchestrator | All eight phone streams | live |
| **5557** | UDP | Python → C++ | Commands, allowlisted | live when the C++ exe runs |
| **5558** | UDP | C++ → Python | Scene telemetry | live when the C++ exe runs |
| **5559** | UDP | → Rust | EEG listener | live; the bridge that feeds it is `DEMO_MODE`-gated |
| **5554** | ZMQ PULL | → Python | C++ mock feed | **dev only.** Nothing in production publishes here |
| **3000** | HTTP | laptop | Vite dev server for `ui_dashboard` | dev; **not guaranteed** — see §6 |

### Phone ↔ laptop, over USB

Two `adb forward` mappings, in **opposite directions**. Both laptop-side ends are in the 91xx
range so a local service claiming a low port cannot collide with them by coincidence.

| Mapping | Direction | Carries |
|---|---|---|
| `adb forward tcp:9100 tcp:9000` | phone → laptop | The eight sensor streams |
| `adb forward tcp:9101 tcp:9001` | **laptop → phone** | Guidance audio |

> **Never `adb forward tcp:9000 tcp:9000`.** Rust governance binds loopback :9000. Whichever
> starts second loses, and if adb wins, Python's heartbeat connects to a phone that answers in a
> format it cannot parse.

The phone binds `:9001` **only while a capture session is running**, not merely while the app is
open — `CaptureController.stop()` tears the audio server down with it.

## 2. Uplink: phone → laptop

```
Android camera  ─┐
IMU 200 Hz       │
GNSS             ├──► PacketMuxer ──► TcpPacketServer :9000
barometer        │                          │
microphone       │                    adb forward
device state    ─┘                          │
                                            ▼
                              laptop :9100 ── phone_bridge_process.py
                                            │
                                            ▼   ZMQ PUB :5560
                                     header left INTACT
                                            │
                                            ▼
                              vision_source.py  PhoneBridgeSource
```

### The wire format

Every packet carries a **13-byte header**, then its payload:

```
struct.Struct("<BQI")
  B   uint8    packet type
  Q   uint64   timestamp_ns   ← the PHONE's elapsedRealtimeNanos
  I   uint32   payload length
```

Eight packet types: `frame`, `imu`, `gps`, `baro`, `audio`, `devstate`, `header`, `framemeta`.
`PROTOCOL.md` in the `blind app/` repo is authoritative and is deliberately **not** vendored into
the orchestrator repo — a vendored copy is one that goes stale.

The IMU batch format is `<BQfff` (21 bytes per sample) with a trailing `<f` for the rotation
vector's `w`, making 25 bytes for that sensor.

### Why the bridge is a separate process

The phone sheds frames when its outbound queue fills. An in-process receiver would let a slow
vision engine apply back-pressure all the way to **capture** — the laptop's problem becoming the
phone's problem. The bridge republishes without re-encoding anything, so the decoder works
straight against `PROTOCOL.md` and the ZMQ hop cannot invent a second format to keep in sync.

### Three transport traps, all found by running against a recording

- **`ZMQ_CONFLATE` silently discards every multipart message.** The obvious "keep only the newest
  frame" option delivers *no frames at all*, with every counter reading zero.
- **SUB subscriptions are prefix matches.** Subscribing to `b"frame"` also receives `framemeta`,
  which then displaces the image it was describing.
- **A PUB-side session header published once is lost to ZMQ's slow joiner** and never re-sent. The
  orchestrator then reports a fully calibrated camera as having no intrinsics.

## 3. Downlink: laptop → phone (audio)

```
TTSMixer._speech_worker
       │  WAV, never MP3
       ▼
PhoneAudioClient ──► laptop :9101 ──adb──► phone :9001
                                              │
                                     AudioPlaybackServer.kt
                                              │
                                     GuidanceAudioPlayer.kt
                                              ▼
                                        user's earpiece
```

**WAV, never MP3**, because MP3 export shells out to ffmpeg, which is not present on this machine,
and the failure was swallowed into a single log line.

**`adb forward` accepts before it checks.** A local `connect()` to `tcp:9101` succeeds — and
`sendall()` succeeds into a buffer adb then discards — even when nothing on the phone is listening
on 9001. That is why "link UP" and "sent 38444 bytes" were once printed for a session in which not
one clip ever played. `PhoneAudioClient._verify_peer_held` now requires the peer to *hold* the
connection for 300 ms before the link counts as up — paid once per connection, never per utterance.

`AUDIO_OUTPUT_TARGET=phone` is the default and means **phone-first, not phone-only**: a failed
send falls back to the laptop for that utterance and says so. For a sighted operator an unplayed
clip is an annoyance; for a blind user walking, **silence is indistinguishable from "the path is
clear"** — the single most dangerous thing this system can say.

## 4. Telemetry: laptop → carer's app

```
main.py  rust_heartbeat_loop   (its own 2 s clock, independent of frames)
       │
       ├──► TCP :9000 ──► Rust governance
       │                    replies ACTION: OK | THROTTLE | SOS_DISPATCH | …
       │
       └──► /ws/telemetry ──LAN──► admin_app  (Flutter, Android + web)
                            └────► ui_dashboard (:3000, browser)
```

### What one real telemetry payload contains

Captured live from the running system on **2026-09-02**:

```json
{
  "fps": 12, "latency": …, "battery": 79.0, "battery_source": …,
  "thermal": 35.0, "thermal_source": …, "thermal_status": …,
  "ai_confidence": 0.9, "ambient_light": …, "motion_state": …,
  "variance": …, "gyro": …, "privacy_mode": …, "phone_audio": …,
  "phone_bridge_stalled": …, "audio_output_target": …,
  "latency_budget_ms": …, "latency_budget_breaches": …,
  "latitude": 20.2502887, "longitude": 85.8000865,
  "gps": {
    "timestamp_ns": 122084109760114,
    "latitude": 20.2502887, "longitude": 85.8000865,
    "altitude_m": -19.799999237060547,
    "accuracy_m": 100.0,
    "fix_type": "phone GNSS",
    "is_rtk_fixed": false
  }
}
```

Note what is **absent** from the `gps` object: `bearing_deg` and `speed_mps`. `gps_telemetry()`
drops NaN and null components rather than zeroing them, because a bearing of `0.0` is a claim of
due north the phone never made. The Dart side keeps them nullable so that contract survives the
trip.

The flat `latitude`/`longitude` keys are kept **alongside** the nested object because
`rust_governance` reads them with `json.get("latitude")` for SOS dispatch. Nesting the new fields
is what stops them colliding in a packet another tier parses.

### Why freshness is keyed on telemetry, not on traffic

Measured on the live socket, **2026-09-02**, twelve seconds:

| message type | count |
|---|---|
| `system_log` | 628 |
| `audio_spectrogram` | 48 |
| **`telemetry`** | **6** |

The mix is roughly **100:1**. An app that judged freshness by "did anything arrive" would report a
healthy link for as long as the engine was logging — which it does constantly — even if position
updates had stopped completely. The carer would be watching a frozen dot labelled *Connected*.

`admin_app/lib/telemetry.dart` therefore stamps `lastTelemetryAt` **only** in the telemetry branch,
and derives:

```dart
String get freshness {
  if (lastMessageAt   == null) return 'down';     // no socket
  if (lastTelemetryAt == null) return 'noData';   // socket up, no telemetry ever
  return isQuiet ? 'stale' : 'live';              // > 8 s since the last one
}
```

The same measurement is why the app skips the JSON decode entirely for messages it does not
consume — a substring test on the raw frame, which cannot produce a false negative because any
message the app handles necessarily contains its own type string.

### Fix age is the lead metric, not the coordinates

The heartbeat republishes the **last known** fix every ~2 s whether or not the phone produced a
new one. Stamping freshness on arrival would therefore make a frozen GNSS look permanently fresh —
the one lie this app exists to avoid. `movedAt` is stamped only when the **coordinates change**.

Past 30 s the marker dims but is never removed: last-known-position is exactly what an operator
needs when a link drops.

## 5. The topology is LAN-only, and that is a real limit

The position originates on the assisted person's phone but is fetched from the **laptop**:

```
phone GNSS → USB (adb) → bridge → orchestrator → /ws/telemetry → carer
```

If the laptop is off, or the phone is unplugged from it, or the carer is not on the same network,
there is **no location at all** — however healthy the phone is. A carer in another building needs
a relay server, accounts and TLS. That is a different architecture, not a configuration change.

## 6. Things that will waste your time

- **Boot order is a hard dependency.** `zmq_hub_loop` opens its :9000 connection during Python's
  startup event, so Rust must already be listening: `rust` → `julia` → `run_server.py` → C++ exe →
  dashboard.
- **Launch the orchestrator through `run_server.py`**, never `python -m uvicorn main:app`. The
  uvicorn CLI builds the event loop *before* importing the app, which leaves `main.py`'s
  `WindowsSelectorEventLoopPolicy` as dead code — and every `zmq.asyncio` call then fails at
  runtime while HTTP keeps serving happily.
- **Only one orchestrator at a time.** A second cannot bind :8000, but it does not fail fast: it
  boots the whole stack (~30 s) and only then dies on `WinError 10048`, having also taken :5554 and
  :5558 on the way.
- **The dashboard silently gives up port 3000.** `vite.config.ts` pins 3000 with
  `strictPort: false`, so with 3000 taken it serves :3001 — and `main.py`'s CORS allowlist is 3000
  and 5173 only. The dashboard then loads, renders, and has every API call rejected by the
  browser's preflight before it reaches FastAPI. Alive, blank, and no error anywhere.
- **Run Python through the project venv.** The system Python here has the CPU-only `onnxruntime`
  1.28; the venv has `onnxruntime-gpu` 1.22 with CUDA. The wrong interpreter makes the latency
  benchmark report a 5× regression that is purely an interpreter mismatch.
