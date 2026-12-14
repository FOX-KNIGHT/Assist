"""clock_domain_probe.py — is the phone's frame age real, or a clock artefact? (LATENCY-13)

Run this with the phone capturing and `phone_bridge_process.py` running:

    python tools/clock_domain_probe.py            # 20 s sample
    python tools/clock_domain_probe.py --seconds 60

Why this exists
---------------
Frame age — how old the picture is that a warning was computed from — is the single most important
number in this system, because a correct warning about a four-second-old scene is a wrong warning.
It is computed as:

    age = host_now - (device_capture_ns + clock_offset_ns)

and `clock_offset_ns` is ESTIMATED, in `vision_source.DeviceClock`, as the running MINIMUM of
`host_arrival - device_stamp` over every packet that arrives. Taking the minimum is the right idea
(the sample with the least transport delay is the least contaminated estimate of the true offset),
and it is the standard NTP trick. It has two properties worth probing:

  1. **It only ever decreases.** Nothing re-bases it. If the true offset rises over a session — two
     unsynchronised crystals, or a device clock that stops advancing while the phone dozes — the
     estimate stays at the earliest, smallest value it ever saw, and every subsequent frame is
     reported as OLDER than it is, by a margin that grows.
  2. **It is fed from every packet type at once.** `DeviceClock.observe()` is called for frames and
     for imu / gps / baro / audio / devstate / framemeta alike. That is correct only if every one
     of those is stamped from the SAME clock on the phone. If a single stream is stamped from a
     different base — a GNSS fix carrying UTC epoch rather than the boot-elapsed clock is the
     classic case — then its offset is wildly smaller than the others, the running minimum locks
     onto it permanently, and every frame age computed afterwards is wrong.

A measured session showed frame age climbing 246 ms -> 2.5 s -> 4.2 s -> 6.8 s while the compute
cost stayed flat near 250 ms. That shape — monotonic growth, unrelated to load — is what both
properties above predict and what a genuine processing backlog does not. This tool separates them
by measuring the offset PER TOPIC instead of collapsing them into one minimum.

What the output means
---------------------
* All topics within a few milliseconds of each other -> one clock domain. The estimator is sound,
  and a large frame age is a real backlog to be chased elsewhere.
* One topic sitting far from the others -> that stream is in a different clock domain, it is
  poisoning the shared minimum, and it must be excluded from `DeviceClock.observe()`.
* The per-topic offset DRIFTING steadily over the sample -> the clocks are diverging and the
  never-re-based minimum is the fault; the estimator needs a windowed minimum.

This measures; it does not fix. Which fix is correct depends on which of the three it shows, and
guessing between them is how the previous hypothesis about this got written into a design document
before it had been tested.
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
    sys.exit("pyzmq is required: run this inside python_engine's venv.")

DEFAULT_ENDPOINT = "tcp://127.0.0.1:5560"
HEADER = struct.Struct("<BQI")
TOPICS = {
    0: "frame", 1: "imu", 2: "gps", 3: "baro",
    4: "audio", 5: "devstate", 6: "header", 7: "framemeta",
}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    ap.add_argument("--seconds", type=float, default=20.0)
    args = ap.parse_args()

    ctx = zmq.Context.instance()
    sub = ctx.socket(zmq.SUB)
    sub.setsockopt(zmq.RCVHWM, 5000)
    sub.setsockopt(zmq.SUBSCRIBE, b"")          # every topic
    sub.connect(args.endpoint)
    poller = zmq.Poller()
    poller.register(sub, zmq.POLLIN)

    print("=" * 78)
    print(" CLOCK DOMAIN PROBE — per-topic device-to-host offset")
    print("=" * 78)
    print(f"  endpoint {args.endpoint}   sampling {args.seconds:.0f} s")
    print("  (start capture in the phone app and run phone_bridge_process.py first)")
    print()

    # offsets[topic] = list of (host_ns, offset_ns)
    offsets: dict[str, list[tuple[int, int]]] = defaultdict(list)
    deadline = time.time() + args.seconds
    while time.time() < deadline:
        if not poller.poll(250):
            continue
        parts = sub.recv_multipart()
        if len(parts) < 2:
            continue
        host_ns = time.monotonic_ns()
        blob = parts[1]
        if len(blob) < HEADER.size:
            continue
        ptype, device_ns, _length = HEADER.unpack_from(blob, 0)
        if device_ns <= 0:
            continue
        name = TOPICS.get(ptype, f"type{ptype}")
        offsets[name].append((host_ns, host_ns - device_ns))

    if not offsets:
        print("  NO PACKETS. The bridge is not publishing — start capture in the phone app,")
        print("  check `adb forward tcp:9100 tcp:9000`, and confirm phone_bridge_process is up.")
        return 1

    print(f"  {'topic':<11}{'n':>7}{'min offset (s)':>18}{'spread (ms)':>14}{'drift (ms)':>13}")
    print("  " + "-" * 61)

    mins: dict[str, float] = {}
    for name in sorted(offsets, key=lambda k: -len(offsets[k])):
        samples = offsets[name]
        vals = [o for _h, o in samples]
        lo, hi = min(vals), max(vals)
        mins[name] = lo / 1e9
        # Drift: how much the running minimum moved between the first and second half of the
        # sample. A steadily diverging clock shows up here and nowhere else.
        half = len(samples) // 2 or 1
        first_min = min(o for _h, o in samples[:half])
        second_min = min(o for _h, o in samples[half:]) if len(samples) > half else first_min
        print(f"  {name:<11}{len(vals):>7}{lo / 1e9:>18.3f}"
              f"{(hi - lo) / 1e6:>14.1f}{(second_min - first_min) / 1e6:>13.1f}")

    print()
    if "frame" not in mins:
        print("  No frames seen — cannot assess the frame clock.")
        return 1

    frame_min = mins["frame"]
    others = {k: v for k, v in mins.items() if k not in ("frame", "header")}
    print("=" * 78)
    if others:
        worst_name = min(others, key=lambda k: others[k])
        worst = others[worst_name]
        skew_s = frame_min - worst
        print(f"  frame offset      {frame_min:.3f} s")
        print(f"  lowest other      {worst:.3f} s   ({worst_name})")
        print(f"  skew              {skew_s:.3f} s")
        print()
        if abs(skew_s) > 0.25:
            print("  VERDICT: MIXED CLOCK DOMAINS.")
            print(f"  '{worst_name}' is stamped from a different clock than frames, and because")
            print("  DeviceClock.observe() takes a MINIMUM across all topics, that stream sets the")
            print(f"  offset for everything. Every frame age is inflated by ~{abs(skew_s):.2f} s as a")
            print(f"  result. Fix: exclude '{worst_name}' from the clock estimate, the way the")
            print("  session header already is.")
        else:
            print("  VERDICT: ONE CLOCK DOMAIN — the estimator is being fed consistently.")
            print("  A large frame age is therefore a REAL backlog, not a clock artefact.")
            print("  Look next at phone-side queueing before transmission (the bridge reports")
            print("  dropped=0, meaning it received everything the phone sent, in order).")
    print("=" * 78)
    print()
    print("  Note on drift: a large positive value in the drift column means the offset grew")
    print("  during the sample. DeviceClock never re-bases its minimum, so a drifting clock makes")
    print("  reported ages grow without bound even when nothing is queueing.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
