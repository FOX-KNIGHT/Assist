"""fake_gps_publisher.py — a synthetic phone, for testing the map without a handset.

Why this rather than a stub in the app
--------------------------------------
The obvious shortcut is to hard-code a coordinate in the admin app and look at it. That tests
the map widget and nothing else. This publishes real PROTOCOL.md type-2 GPS packets onto the same
ZMQ endpoint (:5560) the real bridge uses, so the whole chain is exercised end to end —
`PhoneBridgeSource.ingest_gps` -> `gps_telemetry()` -> `rust_heartbeat_loop`'s `gps` object ->
`/ws/telemetry` -> the app. A bug anywhere in that path still shows up, which is the entire point
of testing with it.

It also does something a recording cannot: it MOVES. A stationary fix cannot demonstrate the
follow camera, the breadcrumb trail, or fix-age recovery, and the recorded walk.bin carries only
~17 fixes across nine minutes — too sparse to watch.

Usage
-----
    python tools/fake_gps_publisher.py                     # walks a loop, 1 fix/s
    python tools/fake_gps_publisher.py --lat 20.25 --lon 85.80 --interval 0.5
    python tools/fake_gps_publisher.py --static            # one place, for testing staleness

Stop the real bridge first: both bind :5560 and the second one to start will refuse.

NOT a substitute for testing with the handset. It emits perfect fixes at a perfect cadence, which
is the one thing a real phone GNSS never does — no dropouts, no accuracy excursions, no gaps
while the user walks under a roof.
"""

import argparse
import math
import struct
import sys
import time

import zmq

# PROTOCOL.md packet framing and the type-2 payload, matching vision_source.py:492-503 exactly.
# Duplicated deliberately rather than imported: this tool must be able to produce a packet the
# decoder REJECTS when testing error handling, which it could not do if it shared the definition.
PACKET_HEADER = struct.Struct("<BQI")
GPS = struct.Struct("<dddfff")  # lat, lon, alt (f64) + accuracy, bearing, speed (f32)
GPS_TYPE = 2
DEVSTATE = struct.Struct("<BBf")
DEVSTATE_TYPE = 5


def packet(ptype: int, payload: bytes, timestamp_ns: int) -> bytes:
    return PACKET_HEADER.pack(ptype, timestamp_ns, len(payload)) + payload


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--endpoint", default="tcp://127.0.0.1:5560")
    ap.add_argument("--lat", type=float, default=20.2503042,
                    help="start latitude (default: the ITER campus fix from walk.bin)")
    ap.add_argument("--lon", type=float, default=85.8000942)
    ap.add_argument("--interval", type=float, default=1.0, help="seconds between fixes")
    ap.add_argument("--accuracy", type=float, default=8.0,
                    help="reported accuracy in metres. The recorded indoor fix was 100 m; 8 is "
                         "a realistic outdoor value and keeps the circle readable.")
    ap.add_argument("--speed", type=float, default=1.4, help="walking pace, m/s")
    ap.add_argument("--radius", type=float, default=60.0,
                    help="radius of the loop walked, metres")
    ap.add_argument("--static", action="store_true",
                    help="do not move — for testing fix-age staleness and the dimming marker")
    ap.add_argument("--no-bearing", action="store_true",
                    help="omit bearing and speed (NaN), as an indoor fix often does, to check "
                         "the app renders 'n/r' rather than zero")
    args = ap.parse_args()

    ctx = zmq.Context.instance()
    sock = ctx.socket(zmq.PUB)
    sock.setsockopt(zmq.SNDHWM, 200)
    try:
        sock.bind(args.endpoint)
    except zmq.ZMQError as e:
        print(f"[fake-gps] Could not bind {args.endpoint}: {e}\n"
              f"[fake-gps] The real phone bridge is probably running. Stop it first — both "
              f"publish on this endpoint.", file=sys.stderr)
        return 1

    print(f"[fake-gps] Publishing on {args.endpoint}. "
          f"{'Stationary' if args.static else f'Walking a {args.radius:.0f} m loop'} "
          f"at {args.lat:.6f}, {args.lon:.6f}, one fix every {args.interval:g}s.")
    print("[fake-gps] Ctrl-C to stop.")

    # Metres -> degrees. Longitude is divided by cos(lat) because a degree of longitude shrinks
    # with latitude; without it the "loop" is an ellipse and the reported speed will not match
    # the distance actually covered.
    m_per_deg_lat = 111_320.0
    m_per_deg_lon = 111_320.0 * max(1e-6, math.cos(math.radians(args.lat)))

    # Angular rate that makes the walk match --speed around a circle of --radius.
    omega = args.speed / max(1.0, args.radius)

    t0 = time.time()
    sent = 0
    try:
        while True:
            elapsed = time.time() - t0
            if args.static:
                lat, lon, bearing = args.lat, args.lon, 0.0
            else:
                theta = omega * elapsed
                lat = args.lat + (args.radius * math.sin(theta)) / m_per_deg_lat
                lon = args.lon + (args.radius * math.cos(theta)) / m_per_deg_lon
                # Heading is the tangent to the circle, converted to a compass bearing.
                bearing = (math.degrees(theta) + 180.0) % 360.0

            nan = float("nan")
            payload = GPS.pack(
                lat, lon, 45.0,
                args.accuracy,
                nan if args.no_bearing else bearing,
                nan if (args.no_bearing or args.static) else args.speed,
            )
            now_ns = time.monotonic_ns()
            sock.send_multipart([b"gps", packet(GPS_TYPE, payload, now_ns)])

            # A device-state packet every few fixes keeps the battery/thermal tiles alive, so the
            # panel does not look half-dead while the location half works.
            if sent % 5 == 0:
                state = DEVSTATE.pack(84, 0, 31.5)  # battery %, thermal status, battery temp
                sock.send_multipart([b"devstate", packet(DEVSTATE_TYPE, state, now_ns)])

            sent += 1
            if sent % 10 == 0:
                print(f"[fake-gps] {sent} fixes  lat={lat:.6f} lon={lon:.6f} "
                      f"bearing={bearing:.0f}", flush=True)
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print(f"\n[fake-gps] Stopped after {sent} fixes.")
    finally:
        sock.close(linger=0)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
