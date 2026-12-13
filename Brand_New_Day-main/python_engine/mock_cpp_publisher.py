"""Development stand-in for the C++ vision core's ZMQ PUSH feed on :5554.

BUG-26 context: this publisher previously emitted detection dicts with no "type" field and no
kinematic history. main.py's zmq_hub_loop gated its Rust heartbeat on `type == "telemetry"`, so
the governance daemon never received a single data point during development — every demo ran with
Rust asleep on its constructor defaults. It also emitted `velocity` as a bare positive scalar,
which does not match the C++ contract (a 3-tuple whose Z component is negative when closing).

This version emits the real contract so that Rust's SOS/throttle path, Julia's TTC path and the
sanity vetter are all genuinely exercised without a Windows/OpenCV build.
"""

import argparse
import json
import random
import time

import zmq

HAZARDS = [
    # label, semantic mass (kg) as C++ KinematicsEngine::EstimateDynamicMass would report
    ("car", 1500.0),
    ("bus", 5000.0),
    ("truck", 3000.0),
    ("motorcycle", 200.0),
    ("person", 75.0),
    ("Negative Obstacle (Drop-off)", 0.0),
    ("Overhang Hazard (Head-Level)", 0.0),
]


def main():
    parser = argparse.ArgumentParser(description="Mock C++ vision publisher")
    parser.add_argument("--interval", type=float, default=2.0, help="Seconds between frames")
    parser.add_argument("--degrade", action="store_true",
                        help="Emit collapsing AI confidence to exercise the Rust SOS path")
    parser.add_argument("--hallucinate", action="store_true",
                        help="Emit a teleporting object to exercise sanity::vet_yolo_inference")
    args = parser.parse_args()

    context = zmq.Context()
    push_socket = context.socket(zmq.PUSH)
    push_socket.connect("tcp://127.0.0.1:5554")

    print("[Mock C++] Vision publisher connected on :5554. Sending telemetry frames...")

    prev_depth = 30.0
    confidence = 0.95

    try:
        while True:
            label, mass = random.choice(HAZARDS)

            # Depth shrinks as the object approaches; velocityZ is therefore negative,
            # matching KinematicsEngine's convention.
            curr_depth = max(1.0, prev_depth - random.uniform(0.5, 3.0))
            dt = args.interval
            velocity_z = (curr_depth - prev_depth) / dt
            ttc = curr_depth / abs(velocity_z) if velocity_z < -0.15 else 99.9

            if args.degrade:
                confidence = max(0.05, confidence - 0.05)
            else:
                confidence = random.uniform(0.75, 0.99)

            data = {
                "type": "telemetry",
                "label": label,
                "x": random.randint(0, 640),
                "y": random.randint(0, 480),
                "width": random.randint(50, 200),
                "height": random.randint(50, 200),
                "mass": mass,
                "velocity": [random.uniform(-1, 1), 0.0, velocity_z],
                "depth_m": round(curr_depth, 2),
                "time_to_collision": round(ttc, 2),
                "hazard_level": 4 if ttc < 2.5 else 1,
                "confidence": round(confidence, 3),
                "fps": random.randint(24, 32),
                "latency": random.randint(12, 45),
                "prev_pos_m": round(prev_depth, 2),
                "curr_pos_m": round(curr_depth, 2),
                "dt_s": dt,
            }

            if args.hallucinate and random.random() < 0.25:
                # 500 m in one frame — sanity::vet_yolo_inference must veto this.
                data["curr_pos_m"] = round(prev_depth + 500.0, 2)

            if "Negative Obstacle" in label:
                data["hazard_type"] = "Negative Obstacle"

            print(f"[Mock C++] {label} @ {curr_depth:.1f}m  TTC={ttc:.1f}s  conf={confidence:.2f}")
            push_socket.send_json(data)

            prev_depth = curr_depth if curr_depth > 2.0 else 30.0
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print("[Mock C++] Stopping publisher.")
    finally:
        push_socket.close()
        context.term()


if __name__ == "__main__":
    main()
