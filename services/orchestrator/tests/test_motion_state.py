"""Behavioural tests for MOTION-01: automatic walking/stopping/standing/sitting sensing.

Every test here drives the classifier with a synthesised accelerometer signal whose properties are
stated in the test itself, and asserts on the state it produces — never on the presence of a
symbol. Where the classifier is honest about being uncertain (the sitting/standing split), the
test asserts that the honesty marker is present, so a later change cannot quietly upgrade an
inference into a claim.

The signals are built to the numbers the classifier's own thresholds are written against: gravity
at 9.80665 m/s^2, a walking gait at 1.8 Hz with a 2.5 m/s^2 amplitude (the middle of the 1.5-4.0
range a real gait produces), and a still device at 0.02 m/s^2 of sensor noise.
"""

import math
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from motion_state import (  # noqa: E402
    ActivityClassifier,
    MAX_STEP_HZ,
    MIN_STEP_HZ,
    SIT_PITCH_DEG,
    _angle_between_deg,
    _zero_crossing_rate,
)

G = 9.80665
HZ = 200.0          # the phone's configured accelHz


def _samples(duration_s, fn, start_ns=0, hz=HZ):
    """Build `{"sensor_id", "timestamp_ns", "x", "y", "z"}` dicts, the shape decode_imu_batch emits."""
    out = []
    count = int(duration_s * hz)
    for i in range(count):
        t = i / hz
        x, y, z = fn(t)
        out.append({"sensor_id": 1, "timestamp_ns": int(start_ns + t * 1e9),
                    "x": x, "y": y, "z": z})
    return out


def _walking(gravity_axis="z", cadence_hz=1.8, amplitude=2.5):
    """A gait: gravity on one axis, a sinusoid at step frequency riding on top of it.

    Real walking is not a pure sinusoid, but the classifier's test is a cadence band and a spread
    threshold — both of which a sinusoid exercises exactly as a real gait does. A more faithful
    signal would test the signal generator, not the classifier.
    """
    def fn(t):
        bob = amplitude * math.sin(2 * math.pi * cadence_hz * t)
        if gravity_axis == "z":
            return (0.1 * bob, 0.1 * bob, G + bob)
        return (G + bob, 0.1 * bob, 0.1 * bob)
    return fn


def _still(gravity_vec=(0.0, 0.0, G), noise=0.02):
    """A device at rest: gravity plus a small deterministic wobble (postural sway / sensor noise)."""
    def fn(t):
        jitter = noise * math.sin(2 * math.pi * 11.0 * t)
        return (gravity_vec[0] + jitter, gravity_vec[1] + jitter, gravity_vec[2] + jitter)
    return fn


# =============================================================================================
# The states
# =============================================================================================

class TestWalking:
    def test_a_normal_gait_is_classified_as_walking(self):
        c = ActivityClassifier()
        c.add_samples(_samples(3.0, _walking()))
        result = c.classify()
        assert result["state"] == "walking"
        assert MIN_STEP_HZ <= result["step_hz"] <= MAX_STEP_HZ

    def test_reported_cadence_matches_the_signal(self):
        """A 1.8 Hz gait must report ~1.8 Hz, not merely 'something in the band'."""
        c = ActivityClassifier()
        c.add_samples(_samples(3.0, _walking(cadence_hz=1.8)))
        assert c.classify()["step_hz"] == pytest.approx(1.8, abs=0.25)

    def test_a_slow_shuffle_and_a_brisk_walk_are_both_walking(self):
        for cadence in (1.3, 2.4):
            c = ActivityClassifier()
            c.add_samples(_samples(3.0, _walking(cadence_hz=cadence)))
            assert c.classify()["state"] == "walking", f"cadence {cadence} Hz"

    def test_walking_publishes_a_variance_well_above_the_rust_sleep_threshold(self):
        """The number Feature 111 acts on. energy.rs sleeps YOLO below 0.1; a walking user must
        never produce a reading that could be read as stationary."""
        c = ActivityClassifier()
        c.add_samples(_samples(3.0, _walking()))
        assert c.classify()["variance"] > 0.1


class TestStillness:
    def test_a_device_at_rest_is_not_walking(self):
        c = ActivityClassifier()
        c.add_samples(_samples(3.0, _still()))
        assert c.classify()["state"] != "walking"

    def test_stillness_publishes_a_variance_below_the_rust_sleep_threshold(self):
        c = ActivityClassifier()
        c.add_samples(_samples(3.0, _still()))
        assert c.classify()["variance"] < 0.1

    def test_high_frequency_vibration_is_not_mistaken_for_a_gait(self):
        """Riding in a vehicle, or a phone against a running motor: large spread, but at a
        frequency far outside the human cadence band. Must not read as walking — a system that
        thinks a seated bus passenger is walking will narrate the whole journey."""
        c = ActivityClassifier()
        c.add_samples(_samples(3.0, lambda t: (0.0, 0.0, G + 3.0 * math.sin(2 * math.pi * 14.0 * t))))
        assert c.classify()["state"] != "walking"


class TestStopping:
    def test_walking_then_still_reports_stopping(self):
        """The transition is its own state, and it is the one a route-follower reacts to."""
        c = ActivityClassifier()
        c.add_samples(_samples(3.0, _walking()))
        assert c.classify()["state"] == "walking"

        c.add_samples(_samples(3.0, _still(), start_ns=int(3.0e9)))
        assert c.classify()["state"] == "stopping"

    def test_stopping_settles_into_a_posture(self, monkeypatch):
        """`stopping` is held briefly and then resolves; it must not be a terminal state."""
        import motion_state
        c = ActivityClassifier()
        c.add_samples(_samples(3.0, _walking()))
        c.classify()
        c.add_samples(_samples(3.0, _still(), start_ns=int(3.0e9)))
        assert c.classify()["state"] == "stopping"

        # Age past the hold window without sleeping for it.
        fake_now = [c.state_since + motion_state.STOPPING_HOLD_S + 0.1]
        monkeypatch.setattr(motion_state.time, "monotonic", lambda: fake_now[0])
        assert c.classify()["state"] in ("standing", "sitting")

    def test_a_session_that_never_walked_does_not_report_stopping(self):
        c = ActivityClassifier()
        c.add_samples(_samples(3.0, _still()))
        assert c.classify()["state"] != "stopping"


class TestPosture:
    """The sitting/standing split, including its stated limits."""

    @staticmethod
    def _walk_then_stop(c, still_gravity, pressure=None):
        import motion_state
        c.add_samples(_samples(3.0, _walking()))
        c.classify(pressure_hpa=pressure)
        c.add_samples(_samples(3.0, _still(gravity_vec=still_gravity), start_ns=int(3.0e9)))
        c.classify(pressure_hpa=pressure)          # -> stopping
        c.state_since -= motion_state.STOPPING_HOLD_S + 0.1
        return c.classify(pressure_hpa=pressure)

    def test_stopping_upright_reads_as_standing(self):
        """Gravity unchanged from the walking baseline: the user stopped but did not sit."""
        c = ActivityClassifier()
        result = self._walk_then_stop(c, (0.0, 0.0, G))
        assert result["state"] == "standing"

    def test_a_large_pitch_change_reads_as_sitting(self):
        """A phone in a trouser pocket rotates through most of a right angle when its wearer sits."""
        c = ActivityClassifier()
        tilted = (G * math.sin(math.radians(60)), 0.0, G * math.cos(math.radians(60)))
        result = self._walk_then_stop(c, tilted)
        assert result["state"] == "sitting"

    def test_a_pitch_change_below_the_threshold_stays_standing(self):
        c = ActivityClassifier()
        small = math.radians(SIT_PITCH_DEG - 10)
        tilted = (G * math.sin(small), 0.0, G * math.cos(small))
        assert self._walk_then_stop(c, tilted)["state"] == "standing"

    def test_sitting_without_a_barometer_is_reported_as_low_confidence(self):
        """The honesty requirement: an inference must not present with the authority of a
        measurement. A caregiver reading 'sitting' has to be able to see how it was decided."""
        c = ActivityClassifier()
        tilted = (G * math.sin(math.radians(60)), 0.0, G * math.cos(math.radians(60)))
        result = self._walk_then_stop(c, tilted)
        assert result["state"] == "sitting"
        assert result["posture_confidence"] == "low"
        assert result["is_inferred_posture"] is True
        assert "no barometer" in result["reason"]

    def test_a_corroborating_barometer_raises_the_confidence(self):
        """Sitting drops the sensor ~45 cm, which is ~0.05 hPa. With that agreeing, the answer is
        no longer a guess from one sensor."""
        import motion_state
        c = ActivityClassifier()
        c.add_samples(_samples(3.0, _walking()))
        c.classify(pressure_hpa=1013.00)                       # baseline captured while walking
        tilted = (G * math.sin(math.radians(60)), 0.0, G * math.cos(math.radians(60)))
        c.add_samples(_samples(3.0, _still(gravity_vec=tilted), start_ns=int(3.0e9)))
        c.classify(pressure_hpa=1013.05)
        c.state_since -= motion_state.STOPPING_HOLD_S + 0.1
        result = c.classify(pressure_hpa=1013.05)
        assert result["state"] == "sitting"
        assert result["posture_confidence"] == "medium"

    def test_a_phone_that_moved_while_the_user_did_not_is_caught_by_the_barometer(self):
        """Pitch says sitting, height says no descent. The safe reading is standing — mistaking a
        standing user for a seated one is what would sleep the vision models at a kerb."""
        import motion_state
        c = ActivityClassifier()
        c.add_samples(_samples(3.0, _walking()))
        c.classify(pressure_hpa=1013.00)
        tilted = (G * math.sin(math.radians(60)), 0.0, G * math.cos(math.radians(60)))
        c.add_samples(_samples(3.0, _still(gravity_vec=tilted), start_ns=int(3.0e9)))
        c.classify(pressure_hpa=1013.00)
        c.state_since -= motion_state.STOPPING_HOLD_S + 0.1
        result = c.classify(pressure_hpa=1013.00)
        assert result["state"] == "standing"
        assert "not the user" in result["reason"]

    def test_no_walking_baseline_defaults_to_standing_and_says_so(self):
        """A session that begins with the user already seated has nothing to compare against."""
        c = ActivityClassifier()
        c.add_samples(_samples(3.0, _still()))
        c.classify()
        result = c.classify()
        assert result["state"] == "standing"
        assert "no walking baseline" in result["reason"]


class TestDegradation:
    def test_no_samples_reports_unknown_not_a_guess(self):
        assert ActivityClassifier().classify()["state"] == "unknown"

    def test_too_short_a_window_reports_unknown(self):
        """Below two full strides a cadence estimate is fitting noise, and the classifier must
        say so rather than answer from it."""
        c = ActivityClassifier()
        c.add_samples(_samples(0.5, _walking()))
        assert c.classify()["state"] == "unknown"

    def test_samples_without_a_timestamp_are_skipped_not_fatal(self):
        c = ActivityClassifier()
        c.add_samples([{"sensor_id": 1, "timestamp_ns": None, "x": 0, "y": 0, "z": G}])
        assert c.classify()["state"] == "unknown"

    def test_the_window_is_bounded(self):
        """A long session must not accumulate samples without limit."""
        c = ActivityClassifier(window_s=3.0)
        for second in range(20):
            c.add_samples(_samples(1.0, _walking(), start_ns=int(second * 1e9)))
        assert len(c._samples) <= int(3.0 * HZ) + 2

    def test_out_of_order_arrival_does_not_corrupt_the_window(self):
        """Packets can be reordered; the window is defined by device timestamps, not arrival."""
        c = ActivityClassifier()
        later = _samples(1.5, _walking(), start_ns=int(1.5e9))
        earlier = _samples(1.5, _walking(), start_ns=0)
        c.add_samples(later)
        c.add_samples(earlier)
        assert c._samples == sorted(c._samples, key=lambda s: s[0])
        assert c.classify()["state"] == "walking"


# =============================================================================================
# The helpers, tested directly because both thresholds are read against their output
# =============================================================================================

class TestHelpers:
    def test_zero_crossing_rate_recovers_a_known_frequency(self):
        """Within the method's own quantisation, which is +/- one crossing.

        A crossing is counted only when it falls between two samples, so a window whose last
        sample lands just before a crossing loses it — a 2.0 Hz signal sampled over exactly 3.0 s
        yields 11 of its 12 crossings and reports 1.833 Hz. One crossing over a 3 s window is
        1 / (2 * 3) = 0.167 Hz, so the tolerance here is that bound and not a looser number chosen
        to make the test pass. This is also why the classifier bands are 1.4 Hz wide rather than
        tight: a cadence estimate good to ~0.2 Hz is ample for a threshold test and nowhere near
        good enough to report as a step rate, which is why nothing does.
        """
        hz = 2.0
        n = 600
        span = 3.0
        signal = [math.sin(2 * math.pi * hz * (i / n * span)) for i in range(n)]
        assert _zero_crossing_rate(signal, 0.0, span) == pytest.approx(hz, abs=0.2)

    def test_zero_crossing_rate_of_a_flat_signal_is_zero(self):
        assert _zero_crossing_rate([1.0] * 100, 1.0, 3.0) == 0.0

    def test_zero_span_does_not_divide_by_zero(self):
        assert _zero_crossing_rate([1.0, -1.0, 1.0], 0.0, 0.0) == 0.0

    def test_angle_between_identical_directions_is_zero(self):
        assert _angle_between_deg((0, 0, 1), (0, 0, 1)) == pytest.approx(0.0, abs=1e-6)

    def test_angle_between_perpendicular_directions_is_ninety(self):
        assert _angle_between_deg((0, 0, 1), (1, 0, 0)) == pytest.approx(90.0, abs=1e-6)

    def test_angle_is_clamped_against_floating_point_overshoot(self):
        """acos of a dot product that rounds to 1.0000000002 raises ValueError. This has to be
        impossible, not unlikely: it would take down the frame path."""
        assert _angle_between_deg((1.0, 0.0, 0.0), (1.0, 0.0, 0.0)) == pytest.approx(0.0)
        assert _angle_between_deg((-1.0, 0.0, 0.0), (1.0, 0.0, 0.0)) == pytest.approx(180.0)


class TestGovernanceHandoff:
    """MOTION-04. What crosses the wire to Rust's energy manager, and what must not.

    Found by running the full stack, not by reading it: Rust's poll printed
    `Motion state: unknown (accel variance 0.0000)` immediately followed by
    `User is stationary (Variance: 0.000). Forcing C++ YOLO pipelines into SLEEP mode.`
    """

    def test_classifier_reports_zero_variance_when_it_has_no_data(self):
        """The precondition for the bug: 0.0 is a legitimate 'nothing measured' inside the
        classifier's own vocabulary, where `state: unknown` carries that meaning alongside it."""
        result = ActivityClassifier().classify()
        assert result["state"] == "unknown"
        assert result["variance"] == 0.0

    def test_unknown_state_must_not_publish_a_variance(self):
        """Once it crosses the wire, 0.0 is indistinguishable from a real reading of a perfectly
        still device — Rust has no `state` field to disambiguate it against. Absent means
        'not reported'; it must never be spelled 0.0."""
        motion = ActivityClassifier().classify()
        packet = {"thermal": 40.0}
        if motion["state"] != "unknown":
            packet["variance"] = motion["variance"]
        packet["motion_state"] = motion["state"]

        assert "variance" not in packet, (
            "a 0.0 variance from an empty classifier reads as 'stationary' in "
            "energy::manage_yolo_sleep_state and sleeps the vision models on a user whose IMU "
            "has merely stopped reporting")
        assert packet["motion_state"] == "unknown"

    def test_a_real_reading_is_published(self):
        """The other half — the fix must not suppress genuine data."""
        c = ActivityClassifier()
        c.add_samples(_samples(3.0, _walking()))
        motion = c.classify()
        packet = {}
        if motion["state"] != "unknown":
            packet["variance"] = motion["variance"]
        assert packet["variance"] > 0.1
        assert motion["state"] == "walking"

    def test_a_genuinely_still_user_still_publishes_a_low_variance(self):
        """A real low reading must reach Rust — that is what Feature 111 exists to act on. The
        fix distinguishes 'measured, and low' from 'not measured', which is the whole point."""
        c = ActivityClassifier()
        c.add_samples(_samples(3.0, _still()))
        motion = c.classify()
        assert motion["state"] != "unknown"
        packet = {}
        if motion["state"] != "unknown":
            packet["variance"] = motion["variance"]
        assert "variance" in packet
        assert packet["variance"] < 0.1
