# `blind app/android/` — the native capture stack

**Every byte of sensor data is captured, framed and transmitted here.** Flutter sends configuration
down and reads a status map back up; nothing high-rate crosses the platform channel.

19 Kotlin files, 4253 lines, under
`app/src/main/kotlin/com/blindnav/blind_sensor_bridge/`.

```bash
flutter build apk --release              # from the repo root
cd android && ./gradlew :app:testDebugUnitTest
```

---

## Package layout

### `wire/` — the protocol

| File | Lines | What it owns |
|---|---|---|
| `Protocol.kt` | 132 | Packet types, the 13-byte little-endian `<BQI` header, and the payload builder. The authoritative writer for [`../PROTOCOL.md`](../PROTOCOL.md). |

Unit-tested by `app/src/test/.../ProtocolTest.kt` against byte sequences written by hand from the
spec — **the same sequences `../tests/test_receiver.py` asserts**, so writer and parser are both
pinned to the document rather than to each other.

### `capture/` — the sensors

| File | Lines | What it owns |
|---|---|---|
| `CameraCapture.kt` | 759 | Camera2. JPEG and raw I420, per-frame metadata, exposure control, EXIF stripping, camera-eviction recovery. |
| `SessionHeaderBuilder.kt` | 564 | The type-6 header: intrinsics, distortion, sensor inventory, clock check, warnings. |
| `SensorCapture.kt` | 365 | Gyro, accelerometer, rotation vector. Software batching and decimation. |
| `CaptureController.kt` | 311 | Session lifecycle, the status snapshot Flutter reads. |
| `CaptureService.kt` | 181 | The foreground service — camera, microphone and location service types, plus a partial wake lock. |
| `DeviceStateCapture.kt` | 175 | Battery, thermal status, CPU temperature, heartbeat. |
| `LocationCapture.kt` | 133 | The platform `fused` provider. |
| `AudioCapture.kt` | 229 | 16 kHz mono PCM, ~20 ms packets, timestamp anchoring. |
| `CaptureConfig.kt` | 104 | The settings object Flutter mutates. |
| `ClockDomain.kt` | 87 | `elapsedRealtimeNanos` plus the `SENSOR_INFO_TIMESTAMP_SOURCE` check. |

### `io/` and `net/` — getting it off the device

| File | Lines | What it owns |
|---|---|---|
| `PacketMuxer.kt` | 242 | The socket lane and the log lane, and session-header retention for reconnects. |
| `PacketQueue.kt` | 144 | A bounded queue with **tiered eviction**. |
| `LocalPacketLog.kt` | 90 | The `.bin` writer — identical wire format. |
| `TcpPacketServer.kt` | 109 | The loopback listener on `:9000`. |
| `WirelessConfig.kt` | 103 | Wireless mode and its shared-secret handshake. **Unverified on device.** |

### `audio/` — guidance playback (laptop → phone)

| File | Lines | What it owns |
|---|---|---|
| `AudioPlaybackServer.kt` | 126 | A second, independent loopback listener on `:9001`. |
| `GuidanceAudioPlayer.kt` | 179 | `MediaPlayer` clip playback, one clip at a time, strictly serialised. |

Wire format: one byte of format tag (0 = WAV, 1 = MP3), a big-endian `uint32` length, then that many
bytes of a complete clip. Reached from the laptop with `adb forward tcp:9101 tcp:9001`.

**Deliberately isolated from the capture path.** A bug here cannot touch the sensor stream, and vice
versa. It starts and stops with the same session lifecycle, and a failure to start it does not
prevent capture from starting.

### `MainActivity.kt` (220 lines)

The MethodChannel / EventChannel control surface. Config down, status up.

---

## The five design constraints

These are load-bearing. Changing one defeats the purpose of the app.

1. **No sensor or frame data crosses the Flutter platform channel.**
2. **All timestamps originate on the device**, in `SystemClock.elapsedRealtimeNanos()`. The camera's
   `SENSOR_INFO_TIMESTAMP_SOURCE` is checked at startup and recorded in the header. **Nothing is
   ever stamped at receipt time on the laptop.**
3. **Capture runs in a foreground service** with the camera, microphone and location service types
   plus a partial wake lock, so it survives screen-off.
4. **Transport is a single TCP socket over ADB port forwarding.** Not Wi-Fi, not USB tethering. The
   phone binds `127.0.0.1:9000`, which `adb forward` reaches from on-device and which is unreachable
   over Wi-Fi by construction.
5. **Everything sent is also written to a local file** in the same wire format. The socket lane and
   the log lane are separate queues with separate threads, so a stalled laptop cannot punch holes in
   the recording.

---

## Measured device behaviour (SM-S711B, Android 16)

**This device pads every preview JPEG massively.** A 640×480 frame arrives as ~108 KB of which only
~5 KB is image: the HAL attaches a maxed-out 64 KB EXIF block with a full embedded thumbnail plus a
~36 KB proprietary APP4 payload. Better than 95 % of every frame was padding, paid for on the wire,
in the log and in latency, thirty times a second. `CameraCapture` strips APP1–APP15 and comment
segments after encoding, taking image content from 4.8 % to 89 % of the file. Setting
`JPEG_THUMBNAIL_SIZE` to 0×0 is also requested, but the HAL does not honour it — which is why the
bytes are stripped rather than trusted. Disable with `stripJpegMetadata = false` if EXIF is ever
wanted.

**The 4/6 ms alternation on gyro and accel is correct, not jitter.** The HAL runs at 500 Hz (2 ms)
and 500/200 is not an integer, so no decimation can produce uniform 5 ms spacing. The decimator
advances its deadline by a fixed interval instead of measuring from the last emitted sample, which
keeps the long-run mean at exactly 5.000 ms; a naive "has 5 ms elapsed?" test would silently yield
167 Hz. Per-sample timestamps are exact device timestamps regardless. **If perfectly uniform spacing
ever matters more than hitting 200 Hz exactly, request 250 Hz** — it divides 500 evenly and yields a
clean 4 ms.

**The rotation vector is not decimated.** Its `minDelay` claims a 100 Hz ceiling but it delivers
~125 Hz, and decimating a source that cannot outrun the target only destroys samples — it cost about
one sample in five and produced a ragged 8/16 ms split. `SensorCapture` now passes any sensor
through undecimated when the HAL cannot beat the requested rate.

**Audio timestamps are extrapolated from a frame-position anchor**, not re-sampled every second.
Replacing the anchor on every refresh injected the current sampling error into the next timestamp,
so nominally 20 ms gaps landed anywhere between 5 and 35 ms. The anchor is now held and replaced
only once the error exceeds 20 ms — spacing went from a 5–35 ms spread to 10–29 ms, median
20.018 ms. Between resyncs the extrapolation is exact by construction.

**Sensor ceilings** that constrain the IMU step:

| sensor | part | max rate | HW FIFO |
|---|---|---|---|
| gyroscope | LSM6DSVTR | 500 Hz | 0 |
| accelerometer | LSM6DSVTR | 500 Hz | 3000 |
| rotation vector | Samsung fused | 100 Hz claimed (~125 Hz actual) | 0 |
| barometer | BMP580 | 12.5 Hz | 300 |

Gyro and rotation vector have no hardware FIFO, so batching is done in software.

---

## Known behaviours that are not faults

- **The rotation vector drops out occasionally** — worst gap 64 ms in a 125 s session. Samsung's
  fused sensor, not backpressure: gyro and accel are continuous across the same instants. Downstream
  pose code should expect rare ~30–65 ms holes and interpolate rather than assume a fixed cadence.
- **`cpu_temp_c` is always NaN.** The sysfs thermal zones are unreadable to apps on this device.
  Battery and thermal status are real, and the protocol permits NaN for exactly this reason.
- **`audioClock` reports `estimated`.** `AudioRecord.getTimestamp` does not succeed here, so audio
  timestamps use the `now − packet_duration` fallback. Still device-side, still the right clock
  domain; rate holds at 50.00 packets/s with ~0.04 % drift.
- **Another app taking the camera** stops the video stream. The app detects the
  `ERROR_CAMERA_DISCONNECTED` eviction, shows `Stream: STOPPED`, and retries every 1.5 s until it
  recovers. Every other stream continues throughout.

---

## Guidance audio is unverified on hardware

Everything else in this stack earned its certainty from the hardware verification table in
[`../README.md`](../README.md). The `audio/` package has none of that yet.

It has been through a real (non-Android) Kotlin compiler against this repo's own code, with the
small set of Android framework types it touches precisely stubbed — see
[`../verification/kotlin_compile_check/README.md`](../verification/kotlin_compile_check/README.md)
for exactly what that does and does not establish. Short version: no syntax or type errors, real
integration with this repo's existing classes; still not a Gradle build, and still not proof it works
on a phone.

**Note this is separate from the laptop-side verification.** The laptop has since observed
`AudioPlaybackServer: accepted audio connection` in the phone's own logcat on a *different* build.
Grep the installed APK and read logcat before trusting any phone-side claim — **source present is
not code running.** That lesson cost a full silent session.

---

## Signing

Release signing is mapped to the debug config. The APK sideloads fine and is what this project uses.
**It is not suitable for the Play Store**; a proper upload keystore would be needed first.

---

## Upgrade notes

- **On-device inference belongs here.** YOLO11n/YOLOv8n INT8 via NNAPI, the Qualcomm QNN delegate or
  the TFLite GPU delegate runs at 30+ fps on this device's Snapdragon 8 Gen 1. The phone would then
  send *detections* — a few hundred bytes — instead of 5.4 KB (or 108 KB unstripped) JPEGs, which
  dissolves the open frame-age problem and makes the laptop optional. Master README §5.10.1.
- **Newest-frame-wins belongs in `PacketQueue.kt`.** It already has tiered eviction; make frames the
  most-evictable class and record the drop count in the session stats. Doing this on the ZMQ side
  instead does not work — `ZMQ_CONFLATE` silently discards every multipart message.
- **Add a type-8 depth packet** if you adopt the ARCore Depth API. This device supports motion-stereo
  metric depth with no ToF sensor, and that is the only path to *sensor-grade* metric depth —
  strictly better than any monocular depth model.
- **Verify wireless mode**, or remove it. Implemented and unverified is the worst of the three states.
- **Verify guidance audio on the current build**, then update `../README.md`'s status table with what
  actually happened, good or bad.
