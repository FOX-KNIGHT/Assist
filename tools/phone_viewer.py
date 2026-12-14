"""phone_viewer.py — standalone debug viewer for the Android phone bridge (ZMQ PUB :5560).

DELIBERATELY INDEPENDENT OF THE ORCHESTRATOR. It imports nothing from `python_engine` except the
frame decoder, holds no reference to the FastAPI app, and survives an orchestrator restart. That
independence is the point: this is the tool you reach for when the pipeline is the thing that is
broken.

It is also the demo visual. A live feed with the frame age counting in milliseconds, running
while spatial-audio warnings fire, communicates the latency story to an audience far better than
terminal output does.

Overlays:
  * frame age in ms (now - device capture timestamp) — green under 120 ms, amber under 200 ms,
    red beyond, because beyond ~200 ms the bridge spec treats the stream as faulted;
  * a horizon indicator driven by the rotation-vector quaternion, so you can see head pose
    tracking the phone as you tilt it;
  * dropped-frame and stall counters.

Usage:
    python tools/phone_viewer.py [--endpoint tcp://127.0.0.1:5560] [--no-window]

`cv2.imshow` must run on the main thread, so the subscriber runs in a worker and hands frames
over a 1-slot queue — the viewer always draws the newest frame and never builds a backlog.
"""

from __future__ import annotations

import argparse
import math
import os
import queue
import sys
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "services", "orchestrator"))

import cv2  # noqa: E402
import numpy as np  # noqa: E402
import zmq  # noqa: E402

from vision_source import PhoneBridgeSource, now_ns  # noqa: E402

AGE_GOOD_MS = 120.0
AGE_WARN_MS = 200.0


def quaternion_to_roll_pitch(q) -> tuple:
    """(w, x, y, z) -> (roll, pitch) in degrees. Standard ZYX extraction."""
    w, x, y, z = (float(v) for v in q)
    roll = math.atan2(2.0 * (w * x + y * z), 1.0 - 2.0 * (x * x + y * y))
    sin_pitch = 2.0 * (w * y - z * x)
    sin_pitch = max(-1.0, min(1.0, sin_pitch))
    pitch = math.asin(sin_pitch)
    return math.degrees(roll), math.degrees(pitch)


def draw_horizon(canvas, roll_deg: float, pitch_deg: float) -> None:
    """Artificial-horizon line: rolls with the phone, rises and falls with pitch."""
    h, w = canvas.shape[:2]
    cx, cy = w // 2, h // 2
    cy += int((pitch_deg / 45.0) * (h / 4.0))

    length = int(w * 0.35)
    rad = math.radians(roll_deg)
    dx, dy = math.cos(rad) * length, math.sin(rad) * length
    p1 = (int(cx - dx), int(cy - dy))
    p2 = (int(cx + dx), int(cy + dy))

    cv2.line(canvas, p1, p2, (0, 220, 255), 2, cv2.LINE_AA)
    cv2.circle(canvas, (cx, cy), 4, (0, 220, 255), -1, cv2.LINE_AA)
    cv2.putText(canvas, f"roll {roll_deg:+.0f}  pitch {pitch_deg:+.0f}",
                (cx - 90, cy + 28), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 220, 255), 1, cv2.LINE_AA)


def draw_overlay(canvas, age_ms: float, seq: int, drops: int, stalled: bool, derived: bool) -> None:
    h, w = canvas.shape[:2]
    cv2.rectangle(canvas, (0, 0), (w, 76), (0, 0, 0), -1)

    if age_ms <= AGE_GOOD_MS:
        colour = (0, 220, 0)
    elif age_ms <= AGE_WARN_MS:
        colour = (0, 200, 255)
    else:
        colour = (0, 0, 255)

    cv2.putText(canvas, f"frame age {age_ms:6.1f} ms", (12, 30),
                cv2.FONT_HERSHEY_SIMPLEX, 0.8, colour, 2, cv2.LINE_AA)
    cv2.putText(canvas, f"seq {seq}   drops {drops}", (12, 58),
                cv2.FONT_HERSHEY_SIMPLEX, 0.5, (200, 200, 200), 1, cv2.LINE_AA)

    if stalled:
        cv2.putText(canvas, "STALLED (>200 ms, no packets)", (w - 380, 30),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 255), 2, cv2.LINE_AA)
    if derived:
        cv2.putText(canvas, "INTRINSICS DERIVED - distance accuracy reduced", (w - 470, 58),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 200, 255), 1, cv2.LINE_AA)


def subscriber_loop(source: PhoneBridgeSource, slot: "queue.Queue", stop: threading.Event) -> None:
    """Runs off the main thread; keeps only the newest frame so the viewer never lags behind."""
    source.start()
    while not stop.is_set():
        # Frames and everything else arrive on separate sockets. The horizon overlay is driven by
        # the rotation vector and the `derived` badge by the session header, and both live on the
        # trajectory lane — without this drain the viewer shows a live picture with a frozen
        # horizon and no intrinsics, which looks like a sensor fault rather than a missing call.
        source.poll_streams()
        frame = source.read()
        if frame is None:
            time.sleep(0.002)
            continue
        # 1-slot queue: drop the previous frame rather than queue behind it.
        try:
            slot.get_nowait()
            source.drop_counter += 1
        except queue.Empty:
            pass
        slot.put(frame)
    source.stop()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--endpoint", default=os.environ.get("PHONE_BRIDGE_ENDPOINT",
                                                             "tcp://127.0.0.1:5560"))
    parser.add_argument("--no-window", action="store_true",
                        help="Print stats instead of opening a window (headless/CI).")
    parser.add_argument("--timeout", type=float, default=0.0,
                        help="Exit after N seconds (0 = run until q/ESC).")
    args = parser.parse_args()

    source = PhoneBridgeSource(endpoint=args.endpoint)
    slot: "queue.Queue" = queue.Queue(maxsize=1)
    stop = threading.Event()
    worker = threading.Thread(target=subscriber_loop, args=(source, slot, stop),
                              name="phone-viewer-sub", daemon=True)
    worker.start()

    print(f"[phone_viewer] Subscribed to {args.endpoint}. Waiting for frames "
          f"(start the bridge with: receiver.py --publish). Press q or ESC to quit.")

    started = time.time()
    last_report = 0.0
    exit_code = 0
    try:
        while True:
            if args.timeout and (time.time() - started) > args.timeout:
                break
            try:
                frame = slot.get(timeout=0.25)
            except queue.Empty:
                if args.no_window and (time.time() - last_report) > 1.0:
                    last_report = time.time()
                    print(f"[phone_viewer] no frames yet "
                          f"(stalled={source.is_stalled}, drops={source.drop_counter})")
                if not args.no_window and (cv2.waitKey(1) & 0xFF) in (ord('q'), 27):
                    break
                continue

            age_ms = frame.age_s(now_ns()) * 1000.0
            derived = bool(frame.intrinsics and frame.intrinsics.derived)

            if args.no_window:
                if (time.time() - last_report) > 1.0:
                    last_report = time.time()
                    print(f"[phone_viewer] seq={frame.sequence} age={age_ms:.1f}ms "
                          f"drops={source.drop_counter} derived={derived}")
                continue

            image = cv2.imdecode(np.frombuffer(frame.jpeg, np.uint8), cv2.IMREAD_COLOR)
            if image is None:
                source.drop_counter += 1
                continue

            if frame.rotation_quaternion:
                roll, pitch = quaternion_to_roll_pitch(frame.rotation_quaternion)
                draw_horizon(image, roll, pitch)

            draw_overlay(image, age_ms, frame.sequence, source.drop_counter,
                         source.is_stalled, derived)
            cv2.imshow("BLIND — phone bridge", image)
            if (cv2.waitKey(1) & 0xFF) in (ord('q'), 27):
                break
    except KeyboardInterrupt:
        pass
    except Exception as e:
        print(f"[phone_viewer] fatal: {type(e).__name__}: {e}")
        exit_code = 1
    finally:
        stop.set()
        worker.join(timeout=1.0)
        if not args.no_window:
            cv2.destroyAllWindows()
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
