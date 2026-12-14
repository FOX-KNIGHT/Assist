"""GYRO-01: the gyroscope lane is observable, and says only what is true."""
import struct
import sys, os

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))), "tools"))

from vision_source import PhoneBridgeSource


class TestProbeMatchesEngine:
    """The probe re-implements the batch format. If the two ever diverge, the probe reports a
    confident 'gyro not arriving' for a lane that is perfectly healthy — which is the one failure
    a diagnostic must never have. The first draft got this wrong (`<iqfff` vs `<BQfff`)."""

    def test_sample_struct_is_identical(self):
        gyro_probe = pytest.importorskip("gyro_probe")
        assert gyro_probe._XYZ.format == PhoneBridgeSource._IMU_XYZ.format
        assert gyro_probe._XYZ.size == PhoneBridgeSource._IMU_XYZ.size == 21

    def test_rotation_vector_tail_is_identical(self):
        gyro_probe = pytest.importorskip("gyro_probe")
        assert gyro_probe._W.format == PhoneBridgeSource._IMU_W.format


def _batch(samples):
    """Build a wire-format IMU batch the way the phone does."""
    out = struct.pack("<H", len(samples))
    for sid, ts, x, y, z, w in samples:
        out += PhoneBridgeSource._IMU_XYZ.pack(sid, ts, x, y, z)
        if sid == PhoneBridgeSource.SENSOR_ROTATION_VECTOR:
            out += PhoneBridgeSource._IMU_W.pack(w)
    return out


class TestGyroCounters:
    @pytest.fixture
    def src(self):
        return PhoneBridgeSource()

    def test_gyro_samples_are_counted_not_discarded(self, src):
        """Before GYRO-01 gyro fell through ingest_imu's if/elif and vanished, exactly as accel
        did before MOTION-01."""
        before = src.gyro_samples
        src.ingest_imu(src.decode_imu_batch(_batch([
            (PhoneBridgeSource.SENSOR_GYRO, 1_000, 0.01, -0.02, 0.03, None),
            (PhoneBridgeSource.SENSOR_GYRO, 2_000, 0.04, -0.05, 0.06, None),
        ])))
        assert src.gyro_samples == before + 2

    def test_the_latest_sample_is_retained_for_telemetry(self, src):
        src.ingest_imu(src.decode_imu_batch(_batch([
            (PhoneBridgeSource.SENSOR_GYRO, 5_000, 0.11, -0.22, 0.33, None),
        ])))
        t = src.gyro_telemetry()
        assert t["x"] == pytest.approx(0.11)
        assert t["y"] == pytest.approx(-0.22)
        assert t["z"] == pytest.approx(0.33)
        assert t["samples"] >= 1

    def test_other_sensors_do_not_inflate_the_gyro_count(self, src):
        """'The IMU lane is alive' must never be reported as 'the gyro is alive'."""
        src.ingest_imu(src.decode_imu_batch(_batch([
            (PhoneBridgeSource.SENSOR_ACCEL, 1_000, 0.1, 0.2, 9.8, None),
            (PhoneBridgeSource.SENSOR_ROTATION_VECTOR, 1_100, 0.0, 0.0, 0.0, 1.0),
        ])))
        assert src.gyro_telemetry()["samples"] == 0

    def test_freshness_reports_no_data_before_anything_arrives(self, src):
        t = src.gyro_telemetry()
        assert t["freshness"] == "NO DATA"
        assert t["age_ms"] is None, "age must be absent, never 0 — 0 ms would read as 'just now'"


class TestHonestyOfTheClaim:
    def test_telemetry_states_that_navigation_does_not_use_the_gyro(self):
        """The single most important assertion in this file.

        The gyro is transmitted and decoded but NOTHING consumes it — not navigation, not safety,
        not TTC, not threat evaluation. A diagnostics panel that shows live gyro values invites
        the reader to assume it is being used. This flag is what stops that, and it must not be
        flipped to True until a real consumer exists."""
        src = PhoneBridgeSource()
        assert src.gyro_telemetry()["used_by_navigation"] is False

    def test_no_navigation_module_reads_gyro(self):
        """Guards the claim above against a future edit that adds a consumer without updating the
        flag or this test."""
        import inspect
        import vision_source
        source = inspect.getsource(vision_source.PhoneBridgeSource.ingest_imu)
        # The gyro branch must keep counters only: no history list, no fusion hand-off.
        gyro_branch = source.split("SENSOR_GYRO")[1].split("elif")[0]
        for forbidden in ("_rotation_history.append", "_accel_pending.append"):
            assert forbidden not in gyro_branch
