"""gyro_probe.py — does the gyroscope actually reach the laptop? (GYRO-01)

    python tools/gyro_probe.py                 # 15 s sample off the bridge's ZMQ lane
    python tools/gyro_probe.py --seconds 60

Requires: phone connected, capture STARTED in the app, `phone_bridge_process.py` running.

Why this exists
---------------
"The gyro is being sent" was, until this tool, an assumption. Reading the source proves only that
transmission is *intended* — `SensorCapture` registers `Sensor.TYPE_GYROSCOPE`, batches it, and
`decode_imu_batch` on the laptop unpacks it. None of that is evidence that a single sample ever
crosses the wire on real hardware.

This subscribes to the bridge's IMU lane, decodes the same batch format the engine does, and
counts what actually arrives — separately per sensor id, so "the IMU lane is alive" cannot be
mistaken for "the gyro is alive". Those are different claims: the rotation vector and the
accelerometer share the batch, and a gyro that never registered would leave the lane looking
perfectly healthy.

What it CANNOT tell you
-----------------------
How many samples the PHONE sent. The protocol carries no per-sensor sent-count, and adding one
would grow every IMU packet for a diagnostic — so a gap between phone and laptop shows up here as
a low rate, not as an exact drop count. `SensorCapture.batchesSent` exists on the device and is
visible in logcat; compare against it if you need the sent side.

It also cannot tell you whether anything USES the gyro. As of GYRO-01 nothing does: `ingest_imu`
retains rotation-vector and accelerometer samples, and the gyro branch added alongside this tool
keeps counters only. The engine's own telemetry reports `used_by_navigation: false` for exactly
this reason.
"""
from __future__ import annotations

import argparse
import struct
import sys
import time
from collections import defaultdict

try:
    import zmq
except ImportError:
    sys.exit("pyzmq required — run inside python_engine's venv.")

DEFAULT_ENDPOINT = "tcp://127.0.0.1:5560"
HEADER = struct.Struct("<BQI")
TYPE_IMU = 1

# Mirrors VisionSource.decode_imu_batch — sensor_id, timestamp, x, y, z, and a trailing w for the
# rotation vector only.
# These MUST stay byte-identical to VisionSource's. They were wrong on the first draft
# (`<iqfff` instead of `<BQfff`), which would have mis-parsed every batch and reported a
# confident "gyro not arriving" — the exact failure mode this tool exists to rule out.
_COUNT = struct.Struct("<H")            # sample count
_XYZ = struct.Struct("<BQfff")          # sensor_id u8, timestamp u64, x/y/z f32 — 21 bytes
_W = struct.Struct("<f")                # rotation vector only: +4

SENSOR_NAMES = {0: "gyroscope", 1: "accelerometer", 2: "rotation_vector"}
SENSOR_GYRO = 0


def decode_batch(payload: bytes):
    (count,) = _COUNT.unpack_from(payload, 0)
    offset = _COUNT.size
    out = []
    for _ in range(count):
        sensor_id, ts, x, y, z = _XYZ.unpack_from(payload, offset)
        offset += _XYZ.size
        if sensor_id == 2:
            offset += _W.size
        out.append((sensor_id, ts, x, y, z))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    ap.add_argument("--seconds", type=float, default=15.0)
    args = ap.parse_args()

    ctx = zmq.Context.instance()
    sub = ctx.socket(zmq.SUB)
    sub.setsockopt(zmq.RCVHWM, 5000)
    sub.setsockopt(zmq.SUBSCRIBE, b"imu")
    sub.connect(args.endpoint)
    poller = zmq.Poller()
    poller.register(sub, zmq.POLLIN)

    print("=" * 74)
    print(" GYROSCOPE END-TO-END PROBE")
    print("=" * 74)
    print(f"  endpoint {args.endpoint}   sampling {args.seconds:.0f} s")
    print()

    counts = defaultdict(int)
    first_ts = {}
    last_ts = {}
    batches = 0
    parse_errors = 0
    first_host = None
    last_host = None
    last_gyro = None
    started = time.time()

    while time.time() - started < args.seconds:
        if not poller.poll(250):
            continue
        parts = sub.recv_multipart()
        if len(parts) < 2:
            continue
        blob = parts[1]
        if len(blob) < HEADER.size:
            continue
        ptype, _ts, length = HEADER.unpack_from(blob, 0)
        if ptype != TYPE_IMU:
            continue
        batches += 1
        host_ns = time.monotonic_ns()
        first_host = first_host or host_ns
        last_host = host_ns
        try:
            samples = decode_batch(blob[HEADER.size:HEADER.size + length])
        except Exception:
            parse_errors += 1
            continue
        for sensor_id, ts, x, y, z in samples:
            counts[sensor_id] += 1
            first_ts.setdefault(sensor_id, ts)
            last_ts[sensor_id] = ts
            if sensor_id == SENSOR_GYRO:
                last_gyro = (ts, x, y, z, host_ns)

    if batches == 0:
        print("  NO IMU PACKETS RECEIVED.")
        print()
        print("  This is NOT evidence that the gyro is broken — it is evidence that nothing is")
        print("  streaming. Check, in order:")
        print("    1. adb devices                      — is the phone attached?")
        print("    2. Start capture IN THE APP         — the sensor port binds with the session")
        print("    3. adb forward tcp:9100 tcp:9000")
        print("    4. phone_bridge_process.py running, publishing on :5560")
        return 1

    span_s = max(1e-9, (last_host - first_host) / 1e9)
    print(f"  IMU BATCHES RECEIVED : {batches}   over {span_s:.1f} s")
    print(f"  PARSE ERRORS         : {parse_errors}")
    print()
    print(f"  {'sensor':<18}{'samples':>10}{'rate Hz':>10}{'span (s)':>12}")
    print("  " + "-" * 50)
    for sid in sorted(counts):
        name = SENSOR_NAMES.get(sid, f"id{sid}")
        device_span = (last_ts[sid] - first_ts[sid]) / 1e9 if sid in first_ts else 0.0
        print(f"  {name:<18}{counts[sid]:>10}{counts[sid] / span_s:>10.1f}{device_span:>12.2f}")
    print()

    print("=" * 74)
    if counts.get(SENSOR_GYRO, 0) == 0:
        print("  VERDICT: GYROSCOPE NOT ARRIVING.")
        print("  The IMU lane is alive but carries no sensor_id=0 samples. Either the phone did")
        print("  not register TYPE_GYROSCOPE (no such sensor, or permission/registration failed),")
        print("  or gyroHz is configured to zero. Check logcat for 'sensor capture' on the device.")
        return 1

    ts, x, y, z, host_ns = last_gyro
    age_ms = (time.monotonic_ns() - host_ns) / 1e6
    print("  VERDICT: GYROSCOPE IS ARRIVING.")
    print(f"    samples      : {counts[SENSOR_GYRO]}")
    print(f"    rate         : {counts[SENSOR_GYRO] / span_s:.1f} Hz")
    print(f"    last sample  : x={x:+.4f}  y={y:+.4f}  z={z:+.4f} rad/s")
    print(f"    device stamp : {ts} ns")
    print(f"    age at exit  : {age_ms:.1f} ms")
    print()
    print("  NOTE — this proves TRANSMISSION AND DECODE ONLY.")
    print("  Nothing in navigation, safety, TTC or threat evaluation consumes the gyroscope.")
    print("  The engine reports `used_by_navigation: false`, and that is accurate.")
    print("=" * 74)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
