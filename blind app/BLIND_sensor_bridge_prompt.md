# Claude Code Prompt — BLIND Sensor Bridge (Android)

Paste everything below the line into Claude Code from the root of a new repo.

---

Build an Android app called **BLIND Sensor Bridge**. It turns a Samsung Galaxy S23 FE into a wearable sensor head for an existing desktop AI navigation system, streaming camera + IMU + GPS + audio over USB to a laptop with the lowest achievable latency.

This is a Phase 1 hardware surrogate. The laptop side already exists (C++ vision engine, Python FastAPI orchestrator, Julia physics, Rust governance). **Do not build or modify anything on the laptop side except the Python receiver described below.** Your job is the phone app and the receiver that unpacks its stream.

## Hard architectural constraints

These are not negotiable; violating them defeats the purpose of the app.

1. **No sensor or frame data crosses the Flutter platform channel.** Flutter is a control shell only — start, stop, config, status display. All capture and all networking live in Kotlin. If you find yourself serializing a frame to send to Dart, stop and reconsider.
2. **All timestamps originate on the device**, taken from the same clock domain. `SensorEvent.timestamp` and Camera2's `SENSOR_TIMESTAMP` are both `SystemClock.elapsedRealtimeNanos()` on this device — verify this at runtime by checking `SENSOR_INFO_TIMESTAMP_SOURCE == REALTIME` and log loudly if it isn't. Never stamp a packet at receipt time on the laptop.
3. **Capture runs in a foreground service** with `camera`, `microphone`, and `location` service types, so it survives screen-off.
4. **Transport is a single TCP socket over ADB port forwarding** (`adb forward tcp:9000 tcp:9000`). Phone listens, laptop connects. Not Wi-Fi, not USB tethering.
5. **Everything sent is also written to a local file** in the same wire format, so a dropped USB connection never costs a walking session.

## Architecture

```
Flutter UI  ──MethodChannel──►  CaptureService (Kotlin foreground service)
(start/stop, status,             ├─ Camera2 → ImageReader
 resolution, fps, log path)      ├─ SensorManager (gyro, accel, rotation vector, baro)
                                 ├─ FusedLocationProvider
                                 ├─ AudioRecord
                                 ├─ PowerManager thermal polling
                                 ├─ PacketMuxer ──► TCP :9000 ──► laptop
                                 └─            └─► local .bin log
```

## Wire protocol

Length-prefixed binary packets on one socket. Little-endian.

```
[u8  type]
[u64 timestamp_ns]     // device clock, elapsedRealtimeNanos domain
[u32 payload_length]
[payload bytes]
```

| type | stream | payload |
|---|---|---|
| 0 | camera frame | JPEG bytes |
| 1 | IMU batch | see below |
| 2 | GPS fix | float64 lat, lon, alt; float32 accuracy_m, bearing, speed |
| 3 | barometer | float32 hPa |
| 4 | audio | int16 PCM mono 16 kHz, ~20 ms per packet |
| 5 | device state | uint8 battery_pct, uint8 thermal_status, float32 cpu_temp_c (or NaN) |
| 6 | session header | JSON, sent once immediately on connect |
| 7 | frame metadata | JSON, sent immediately before each type-0 packet |

**IMU batch (type 1)** — batch ~20 samples per packet at roughly 10 Hz rather than writing one packet per sample:

```
[u16 sample_count]
then per sample:
  [u8 sensor_id]        // 0=gyro 1=accel 2=rotation_vector
  [u64 timestamp_ns]    // per-sample, not per-batch
  [f32 x][f32 y][f32 z]
  [f32 w]               // present only when sensor_id==2
```

**Session header (type 6)** — this is the most important packet in the protocol. Without camera intrinsics the laptop cannot convert bounding-box pixel height into metric distance, and the downstream time-to-collision math silently runs on a guessed focal length. Include:

- `fx, fy, cx, cy, skew` from `LENS_INTRINSIC_CALIBRATION`; if the device returns null, derive fx/fy from `LENS_INFO_AVAILABLE_FOCAL_LENGTHS` and `SENSOR_INFO_PHYSICAL_SIZE` and set a `"derived": true` flag
- `LENS_DISTORTION` coefficients if available
- `SENSOR_INFO_ACTIVE_ARRAY_SIZE` and the actual configured output resolution — the laptop must rescale intrinsics if these differ
- `SENSOR_ORIENTATION`, `LENS_FACING`
- device model, Android version, app version, session UUID, wall-clock time at session start (for correlating with the monotonic device clock)
- reported sensor rates and vendor/resolution for each IMU sensor

**Frame metadata (type 7)** — per-frame `CaptureResult` values: exposure time, ISO, focal length, AE/AF state, rolling shutter skew if reported, and frame sequence number.

## Capture configuration

- **Camera:** Camera2 directly, not CameraX. `TEMPLATE_PREVIEW`. Default 640×480 @ 30 fps, configurable. Use `ImageReader` with hardware JPEG output — never `Bitmap.compress`. Support a config flag for raw YUV_420_888 output instead of JPEG so end-to-end latency can be compared both ways.
- **Exposure:** support a manual lock mode — `CONTROL_AE_MODE_OFF` with fixed `SENSOR_EXPOSURE_TIME` and `SENSOR_SENSITIVITY`, exposed as an app setting. Auto-exposure hunting during indoor/outdoor transitions is a known problem for the downstream detector.
- **Sensors:** register with `SENSOR_DELAY_FASTEST` and decimate in code to the target rate. Requesting a nominal rate returns whatever the vendor HAL chooses. Request `HIGH_SAMPLING_RATE_SENSORS` permission. Target 200 Hz gyro/accel, 100 Hz rotation vector, 5 Hz barometer.
- **Rotation vector** is the fused quaternion — this is the head-pose source and must be treated as a first-class stream, not an afterthought.
- **Audio:** `AudioRecord`, 16 kHz mono, `VOICE_RECOGNITION` source.
- **Thermal:** poll `PowerManager.getCurrentThermalStatus()` every 5 s. This is a real input the laptop's governance layer consumes, not diagnostics.

## Networking

- `TCP_NODELAY` on. Nagle's algorithm will otherwise coalesce small IMU packets and add tens of milliseconds.
- Single writer thread draining a bounded queue. On queue overflow, **drop camera frames first, never IMU or GPS** — a missed frame is recoverable, a gap in the motion trace is not. Log every drop with a counter.
- Accept reconnection without restarting capture. If the laptop disconnects, keep capturing to the local log and accept a new connection when it returns.
- Emit a heartbeat packet (type 5) at least every 5 s so the laptop can detect a stalled stream. The laptop treating "no data for 200 ms" as a fault is intended behaviour.

## Flutter UI

Minimal and functional. Single screen:

- Start / stop capture
- Live status: connected or not, current fps, bytes/sec, dropped-frame count, thermal status, battery
- Config: resolution, target fps, JPEG vs YUV, AE lock on/off with exposure/ISO sliders
- Local log file path, size, and a share/export button
- A large, obvious indicator of whether the session header was successfully sent with real (non-derived) intrinsics

## Python receiver

Also build `receiver.py` — a standalone script, no framework dependency, that:

- Connects to `localhost:9000`, parses the protocol, and reconstructs each stream
- Sorts packets into a time-ordered ring buffer by device timestamp
- Exposes a simple callback API: `on_frame(jpeg_bytes, timestamp_ns, metadata)`, `on_imu(samples)`, `on_gps(fix)`, etc.
- Prints a live one-line stats display: fps, IMU Hz, latency estimate, packets dropped
- Can also replay a local `.bin` log file through the identical callback API, so downstream code cannot tell live capture from replay

That replay path matters more than it sounds — most algorithm iteration should happen against recorded sessions rather than by re-walking a corridor for every change.

## Deliverables

```
android/            Kotlin app (Flutter shell + native capture)
receiver.py         Python receiver + replay tool
PROTOCOL.md         wire format spec, byte-exact
README.md           setup, adb forward command, permissions, troubleshooting
tools/latency.py    latency measurement harness (see below)
```

**Latency harness:** a script that renders a millisecond counter fullscreen on the laptop, and a receiver mode that displays the incoming frame beside the live counter, so photographing the screen gives true glass-to-display latency. Report median, p95, and p99 separately — for a safety system the tail is the number that matters, not the average.

## Acceptance criteria

1. `adb forward tcp:9000 tcp:9000` then running the receiver produces a live stream with no manual pairing steps.
2. Session header arrives before any frame, with real or explicitly-flagged-derived intrinsics.
3. IMU timestamps and frame timestamps are in the same clock domain, verified by the runtime check.
4. Screen-off does not stop capture.
5. Unplugging USB mid-session does not crash the app; the local log stays continuous and reconnection works.
6. A recorded log replays through `receiver.py` and produces byte-identical callback data to the live session it was recorded from.
7. `tools/latency.py` produces a median/p95/p99 breakdown.

## Non-goals

Do not implement object detection, audio output, spatial audio, TTS, or any navigation logic in the app. Do not add Firebase, analytics, or crash reporting. Do not use CameraX, `sensors_plus`, or any Flutter plugin that abstracts the capture path. The phone captures and transmits; all intelligence lives on the laptop.

## Order of work

Build and verify in this order, testing each before moving on: session header and intrinsics → IMU stream → camera frames → local logging → replay → GPS/audio/baro/thermal → Flutter UI → latency harness.
