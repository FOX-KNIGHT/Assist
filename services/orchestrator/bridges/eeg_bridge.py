import time
import random
import os

# Deep-scan fix: same problem and same fix as bridges/lidar_bridge.py. `read_cognitive_state()`'s
# stress_warning is a bounded random walk with no real Muse headband behind it, and it wasn't inert
# — main.py's audio_ingestion_loop used it to toggle manager.audio_processor.is_calibrated on every
# loop iteration ("Mute lower priority environmental warnings if user is highly focused/stressed"),
# so real environmental hazard audio could get suppressed for stretches of time controlled by
# nothing but random.uniform(). Gated behind DEMO_MODE now, same flag vision.py's BUG-6 fix already
# uses for the same category of problem (a mock that looks like a real reading).
class EEGBridge:
    def __init__(self, device_id="MUSE_2"):
        self.device_id = device_id
        self.is_connected = False
        self.focus_level = 0.5 # 0.0 to 1.0 (1.0 = highly focused/stressed)
        self.demo_mode = os.environ.get("DEMO_MODE", "false").lower() == "true"

    def connect(self):
        if not self.demo_mode:
            print(
                f"[EEG Bridge] No real {self.device_id} integration exists yet — staying "
                "disconnected rather than fabricate a cognitive-state reading. Set DEMO_MODE=true "
                "to simulate a headband for demos (never on a device a blind user relies on)."
            )
            self.is_connected = False
            return False
        print(f"[EEG Bridge][DEMO_MODE] Simulating {self.device_id} brainwave headband (no real hardware).")
        self.is_connected = True
        return True

    def read_cognitive_state(self):
        """
        Simulates reading Alpha/Beta/Gamma wave ratios.
        Returns a cognitive load index.
        """
        if not self.is_connected:
            return None

        # Random walk for cognitive load
        self.focus_level += random.uniform(-0.1, 0.1)
        self.focus_level = max(0.0, min(1.0, self.focus_level))

        state = {
            "focus_index": round(self.focus_level, 2),
            "stress_warning": self.focus_level > 0.85
        }
        return state
