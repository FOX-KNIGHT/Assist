"""Automatic motion-state sensing: WALKING / STOPPING / STANDING / SITTING.

MOTION-01. This capability did not exist. Before this module the system had exactly one
motion-related signal anywhere in the polyglot stack:

    rust_governance/src/energy.rs :: manage_yolo_sleep_state(accelerometer_history)

which computes the variance of a slice of floats and, below 0.1, calls the user "stationary" and
puts YOLO to sleep (blueprint Feature 111, Energy-Aware Tracking). Three things were wrong with
treating that as motion detection:

1. **It was never fed.** `main.rs` parses a `variance` field out of the heartbeat JSON, and
   `main.py` has never sent one — main.rs:210 says so in its own comment. The only values that
   ever reached `manage_yolo_sleep_state` were the five literals seeded at main.rs:425, labelled
   in a comment as "Low variance (sitting)". Feature 111 has been evaluating a hardcoded constant
   for its entire existence.
2. **The accelerometer it needs was being thrown away.** The phone streams accel and gyro at
   200 Hz (`CaptureConfig.accelHz`), `PhoneBridgeSource.decode_imu_batch` decodes every sample
   correctly, and then `ingest_imu` kept only `SENSOR_ROTATION_VECTOR` and dropped accel and gyro
   on the floor. The data was arriving and being discarded one function short of a consumer.
3. **Variance alone cannot tell sitting from standing.** Both are "not moving". A system that
   calls them the same thing cannot do the two things the blueprint asks for with the
   distinction — Feature 111 sleeping the vision models when the user sits down, and Feature 113
   staying quiet on familiar ground — because standing at a kerb waiting to cross is the single
   worst moment to sleep the vision models.

## What this classifies, and how honest each answer is

| state | signal | confidence |
|---|---|---|
| `walking` | step cadence in the 1.2-2.6 Hz human band, confirmed by accel magnitude spread | high — this is a solved problem |
| `stopping` | the walking -> still transition edge, held briefly | high — derived from the above |
| `standing` | still, and the device's gravity vector is where it was while walking | medium |
| `sitting` | still, and the gravity vector pitched by more than `SIT_PITCH_DEG` across the transition | **low — inferred, see below** |
| `unknown` | not enough samples yet, or no accelerometer at all | — |

The sitting/standing split is the weak one and is labelled as such in its own output
(`posture_confidence`), following this codebase's honesty pattern: a feature that is an
approximation says so in the value it returns, rather than presenting an inference with the same
authority as a measurement.

The reason it is weak is physical, not fixable by more code here. A phone in a chest lanyard
barely changes pitch when its wearer sits; a phone in a trouser pocket rotates through most of a
right angle. So `sitting` is detected from the *transition* — a pitch change of the gravity vector
across the moment the user stopped — rather than from any absolute orientation, and when the
transition is ambiguous the answer is `standing`, because that is the safe error: standing keeps
the vision models awake, and mistaking a standing user for a sitting one is what would sleep the
obstacle detection of someone waiting at a road crossing.

## Where the real fix for that lives

A barometer resolves it outright: sitting drops the sensor ~45 cm, which is ~0.05 hPa, well inside
the resolution of the phone's barometer, and it is already streamed (`TYPE_BARO`, retained as
`PhoneBridgeSource.last_baro`). `classify()` accepts a `pressure_hpa` and uses it when present,
which promotes `posture_confidence` from "low" to "medium". It is not required, because the
barometer is 5 Hz and drifts with weather and with doors opening, so it corroborates the
accelerometer rather than replacing it.

Nothing in this module needs the phone specifically. It takes accelerometer samples; whether they
came from the phone bridge, `bridges/imu_bridge.py`, or a replay file is not its concern.
"""
from __future__ import annotations

import math
import time

# Human walking cadence. A step every 0.38-0.83 s covers a slow shuffle through a brisk walk;
# running is above this and is deliberately not a state — this system guides pedestrians, and a
# running user has bigger problems than a mislabelled activity.
MIN_STEP_HZ = 1.2
MAX_STEP_HZ = 2.6

# Accel magnitude standard deviation, m/s^2. A phone lying still on a table sits under 0.05;
# held in a stationary hand it wanders up to ~0.3 with postural sway. Walking is 1.5-4.0.
STILL_STD = 0.35
WALK_STD = 0.9

# How far the gravity vector must pitch across a stop before the stop is read as a sit.
SIT_PITCH_DEG = 25.0

# Pressure rise, in hPa, consistent with the sensor descending roughly half a metre.
SIT_PRESSURE_HPA = 0.035

# How long after motion ceases the state reads `stopping` rather than the posture it settles into.
# This is the window in which guidance says "you have stopped" — a distinct event from "you are
# standing", and the one a route-follower reacts to.
STOPPING_HOLD_S = 2.0

# Minimum span of samples before any answer is given. At 200 Hz this is 1.5 s, which is two full
# strides — below that a cadence estimate is fitting noise.
MIN_WINDOW_S = 1.5

GRAVITY = 9.80665


class ActivityClassifier:
    """Rolling accelerometer window -> motion state.

    Stateful on purpose: `stopping` and `sitting` are both defined by a transition, so they cannot
    be computed from a window of samples alone. One instance per user; not thread-safe, and used
    from the orchestrator's single event-loop thread.
    """

    def __init__(self, window_s: float = 3.0):
        self.window_s = window_s
        self._samples: list[tuple[float, float, float, float]] = []   # (t_s, ax, ay, az)
        self.state = "unknown"
        self.posture_confidence = "none"
        self.state_since = time.monotonic()
        self.last_step_hz = 0.0
        self.last_variance = 0.0
        # Gravity direction sampled while the user was last definitely walking; the reference the
        # sit/stand pitch comparison is made against. None until they have walked once, which is
        # why a session that begins with the user already seated reports `standing` — an honest
        # "I have no baseline" rather than a guess.
        self._walking_gravity: tuple[float, float, float] | None = None
        self._walking_pressure: float | None = None

    # -- ingestion --------------------------------------------------------------------------

    def add_samples(self, samples) -> None:
        """Append `{"timestamp_ns", "x", "y", "z"}` dicts (accelerometer only) and evict old ones.

        Accepts the exact dict shape `PhoneBridgeSource.decode_imu_batch` produces, so the caller
        does not reshape anything. Sample timestamps are DEVICE timestamps and are used only for
        intervals within this window — never compared against host time, for the reason
        `DeviceClock` exists.
        """
        for sample in samples:
            ts = sample.get("timestamp_ns")
            if ts is None:
                continue
            self._samples.append((ts / 1e9, float(sample["x"]),
                                  float(sample["y"]), float(sample["z"])))
        if not self._samples:
            return
        self._samples.sort(key=lambda s: s[0])
        cutoff = self._samples[-1][0] - self.window_s
        # Linear scan from the front; the window holds ~600 samples at 200 Hz and is drained
        # every frame, so this never walks far.
        first_keep = 0
        for index, sample in enumerate(self._samples):
            if sample[0] >= cutoff:
                first_keep = index
                break
        if first_keep:
            del self._samples[:first_keep]

    # -- classification ---------------------------------------------------------------------

    def classify(self, pressure_hpa: float | None = None) -> dict:
        """Current motion state. Cheap enough to call every frame; called once per frame."""
        window = self._samples
        if len(window) < 8 or (window[-1][0] - window[0][0]) < MIN_WINDOW_S:
            return self._result("unknown", "none", reason="insufficient accelerometer history")

        magnitudes = [math.sqrt(x * x + y * y + z * z) for _, x, y, z in window]
        mean = sum(magnitudes) / len(magnitudes)
        variance = sum((m - mean) ** 2 for m in magnitudes) / len(magnitudes)
        std = math.sqrt(variance)
        self.last_variance = variance

        span_s = window[-1][0] - window[0][0]
        step_hz = _zero_crossing_rate(magnitudes, mean, span_s)
        self.last_step_hz = step_hz

        gravity_dir = _mean_direction(window)

        moving = std >= WALK_STD and MIN_STEP_HZ <= step_hz <= MAX_STEP_HZ
        still = std < STILL_STD

        if moving:
            # Refresh the upright reference on every confirmed walking window: a phone that shifts
            # in a pocket over an hour must not leave the sit/stand comparison anchored to where it
            # was at the start of the walk.
            self._walking_gravity = gravity_dir
            self._walking_pressure = pressure_hpa
            return self._result("walking", "n/a",
                                reason=f"cadence {step_hz:.2f} Hz, accel std {std:.2f} m/s^2")

        if not still:
            # Between the two thresholds: moving, but not with a gait. Shuffling, turning in place,
            # being jostled in a crowd. Reported as its own thing rather than being forced into
            # walking or standing, both of which would be false.
            return self._result("moving", "n/a",
                                reason=f"motion without gait (std {std:.2f} m/s^2, "
                                       f"cadence {step_hz:.2f} Hz)")

        # Still. Which kind of still depends on how we got here.
        if self.state in ("walking", "moving"):
            self.state_since = time.monotonic()
            return self._result("stopping", "n/a",
                                reason="motion ceased", gravity=gravity_dir)

        if self.state == "stopping" and (time.monotonic() - self.state_since) < STOPPING_HOLD_S:
            return self._result("stopping", "n/a", reason="settling", gravity=gravity_dir)

        posture, confidence, reason = self._posture(gravity_dir, pressure_hpa)
        return self._result(posture, confidence, reason=reason, gravity=gravity_dir)

    def _posture(self, gravity_dir, pressure_hpa):
        """Standing or sitting, from the pitch change since the last confirmed walking window."""
        if self._walking_gravity is None:
            return ("standing", "low",
                    "no walking baseline this session; defaulting to standing, which is the "
                    "posture that keeps the vision models awake")

        pitch_deg = _angle_between_deg(self._walking_gravity, gravity_dir)
        pitched = pitch_deg >= SIT_PITCH_DEG

        descended = None
        if pressure_hpa is not None and self._walking_pressure is not None:
            descended = (pressure_hpa - self._walking_pressure) >= SIT_PRESSURE_HPA

        if pitched and descended:
            return ("sitting", "medium",
                    f"device pitched {pitch_deg:.0f} deg and barometric pressure rose "
                    f"{pressure_hpa - self._walking_pressure:.3f} hPa (a descent of roughly "
                    f"half a metre)")
        if pitched and descended is None:
            return ("sitting", "low",
                    f"device pitched {pitch_deg:.0f} deg since walking; no barometer available "
                    f"to corroborate a change in height")
        if pitched and descended is False:
            return ("standing", "low",
                    f"device pitched {pitch_deg:.0f} deg but the barometer shows no descent — "
                    f"most likely the phone moved, not the user")
        if descended:
            return ("sitting", "low",
                    "barometer shows a descent but the device did not pitch; consistent with a "
                    "chest-mounted phone on a user who sat down")
        return ("standing", "medium" if descended is False else "low",
                f"still, device within {pitch_deg:.0f} deg of its walking orientation")

    def _result(self, state, posture_confidence, reason="", gravity=None) -> dict:
        if state != self.state:
            self.state_since = time.monotonic()
            self.state = state
        self.posture_confidence = posture_confidence
        return {
            "state": state,
            # Blueprint Feature 111's actual input. Published so Rust's energy manager is finally
            # fed a real number instead of the literals seeded in main.rs.
            "variance": round(self.last_variance, 4),
            "step_hz": round(self.last_step_hz, 2),
            "posture_confidence": posture_confidence,
            "reason": reason,
            "seconds_in_state": round(time.monotonic() - self.state_since, 1),
            "gravity_dir": gravity,
            # The one thing a consumer must not get wrong: `sitting` from this classifier is an
            # inference, and anything that would be unsafe if it were wrong must check this.
            "is_inferred_posture": state in ("sitting", "standing"),
        }


# -- helpers ---------------------------------------------------------------------------------

def _zero_crossing_rate(magnitudes, mean, span_s) -> float:
    """Step frequency, in Hz, from mean crossings of the accelerometer magnitude.

    Two crossings per step (one up, one down), so the rate is crossings / 2 / span. A full FFT
    would resolve the peak more precisely and cost an order of magnitude more per frame for a
    number that is then compared against a band 1.4 Hz wide; crossing-counting is the right tool
    for a threshold test. It is biased upward by high-frequency noise, which is exactly why the
    `std >= WALK_STD` test has to pass as well before `walking` is returned — noise raises the
    apparent cadence but not the spread of a real gait.
    """
    if span_s <= 0:
        return 0.0
    crossings = 0
    for i in range(1, len(magnitudes)):
        if (magnitudes[i - 1] - mean) * (magnitudes[i] - mean) < 0:
            crossings += 1
    return (crossings / 2.0) / span_s


def _mean_direction(window):
    """Unit vector of mean acceleration — gravity, once motion is averaged out."""
    n = len(window)
    mx = sum(s[1] for s in window) / n
    my = sum(s[2] for s in window) / n
    mz = sum(s[3] for s in window) / n
    norm = math.sqrt(mx * mx + my * my + mz * mz)
    if norm < 1e-6:
        return (0.0, 0.0, 0.0)
    return (mx / norm, my / norm, mz / norm)


def _angle_between_deg(a, b) -> float:
    dot = max(-1.0, min(1.0, a[0] * b[0] + a[1] * b[1] + a[2] * b[2]))
    return math.degrees(math.acos(dot))
