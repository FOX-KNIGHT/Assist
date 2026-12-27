# BLIND Sensor Bridge — wire protocol

Version 1. All multi-byte fields are **little-endian**. There is no padding and
no alignment: every field begins immediately after the previous one.

The same byte stream is used for the TCP socket and the local `.bin` log. A log
file is exactly the concatenation of the packets that were produced, in
production order, and can be fed to a parser that has never seen a socket.

## Framing

Every packet is length-prefixed with a 13-byte header:

| offset | size | type | field |
|---|---|---|---|
| 0 | 1 | u8 | `type` |
| 1 | 8 | u64 | `timestamp_ns` |
| 9 | 4 | u32 | `payload_length` |
| 13 | `payload_length` | bytes | `payload` |

```
struct.Struct("<BQI")   # Python
ByteBuffer.order(LITTLE_ENDIAN)  # Kotlin
```

### timestamp_ns

Device clock, `SystemClock.elapsedRealtimeNanos()` domain, taken at the moment
the data was produced on the phone — not when it was framed, and never when it
was received on the laptop.

`SensorEvent.timestamp` is already in this domain. Camera2 frame timestamps are
only in this domain when the device reports
`SENSOR_INFO_TIMESTAMP_SOURCE == REALTIME`; the app verifies this at startup,
records the result in the session header under `clock`, and logs loudly if it
does not hold.

## Packet types

| type | stream | payload |
|---|---|---|
| 0 | camera frame | JPEG bytes, or tightly packed I420 when configured |
| 1 | IMU batch | see below |
| 2 | GPS fix | see below |
| 3 | barometer | `f32` hPa |
| 4 | audio | int16 PCM, mono, 16 kHz, ~20 ms per packet |
| 5 | device state | see below |
| 6 | session header | UTF-8 JSON, sent once immediately on connect |
| 7 | frame metadata | UTF-8 JSON, sent immediately before each type-0 packet |

### Type 0 — Camera frame

In JPEG mode the payload is a complete JPEG file, straight from the hardware
encoder. `timestamp_ns` is the frame's `SENSOR_TIMESTAMP` — the exposure start
as the sensor reports it, not the time the encode finished.

In raw mode the payload is **tightly packed I420**: the full Y plane
(`width × height`), then U, then V (each `width/2 × height/2`), with no row
padding. Android delivers `YUV_420_888` with arbitrary row and pixel strides —
usually a semi-planar layout with `pixelStride == 2` on the chroma planes — so
the app repacks it and the receiver can rely on the packed form. Dimensions come
from the accompanying type-7 metadata; the payload is exactly
`width × height × 3 / 2` bytes.

### Type 1 — IMU batch

Batched rather than one packet per sample. The batch header timestamp is the
time the batch was framed; **each sample carries its own timestamp** and that is
the one to use.

A batch is flushed at 20 samples or 100 ms, whichever comes first. At the target
rates the sample count is what fires: gyro, accel and rotation vector together
produce ~500 samples/s, so a 20-sample packet is ~40 ms of data and packets
leave at roughly 25 Hz. The interval is a floor that keeps a quiet stream from
sitting in the buffer.

```
[u16 sample_count]
repeated sample_count times:
  [u8  sensor_id]     0 = gyro, 1 = accel, 2 = rotation_vector
  [u64 timestamp_ns]
  [f32 x][f32 y][f32 z]
  [f32 w]             present only when sensor_id == 2
```

A sample is therefore 21 bytes, or 25 bytes for a rotation vector. Sensor kinds
may be interleaved freely within one batch.

Gyro is rad/s, accel is m/s². The rotation vector is the fused orientation
quaternion as `(x, y, z, w)` — this is the head-pose source, not a diagnostic.

### Type 2 — GPS fix

36 bytes.

```
[f64 latitude_deg]
[f64 longitude_deg]
[f64 altitude_m]
[f32 accuracy_m]
[f32 bearing_deg]
[f32 speed_mps]
```

`timestamp_ns` is `Location.getElapsedRealtimeNanos()`, already in the device
clock domain; the fix's wall-clock field is not used.

Any component the fix does not carry is **NaN**, never zero — a receiver must be
able to distinguish "no bearing reported" from "heading due north", and a
zero-filled altitude at sea level is indistinguishable from a real one.
Latitude and longitude are always present.

### Type 3 — Barometer

```
[f32 pressure_hpa]
```

### Type 4 — Audio

Raw `int16` little-endian PCM samples, mono, 16 kHz, from the
`VOICE_RECOGNITION` source. 320 samples (640 bytes) per packet at the default
20 ms framing.

`timestamp_ns` is the capture time of the **first** sample in the packet,
derived from the audio clock: `AudioRecord.getTimestamp` on the `BOOTTIME`
timebase anchors a frame position to the device clock, and packet timestamps are
extrapolated from that anchor by frame count. It is not the time the read
returned, which would fold buffer depth and scheduler jitter into the value. If
the device refuses to supply an audio timestamp the app falls back to
`now − packet_duration` and reports `audioClock: false` in its status.

### Type 5 — Device state

6 bytes. Also serves as the heartbeat: emitted at least every 5 s so a stalled
stream is detectable. Treating "no data for 200 ms" as a fault is intended
behaviour on the receiving side.

```
[u8  battery_pct]        0-100
[u8  thermal_status]     PowerManager.getCurrentThermalStatus()
[f32 cpu_temp_c]         NaN when the device does not report it
```

`thermal_status` values follow `PowerManager`: 0 NONE, 1 LIGHT, 2 MODERATE,
3 SEVERE, 4 CRITICAL, 5 EMERGENCY, 6 SHUTDOWN. On iOS,
`ProcessInfo.thermalState` maps `.nominal -> 0`, `.fair -> 1`, `.serious -> 3`,
`.critical -> 4` so the orchestrator's >= 3 throttle threshold matches both OSes.

### Type 6 — Session header

UTF-8 JSON. **The most important packet in the protocol.** Without camera
intrinsics the laptop cannot convert a bounding-box pixel height into a metric
distance, and the time-to-collision math downstream will run on a guessed focal
length without announcing that it is guessing.

Sent once immediately on connect, and re-sent in full on every reconnection — a
laptop that reattaches mid-session has no memory of the previous connection.

Top-level keys:

| key | contents |
|---|---|
| `protocol` | version, endianness, header size, timestamp domain |
| `session` | session UUID, wall-clock start (UTC ms + ISO), matching `elapsed_realtime_ns`, timezone |
| `device` | `platform` (`android` \| `ios`), `os_version`, manufacturer/model, app version and build (plus Android SDK level when on Android) |
| `clock` | camera timestamp source, whether it matches the sensor clock, `realtime_minus_uptime_ns` |
| `camera` | id, facing, orientation, hardware level, active / pre-correction / pixel array sizes, physical size in mm, available focal lengths, configured output |
| `intrinsics` | `fx`, `fy`, `cx`, `cy`, `skew`, `derived`, `source`, `reference_frame` |
| `intrinsics_output` | the same rescaled to the configured output resolution, plus crop and `aspect_match` |
| `distortion` | Brown-Conrady `k1..k3`, `p1`, `p2` when available |
| `sensors` | per IMU sensor: name, vendor, resolution, min/max delay, max rate, requested rate, FIFO depth, reporting mode |
| `warnings` | human-readable strings for everything that was not ideal |

#### Intrinsics semantics

`intrinsics` is expressed in the **pre-correction active array** coordinate
system when the device reports one, otherwise the active array;
`reference_frame` says which. `source` is one of:

- `LENS_INTRINSIC_CALIBRATION` — factory calibration, `derived: false`
- `LENS_INFO_AVAILABLE_FOCAL_LENGTHS + SENSOR_INFO_PHYSICAL_SIZE` — computed as
  `fx = f_mm × pixel_array_width / physical_width_mm`, principal point assumed
  at the array centre, `derived: true`
- `unavailable` — all fields null; the session cannot support metric distance

**A receiver must check `derived` and refuse to treat a derived focal length as
a calibrated one.**

`intrinsics_output` applies the centre-crop-then-scale model the camera uses
when the output aspect ratio differs from the sensor array. When
`aspect_match` is false, a naive width-ratio rescale of `intrinsics` would be
wrong, which is why the crop rectangle is included.

### Type 7 — Frame metadata

UTF-8 JSON, sent immediately before the type-0 packet it describes. Carries the
per-frame `CaptureResult` values: `frame_number`, `exposure_ns`, `iso`,
`frame_duration_ns`, `rolling_shutter_skew_ns`, `focal_length_mm`, `aperture`,
`focus_distance`, `ae_state`, `af_state`, `ae_locked`, plus `format`, `width`,
`height` and `payload_bytes` for the frame that follows. Any value the device
does not report is `null` rather than omitted.

**Pairing is by timestamp, not by position.** The metadata packet and its frame
carry the identical `timestamp_ns` — the frame's `SENSOR_TIMESTAMP`. A receiver
must confirm the match before attaching metadata to a frame, and treat the
metadata as absent otherwise.

Position alone is not safe: camera packets are the first thing shed under
backpressure, and a dropped frame would otherwise leave its metadata to be
attached to the *next* frame. Wrong exposure and ISO silently bound to the wrong
image is worse than no metadata at all.

## Wireless authentication handshake (optional LAN mode)

USB loopback (`adb forward` on Android, `iproxy` on iOS) binds `127.0.0.1` and
skips auth. Binding a non-loopback interface (`0.0.0.0`) **fails closed** unless
a shared secret (`WIRELESS_SHARED_SECRET`, min 16 chars, stored in iOS Keychain /
Android app prefs) is configured.

On wireless connect, before Type 6 is sent:
1. Phone sends a challenge nonce (`[u32_le nonce_len][nonce_bytes]`, `1 <= nonce_len <= 1024`).
2. Host replies with lowercase hex SHA-256 of `secret || nonce` (64 ASCII bytes).
3. Phone verifies in constant time; on mismatch it closes the socket immediately.

> **Security note:** Wireless mode uses plaintext TCP after authentication (no TLS).
> Prefer USB (`adb forward` / `iproxy`) or a WireGuard VPN outside a trusted LAN.

## Guidance audio return channel (TCP `:9001` ↔ laptop `:9101`)

Independent TCP socket from the laptop (`phone_audio_client.py`) to the phone
(`GuidanceAudioPlayer.kt` / `AudioPlaybackServer.swift`). When wireless mode is
enabled on `:9001`, the same SHA-256 challenge/response runs before framing.

Each clip frame:

| offset | size | type | field |
|---|---|---|---|
| 0 | 1 | u8 | `format`: `0` = WAV, `1` = MP3, `2` = CANCEL (stop current clip immediately) |
| 1 | 4 | u32_le | `payload_length` (`0` required for `CANCEL`; max rejected on overflow) |
| 5 | `payload_length` | bytes | audio container bytes |

## Ordering and delivery

- The session header is the first packet on every connection and the first
  packet in every log file.
- Packets are otherwise sent in production order. Because IMU is batched and
  frames are not, **timestamps interleave** — a receiver that needs strict time
  order must sort by `timestamp_ns` rather than assume arrival order.
- Under queue pressure camera frames are dropped first, then audio. IMU, GPS,
  barometer, device state and the session header are never dropped. Every drop
  is counted and the counters are visible in the app.
- The socket lane and the log lane are independent. A stalled or disconnected
  laptop causes socket-lane drops only; the log stays continuous.
