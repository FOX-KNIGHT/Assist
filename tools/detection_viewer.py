"""detection_viewer.py — live bounding boxes on the laptop screen, from the phone's camera.

What this is for
----------------
Until now the only way to know what the detector was seeing was to read spoken output or scrape
telemetry. That makes two very different failures look identical: "the detector found nothing"
and "the detector found something and the reasoning above it discarded it". This draws what the
detector actually produced, so you can point the phone at a chair and see whether a box appears.

Like `phone_viewer.py`, this is DELIBERATELY INDEPENDENT OF THE ORCHESTRATOR. It subscribes to
the bridge's ZMQ PUB (:5560) and runs its own `GpuVisionEngine`. It imports no FastAPI app, holds
no orchestrator state, and keeps working while the orchestrator is down or being restarted —
which is exactly when you want to know whether the camera and the detector are healthy.

Running it alongside the orchestrator means two processes each running YOLO on the same frames.
On the RTX 3050 that is ~10 ms of GPU each and they coexist, but if you are measuring the
orchestrator's frame budget, close this first — see `--no-detect` for a boxes-free feed.

Overlays
--------
  * one box per detection, coloured by `hazard_level` (the C++ ThreatLevel scale, LOW..CRITICAL);
  * label, confidence, and the monocular distance in metres;
  * a bang (!) next to any distance derived from the FALLBACK focal length rather than the
    phone's real intrinsics — those distances are systematically wrong and must not be read as
    measurements (see gpu_detector's DEPTH-01);
  * frame age, using the same green/amber/red thresholds phone_viewer uses (120/200 ms), because
    a box drawn on a 2-second-old frame is a picture of where things WERE;
  * detector time and the live FPS this viewer is achieving.

Usage
-----
    python tools/detection_viewer.py
    python tools/detection_viewer.py --conf 0.35        # catch more near/partial objects
    python tools/detection_viewer.py --replay walk.bin  # no phone needed
    python tools/detection_viewer.py --no-detect        # plain feed, zero GPU cost

Press q or Esc to quit.
"""

import argparse
import os
import queue
import sys
import threading
import time

# The engine and the source both live in python_engine/.
_HERE = os.path.dirname(os.path.abspath(__file__))
_ENGINE = os.path.join(os.path.dirname(_HERE), "services", "orchestrator")
if _ENGINE not in sys.path:
    sys.path.insert(0, _ENGINE)

import cv2                                    # noqa: E402
import numpy as np                            # noqa: E402

from vision_source import PhoneBridgeSource   # noqa: E402
from gpu_detector import (                    # noqa: E402
    HAZARD_COLOURS, HAZARD_NAMES, draw_detections)

# UX-06: the colour tables and `draw_detections` now live in gpu_detector and are imported
# above. They were duplicated here first, which is one edit away from the viewer and the
# dashboard overlay disagreeing about what "amber" means — the exact confusion this tool exists
# to remove.


def age_colour(age_ms: float):
    """phone_viewer.py's thresholds, kept identical on purpose so the two tools agree about when
    a frame is too old to trust."""
    if age_ms < 120:
        return (0, 255, 0)
    if age_ms < 200:
        return (0, 200, 255)
    return (0, 0, 255)


def draw_hud(canvas, age_ms, n_det, infer_ms, fps, drops, backend, real_intrinsics) -> None:
    h, w = canvas.shape[:2]
    cv2.rectangle(canvas, (0, 0), (w, 46), (0, 0, 0), -1)
    cv2.putText(canvas, f"age {age_ms:6.0f} ms", (8, 18),
                cv2.FONT_HERSHEY_SIMPLEX, 0.5, age_colour(age_ms), 1, cv2.LINE_AA)
    cv2.putText(canvas, f"{n_det} det   infer {infer_ms:4.1f} ms   {fps:4.1f} fps   drops {drops}",
                (150, 18), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (220, 220, 220), 1, cv2.LINE_AA)
    intr_txt = "intrinsics: REAL" if real_intrinsics else "intrinsics: FALLBACK - distances suspect"
    cv2.putText(canvas, f"{backend}   {intr_txt}", (8, 36),
                cv2.FONT_HERSHEY_SIMPLEX, 0.45,
                (0, 255, 0) if real_intrinsics else (0, 165, 255), 1, cv2.LINE_AA)


def subscriber_loop(source, slot: "queue.Queue", stop: threading.Event) -> None:
    """Newest-frame-only handoff, same shape as phone_viewer's.

    A 1-slot queue that the producer drains before putting means the viewer always draws the
    freshest frame and never accumulates a backlog. Drawing a queue would defeat the entire point
    of a latency-visualising tool.
    """
    while not stop.is_set():
        source.poll_streams()
        frame = source.read()
        if frame is None:
            time.sleep(0.002)
            continue
        try:
            slot.get_nowait()
        except queue.Empty:
            pass
        try:
            slot.put_nowait(frame)
        except queue.Full:
            pass


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--endpoint", default=os.environ.get("PHONE_BRIDGE_ENDPOINT",
                                                             "tcp://127.0.0.1:5560"))
    parser.add_argument("--conf", type=float, default=None,
                        help="confidence threshold; lower (e.g. 0.35) surfaces near/partial "
                             "objects the 0.50 default drops")
    parser.add_argument("--no-detect", action="store_true",
                        help="plain feed with no detector — use when measuring the orchestrator")
    parser.add_argument("--timeout", type=float, default=0.0,
                        help="exit after N seconds (0 = run until quit)")
    parser.add_argument("--replay", metavar="WALK.BIN",
                        help="replay a recording instead of needing a phone. Starts "
                             "bridges/phone_bridge_process.py --replay for you and publishes to "
                             "the same endpoint, so the viewer path is identical to live.")
    args = parser.parse_args()

    engine = None
    if not args.no_detect:
        try:
            from gpu_detector import GpuVisionEngine
            import gpu_detector
            from model_paths import YOLO_ONNX
            if args.conf is not None:
                gpu_detector.YOLO_CONFIDENCE_THRESHOLD = args.conf
                print(f"[viewer] confidence threshold {args.conf}")
            engine = GpuVisionEngine(YOLO_ONNX)
        except Exception as e:
            print(f"[viewer] detector unavailable ({type(e).__name__}: {e}); "
                  f"showing the plain feed.")

    replay_proc = None
    if args.replay:
        import subprocess
        bridge = os.path.join(_ENGINE, "bridges", "phone_bridge_process.py")
        # Same interpreter this viewer is running under, so the replay cannot pick up a different
        # environment than the one being debugged.
        replay_proc = subprocess.Popen(
            [sys.executable, "-u", bridge, "--replay", args.replay, "--realtime"],
            stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
        print(f"[viewer] replaying {args.replay} (pid {replay_proc.pid})")
        time.sleep(2.0)          # let it bind and publish the session header

    source = PhoneBridgeSource(endpoint=args.endpoint)
    source.start()

    slot: "queue.Queue" = queue.Queue(maxsize=1)
    stop = threading.Event()
    worker = threading.Thread(target=subscriber_loop, args=(source, slot, stop), daemon=True)
    worker.start()

    started = time.time()
    shown = 0
    fps = 0.0
    last_t = time.time()
    print("[viewer] running — press q or Esc to quit")
    try:
        while True:
            if args.timeout and time.time() - started > args.timeout:
                break
            try:
                frame = slot.get(timeout=1.0)
            except queue.Empty:
                continue

            image = cv2.imdecode(np.frombuffer(frame.jpeg, np.uint8), cv2.IMREAD_COLOR)
            if image is None:
                continue

            detections = []
            infer_ms = 0.0
            if engine is not None:
                detections, _ = engine.process_frame(frame.jpeg, 0.033)
                infer_ms = engine.last_inference_ms

            draw_detections(image, detections)
            now = time.time()
            dt = now - last_t
            last_t = now
            if dt > 0:
                # Light smoothing: a raw 1/dt on a 30 fps feed is unreadable noise.
                fps = 0.9 * fps + 0.1 * (1.0 / dt) if fps else 1.0 / dt
            draw_hud(image, frame.age_s() * 1000.0, len(detections), infer_ms, fps,
                     getattr(source, "drop_counter", 0),
                     ("CUDA" if getattr(engine, "on_gpu", False) else
                      ("CPU" if engine is not None else "no detector")),
                     bool(getattr(engine, "intrinsics_are_real", False)))

            cv2.imshow("BLIND - detections", image)
            shown += 1
            key = cv2.waitKey(1) & 0xFF
            if key in (ord("q"), 27):
                break
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        worker.join(timeout=2.0)
        source.stop()
        cv2.destroyAllWindows()
        if replay_proc is not None:
            replay_proc.terminate()
            try:
                replay_proc.wait(timeout=5)
            except Exception:
                replay_proc.kill()

    print(f"[viewer] {shown} frames shown")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
