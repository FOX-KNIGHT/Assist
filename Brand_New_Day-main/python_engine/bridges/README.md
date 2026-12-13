# `python_engine/bridges/` — out-of-process sensor bridges

Each bridge owns a physical device (or a serial port, or a socket) and republishes its data to the
orchestrator. They are **separate processes on purpose**: a bridge that lives inside the
orchestrator lets a slow vision engine apply backpressure to *capture*, which is the one thing that
must never happen.

| File | Lines | Device | Transport out | State |
|---|---|---|---|---|
| **`phone_bridge_process.py`** | 382 | The Android sensor bridge over `adb forward` | **ZMQ PUB :5560** | **The production path.** Fully working, hardware-verified |
| `gps_bridge.py` | 43 | Serial NMEA / dual-band RTK receiver | UDP :5558 | Real serial read; `--mock` emits one fixed NMEA sentence and says so |
| `imu_bridge.py` | 71 | MPU6050 over I2C/serial | UDP :5558 | Real read path; `--mock` emits a synthetic stream and says so |
| `lidar_bridge.py` | 63 | Solid-state LiDAR puck | in-process, read by `main.py` | **`DEMO_MODE`-gated.** No device handshake exists |
| `eeg_bridge.py` | 48 | EEG headset, P300 panic detection | UDP :5559 (Rust) | **`DEMO_MODE`-gated.** No device handshake exists |

---

## `phone_bridge_process.py` — the one that matters

```
phone --USB--> adb forward tcp:9100 --> THIS PROCESS --ZMQ PUB :5560--> orchestrator
```

```bash
adb forward tcp:9100 tcp:9000            # NOT 9000:9000 — Rust owns laptop :9000
python bridges/phone_bridge_process.py
python bridges/phone_bridge_process.py --replay walk.bin --realtime
python bridges/phone_bridge_process.py --port 9100 --record walk.bin
```

**It does not own a parser.** `_load_receiver()` imports `Receiver` from the sibling checkout's
`../blind app/receiver.py`, resolved from the combined layout with no configuration
(`PHONE_BRIDGE_REPO` overrides it if you move things). That repo's `PROTOCOL.md` is authoritative
and a vendored copy is one that goes stale.

**It republishes each packet with its 13-byte protocol header intact:**

```
[topic][<BQI: u8 type, u64 timestamp_ns, u32 length>][payload]          all streams
[b"frame"][<BQI header>][jpeg or I420][type-7 metadata json]            frames + metadata, paired
```

Nothing is re-encoded, so `PhoneBridgeSource` in `vision_source.py` decodes straight against
`PROTOCOL.md` and the ZMQ hop cannot invent a second format to keep in sync.

Frames arrive on their own socket and are drained to the newest; everything else comes through
`poll_streams()`, which both the frame path and the heartbeat call.

### Three transport faults that unit tests cannot see

Found by running the bridge against a recording, not by reading it (BUG-50/51/52):

1. **`ZMQ_CONFLATE` silently discards every multipart message.** The obvious "keep only the newest
   frame" option therefore delivers *no frames at all*, with every counter reading zero.
2. **SUB subscriptions are prefix matches.** Subscribing to `b"frame"` also receives `framemeta`,
   which then displaces the image it was describing.
3. **A PUB-side session header published once is lost to ZMQ's slow joiner** and never re-sent to a
   late consumer. The orchestrator then reports a fully calibrated camera as having no intrinsics.

**Run `--replay` before believing this path works.**

---

## The `DEMO_MODE`-gated bridges, and why

`lidar_bridge.py` and `eeg_bridge.py` both used to set `is_connected = True` unconditionally with
no serial handshake behind it, then feed `random.uniform()` straight into the real pipelines:

- LiDAR → `main.py`'s hazard list as `"LiDAR Obstacle {d}m ahead"`, indistinguishable from a genuine
  detection, roughly every time the random walk crossed under 1 m.
- EEG → the audio-suppression path and Rust's P300 panic SOS.

Every install without the physical hardware — which is currently everyone — got phantom obstacle
warnings and random suppression of real hazard audio, sourced from nothing. Both are now behind
`DEMO_MODE`, the same flag `vision.py` uses for the identical class of problem, and they **refuse
to connect** rather than fabricate a reading when it is off.

This is the repo's honesty pattern. Copy it for any new bridge: **no device handshake, no data.**

---

## `gps_bridge.py` and `imu_bridge.py`

Both are real hardware readers with an explicit, labelled `--mock` flag rather than a silent
fallback.

- **GPS** reads NMEA from a serial port and forwards `GPGGA` / `GPRMC` as
  `{"type": "gps_raw", "nmea": ...}` over UDP :5558. `RoutingEngine.parse_rtk_gps_nmea` reads the
  fix-quality field to distinguish an RTK fix (quality 4/5) from a standard ~3 m fix — which is the
  entire reason for a dual-band receiver.
  `--port /dev/ttyUSB0 --baud 9600 --udp_target 127.0.0.1 --udp_port 5558 [--mock]`
- **IMU** reads an MPU6050 and forwards to `ConnectionManager.ingest_imu_sample` over UDP :5558,
  for fall detection.
  `--udp_target --udp_port [--mock]`

In the phone-bridge configuration neither is needed: the phone supplies GNSS and a 200 Hz
gyro/accel/rotation-vector stream over the type-1 and type-2 packets.

---

## Testing without hardware

```bash
python bridges/phone_bridge_process.py --replay walk.bin --realtime   # a whole recorded session
python ../tools/fake_gps_publisher.py                                  # a synthetic walking phone
python ../tools/fake_gps_publisher.py --static                         # to watch fix age go stale
python ../tools/fake_gps_publisher.py --no-bearing                     # to check "n/r", not "0"
```

`fake_gps_publisher.py` emits **real `PROTOCOL.md` type-2 packets onto the bridge's own ZMQ
endpoint**, so the whole chain is exercised rather than just the map widget. It is not a substitute
for a handset: it emits perfect fixes at a perfect cadence, which is the one thing a real phone GNSS
never does.

---

## Upgrade notes

- **Move detection onto the phone** (master README §5.10.1) and this directory changes shape
  entirely: the bridge would carry *detections*, a few hundred bytes, instead of JPEGs.
- **Add a type-8 depth packet** if you adopt the ARCore Depth API — that is the only path to
  sensor-grade metric depth, and it belongs here.
- **Newest-frame-wins belongs on the phone**, not here. `PacketQueue.kt` already has tiered
  eviction; make frames the most-evictable class rather than trying to conflate on the ZMQ side,
  which does not work (see fault 1 above).
- If the LiDAR puck or EEG headset ever arrives, write a **real handshake** first and only then
  remove the `DEMO_MODE` gate.
