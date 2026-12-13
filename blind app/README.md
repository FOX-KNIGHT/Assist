# BLIND Sensor Bridge

Turns a Samsung Galaxy S23 FE into a wearable sensor head for the desktop AI
navigation system: camera, IMU, GPS and audio streamed over USB to the laptop
with the lowest achievable latency.

> **Sub-directory detail:** [`android/`](android/README.md) — the Kotlin capture stack, file by file,
> plus every measured device behaviour · [`lib/`](lib/README.md) — the Flutter control shell and the
> settings split · [`tests/`](tests/README.md) — why the Python and Kotlin suites are both pinned to
> `PROTOCOL.md` rather than to each other · [`tools/`](tools/README.md) — the latency harness and
> the three non-comparable latency numbers this project produces.
>
> **Whole-system view:** [`../PROJECT_MASTER_README.md`](../PROJECT_MASTER_README.md). The laptop
> side lives in [`../Brand_New_Day-main/`](../Brand_New_Day-main/README.md).
>
> `PROTOCOL.md`, `LATENCY.md` and `INTEGRATION.md` in this directory are **authoritative** — where
> the engine repo's decoders disagree with them, the decoders are what is wrong.

This is a Phase 1 hardware surrogate. The laptop side already exists; the only
laptop-side code here is `receiver.py`, which unpacks the phone's stream.

## Build status

Implemented so far — **step 1 of the build order: session header and intrinsics.**

| Piece | State |
|---|---|
| Wire framing, packet types, payload builder | done |
| TCP server on :9000, reconnect, drop policy | done |
| Local `.bin` log, identical wire format | done |
| Foreground service, wake lock, permissions | done |
| Session header with camera intrinsics | done |
| Flutter control shell + intrinsics indicator | done |
| `receiver.py` parser, replay, stats | done |
| IMU stream (gyro, accel, rotation vector) | done |
| Camera frames + per-frame metadata (JPEG and raw YUV) | done |
| GPS, audio, barometer, thermal / heartbeat | done |
| Config surface: resolution, fps, format, AE lock, export | done |
| `tools/latency.py` | done |

Every deliverable in the original spec now exists. The camera, IMU, GPS, audio,
barometer and thermal streams have all been verified on hardware; the latency
harness has been verified in simulation but **not yet against the phone**.

## Verification status

All seven acceptance criteria from the original spec, checked on hardware
(SM-S711B, Android 16). Evidence is what was actually observed, not what the code
intends.

| # | criterion | evidence |
|---|---|---|
| 1 | `adb forward` then the receiver produces a live stream with no manual pairing | verified — connect, header, all streams, no configuration |
| 2 | session header arrives before any frame, intrinsics real or explicitly flagged derived | verified — header is packet 1 in every log and on every connection; `LENS_INTRINSIC_CALIBRATION` present, `derived: false` |
| 3 | IMU and frame timestamps in one clock domain, verified by the runtime check | verified — `SENSOR_INFO_TIMESTAMP_SOURCE == REALTIME`, recorded in the header |
| 4 | screen-off does not stop capture | verified — log grew steadily at ~12.5 KB/s through `DOZE`, `OFF` and `DOZE_SUSPEND`; no IMU gap over 6 ms |
| 5 | unplugging mid-session does not crash; log stays continuous; reconnection works | verified — transport dropped for 10 s: process survived, log grew 10.7 MB while disconnected, reconnect replayed the header with the **same session id**, and gyro/accel show 200.00 Hz with a 6.05 ms worst gap across the whole 125 s session |
| 6 | a recorded log replays producing byte-identical callback data to the live session | verified — 1702 callbacks across all eight streams; SHA-256 of the entire callback sequence identical between live and replay |
| 7 | `tools/latency.py` produces a median/p95/p99 breakdown | verified — see [LATENCY.md](LATENCY.md) |

Criterion 5 was exercised by dropping the ADB forward, which kills the socket
exactly as a cable pull does. A physical unplug additionally takes down `adbd`,
but the app sees the same thing: a dead socket, capture unaffected.

### Known behaviours that are not faults

- The **rotation vector** drops out occasionally — worst gap 64 ms in a 125 s
  session. Samsung's fused sensor, not backpressure: gyro and accelerometer are
  continuous across the same instants.
- **`cpu_temp_c` is always NaN.** The sysfs thermal zones are unreadable to apps
  on this device. Battery and thermal status are real.
- **`audioClock` reports `estimated`.** `AudioRecord.getTimestamp` does not
  succeed here, so audio timestamps use the `now − packet_duration` fallback.
  Still device-side and still in the right clock domain; rate holds at 50.00
  packets/s with ~0.04% drift.
- **Another app taking the camera** stops the video stream. The app detects it,
  shows `Stream: STOPPED`, and retries every 1.5 s until it recovers. Every other
  stream continues throughout.

## What the S23 FE actually reports

Verified on hardware (SM-S711B, Android 16 / SDK 36):

- **Intrinsics are real.** `LENS_INTRINSIC_CALIBRATION` returns factory
  calibration — `fx 2873.58, fy 2870.87, cx 2034.86, cy 1534.55, skew 0` in the
  pre-correction active array (4080×3060). Scaled to 640×480 that is
  `fx 450.76, fy 450.33, cx 319.19, cy 240.71`, and the aspect ratios match so
  no crop correction is needed. The banner is green on this device.
- **Distortion is reported.** Brown-Conrady via `LENS_DISTORTION`:
  `k1 0.0871, k2 -0.1914, k3 0.1265, p1 0, p2 0`.
- **Clock domains agree.** `SENSOR_INFO_TIMESTAMP_SOURCE == REALTIME`, so camera
  frames and IMU samples share the `elapsedRealtimeNanos` clock with no
  correction needed.
- **Sensor ceilings**, which constrain the IMU step:

  | sensor | part | max rate | HW FIFO |
  |---|---|---|---|
  | gyroscope | LSM6DSVTR | 500 Hz | 0 |
  | accelerometer | LSM6DSVTR | 500 Hz | 3000 |
  | rotation vector | Samsung fused | 100 Hz | 0 |
  | barometer | BMP580 | 12.5 Hz | 300 |

  Gyro and rotation vector have no hardware FIFO, so batching is done in
  software.

### Measured IMU behaviour

Over a 98 s session, including a period with the screen off:

| stream | delivered | spacing |
|---|---|---|
| gyro | 200.00 Hz | alternating 4/6 ms, mean exactly 5.000 ms, no dropouts |
| accel | 200.00 Hz | as above |
| rotation vector | 127.7 Hz | 94% at 8 ms; 5 gaps over 20 ms, worst 64 ms |

Two things are worth knowing about these numbers.

**The 4/6 ms alternation on gyro and accel is correct, not jitter.** The HAL
runs at 500 Hz (2 ms) and 500/200 is not an integer, so no decimation can
produce uniform 5 ms spacing. The decimator advances its deadline by a fixed
interval instead of measuring from the last emitted sample, which keeps the
long-run mean at exactly 5.000 ms; a naive "has 5 ms elapsed?" test would
silently yield 167 Hz instead. Per-sample timestamps are exact device
timestamps regardless, so integration downstream is unaffected. If perfectly
uniform spacing ever matters more than hitting 200 Hz exactly, request 250 Hz —
that divides 500 evenly and yields a clean 4 ms.

**The rotation vector is not decimated.** Its `minDelay` claims a 100 Hz
ceiling but it actually delivers ~125 Hz, and decimating a source that cannot
outrun the target only destroys samples — it cost about one sample in five and
produced a ragged 8/16 ms split. `SensorCapture` now passes any sensor through
undecimated when the HAL cannot beat the requested rate.

The occasional rotation-vector gaps above 20 ms are Samsung's fused sensor
dropping out, not backpressure: gyro and accel are continuous across the same
instants. Downstream pose code should expect rare ~30-65 ms holes in the
quaternion stream and interpolate rather than assume a fixed cadence.

### Measured camera behaviour

640x480 @ 30 fps, both output modes sustained at a steady 30 fps with no
protocol errors and no metadata mispairing.

| mode | per frame | throughput |
|---|---|---|
| JPEG (metadata stripped) | ~5.4 KB | ~184 KB/s |
| JPEG (as the HAL emits it) | ~108 KB | ~3.3 MB/s |
| raw I420 | 450 KB exactly | ~13.5 MB/s |

**This device pads every preview JPEG massively.** A 640x480 frame arrives as
~108 KB of which only ~5 KB is image: the HAL attaches a maxed-out 64 KB EXIF
block with a full embedded thumbnail plus a ~36 KB proprietary APP4 payload.
Better than 95% of every frame was padding, paid for on the wire, in the log and
in latency, thirty times a second. `CameraCapture` strips APP1-APP15 and comment
segments after encoding, which takes the image content from 4.8% to 89% of the
file. Setting `JPEG_THUMBNAIL_SIZE` to 0x0 is also requested but the HAL does not
honour it, which is why the bytes are stripped rather than trusted. Disable with
`stripJpegMetadata = false` if EXIF is ever wanted.

**Frame latency tracks exposure, not transport.** Cutting frames by 20x did not
move it, and raw 450 KB frames show the same figure — but pointing the camera at
a lit scene took it from ~70 ms to ~21 ms. `SENSOR_TIMESTAMP` marks exposure
*start*, so a 30 ms exposure in a dark room dominates the figure. Frame size
tracks scene detail the same way: ~5 KB against a dark desk, ~44 KB on a lit
scene. The latency harness should still measure glass-to-display rather than
trust this number.

### Measured latency

200 samples, `auto` mode, 640x480 JPEG at 30 fps, phone pointed at the laptop
screen:

| | ms |
|---|---|
| min | 77.1 |
| median | 109.3 |
| p95 | 135.0 |
| p99 | 158.7 |
| max | 228.5 |

Subtracting the half-frame sampling bias gives a median of 92.6 ms and a p99 of
142.1 ms. This is the whole loop — laptop display, phone optics, exposure, ISP,
JPEG encode, USB transport and receiver decode — so it is larger than the
device-timestamp-to-arrival figure the receiver prints during normal capture
(~21 ms in good light). Those two measure different things and should not be
compared: the receiver's number is relative to its own fastest observed packet
and excludes everything before the sensor timestamp.

The tail is the point. The median is comfortable but the distribution has a
right tail reaching 228 ms, and roughly one frame in a hundred lands past
150 ms. For obstacle warning that is the number to design against.

Locking exposure to 3.03 ms — 17 ms shorter than the 19.99 ms auto-exposure
chooses — moved the median by only 5.8 ms, so exposure is not the dominant term.
It did tighten the tail: p99 improved 10.1 ms, nearly twice the median's gain.

**[LATENCY.md](LATENCY.md) has the full treatment**: the two different latency
numbers this project produces and why they are not comparable, how the harness
measures, the half-frame sampling bias, the controlled exposure experiment, and
what to budget downstream.

### Measured GPS, audio, barometer and thermal

From a two-minute indoor session: 3487 frames, 61360 IMU samples, 5831 audio
packets, 585 barometer samples, 24 heartbeats, 4 GPS fixes — zero protocol
errors, zero metadata mispairings.

- **GPS** comes from the platform `fused` provider. Indoors it produced coarse
  fixes (100 m accuracy) with `bearing` and `speed` as NaN, which is the
  documented behaviour for values the fix does not carry and the reason those
  fields are not zero-filled.
- **Barometer** ran at exactly 5.00 Hz, 964.8 hPa, stable to 0.15 hPa.
- **Audio** ran at exactly 50.00 packet/s with every payload exactly 640 bytes.
  Over 116 s the sample count and the timestamp span agreed to within 21 ms.
- **Thermal** stayed NONE. `cpu_temp_c` is NaN on this device: the sysfs thermal
  zones are not readable by apps, which is why the protocol allows NaN. Battery
  and thermal status are both real.
- **Heartbeat** interval measured 5.01 s median, 5.02 s max.
- **All six streams share one clock** — they start within 0.83 s of each other
  and end within 0.18 s, with no per-stream offset.

Audio timestamps are extrapolated from a frame-position anchor rather than
re-sampled every second. Replacing the anchor on every refresh injected the
current sampling error into the next timestamp, so nominally 20 ms gaps landed
anywhere between 5 and 35 ms. The anchor is now held and replaced only once the
error exceeds 20 ms.

That halved the jitter rather than removing it — measured spacing went from a
5-35 ms spread to 10-29 ms, median 20.018 ms. The remainder is the device's own
`getTimestamp` noise arriving through each resync; between resyncs the
extrapolation is exact by construction. Rate and drift are unaffected either way
(50.00 packets/s, 24 ms over 54 s, about 0.04%), and timestamps stay monotonic.
Raising the threshold would trade drift correction for smoother spacing if that
ever matters more.

## Layout

```
android/            Kotlin app (Flutter shell + native capture)
lib/main.dart       Flutter control shell — start/stop, status
lib/config.dart     Capture settings and device-reported exposure limits
lib/config_panel.dart  Configuration controls
receiver.py         Python receiver + replay tool
tools/latency.py    Latency harness
tests/              Receiver and latency-harness tests
PROTOCOL.md         Wire format, byte-exact
LATENCY.md          What the latency numbers mean and where the time goes
INTEGRATION.md      Connecting the stream to the main laptop project
```

## Documentation

| document | covers |
|---|---|
| [PROTOCOL.md](PROTOCOL.md) | the wire format, byte-exact: framing, all eight packet types, timestamp semantics, ordering and drop rules |
| [LATENCY.md](LATENCY.md) | the two latency figures and why they differ, measurement method and its bias, results, where the time goes, what to budget |
| [INTEGRATION.md](INTEGRATION.md) | connecting to the C++ / FastAPI / Julia / Rust system: process shape, IPC per stream, the rules downstream must follow, failure modes |

## Configuration

Resolution, frame rate and pixel format need a new Camera2 capture session, so
they are editable only while idle and the controls grey out during capture —
accepting a change and silently ignoring it would be worse than refusing it.

Exposure is different. AE lock, exposure time and ISO apply to the running
session, because tuning an exposure blind and restarting to see the result is
not a workable way to set one. The sliders bound themselves to the ranges the
device reports rather than to invented limits, and exposure uses a logarithmic
scale since it spans several orders of magnitude.

The local log can be exported from the app through a share sheet, including
while a session is running — the log is flushed per batch, so what is handed
over is complete up to that moment.

Kotlin sources live under
`android/app/src/main/kotlin/com/blindnav/blind_sensor_bridge/`:

```
wire/Protocol.kt              packet types, framing, payload builder
io/PacketQueue.kt             bounded queue with tiered eviction
io/PacketMuxer.kt             socket lane + log lane, session header retention
io/LocalPacketLog.kt          .bin writer
net/TcpPacketServer.kt        loopback listener on :9000
capture/ClockDomain.kt        elapsedRealtimeNanos + timestamp-source check
capture/SessionHeaderBuilder.kt   intrinsics, distortion, sensor inventory
capture/CaptureController.kt  session lifecycle, status snapshot
capture/CaptureService.kt     foreground service
MainActivity.kt               MethodChannel / EventChannel control surface
audio/AudioPlaybackServer.kt  loopback listener on :9001 (feature-request addition, unverified)
audio/GuidanceAudioPlayer.kt  MediaPlayer-based clip playback (feature-request addition, unverified)
```

## Setup

Requires the Flutter SDK, the Android SDK with `platform-tools` on `PATH`, and
Python 3.10+ for the receiver.

```bash
flutter pub get
flutter run --release          # or: flutter build apk --debug
```

Grant camera, microphone, location and notification permissions when the app
asks. Capture will refuse to start without them — Android 14 requires the
runtime permission for every declared foreground service type, so a missing
grant would crash `startForeground` rather than degrade quietly.

## Running a session

1. Plug the phone in over USB and enable USB debugging.
2. Forward the port — the phone listens, the laptop connects:

   ```bash
   adb forward tcp:9000 tcp:9000
   ```

3. Press **Start** in the app. Check the banner at the top of the screen before
   going anywhere: it is green only when the session carries factory-calibrated
   intrinsics.
4. Run the receiver:

   ```bash
   python receiver.py
   ```

There are no pairing steps and no addresses to configure. The phone binds
`127.0.0.1:9000`, which `adb forward` reaches from on-device and which is
unreachable over Wi-Fi by construction.

### Receiver options

```bash
python receiver.py                        # live
python receiver.py --header-only          # print the session header and exit
python receiver.py --record capture.bin   # tee the live stream to disk
python receiver.py --replay session.bin   # replay as fast as possible
python receiver.py --replay session.bin --realtime
python receiver.py --verbose              # log every packet
```

Replay and live capture go through the same decode and dispatch code, so
downstream algorithm code cannot tell them apart. Iterate against recordings
rather than re-walking a corridor for every change.

### Measuring latency

```bash
python tools/latency.py auto --samples 200   # distribution: median, p95, p99
python tools/latency.py compare              # visual ground truth
python tools/latency.py counter              # counter only, for a second display
```

**`auto`** flashes the laptop screen black and white at randomised intervals,
watches for each flash to arrive back through the camera stream, and reports the
distribution. It is automatic precisely because a p99 needs hundreds of samples,
which is not something you can gather by photographing a screen.

It reports a **sampling bias of half a frame interval** (~16.7 ms at 30 fps) and
subtracts it in a clearly labelled second figure. A flash can occur anywhere
within a frame period, so on average it waits half a period before any frame
captures it. That delay is real for a one-off event but is not pipeline latency,
and quoting it as such would overstate the system by a third. Validated against
a simulated stream with a known injected latency: the bias-corrected median
recovers the injected value to within ~1 ms.

**`compare`** is the ground truth the spec describes, and needs no correction:
a live millisecond counter beside the most recent received frame. Photograph the
screen — the counter *inside* the frame is what the phone saw, the counter
beside it is now, and the difference is the true glass-to-display latency.

Percentiles are nearest-rank and deliberately never round down; understating the
tail is the one direction a latency figure must not be wrong in. Below 100
samples the report says outright that the p99 is not yet meaningful.

### Pulling a log off the phone

The app shows the log path on screen. Logs live in app-external storage:

```bash
adb shell ls /sdcard/Android/data/com.blindnav.blind_sensor_bridge/files/sessions/
adb pull /sdcard/Android/data/com.blindnav.blind_sensor_bridge/files/sessions/session-<stamp>.bin
```

### Tests

```bash
py -m unittest discover -s tests               # receiver parser + byte-exact replay
cd android && ./gradlew :app:testDebugUnitTest # Kotlin wire format
flutter test                                   # control shell
```

The Kotlin and Python suites assert the same framing against byte sequences
written out by hand from `PROTOCOL.md`, so the writer and the parser are pinned
to the spec rather than to each other.

## Reading the intrinsics banner

The banner is the one thing to check before walking anywhere.

| Banner | Meaning |
|---|---|
| **REAL INTRINSICS** (green) | `LENS_INTRINSIC_CALIBRATION` returned factory calibration. |
| **DERIVED INTRINSICS** (amber) | The device returned nothing, so `fx`/`fy` were computed from focal length and physical sensor size, and flagged `derived: true` on the wire. Usable, but the principal point is assumed to be the array centre. |
| **NO INTRINSICS** (red) | Neither path worked. Distance and time-to-collision downstream are ungrounded. Do not collect data on this session. |

Most Samsung devices, the S23 FE included, return null for
`LENS_INTRINSIC_CALIBRATION` — amber is the expected result, not a fault.

## Design constraints

These are load-bearing. Changing one defeats the purpose of the app.

1. **No sensor or frame data crosses the Flutter platform channel.** Flutter
   sends config down and reads a status map back up; capture and networking are
   entirely Kotlin.
2. **All timestamps originate on the device**, in the
   `SystemClock.elapsedRealtimeNanos()` domain. The camera's
   `SENSOR_INFO_TIMESTAMP_SOURCE` is checked at startup and recorded in the
   header. Nothing is ever stamped at receipt time on the laptop.
3. **Capture runs in a foreground service** with the camera, microphone and
   location service types, plus a partial wake lock, so it survives screen-off.
4. **Transport is a single TCP socket over ADB port forwarding.** Not Wi-Fi, not
   USB tethering.
5. **Everything sent is also written to a local file** in the same wire format.
   The socket lane and the log lane are separate queues with separate threads, so
   a stalled laptop cannot punch holes in the recording.

## Troubleshooting

**`connection refused` from the receiver**
`adb forward` not run, or capture not started. `adb forward --list` should show
`tcp:9000 tcp:9000`. The forward is dropped whenever the cable is unplugged, so
re-run it after a replug.

**Receiver connects but nothing arrives**
Expected right now — only the session header is produced until the capture
streams are built. `--verbose` will show the one header packet.

**Camera section shows Stream: STOPPED**

Another app took the camera — on this device that happens if anything else opens
camera 0 mid-session, and the eviction arrives as `ERROR_CAMERA_DISCONNECTED`.
The app now logs a loud banner, surfaces it in the UI, and retries opening the
camera every 1.5 s, so the session recovers by itself once the camera is free.
IMU, GPS, audio and barometer keep streaming throughout.

**Capture will not start, error mentions permissions**
Android 14 requires the runtime permission matching every declared foreground
service type. Grant camera, microphone and location, then retry. If a grant was
permanently denied, clear it in Settings → Apps → BLIND Sensor Bridge →
Permissions.

**Banner says NO INTRINSICS**
The device returned neither a calibration nor a usable focal length / physical
size pair. The `warnings` list in the header and in the app says which lookup
failed. Try a different camera id — `camera.available_camera_ids` in the header
lists them.

**Header says the clock source is not REALTIME**
The camera timestamps are on the uptime clock, not the sensor clock. The header
carries `realtime_minus_uptime_ns` for correction, but the offset grows with
every deep sleep, so treat this as a real problem rather than an inconvenience.
Logcat carries a loud banner when this happens.

**Gradle cannot download its distribution**
The wrapper's own downloader is separate from the system proxy and sometimes
times out. Fetch the distribution named in
`android/gradle/wrapper/gradle-wrapper.properties` by hand into
`~/.gradle/wrapper/dists/<name>/<hash>/`, clearing any stale `.part` and `.lck`
files first.

## Non-goals

No object detection, spatial audio synthesis, TTS generation, or navigation
logic in the app — the phone does not decide what to say or compute anything
about the scene; all intelligence stays on the laptop. No Firebase, analytics
or crash reporting. No CameraX, no `sensors_plus`, no Flutter plugin that
abstracts the capture path.

**Amended, feature-request addition:** the app now *plays* pre-rendered audio
clips the laptop sends it (see "Guidance audio playback" below) — audio
*output* is no longer a non-goal, though audio *generation* still is. This
line originally read "No object detection, audio output, spatial audio, TTS,
or navigation logic in the app," full stop; it is being corrected rather than
left to quietly disagree with the feature below it, in the same spirit as
this document's other "known behaviours" sections.

## Guidance audio playback (feature-request addition, unverified on hardware)

A second, independent TCP server — `AudioPlaybackServer` on
`127.0.0.1:9001`, loopback-bound for the identical reason `:9000` is (see
"Design constraints" below; `adb forward tcp:9101 tcp:9001` reaches it from
the laptop, using a different local port than the phone's own port for the
same reason the main project's `phone_bridge_process.py` uses `tcp:9100` for
`:9000` — a laptop-side port collision, not a phone-side one). Receives a
one-byte format tag (0=WAV, 1=MP3), a big-endian uint32 length, then that many
bytes of a complete audio clip, and plays it with `MediaPlayer`. One clip at a
time, strictly serialized — see `GuidanceAudioPlayer`'s docstring.

Deliberately isolated from the capture path this whole document describes: a
bug here cannot touch the sensor stream, and vice versa. Starts and stops
with the same session lifecycle as capture, and a failure to start it does
not prevent capture from starting.

**This has not run on a device.** Everything else in this README earned its
certainty from the hardware verification table at the top — this feature has
none of that yet. It has, however, been through a real (non-Android) Kotlin
compiler against this repo's own real code, with the small set of Android
framework types it touches precisely stubbed — see
`verification/kotlin_compile_check/README.md` for exactly what that does and
does not establish (short version: no syntax or type errors, real integration
with this repo's existing classes; still not a Gradle build, and still not
proof it works on a phone). Build it for real, run it against a real laptop
sending real clips, and update this section with what actually
happened — good or bad — before trusting it the way the rest of this document
can be trusted.
