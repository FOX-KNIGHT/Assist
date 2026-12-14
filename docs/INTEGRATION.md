# Connecting the bridge to the main project

How the phone stream reaches the existing laptop system — the C++ vision engine,
the Python FastAPI orchestrator, the Julia physics layer and the Rust governance
layer.

Read [LATENCY.md](LATENCY.md) before wiring anything to a control loop. The
short version: every frame is about 100 ms old when it arrives, 130-160 ms at the
p99, while IMU samples are a few milliseconds old. Those two facts shape most of
the decisions below.

## Shape of the integration

`receiver.py` runs as its **own process** and republishes to the main project.
It is not imported into the orchestrator.

```
phone ──USB──► adb forward ──► receiver.py (own process) ──IPC──► orchestrator
                                    │                              ├─ C++ vision
                                    └─► .bin log (already on phone) ├─ Julia physics
                                                                    └─ Rust governance
```

Keeping it separate is deliberate:

- **A stall in the vision engine must not stall the socket.** The phone drops
  camera frames first under backpressure and never drops IMU. If the receiver
  lived inside the orchestrator, a slow consumer would back up the TCP socket and
  the phone would start shedding frames because of laptop-side load — coupling
  two failure domains that have no business being coupled.
- **The receiver can be restarted without restarting the orchestrator**, and the
  phone accepts reconnection without interrupting capture or the local log.
- **Replay becomes a drop-in.** Point the same bridge process at a `.bin` file
  instead of the socket and everything downstream is unchanged; it cannot tell
  the difference. Most algorithm iteration should happen this way rather than by
  re-walking a corridor.
- Language boundaries stay clean: the orchestrator sees one IPC contract, not a
  Python object graph.

## What the bridge process does

A thin process that owns a `Receiver` and forwards to IPC. The receiver already
provides the callback API; the bridge only decides what crosses the boundary.

```python
from receiver import Receiver, SocketSource

receiver = Receiver()
receiver.on_session_header = publish_header   # once per connection
receiver.on_frame = publish_frame             # jpeg bytes + timestamp + metadata
receiver.on_imu = publish_imu                 # list[ImuSample]
receiver.on_gps = publish_gps
receiver.on_barometer = publish_baro
receiver.on_audio = publish_audio
receiver.on_device_state = publish_state

with SocketSource("127.0.0.1", 9000) as source:
    receiver.run(source)
```

Swap `SocketSource` for `FileSource(path)` to replay. Nothing else changes.

### Recommended transport per stream

The streams have very different shapes and should not share one mechanism.

| stream | rate | size | suggested IPC |
|---|---|---|---|
| camera frames | 30/s | ~5-45 KB JPEG, 450 KB raw | shared memory ring + notification; avoid copying frames through a queue |
| IMU batches | ~25/s | ~500 B | small message queue, never dropped |
| GPS | ~1/s | 36 B | message queue |
| barometer | 5/s | 4 B | message queue |
| audio | 50/s | 640 B | ring buffer |
| device state | 0.2/s | 6 B | message queue, also serves as heartbeat |
| session header | on connect | ~4 KB JSON | published once and retained; every consumer must be able to fetch the current one |

The natural split is **frames through shared memory, everything else through a
queue**, because frames are the only stream where copying is expensive and the
only one that may be dropped.

### The session header is not optional

Publish it before any frame, and retain it so a consumer starting late can fetch
it. Without `intrinsics` the vision engine cannot convert a bounding-box pixel
height into a metric distance, and the time-to-collision maths will silently run
on a guessed focal length.

Consumers must check `intrinsics.derived`. On this device it is `false` — the
S23 FE reports genuine factory calibration — but a derived focal length must
never be treated as calibrated, and a session with
`intrinsics.source == "unavailable"` should be refused outright.

Use `intrinsics_output` rather than rescaling `intrinsics` by hand: it already
applies the centre-crop-then-scale model for the configured resolution and flags
`aspect_match` when a naive width-ratio rescale would have been wrong.

## Rules the downstream side must follow

**Never re-stamp a packet on arrival.** Every packet carries a device timestamp
in the `elapsedRealtimeNanos` domain. Host arrival time is not a substitute and
will be wrong by a variable ~100 ms for frames.

**Align streams on device timestamps, not arrival order.** IMU is batched and
frames are not, so timestamps interleave. A frame and the IMU samples that
describe the same instant arrive far apart.

**Pair frame metadata by timestamp, not position.** The type-7 metadata packet
and its type-0 frame carry the identical `timestamp_ns`. Confirm the match before
attaching metadata; a frame shed under backpressure would otherwise leave its
metadata to be misattributed to the next one. `receiver.py` already does this and
counts mismatches.

**Expect gaps, and expect them to be uneven:**

- Camera frames are dropped first under pressure. IMU, GPS, barometer, device
  state and the session header are never dropped.
- The rotation vector has occasional 30-65 ms dropouts from Samsung's fused
  sensor. Interpolate; do not assume a fixed cadence.
- Gyro and accelerometer arrive at an exact 200 Hz mean with alternating 4/6 ms
  spacing. That is correct decimation of a 500 Hz source, not jitter, and
  per-sample timestamps are exact.

**Treat silence as a fault.** A type-5 device-state packet arrives at least every
5 s. Nothing for 200 ms means something is wrong — that is the intended
behaviour, not an over-reaction.

**Consume `thermal_status`.** It is a real governance input. A phone throttling
itself is a reason to change behaviour upstream, not a diagnostic to log.
`cpu_temp_c` is NaN on this device; sysfs thermal zones are not readable by apps.

## Failure modes to handle

| symptom | cause | what happens now |
|---|---|---|
| frames stop, other streams continue | another app took the camera | app logs a banner, shows `Stream: STOPPED`, retries every 1.5 s and self-heals |
| all streams stop | USB unplugged or capture stopped | phone keeps capturing to its local log; reconnect resumes without restarting the session |
| stream resumes with a fresh header | laptop reconnected | header is re-sent in full on every connection; re-read it, the session may have changed |
| GPS fields are NaN | fix carries no bearing/speed/altitude | expected indoors; never treat NaN as zero |
| `audioClock: false` | device refused an audio timestamp | timestamps fall back to `now − packet_duration`; still device-side, slightly less exact |

## Development against recordings

The phone writes every packet to a `.bin` log in the identical wire format, and
the log survives a hard kill of the app. Pull it and replay:

```bash
adb pull /storage/emulated/0/Android/data/com.blindnav.blind_sensor_bridge/files/sessions/<file>.bin
python receiver.py --replay <file>.bin --realtime
```

`--realtime` paces playback by device timestamps; without it the log replays as
fast as the consumer can take it, which is what you want for batch evaluation.

An interrupted recording leaves a partial trailing packet. `FileSource` reports
it and replays everything before it; pass `strict=True` to raise instead.

## Before going live

- Confirm the banner reads **REAL INTRINSICS** — green — before any data
  collection walk.
- Confirm `clock.camera_matches_sensors` is true in the header. On this device
  it is; if it ever is not, frame and IMU timestamps are in different domains and
  fusion will be silently wrong.
- Run `tools/latency.py auto --samples 200` on the actual hardware setup and
  budget against the p99, not the median.
