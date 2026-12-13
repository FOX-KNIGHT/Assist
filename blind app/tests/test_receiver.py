"""Parser tests for receiver.py, run against a synthetic log.

These exercise the decode path without a phone attached, and pin down the
byte-exactness that acceptance criterion 6 depends on: replaying a log must
reproduce the identical packet stream it was recorded from.

    py -m unittest discover -s tests
"""

from __future__ import annotations

import json
import math
import os
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from receiver import (  # noqa: E402
    PACKET_HEADER,
    TYPE_AUDIO,
    TYPE_BAROMETER,
    TYPE_CAMERA_FRAME,
    TYPE_DEVICE_STATE,
    TYPE_FRAME_METADATA,
    TYPE_GPS_FIX,
    TYPE_IMU_BATCH,
    TYPE_SESSION_HEADER,
    FileSource,
    ProtocolError,
    Receiver,
    SENSOR_ACCEL,
    SENSOR_GYRO,
    SENSOR_ROTATION_VECTOR,
    decode_imu_batch,
)


def frame(packet_type: int, timestamp_ns: int, payload: bytes) -> bytes:
    return PACKET_HEADER.pack(packet_type, timestamp_ns, len(payload)) + payload


def imu_payload(samples: list[tuple[int, int, float, float, float, float | None]]) -> bytes:
    out = struct.pack("<H", len(samples))
    for sensor_id, ts, x, y, z, w in samples:
        out += struct.pack("<BQfff", sensor_id, ts, x, y, z)
        if sensor_id == SENSOR_ROTATION_VECTOR:
            out += struct.pack("<f", w if w is not None else 0.0)
    return out


SESSION_HEADER = {
    "protocol": {"version": 1, "endian": "little", "packet_header_bytes": 13},
    "session": {"id": "test-session", "wall_clock_utc_ms": 1_700_000_000_000},
    "device": {"model": "SM-S711B", "android_release": "14"},
    "clock": {"camera_timestamp_source": "REALTIME", "camera_matches_sensors": True,
              "realtime_minus_uptime_ns": 0},
    "camera": {"id": "0", "configured_output": {"width": 640, "height": 480}},
    "intrinsics": {"fx": 500.0, "fy": 500.0, "cx": 320.0, "cy": 240.0, "skew": 0.0,
                   "derived": True, "source": "LENS_INFO_AVAILABLE_FOCAL_LENGTHS + SENSOR_INFO_PHYSICAL_SIZE",
                   "reference_frame": "active_array"},
    "intrinsics_output": {"valid": True, "fx": 500.0, "fy": 500.0, "cx": 320.0, "cy": 240.0,
                          "scale": 1.0, "aspect_match": True, "width": 640, "height": 480},
    "distortion": {"available": False},
    "sensors": [],
    "warnings": [],
}


def build_log() -> bytes:
    parts = [
        frame(TYPE_SESSION_HEADER, 1_000, json.dumps(SESSION_HEADER).encode("utf-8")),
        frame(TYPE_IMU_BATCH, 2_000, imu_payload([
            (SENSOR_GYRO, 1_900, 0.01, -0.02, 0.03, None),
            (SENSOR_ACCEL, 1_950, 0.0, 0.0, 9.81, None),
            (SENSOR_ROTATION_VECTOR, 1_980, 0.1, 0.2, 0.3, 0.927),
        ])),
        frame(TYPE_GPS_FIX, 3_000, struct.pack(
            "<dddfff", 51.5074, -0.1278, 35.0, 4.5, 271.0, 1.4)),
        frame(TYPE_BAROMETER, 4_000, struct.pack("<f", 1013.25)),
        frame(TYPE_DEVICE_STATE, 5_000, struct.pack("<BBf", 87, 2, float("nan"))),
        # Metadata and its frame share one SENSOR_TIMESTAMP; that is what makes
        # the pairing verifiable rather than positional.
        frame(TYPE_FRAME_METADATA, 6_010, json.dumps(
            {"frame_number": 12, "exposure_ns": 4_000_000, "iso": 320}).encode("utf-8")),
        frame(TYPE_CAMERA_FRAME, 6_010, b"\xff\xd8\xff\xe0JPEGBODY\xff\xd9"),
        frame(TYPE_AUDIO, 7_000, struct.pack("<4h", 10, -20, 30, -40)),
    ]
    return b"".join(parts)


class ReplayTest(unittest.TestCase):

    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.log_path = os.path.join(self.tempdir.name, "session.bin")
        self.raw = build_log()
        with open(self.log_path, "wb") as handle:
            handle.write(self.raw)

    def tearDown(self) -> None:
        self.tempdir.cleanup()

    def _collect(self, record_to: str | None = None) -> dict:
        seen: dict = {"imu": [], "frames": [], "gps": [], "baro": [], "audio": [],
                      "state": [], "metadata": [], "header": None}
        receiver = Receiver()
        receiver.on_session_header = lambda h: seen.__setitem__("header", h)
        receiver.on_imu = lambda s: seen["imu"].extend(s)
        receiver.on_frame = lambda p, ts, md: seen["frames"].append((p, ts, md))
        receiver.on_frame_metadata = lambda md, ts: seen["metadata"].append((md, ts))
        receiver.on_gps = lambda f: seen["gps"].append(f)
        receiver.on_barometer = lambda hpa, ts: seen["baro"].append((hpa, ts))
        receiver.on_audio = lambda p, ts: seen["audio"].append((p, ts))
        receiver.on_device_state = lambda s: seen["state"].append(s)

        with FileSource(self.log_path) as source:
            receiver.run(source, record_to=record_to)
        seen["receiver"] = receiver
        return seen

    def test_session_header_is_decoded_first(self) -> None:
        seen = self._collect()
        self.assertIsNotNone(seen["header"])
        self.assertEqual(seen["header"]["session"]["id"], "test-session")
        self.assertTrue(seen["header"]["intrinsics"]["derived"])
        self.assertAlmostEqual(seen["header"]["intrinsics"]["fx"], 500.0)

    def test_imu_batch_carries_per_sample_timestamps(self) -> None:
        samples = self._collect()["imu"]
        self.assertEqual(len(samples), 3)
        self.assertEqual([s.timestamp_ns for s in samples], [1_900, 1_950, 1_980])
        self.assertEqual([s.sensor for s in samples], ["gyro", "accel", "rotation_vector"])
        # Only the rotation vector carries w.
        self.assertIsNone(samples[0].w)
        self.assertIsNone(samples[1].w)
        self.assertAlmostEqual(samples[2].w, 0.927, places=5)
        self.assertAlmostEqual(samples[1].z, 9.81, places=5)

    def test_frame_is_paired_with_preceding_metadata(self) -> None:
        seen = self._collect()
        self.assertEqual(len(seen["frames"]), 1)
        payload, ts, metadata = seen["frames"][0]
        self.assertTrue(payload.startswith(b"\xff\xd8"))
        self.assertEqual(ts, 6_010)
        self.assertIsNotNone(metadata)
        self.assertEqual(metadata["frame_number"], 12)
        self.assertEqual(seen["receiver"].stats.metadata_mismatches, 0)

    def test_metadata_is_not_attached_to_a_different_frame(self) -> None:
        """A shed frame must not leave its metadata bound to the next one."""
        raw = b"".join([
            frame(TYPE_SESSION_HEADER, 1_000, json.dumps(SESSION_HEADER).encode("utf-8")),
            # Metadata for a frame that was dropped under backpressure...
            frame(TYPE_FRAME_METADATA, 6_000, json.dumps({"iso": 3200}).encode("utf-8")),
            # ...followed by a different frame, shot at a different exposure.
            frame(TYPE_CAMERA_FRAME, 7_000, b"\xff\xd8second\xff\xd9"),
        ])
        path = os.path.join(self.tempdir.name, "orphan.bin")
        with open(path, "wb") as handle:
            handle.write(raw)

        frames: list = []
        receiver = Receiver()
        receiver.on_frame = lambda p, ts, md: frames.append((ts, md))
        with FileSource(path) as source:
            receiver.run(source)

        self.assertEqual(len(frames), 1)
        ts, metadata = frames[0]
        self.assertEqual(ts, 7_000)
        self.assertIsNone(metadata, "stale metadata must not be attached to a later frame")
        self.assertEqual(receiver.stats.metadata_mismatches, 1)

    def test_gps_barometer_and_device_state(self) -> None:
        seen = self._collect()
        fix = seen["gps"][0]
        self.assertAlmostEqual(fix.lat, 51.5074)
        self.assertAlmostEqual(fix.lon, -0.1278)
        self.assertAlmostEqual(fix.accuracy_m, 4.5, places=5)

        self.assertAlmostEqual(seen["baro"][0][0], 1013.25, places=2)

        state = seen["state"][0]
        self.assertEqual(state.battery_pct, 87)
        self.assertEqual(state.thermal_status, 2)
        self.assertTrue(math.isnan(state.cpu_temp_c))

    def test_ring_buffer_is_time_ordered(self) -> None:
        receiver = self._collect()["receiver"]
        window = receiver.window(0, 10_000)
        timestamps = [item[0] for item in window]
        self.assertEqual(timestamps, sorted(timestamps))
        # IMU samples enter the ring under their own timestamps, ahead of the
        # batch packet that carried them.
        self.assertIn(1_900, timestamps)

    def test_replay_reproduces_the_source_bytes(self) -> None:
        out_path = os.path.join(self.tempdir.name, "roundtrip.bin")
        self._collect(record_to=out_path)
        with open(out_path, "rb") as handle:
            self.assertEqual(handle.read(), self.raw)


class MalformedLogTest(unittest.TestCase):

    def test_truncated_payload_raises_in_strict_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tempdir:
            path = os.path.join(tempdir, "truncated.bin")
            with open(path, "wb") as handle:
                handle.write(PACKET_HEADER.pack(TYPE_CAMERA_FRAME, 1, 64))
                handle.write(b"only-a-few-bytes")
            with self.assertRaises(ProtocolError):
                with FileSource(path, strict=True) as source:
                    Receiver().run(source)

    def test_interrupted_recording_replays_up_to_the_truncation(self) -> None:
        """A killed recorder leaves a partial packet; the rest must still replay."""
        with tempfile.TemporaryDirectory() as tempdir:
            path = os.path.join(tempdir, "interrupted.bin")
            with open(path, "wb") as handle:
                handle.write(build_log())
                handle.write(PACKET_HEADER.pack(TYPE_CAMERA_FRAME, 9_000, 4096))
                handle.write(b"partial")

            seen: list = []
            receiver = Receiver()
            receiver.on_imu = lambda s: seen.extend(s)
            header: list = []
            receiver.on_session_header = header.append

            with FileSource(path) as source:
                receiver.run(source)
                self.assertEqual(source.truncated_tail_bytes, PACKET_HEADER.size + len("partial"))

            self.assertEqual(len(header), 1)
            self.assertEqual(len(seen), 3)
            self.assertEqual(receiver.stats.protocol_errors, 0)

    def test_truncated_imu_batch_is_reported(self) -> None:
        payload = struct.pack("<H", 4) + struct.pack("<BQfff", SENSOR_GYRO, 1, 0.0, 0.0, 0.0)
        with self.assertRaises(ProtocolError):
            decode_imu_batch(payload)

    def test_rotation_vector_missing_w_is_reported(self) -> None:
        payload = struct.pack("<H", 1) + struct.pack(
            "<BQfff", SENSOR_ROTATION_VECTOR, 1, 0.0, 0.0, 0.0)
        with self.assertRaises(ProtocolError):
            decode_imu_batch(payload)


if __name__ == "__main__":
    unittest.main()
