import time
import math
import random
import os

# Feature 16: Solid-State LiDAR Puck bridge
# Absolute 3D topographical ranging. Consumed by main.process_video_frame, which raises a hazard
# when the closest return is under 1 m. Without the physical puck this emits a simulated sweep —
# `is_connected` is set optimistically and there is no device handshake, so treat any reading on a
# machine with no puck attached as synthetic.
#
# Deep-scan fix: `is_connected` used to be set to True unconditionally by connect(), with no real
# serial handshake behind it (self.port/self.baudrate were stored but never opened). That meant
# every install without the physical puck — which per the project's own hardware roadmap is
# effectively everyone right now — got a random walk of "closest_obstacle_m" fed straight into
# main.py's real hazard pipeline (`dl_hazards.append(f"LiDAR Obstacle {d}m ahead")`), indistinguishable
# from a genuine detection, roughly every time the walk crossed under 1m. A blind user relying on
# this for real navigation would get phantom obstacle warnings sourced from nothing but
# random.uniform(). This is the same class of problem BUG-6/vision.py's DEMO_MODE flag already
# exists to prevent for VLM mock responses ("looks like a real verification but isn't — never on a
# device used by a real blind user for safety decisions"), so it gets the same gate here instead of
# a bespoke flag.
class LidarBridge:
    def __init__(self, port="/dev/ttyUSB2", baudrate=921600):
        self.port = port
        self.baudrate = baudrate
        self.is_connected = False
        self.simulated_distance = 5.0 # meters
        self.demo_mode = os.environ.get("DEMO_MODE", "false").lower() == "true"

    def connect(self):
        if not self.demo_mode:
            print(
                "[LiDAR Bridge] No real puck integration exists yet (no serial handshake is "
                "implemented) — staying disconnected rather than fabricate obstacle readings. "
                "Set DEMO_MODE=true to simulate a puck for demos (never on a device a blind user "
                "relies on for real navigation)."
            )
            self.is_connected = False
            return False
        print(f"[LiDAR Bridge][DEMO_MODE] Simulating a puck on {self.port} at {self.baudrate} baud (no real hardware).")
        self.is_connected = True
        return True

    def read_point_cloud(self):
        """
        Simulates reading a 3D point cloud from a LiDAR sensor.
        Returns a simplified spatial hash or closest obstacle distance.
        """
        if not self.is_connected:
            return None

        # Simulate dynamic obstacle movement
        self.simulated_distance -= random.uniform(0.1, 0.5)
        if self.simulated_distance < 0.5:
            self.simulated_distance = 5.0 # Reset

        point_cloud_summary = {
            "closest_obstacle_m": round(self.simulated_distance, 2),
            "azimuth_deg": random.randint(-30, 30),
            "density_pct": random.randint(10, 80)
        }
        return point_cloud_summary
