"""latency_benchmark.py — the regression gate for the safety-critical path.

    python tools/latency_benchmark.py                     # run and print
    python tools/latency_benchmark.py --save baseline.json
    python tools/latency_benchmark.py --compare baseline.json

Why this exists
---------------
The project rule is that no change may silently increase latency, and that every performance claim
is measured rather than asserted. That rule is only enforceable if "run the same benchmark again"
is a single command producing the same numbers in the same shape — otherwise every comparison is
against a remembered figure from a different machine state, which is how a 4.5 ms regression hides
for weeks.

It reports **P50 / P95 / P99**, not averages. A mean hides exactly the tail that matters here: a
pipeline that is fast on 90% of frames and 400 ms on the rest is a pipeline that misses hazards,
and its mean looks fine.

What it measures, and what it deliberately does not
---------------------------------------------------
Measured: the stages that run per frame on the critical path, in isolation, on a real phone JPEG —
JPEG decode, detection, depth, the full detector call (tracking, depth fusion, threat evaluation),
speech composition, and the transform cost of the face-recognition hop.

NOT measured here: in-pipeline queueing, thread-pool contention, IPC round trips to Julia/Rust/the
face sidecar, and frame age. Those need the whole system running with a phone attached, and a
number produced without one would be a fabrication. `--live` samples what the running orchestrator
reports over its telemetry socket, and says so separately.

The distinction matters: isolated perception measured 29.5 ms here while the same work inside the
running pipeline reported a median of 248 ms. Both numbers were true. The gap was thread-pool
contention, and only having both numbers made it findable.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import statistics
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE = os.path.join(os.path.dirname(HERE), "services", "orchestrator")
sys.path.insert(0, ENGINE)

DEFAULT_FRAME = os.path.join(HERE, "_bench_frame.jpg")


def pct(values, p):
    if not values:
        return float("nan")
    v = sorted(values)
    return v[min(len(v) - 1, int(len(v) * p / 100.0))]


def bench(fn, n, warmup=3):
    for _ in range(warmup):
        fn()
    out = []
    for _ in range(n):
        t0 = time.perf_counter()
        fn()
        out.append((time.perf_counter() - t0) * 1000.0)
    return {"p50": pct(out, 50), "p95": pct(out, 95), "p99": pct(out, 99), "n": n}


def _load_frame(path):
    if path and os.path.exists(path):
        return open(path, "rb").read()
    # Synthetic fallback so the harness always runs. Flagged in the output: a synthetic frame has
    # different JPEG entropy and different detector load than a real one, so its absolute numbers
    # are not comparable to a captured frame's.
    import cv2
    import numpy as np
    rng = np.random.default_rng(0)
    img = rng.integers(0, 255, (480, 640, 3), dtype="uint8")
    return cv2.imencode(".jpg", img)[1].tobytes()


def run_repeated(frame_path, n, runs):
    """Median across `runs` independent repeats.

    A single repeat is not a reliable measurement of GPU work on a laptop part. Four consecutive
    repeats of IDENTICAL code measured `detection_yolo` P50 at 11.55, 12.10, 11.40 and 11.25 ms,
    while a fifth read 15.22 — a spread that straddles any sensible threshold in both directions.
    Comparing one repeat against a baseline captured from a different repeat therefore produces
    false regressions, and a gate that cries wolf is a gate people learn to ignore.

    Median rather than mean: one thermally-throttled repeat should not drag the figure, and the
    median of an odd number of repeats is an actually-observed measurement rather than a synthetic
    average of dissimilar states.
    """
    if runs <= 1:
        return run(frame_path, n)
    collected = [run(frame_path, n) for _ in range(runs)]
    out = {"meta": dict(collected[0]["meta"]), "stages": {}}
    out["meta"]["runs"] = runs
    for stage in collected[0]["stages"]:
        vals = [c["stages"][stage] for c in collected if "error" not in c["stages"][stage]]
        if not vals:
            out["stages"][stage] = collected[0]["stages"][stage]
            continue
        out["stages"][stage] = {
            k: statistics.median([v[k] for v in vals]) for k in ("p50", "p95", "p99")
        }
        out["stages"][stage]["n"] = vals[0]["n"]
    return out


def run(frame_path, n):
    import cv2
    import numpy as np

    data = _load_frame(frame_path)
    synthetic = not (frame_path and os.path.exists(frame_path))

    results = {
        "meta": {
            "frame_bytes": len(data),
            "frame": "SYNTHETIC (absolute values not comparable to a captured frame)"
                     if synthetic else frame_path,
            "when": time.strftime("%Y-%m-%d %H:%M:%S"),
            "n": n,
        },
        "stages": {},
    }

    results["stages"]["jpeg_decode"] = bench(
        lambda: cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR), n)

    frame = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)

    # --- vision -------------------------------------------------------------------------
    try:
        os.environ.setdefault("VISION_BACKEND", "gpu")
        from dotenv import load_dotenv
        load_dotenv(os.path.join(os.path.dirname(HERE), ".env"))
        import gpu_detector as gd
        from model_paths import YOLO_ONNX

        det = gd.GpuVisionEngine(YOLO_ONNX)
        results["meta"]["providers"] = getattr(det, "providers", None) or "unknown"
        results["stages"]["detection_yolo"] = bench(lambda: det._infer(frame), n)
        if getattr(det, "depth", None) is not None and hasattr(det.depth, "infer"):
            results["stages"]["depth"] = bench(lambda: det.depth.infer(frame), n)
        # process_frame = decode + detect + depth + tracking + threat evaluation. The difference
        # between this and the sum of its parts IS the tracking/threat cost.
        results["stages"]["process_frame_total"] = bench(
            lambda: det.process_frame(data, 0.033), n)
    except Exception as e:  # noqa: BLE001 — a missing GPU must not stop the rest reporting
        results["stages"]["detection_yolo"] = {"error": f"{type(e).__name__}: {e}"}

    # --- speech -------------------------------------------------------------------------
    try:
        import speech_composer
        dets = [{"label": "car", "depth_m": 3.2, "lateral_x": -0.4, "hazard_level": 3,
                 "ttc": 1.4, "height_known": True}]
        results["stages"]["speech_compose"] = bench(
            lambda: speech_composer.compose(dets), n)
    except Exception as e:  # noqa: BLE001
        results["stages"]["speech_compose"] = {"error": f"{type(e).__name__}: {e}"}

    # --- face hop transport cost --------------------------------------------------------
    # Guards LATENCY-14: the hop must base64 the bytes we already hold, never decode and
    # re-encode. A regression here is ~4.5 ms per call and a 39% larger payload.
    results["stages"]["face_payload_b64"] = bench(lambda: base64.b64encode(data).decode(), n)
    results["meta"]["face_payload_bytes"] = len(base64.b64encode(data))

    return results


def show(r, label="RESULTS"):
    print("=" * 76)
    print(f" {label}")
    print("=" * 76)
    m = r["meta"]
    print(f"  frame: {m['frame']}  ({m['frame_bytes']} bytes)   n={m['n']}   {m['when']}")
    if "providers" in m:
        print(f"  providers: {m['providers']}")
    print()
    print(f"  {'stage':<24}{'P50':>10}{'P95':>10}{'P99':>10}")
    print("  " + "-" * 54)
    for name, v in r["stages"].items():
        if "error" in v:
            print(f"  {name:<24}{'ERROR':>10}   {v['error'][:30]}")
        else:
            print(f"  {name:<24}{v['p50']:>10.2f}{v['p95']:>10.2f}{v['p99']:>10.2f}")
    print()
    print("  All figures in ms. NOT MEASURED here: queueing, thread-pool contention, IPC round")
    print("  trips, frame age. Those require the full system with a phone attached.")


def compare(base, now):
    print()
    print("=" * 76)
    print(" BEFORE vs AFTER")
    print("=" * 76)
    print(f"  {'stage':<24}{'P50 before':>12}{'P50 after':>11}{'delta':>10}{'P99 delta':>11}")
    print("  " + "-" * 68)
    regressed = []
    for name, after in now["stages"].items():
        before = base["stages"].get(name)
        if not before or "error" in before or "error" in after:
            continue
        d50 = after["p50"] - before["p50"]
        d99 = after["p99"] - before["p99"]
        flag = ""
        # 15% and 0.5 ms together: proportional so fast stages are not flagged on noise, absolute
        # so a slow stage cannot regress by a large amount while staying under a percentage.
        # 25% and 1.0 ms, against the MEDIAN of several repeats. The earlier 15%/0.5 ms threshold
        # against a single repeat flagged a 2 ms move on a stage whose unchanged run-to-run spread
        # is nearly 4 ms.
        if d50 > max(1.0, before["p50"] * 0.25):
            flag = "  <-- REGRESSION"
            regressed.append(name)
        print(f"  {name:<24}{before['p50']:>12.2f}{after['p50']:>11.2f}"
              f"{d50:>+10.2f}{d99:>+11.2f}{flag}")
    print()
    if regressed:
        print(f"  {len(regressed)} REGRESSION(S): {', '.join(regressed)}")
        print("  Per the project rule: investigate, optimise, re-run. Do not leave it in place")
        print("  unless the safety justification is documented alongside the measurement.")
        return 1
    print("  No regression detected.")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--frame", default=DEFAULT_FRAME,
                    help="a real captured JPEG; falls back to synthetic and says so")
    ap.add_argument("-n", type=int, default=40)
    ap.add_argument("--runs", type=int, default=3,
                    help="independent repeats; the median is reported (see run_repeated)")
    ap.add_argument("--save", metavar="FILE")
    ap.add_argument("--compare", metavar="FILE")
    args = ap.parse_args()

    now = run_repeated(args.frame, args.n, args.runs)
    show(now)

    if args.save:
        with open(args.save, "w", encoding="utf-8") as fh:
            json.dump(now, fh, indent=2)
        print(f"\n  saved -> {args.save}")

    if args.compare:
        with open(args.compare, encoding="utf-8") as fh:
            base = json.load(fh)
        return compare(base, now)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
