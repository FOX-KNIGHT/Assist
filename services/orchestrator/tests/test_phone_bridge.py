"""Tests for the phone-bridge integration seam (PHONE_BRIDGE_INTEGRATION.md).

These cover the properties the spec calls out as producing *silently wrong* behaviour rather than
errors — which is exactly the class of bug a test suite has to catch, because nothing else will:

  §1 never re-stamp on arrival        -> capture_ns must survive untouched
  §2 align on device timestamps       -> age is computed against the device clock
  §3 forward-predict to present time  -> stale depth must not read as "further away"
  §4 use real intrinsics              -> refuse the distance path rather than guess fx

Plus the architectural rule that the phone must not become a third vision path.
"""

import json
import math
import os
import struct
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from vision_source import (  # noqa: E402
    CameraIntrinsics,
    DeviceClock,
    Frame,
    PhoneBridgeSource,
    StandaloneExeSource,
    VisionSourceManager,
    WebcamSource,
    forward_predict,
    now_ns,
    quaternion_yaw_deg,
    slerp,
)

# The phone-bridge repo's `receiver.py` is deliberately not vendored (PROTOCOL.md is authoritative
# there, and a vendored copy is a copy that goes stale). The round-trip tests below need the real
# module, so they are skipped rather than faked when it is absent.
_RECEIVER_ON_PATH = False
for _candidate in filter(None, [
    os.environ.get("PHONE_BRIDGE_REPO"),
    os.path.join(os.path.dirname(__file__), "..", "..", "..", "apps", "sensor_bridge"),
    os.path.join(os.path.dirname(__file__), "..", "..", "..", "blind app"),
    os.path.join(os.path.dirname(__file__), "..", "..", "..", "blind_sensor_bridge"),
]):
    if os.path.isfile(os.path.join(_candidate, "receiver.py")):
        sys.path.insert(0, os.path.abspath(_candidate))
        _RECEIVER_ON_PATH = True
        break


class TestFrameTimestamps:
    """§1 and §2 — the device clock is the only clock that matters."""

    def test_capture_timestamp_is_not_rewritten(self):
        stamp = now_ns() - 500_000_000
        frame = Frame(jpeg=b"x", capture_ns=stamp)
        assert frame.capture_ns == stamp

    def test_age_is_measured_from_the_device_stamp(self):
        frame = Frame(jpeg=b"x", capture_ns=now_ns() - 100_000_000)
        assert 0.05 < frame.age_s() < 0.30

    def test_future_timestamp_clamps_to_zero(self):
        """Clock skew must not produce a negative age that would back-predict a track."""
        frame = Frame(jpeg=b"x", capture_ns=now_ns() + 1_000_000_000)
        assert frame.age_s() == 0.0

    def test_age_accepts_an_explicit_reference(self):
        frame = Frame(jpeg=b"x", capture_ns=1_000_000_000)
        assert frame.age_s(reference_ns=1_200_000_000) == pytest.approx(0.2)


class TestForwardPrediction:
    """§3 — 'the single highest-impact change in this document'."""

    def test_zero_age_is_a_no_op(self):
        assert forward_predict((10.0,), (-1.4,), 0.0) == (10.0,)

    def test_approaching_object_gets_closer_not_further(self):
        """The error this corrects is directional: stale depth always over-reports distance."""
        measured = 10.0
        predicted = forward_predict((measured,), (-1.4,), 0.105)[0]
        assert predicted < measured
        assert predicted == pytest.approx(10.0 - 1.4 * 0.105)

    def test_correction_matches_the_documented_magnitude(self):
        """~105 ms at 1.4 m/s is ~15 cm; the spec's p99 tail is over 20 cm."""
        median = 10.0 - forward_predict((10.0,), (-1.4,), 0.105)[0]
        p99 = 10.0 - forward_predict((10.0,), (-1.4,), 0.160)[0]
        assert 0.13 < median < 0.16
        assert p99 > 0.20

    def test_receding_object_moves_away(self):
        assert forward_predict((5.0,), (2.0,), 0.1)[0] == pytest.approx(5.2)

    def test_multi_axis_prediction(self):
        out = forward_predict((1.0, 2.0, 3.0), (1.0, 0.0, -1.0), 2.0)
        assert out == pytest.approx((3.0, 2.0, 1.0))


class TestCameraIntrinsics:
    """§4 — a guessed fx makes every TTC meaningless in a way that still looks plausible."""

    def test_rescaling_scales_all_four_terms(self):
        intr = CameraIntrinsics(fx=1000.0, fy=1000.0, cx=640.0, cy=360.0,
                                width=1280, height=720)
        out = intr.rescaled_to(640, 360)
        assert out.fx == pytest.approx(500.0)
        assert out.fy == pytest.approx(500.0)
        assert out.cx == pytest.approx(320.0)
        assert out.cy == pytest.approx(180.0)

    def test_rescaling_records_what_it_did(self):
        intr = CameraIntrinsics(fx=1000.0, fy=1000.0, cx=640.0, cy=360.0,
                                width=1280, height=720, source="phone session header")
        assert "rescaled" in intr.rescaled_to(640, 360).source

    def test_derived_flag_survives_rescaling(self):
        intr = CameraIntrinsics(fx=1.0, fy=1.0, cx=1.0, cy=1.0, width=2, height=2, derived=True)
        assert intr.rescaled_to(4, 4).derived is True

    def test_degenerate_intrinsics_are_not_rescaled(self):
        intr = CameraIntrinsics(fx=1.0, fy=1.0, cx=1.0, cy=1.0, width=0, height=0)
        assert intr.rescaled_to(640, 480) is intr


class TestPhoneSessionHeader:
    def test_missing_intrinsics_leaves_distance_disabled(self):
        """Refuse the distance path rather than start it on a guessed fx."""
        source = PhoneBridgeSource()
        source.ingest_header({"session_uuid": "abc"})
        assert source.intrinsics is None

    def test_valid_header_is_accepted(self):
        source = PhoneBridgeSource()
        source.ingest_header({"session_uuid": "abc", "fx": 1400.0, "fy": 1400.0,
                              "cx": 960.0, "cy": 540.0,
                              "array_width": 1920, "array_height": 1080})
        assert source.intrinsics.fx == pytest.approx(1400.0)

    def test_output_resolution_triggers_rescale(self):
        """Array size and output size usually differ; using array fx on an output bbox is a
        silent scale error on every distance."""
        source = PhoneBridgeSource()
        source.ingest_header({"session_uuid": "abc", "fx": 1400.0, "fy": 1400.0,
                              "cx": 960.0, "cy": 540.0,
                              "array_width": 1920, "array_height": 1080,
                              "output_width": 960, "output_height": 540})
        assert source.intrinsics.fx == pytest.approx(700.0)

    def test_derived_intrinsics_are_flagged(self):
        source = PhoneBridgeSource()
        source.ingest_header({"session_uuid": "abc", "fx": 1.0, "fy": 1.0, "cx": 1.0, "cy": 1.0,
                              "array_width": 2, "array_height": 2, "derived": True})
        assert source.intrinsics.derived is True

    def test_replayed_header_keeps_the_same_session(self):
        """A reconnect replays the header with the same UUID. Treating it as a new session would
        discard tracker identity every time ADB hiccuped."""
        source = PhoneBridgeSource()
        header = {"session_uuid": "same-uuid", "fx": 1.0, "fy": 1.0, "cx": 1.0, "cy": 1.0,
                  "array_width": 2, "array_height": 2}
        source.ingest_header(header)
        source.ingest_header(header)
        assert source._session_uuid == "same-uuid"


class TestStallDetection:
    def test_fresh_source_is_not_stalled(self):
        source = PhoneBridgeSource()
        source.last_packet_ns = now_ns()
        assert source.is_stalled is False

    def test_silence_beyond_200ms_is_a_fault(self):
        source = PhoneBridgeSource()
        source.last_packet_ns = now_ns() - 300_000_000
        assert source.is_stalled is True

    def test_never_connected_is_not_reported_as_stalled(self):
        assert PhoneBridgeSource().is_stalled is False


class TestVisionSourceExclusivity:
    """'The phone must not become a third path.' (AR-01)"""

    def test_manager_registers_all_three_sources(self):
        manager = VisionSourceManager()
        manager.register(WebcamSource())
        manager.register(StandaloneExeSource())
        manager.register(PhoneBridgeSource())
        assert set(manager.sources) == {"webcam", "standalone_exe", "phone_bridge"}

    def test_one_live_source_raises_no_warning(self):
        manager = VisionSourceManager()
        manager.register(StandaloneExeSource())
        manager.sources["standalone_exe"].submit(b"jpeg")
        assert manager.check_exclusive() == ""

    def test_two_live_sources_are_reported_loudly(self):
        manager = VisionSourceManager()
        exe = StandaloneExeSource()
        phone = PhoneBridgeSource()
        exe.submit(b"jpeg")
        phone._frame_sock = object()          # simulate a connected subscriber
        manager.register(exe)
        manager.register(phone)
        warning = manager.check_exclusive()
        assert "MORE THAN ONE VISION SOURCE" in warning
        assert "AR-01" in warning

    def test_unknown_source_is_rejected(self):
        manager = VisionSourceManager()
        with pytest.raises(KeyError):
            manager.select("hologram")

    def test_env_selection_falls_back_to_webcam(self, monkeypatch):
        monkeypatch.setenv("VISION_SOURCE", "not_a_real_source")
        assert VisionSourceManager.from_env().active == "webcam"

    def test_env_selection_honours_a_valid_choice(self, monkeypatch):
        monkeypatch.setenv("VISION_SOURCE", "phone_bridge")
        assert VisionSourceManager.from_env().active == "phone_bridge"


class TestStandaloneExeSource:
    def test_submitted_frame_is_readable_once(self):
        source = StandaloneExeSource()
        source.submit(b"jpeg-bytes")
        assert source.read().jpeg == b"jpeg-bytes"
        assert source.read() is None

    def test_supplied_capture_timestamp_is_preserved(self):
        source = StandaloneExeSource()
        stamp = now_ns() - 50_000_000
        source.submit(b"x", capture_ns=stamp)
        assert source.read().capture_ns == stamp


class TestGPSAccuracyHonesty:
    """'Do not claim RTK accuracy anywhere in code, docs, or UI.'"""

    @pytest.fixture(scope="class")
    @classmethod
    def router(cls):
        from routing import RoutingEngine
        return RoutingEngine()

    def test_standard_fix_is_not_reported_as_rtk(self, router):
        fix = router.parse_gps_nmea(
            "$GNGGA,123519,2014.8680,N,08548.0660,E,1,08,0.9,545.4,M,46.9,M,,*5B")
        assert fix["is_rtk_fixed"] is False
        assert fix["fix_type"] == "standard GPS"
        assert fix["accuracy_m"] >= 4.0

    def test_rtk_fix_is_recognised(self, router):
        fix = router.parse_gps_nmea(
            "$GNGGA,123519,2014.8680,N,08548.0660,E,4,08,0.9,545.4,M,46.9,M,,*5E")
        assert fix["is_rtk_fixed"] is True
        assert fix["accuracy_m"] < 0.1

    def test_poor_hdop_widens_the_accuracy_estimate(self, router):
        good = router.parse_gps_nmea(
            "$GNGGA,123519,2014.8680,N,08548.0660,E,1,08,1.0,545.4,M,46.9,M,,*53")
        poor = router.parse_gps_nmea(
            "$GNGGA,123519,2014.8680,N,08548.0660,E,1,08,4.0,545.4,M,46.9,M,,*56")
        assert poor["accuracy_m"] > good["accuracy_m"]

    def test_legacy_name_still_works(self, router):
        """Renaming must not break the existing call sites."""
        assert router.parse_rtk_gps_nmea(
            "$GNGGA,123519,2014.8680,N,08548.0660,E,4,08,0.9,545.4,M,46.9,M,,*5E"
        )["latitude"] == pytest.approx(20.2478)

    def test_malformed_sentence_returns_empty(self, router):
        assert router.parse_gps_nmea("not a sentence") == {}
        assert router.parse_gps_nmea(
            "$GNGGA,123519,2014.8680,N,08548.0660,E,1,08,0.9,545.4,M,46.9,M,,*47"
        ) == {}


# ============================================================================================
# Wire format — added once the bridge repo's PROTOCOL.md was available (2026-08-19).
#
# Until then `_decode_frame` carried a provisional envelope (big-endian, JSON length prefix) that
# was documented as a placeholder. These tests pin the real thing: little-endian `<BQI`, packet
# types 0-7, and the payload layouts in PROTOCOL.md's "Packet types" table.
# ============================================================================================


def pack_packet(ptype: int, timestamp_ns: int, payload: bytes) -> bytes:
    """PROTOCOL.md "Framing" — 13-byte little-endian header, then the payload."""
    return struct.pack("<BQI", ptype, timestamp_ns, len(payload)) + payload


class TestPacketFraming:
    def test_header_is_little_endian_and_13_bytes(self):
        blob = pack_packet(0, 123456789, b"jpegbytes")
        assert len(blob) == 13 + 9
        ptype, ts, payload = PhoneBridgeSource.unpack_packet(blob)
        assert (ptype, ts, payload) == (0, 123456789, b"jpegbytes")

    def test_endianness_is_not_accidentally_symmetric(self):
        """A big-endian reader of this stream sees a plausible-looking but wrong timestamp rather
        than an error, which is why the byte order is asserted directly."""
        blob = pack_packet(1, 1, b"")
        assert blob[1:9] == b"\x01\x00\x00\x00\x00\x00\x00\x00"

    def test_truncated_payload_is_rejected_not_padded(self):
        blob = pack_packet(0, 5, b"12345")[:-2]
        with pytest.raises(ValueError, match="declares 5 payload bytes"):
            PhoneBridgeSource.unpack_packet(blob)

    def test_runt_packet_is_rejected(self):
        with pytest.raises(ValueError, match="shorter than the 13-byte header"):
            PhoneBridgeSource.unpack_packet(b"\x00\x01\x02")


class TestImuDecoding:
    """PROTOCOL.md "Type 1" — 21 bytes per sample, 25 for a rotation vector."""

    @staticmethod
    def _batch(samples):
        out = bytearray(struct.pack("<H", len(samples)))
        for sid, ts, x, y, z, w in samples:
            out += struct.pack("<BQfff", sid, ts, x, y, z)
            if sid == 2:
                out += struct.pack("<f", w)
        return bytes(out)

    def test_mixed_batch_decodes_with_per_sample_timestamps(self):
        payload = self._batch([(0, 1000, 0.1, 0.2, 0.3, None),
                               (2, 1005, 0.0, 0.0, 0.0, 1.0),
                               (1, 1010, 9.8, 0.0, 0.0, None)])
        samples = PhoneBridgeSource.decode_imu_batch(payload)
        assert [s["timestamp_ns"] for s in samples] == [1000, 1005, 1010]
        assert samples[0]["w"] is None
        assert samples[1]["w"] == pytest.approx(1.0)

    def test_sample_sizes_match_the_spec(self):
        assert PhoneBridgeSource._IMU_XYZ.size == 21
        assert PhoneBridgeSource._IMU_XYZ.size + PhoneBridgeSource._IMU_W.size == 25

    def test_truncated_batch_raises_rather_than_returning_what_it_read(self):
        """A short batch that decoded to 'whatever fitted' would feed a partial trajectory into
        dead reckoning, which drifts silently rather than failing."""
        payload = self._batch([(0, 1, 1.0, 2.0, 3.0, None)])[:-4]
        with pytest.raises(ValueError, match="truncated at sample 0"):
            PhoneBridgeSource.decode_imu_batch(payload)

    def test_rotation_vector_missing_w_raises(self):
        payload = struct.pack("<H", 1) + struct.pack("<BQfff", 2, 1, 0.0, 0.0, 0.0)
        with pytest.raises(ValueError, match="missing its w component"):
            PhoneBridgeSource.decode_imu_batch(payload)


class TestGpsDecoding:
    """PROTOCOL.md "Type 2" — 36 bytes, absent components are NaN."""

    def test_payload_is_36_bytes(self):
        assert PhoneBridgeSource._GPS.size == 36

    def test_fix_decodes(self):
        payload = struct.pack("<dddfff", 20.2478, 85.8011, 45.0, 3.2, 91.5, 1.4)
        fix = PhoneBridgeSource.decode_gps(payload, 999)
        assert fix["latitude"] == pytest.approx(20.2478)
        assert fix["accuracy_m"] == pytest.approx(3.2, abs=1e-4)
        assert fix["timestamp_ns"] == 999

    def test_nan_components_are_not_zeroed(self):
        """'A receiver must be able to distinguish "no bearing reported" from "heading due
        north".' Zeroing here is the failure mode the NaN exists to prevent."""
        nan = float("nan")
        payload = struct.pack("<dddfff", 20.0, 85.0, nan, 3.0, nan, nan)
        fix = PhoneBridgeSource.decode_gps(payload, 1)
        assert math.isnan(fix["bearing_deg"])
        assert math.isnan(fix["altitude_m"])

    def test_nan_components_are_dropped_from_telemetry_not_defaulted(self):
        nan = float("nan")
        source = PhoneBridgeSource()
        source.ingest_gps(PhoneBridgeSource.decode_gps(
            struct.pack("<dddfff", 20.0, 85.0, nan, 3.0, nan, nan), 1))
        out = source.gps_telemetry()
        assert "bearing_deg" not in out and "speed_mps" not in out and "altitude_m" not in out
        assert out["accuracy_m"] == pytest.approx(3.0)

    def test_phone_fix_never_claims_rtk(self):
        source = PhoneBridgeSource()
        source.ingest_gps(PhoneBridgeSource.decode_gps(
            struct.pack("<dddfff", 20.0, 85.0, 1.0, 3.0, 1.0, 1.0), 1))
        out = source.gps_telemetry()
        assert out["is_rtk_fixed"] is False
        assert "rtk" not in out["fix_type"].lower()

    def test_no_fix_yields_no_telemetry(self):
        assert PhoneBridgeSource().gps_telemetry() == {}


class TestDeviceStateDecoding:
    """PROTOCOL.md "Type 5" — 6 bytes, and the stream's heartbeat."""

    def test_payload_is_6_bytes(self):
        assert PhoneBridgeSource._DEVICE_STATE.size == 6

    def test_state_decodes(self):
        state = PhoneBridgeSource.decode_device_state(struct.pack("<BBf", 63, 3, 41.5), 7)
        assert state["battery_pct"] == 63
        assert state["thermal_status"] == 3
        assert state["cpu_temp_c"] == pytest.approx(41.5)

    def test_short_payload_raises(self):
        with pytest.raises(ValueError, match="expected 6"):
            PhoneBridgeSource.decode_device_state(b"\x01\x02", 0)


class TestGovernanceTelemetry:
    """INTEGRATION.md: 'Consume thermal_status. It is a real governance input.'"""

    @staticmethod
    def _source(battery=50, thermal=0, temp=float("nan")):
        source = PhoneBridgeSource()
        source.ingest_device_state(
            PhoneBridgeSource.decode_device_state(struct.pack("<BBf", battery, thermal, temp), 1))
        return source

    def test_no_state_yields_nothing_rather_than_a_default(self):
        """S3: asserting a battery level that does not exist could trigger a spurious INT8
        downgrade in energy::manage_quantization."""
        assert PhoneBridgeSource().governance_telemetry() == {}

    def test_battery_reaches_the_heartbeat_field_rust_reads(self):
        assert self._source(battery=17).governance_telemetry()["battery"] == pytest.approx(17.0)

    def test_severe_thermal_crosses_the_rust_throttle_threshold(self):
        """rust_governance/src/main.rs throttles above 85.0. Forwarding the raw PowerManager
        ordinal (3) would mean the phone could report SHUTDOWN and never trigger a throttle."""
        assert self._source(thermal=3).governance_telemetry()["thermal"] > 85.0

    def test_nominal_thermal_stays_below_the_threshold(self):
        for bucket in (0, 1, 2):
            assert self._source(thermal=bucket).governance_telemetry()["thermal"] < 85.0

    def test_thermal_scale_is_monotonic_across_all_seven_buckets(self):
        values = [PhoneBridgeSource.THERMAL_SCALE[b] for b in range(7)]
        assert values == sorted(values)

    def test_raw_ordinal_is_still_reported_alongside(self):
        out = self._source(thermal=4).governance_telemetry()
        assert out["thermal_status"] == 4
        assert out["thermal_source"] == "phone PowerManager"

    def test_nan_cpu_temp_is_omitted_not_serialised(self):
        """NaN is not valid JSON; serde would reject the whole heartbeat line, taking battery and
        confidence down with it. cpu_temp_c is NaN on this hardware."""
        out = self._source(temp=float("nan")).governance_telemetry()
        assert "cpu_temp_c" not in out
        json.dumps(out)

    def test_real_cpu_temp_is_passed_through(self):
        assert self._source(temp=44.5).governance_telemetry()["cpu_temp_c"] == pytest.approx(44.5)


class TestDeviceClock:
    """BUG-49 — the device and host epochs are unrelated, so an age taken against a raw device
    stamp is not approximate, it is meaningless."""

    def test_raw_device_stamp_would_produce_a_nonsense_age(self):
        """The phone booted long before this host: `now_ns() - capture_ns` is hours, not 0.1 s."""
        phone_boot_ns = now_ns() + 86_400_000_000_000        # phone uptime a day ahead of ours
        naive_age = (now_ns() - phone_boot_ns) / 1e9
        assert naive_age < -80_000       # clamps to 0.0, disabling forward prediction entirely

    def test_offset_recovers_a_realistic_age(self):
        """BUG-71. `host` must not be tied to the real `now_ns()`: `time.monotonic_ns()`'s origin
        is unspecified by Python and was ~340 s into this sandbox's clock, not the >1-day uptime
        the old `host = now_ns()` implicitly assumed. `host - skew` then went negative and tripped
        `observe()`'s deliberate "ignore nonpositive device stamps" guard (see
        `test_nonpositive_stamps_are_ignored` — that guard is correct and stays), so the offset
        was silently never recorded and the test degenerated into asserting the *unfixed* BUG-49
        behaviour it exists to catch. A fresh CI runner has low uptime too, so this was a real
        flake risk, not just a sandbox artifact. Use a synthetic baseline that is unconditionally
        larger than `skew` so the scenario is deterministic regardless of the host machine's clock."""
        clock = DeviceClock()
        skew = 86_400_000_000_000
        host = skew + 10_000_000_000          # skew + 10s headroom — never negative when offset
        clock.observe(host - skew, host_ns=host)             # a zero-queue reference packet
        frame = Frame(jpeg=b"x", capture_ns=host + 100_000_000 - skew,
                      clock_offset_ns=clock.offset_ns)
        assert 0.0 <= frame.age_s(reference_ns=host + 200_000_000) < 0.3

    def test_offset_only_ratchets_downward(self):
        """A burst of queueing must not inflate the baseline and report later frames as fresh."""
        clock = DeviceClock()
        clock.observe(1_000, host_ns=1_100)                  # offset 100
        clock.observe(2_000, host_ns=2_500)                  # offset 500 — queued, ignore
        assert clock.offset_ns == 100
        clock.observe(3_000, host_ns=3_050)                  # offset 50 — faster, adopt
        assert clock.offset_ns == 50

    def test_unknown_offset_is_zero_not_a_guess(self):
        clock = DeviceClock()
        assert clock.offset_ns == 0
        assert clock.is_estimated is False

    def test_nonpositive_stamps_are_ignored(self):
        clock = DeviceClock()
        clock.observe(0, host_ns=1_000)
        assert clock.is_estimated is False

    def test_capture_ns_is_still_the_untouched_device_stamp(self):
        """The offset is metadata alongside the stamp, never applied to it — `capture_ns` is what
        IMU samples and frame metadata are keyed on."""
        frame = Frame(jpeg=b"x", capture_ns=12345, clock_offset_ns=999)
        assert frame.capture_ns == 12345
        assert frame.host_capture_ns() == 12345 + 999


class TestHeadPose:
    """Spatial audio panning is computed from a ~100 ms old frame; the head has moved since."""

    @staticmethod
    def _yaw_quat(degrees):
        half = math.radians(degrees) / 2.0
        return (math.cos(half), 0.0, 0.0, math.sin(half))

    def _source_with_history(self):
        source = PhoneBridgeSource()
        for i, deg in enumerate((0.0, 10.0, 20.0, 30.0)):
            w, x, y, z = self._yaw_quat(deg)
            source.ingest_imu([{"sensor_id": 2, "timestamp_ns": 1_000 + i * 1_000,
                                "x": x, "y": y, "z": z, "w": w}])
        return source

    def test_yaw_extraction_matches_the_rotation_applied(self):
        assert quaternion_yaw_deg(self._yaw_quat(45.0)) == pytest.approx(45.0, abs=1e-6)
        assert quaternion_yaw_deg(self._yaw_quat(-90.0)) == pytest.approx(-90.0, abs=1e-6)

    def test_pose_is_interpolated_between_samples_not_snapped(self):
        source = self._source_with_history()
        pose = source.rotation_at(1_500)                      # midway between 0 deg and 10 deg
        assert quaternion_yaw_deg(pose) == pytest.approx(5.0, abs=0.01)

    def test_pose_at_capture_is_not_the_latest_pose(self):
        """The bug this prevents: using the current head pose for a frame taken 100 ms ago."""
        source = self._source_with_history()
        assert quaternion_yaw_deg(source.rotation_at(1_000)) == pytest.approx(0.0, abs=1e-6)
        assert quaternion_yaw_deg(source.rotation_at(4_000)) == pytest.approx(30.0, abs=1e-6)

    def test_yaw_delta_reports_the_turn_since_capture(self):
        source = self._source_with_history()
        assert source.head_yaw_delta_deg(1_000) == pytest.approx(30.0, abs=0.01)

    def test_delta_wraps_the_short_way_around(self):
        """A turn from +170 to -170 is 20 degrees, not 340. Unwrapped, it would swing a cue
        clean across the user."""
        source = PhoneBridgeSource()
        for i, deg in enumerate((170.0, -170.0)):
            w, x, y, z = self._yaw_quat(deg)
            source.ingest_imu([{"sensor_id": 2, "timestamp_ns": 1_000 + i * 1_000,
                                "x": x, "y": y, "z": z, "w": w}])
        assert abs(source.head_yaw_delta_deg(1_000)) == pytest.approx(20.0, abs=0.01)

    def test_no_history_degrades_to_no_correction(self):
        assert PhoneBridgeSource().head_yaw_delta_deg(1_000) == 0.0
        assert PhoneBridgeSource().rotation_at(1_000) is None

    def test_only_the_rotation_vector_is_retained(self):
        """Gyro and accel belong to the dead-reckoning bridge; keeping them here would give two
        components different ideas of the same trajectory."""
        source = PhoneBridgeSource()
        source.ingest_imu([{"sensor_id": 0, "timestamp_ns": 1, "x": 1.0, "y": 0.0,
                            "z": 0.0, "w": None},
                           {"sensor_id": 1, "timestamp_ns": 2, "x": 9.8, "y": 0.0,
                            "z": 0.0, "w": None}])
        assert source.rotation_at(1) is None

    def test_slerp_endpoints_are_exact(self):
        q0, q1 = self._yaw_quat(0.0), self._yaw_quat(90.0)
        assert quaternion_yaw_deg(slerp(q0, q1, 0.0)) == pytest.approx(0.0, abs=1e-6)
        assert quaternion_yaw_deg(slerp(q0, q1, 1.0)) == pytest.approx(90.0, abs=1e-6)

    def test_slerp_takes_the_short_arc(self):
        """Negating a quaternion gives the same orientation; interpolating without the sign fix
        rotates the long way round."""
        q0 = self._yaw_quat(10.0)
        q1 = tuple(-c for c in self._yaw_quat(20.0))
        assert quaternion_yaw_deg(slerp(q0, q1, 0.5)) == pytest.approx(15.0, abs=0.01)


class TestRealSessionHeader:
    """PROTOCOL.md "Type 6" in its nested form — a hand-built fixture.

    `TestRealDeviceHeader` at the end of this file is the authoritative one: it loads a type-6
    packet captured from an actual device. Where the two disagree, the device wins.
    """

    HEADER = {
        "protocol": {"version": 1, "endianness": "little", "header_size": 13},
        "session": {"uuid": "9f2c-real", "elapsed_realtime_ns": 5_000_000_000},
        "device": {"manufacturer": "samsung", "model": "SM-S711B"},
        "clock": {"camera_matches_sensors": True, "realtime_minus_uptime_ns": 0},
        # Key names match the real device header (tests/fixtures/real_session_header.json);
        # this fixture originally used shortened names guessed from PROTOCOL.md's prose, which is
        # exactly the mistake BUG-57 was. Keep the two in step.
        "camera": {"id": "0", "facing": "back",
                   "active_array_size": {"width": 4032, "height": 3024},
                   "pre_correction_active_array_size": {"width": 4032, "height": 3024},
                   "configured_output": {"width": 640, "height": 480}},
        "intrinsics": {"fx": 3200.0, "fy": 3200.0, "cx": 2016.0, "cy": 1512.0,
                       "skew": 0.0, "derived": False,
                       "source": "LENS_INTRINSIC_CALIBRATION",
                       "reference_frame": "pre_correction_active_array"},
        "intrinsics_output": {"fx": 508.0, "fy": 508.0, "cx": 320.0, "cy": 240.0,
                              "width": 640, "height": 480, "aspect_match": False},
        "distortion": {"k1": -0.02, "k2": 0.01, "k3": 0.0, "p1": 0.0, "p2": 0.0},
        "warnings": ["audio timestamp unavailable"],
    }

    def test_nested_intrinsics_are_read(self):
        source = PhoneBridgeSource()
        source.ingest_header(self.HEADER)
        assert source.intrinsics is not None

    def test_intrinsics_output_is_preferred_over_manual_rescaling(self):
        """'Use intrinsics_output rather than rescaling intrinsics by hand.' A width-ratio rescale
        of 3200 to 640/4032 gives ~508 by luck here, but the crop makes cy wrong: naive rescaling
        yields 240 only because this crop happens to be symmetric, and aspect_match is false
        precisely to say do not rely on that."""
        source = PhoneBridgeSource()
        source.ingest_header(self.HEADER)
        assert source.intrinsics.fx == pytest.approx(508.0)
        assert source.intrinsics.width == 640
        assert "LENS_INTRINSIC_CALIBRATION" in source.intrinsics.source

    def test_unavailable_intrinsics_are_refused_outright(self):
        """'A session with intrinsics.source == "unavailable" should be refused outright.'"""
        header = dict(self.HEADER)
        header["intrinsics"] = {"fx": None, "fy": None, "cx": None, "cy": None,
                                "derived": True, "source": "unavailable"}
        header.pop("intrinsics_output")
        source = PhoneBridgeSource()
        source.ingest_header(header)
        assert source.intrinsics is None

    def test_derived_intrinsics_are_flagged_from_the_nested_form(self):
        header = json.loads(json.dumps(self.HEADER))
        header["intrinsics"]["derived"] = True
        header["intrinsics"]["source"] = "LENS_INFO_AVAILABLE_FOCAL_LENGTHS + SENSOR_INFO_PHYSICAL_SIZE"
        source = PhoneBridgeSource()
        source.ingest_header(header)
        assert source.intrinsics.derived is True

    def test_clock_mismatch_is_recorded(self):
        header = json.loads(json.dumps(self.HEADER))
        header["clock"]["camera_matches_sensors"] = False
        source = PhoneBridgeSource()
        source.ingest_header(header)
        assert source.clock_ok is False
        assert source.status()["camera_matches_sensors"] is False

    def test_brown_conrady_distortion_is_read_in_spec_order(self):
        source = PhoneBridgeSource()
        source.ingest_header(self.HEADER)
        assert source.intrinsics.distortion == pytest.approx((-0.02, 0.01, 0.0, 0.0, 0.0))

    def test_warnings_are_retained_for_the_dashboard(self):
        source = PhoneBridgeSource()
        source.ingest_header(self.HEADER)
        assert "audio timestamp unavailable" in source.status()["warnings"]

    def test_session_uuid_comes_from_the_nested_session_block(self):
        source = PhoneBridgeSource()
        source.ingest_header(self.HEADER)
        assert source._session_uuid == "9f2c-real"

    def test_array_intrinsics_are_rescaled_when_no_output_block_is_present(self):
        header = json.loads(json.dumps(self.HEADER))
        header.pop("intrinsics_output")
        source = PhoneBridgeSource()
        source.ingest_header(header)
        assert source.intrinsics.fx == pytest.approx(3200.0 * 640 / 4032)
        assert source.intrinsics.width == 640


class TestFrameDecoding:
    def test_jpeg_frame_decodes_with_its_device_timestamp(self):
        source = PhoneBridgeSource()
        blob = pack_packet(0, 42_000_000_000, b"\xff\xd8jpegdata")
        frame = source._decode_frame(blob, json.dumps(
            {"frame_number": 17, "format": "jpeg", "width": 640, "height": 480,
             "iso": 640, "exposure_ns": 19_990_000}).encode())
        assert frame.jpeg == b"\xff\xd8jpegdata"
        assert frame.capture_ns == 42_000_000_000
        assert frame.sequence == 17
        assert frame.extra["iso"] == 640

    def test_wrong_packet_type_on_the_frame_lane_is_refused(self):
        source = PhoneBridgeSource()
        assert source._decode_frame(pack_packet(1, 1, b"notaframe")) is None
        assert source.drop_counter == 1

    def test_absent_metadata_is_counted_not_invented(self):
        source = PhoneBridgeSource()
        frame = source._decode_frame(pack_packet(0, 1_000, b"jpeg"), b"")
        assert frame is not None and frame.extra == {}
        assert source.metadata_unpaired == 1

    def test_zero_timestamp_is_rejected(self):
        """A frame with no usable device stamp cannot be fused, and stamping it on arrival would
        fold ~100 ms of network jitter into the sensor record."""
        source = PhoneBridgeSource()
        assert source._decode_frame(pack_packet(0, 0, b"jpeg")) is None

    def test_short_i420_buffer_is_dropped_rather_than_reshaped(self):
        """A short raw buffer reshaped to the declared size decodes as a sheared image that still
        looks like a photograph."""
        source = PhoneBridgeSource()
        meta = json.dumps({"format": "i420", "width": 64, "height": 48}).encode()
        frame = source._decode_frame(pack_packet(0, 1_000, b"\x00" * 100), meta)
        assert frame is None
        assert source.drop_counter == 1

    def test_frame_carries_the_clock_offset_it_was_decoded_under(self):
        source = PhoneBridgeSource()
        source.clock.observe(1_000, host_ns=1_500)
        frame = source._decode_frame(pack_packet(0, 2_000, b"jpeg"))
        assert frame.clock_offset_ns == source.clock.offset_ns

    def test_frame_gets_the_head_pose_from_its_own_capture_instant(self):
        source = PhoneBridgeSource()
        for i, deg in enumerate((0.0, 40.0)):
            half = math.radians(deg) / 2.0
            source.ingest_imu([{"sensor_id": 2, "timestamp_ns": 1_000 + i * 1_000,
                                "x": 0.0, "y": 0.0, "z": math.sin(half),
                                "w": math.cos(half)}])
        frame = source._decode_frame(pack_packet(0, 1_500, b"jpeg"))
        assert quaternion_yaw_deg(frame.rotation_quaternion) == pytest.approx(20.0, abs=0.05)


class TestStreamRouting:
    def test_device_state_packet_reaches_governance(self):
        source = PhoneBridgeSource()
        source.ingest_packet(pack_packet(5, 1_000, struct.pack("<BBf", 12, 4, float("nan"))))
        assert source.governance_telemetry()["battery"] == pytest.approx(12.0)

    def test_barometer_packet_is_retained_with_its_timestamp(self):
        source = PhoneBridgeSource()
        source.ingest_packet(pack_packet(3, 7_000, struct.pack("<f", 1013.25)))
        assert source.last_baro["pressure_hpa"] == pytest.approx(1013.25)
        assert source.last_baro["timestamp_ns"] == 7_000

    def test_audio_packets_are_counted_not_buffered(self):
        """mic_listener.py owns audio; a second ring buffer here would give two components a
        different idea of what the user just said."""
        source = PhoneBridgeSource()
        source.ingest_packet(pack_packet(4, 1_000, b"\x00" * 640))
        assert source.status()["audio_packets"] == 1

    def test_header_packet_routes_to_ingest_header(self):
        source = PhoneBridgeSource()
        source.ingest_packet(pack_packet(6, 1_000, json.dumps(
            TestRealSessionHeader.HEADER).encode()))
        assert source.intrinsics is not None

    def test_frame_metadata_on_the_stream_lane_is_a_no_op(self):
        """It is already paired to its frame by timestamp in the bridge process; re-pairing here
        would be a second, disagreeing implementation."""
        source = PhoneBridgeSource()
        source.ingest_packet(pack_packet(7, 1_000, b"{}"))

    def test_unknown_packet_type_raises(self):
        with pytest.raises(ValueError, match="unknown packet type 9"):
            PhoneBridgeSource().ingest_packet(pack_packet(9, 1, b""))

    def test_session_header_does_not_drag_the_clock_estimate(self):
        """Its timestamp is the connect instant, not a sample time; letting it in would bias the
        offset by the whole connection setup."""
        source = PhoneBridgeSource()
        source.ingest_packet(pack_packet(6, 1_000, b"{}"))
        assert source.clock.is_estimated is False

    def test_stall_detection_covers_non_frame_streams(self):
        """Camera frames stop when another app takes the camera while IMU keeps flowing. A
        frames-only stall check reports that identically to an unplugged cable."""
        source = PhoneBridgeSource()
        source.last_packet_ns = now_ns() - 300_000_000
        assert source.is_stalled is True
        source.last_packet_ns = now_ns()
        assert source.is_stalled is False


class TestBridgeRoundTrip:
    """End-to-end across both repos: bytes produced the way the phone produces them, decoded by
    the real `receiver.py`, republished by `phone_bridge_process.Republisher`, and decoded again by
    `PhoneBridgeSource`. The failure this guards against is the one the earlier pass refused to
    risk — two sides that each look correct and disagree about the wire."""

    @staticmethod
    def _receiver_module():
        return pytest.importorskip("receiver") if _RECEIVER_ON_PATH else pytest.skip(
            "phone-bridge receiver.py not found; set PHONE_BRIDGE_REPO")

    def _pump(self, packets):
        """Feed raw packets through Receiver -> Republisher and collect what would be published."""
        receiver_mod = self._receiver_module()
        from bridges import phone_bridge_process as bridge

        collected = []

        class _Collector:
            def send_multipart(self, parts, flags=0):
                collected.append([bytes(p) for p in parts])

            def setsockopt(self, *a):
                pass

            def bind(self, *a):
                pass

        pub = bridge.Republisher.__new__(bridge.Republisher)
        pub.sock = _Collector()
        pub.endpoint = "test"
        pub.strict_intrinsics = False
        pub.header = None
        pub._header_blob = None
        pub._header_sent_at = 0.0
        pub.session_ok = True
        pub.counts = {name.decode(): 0 for name in bridge.TOPICS.values()}
        pub.dropped_frames = 0
        pub._last_state_ns = 0

        receiver = receiver_mod.Receiver()
        bridge.bind_callbacks(receiver, pub)
        for packet in packets:
            receiver._dispatch(packet)
        return collected, receiver_mod

    def test_header_size_agrees_between_the_two_repos(self):
        receiver_mod = self._receiver_module()
        assert receiver_mod.PACKET_HEADER_SIZE == PhoneBridgeSource.PACKET_HEADER_SIZE
        assert receiver_mod.PACKET_HEADER.format == PhoneBridgeSource.PACKET_HEADER.format

    def test_packet_type_numbers_agree(self):
        receiver_mod = self._receiver_module()
        assert receiver_mod.TYPE_CAMERA_FRAME == PhoneBridgeSource.TYPE_FRAME
        assert receiver_mod.TYPE_IMU_BATCH == PhoneBridgeSource.TYPE_IMU
        assert receiver_mod.TYPE_GPS_FIX == PhoneBridgeSource.TYPE_GPS
        assert receiver_mod.TYPE_BAROMETER == PhoneBridgeSource.TYPE_BARO
        assert receiver_mod.TYPE_AUDIO == PhoneBridgeSource.TYPE_AUDIO
        assert receiver_mod.TYPE_DEVICE_STATE == PhoneBridgeSource.TYPE_DEVSTATE
        assert receiver_mod.TYPE_SESSION_HEADER == PhoneBridgeSource.TYPE_HEADER
        assert receiver_mod.TYPE_FRAME_METADATA == PhoneBridgeSource.TYPE_FRAMEMETA

    def test_frame_and_metadata_survive_the_round_trip_paired(self):
        receiver_mod = self._receiver_module()
        meta = {"frame_number": 91, "format": "jpeg", "width": 640, "height": 480, "iso": 800}
        packets = [
            receiver_mod.Packet(7, 55_000, json.dumps(meta).encode()),
            receiver_mod.Packet(0, 55_000, b"\xff\xd8jpeg-payload"),
        ]
        collected, _ = self._pump(packets)
        frame_msgs = [m for m in collected if m[0] == b"frame"]
        assert len(frame_msgs) == 1

        source = PhoneBridgeSource()
        frame = source._decode_frame(frame_msgs[0][1], frame_msgs[0][2])
        assert frame.capture_ns == 55_000
        assert frame.jpeg == b"\xff\xd8jpeg-payload"
        assert frame.sequence == 91
        assert frame.extra["iso"] == 800

    def test_mismatched_metadata_is_not_bound_to_the_next_frame(self):
        """'Wrong exposure and ISO silently bound to the wrong image is worse than no metadata at
        all.' The frame here carries a different timestamp than the metadata before it."""
        receiver_mod = self._receiver_module()
        packets = [
            receiver_mod.Packet(7, 55_000, json.dumps({"iso": 800}).encode()),
            receiver_mod.Packet(0, 66_000, b"jpeg"),
        ]
        collected, _ = self._pump(packets)
        frame_msg = [m for m in collected if m[0] == b"frame"][0]
        assert frame_msg[2] == b""
        source = PhoneBridgeSource()
        assert source._decode_frame(frame_msg[1], frame_msg[2]).extra == {}

    def test_imu_batch_survives_re_encoding_byte_for_byte(self):
        """The bridge re-encodes IMU because Receiver hands over decoded samples. Any drift in that
        re-encoding would show up as a plausible but wrong trajectory."""
        receiver_mod = self._receiver_module()
        payload = (struct.pack("<H", 2)
                   + struct.pack("<BQfff", 0, 1_000, 0.5, -0.25, 0.125)
                   + struct.pack("<BQfff", 2, 1_005, 0.0, 0.0, 0.70710678)
                   + struct.pack("<f", 0.70710678))
        collected, _ = self._pump([receiver_mod.Packet(1, 1_000, payload)])
        imu_msg = [m for m in collected if m[0] == b"imu"][0]
        _, _, republished = PhoneBridgeSource.unpack_packet(imu_msg[1])
        assert republished == payload

        samples = PhoneBridgeSource.decode_imu_batch(republished)
        assert samples[0]["x"] == pytest.approx(0.5)
        assert samples[1]["w"] == pytest.approx(0.70710678, abs=1e-6)

    def test_gps_nan_survives_the_round_trip_as_nan(self):
        receiver_mod = self._receiver_module()
        nan = float("nan")
        payload = struct.pack("<dddfff", 20.2478, 85.8011, nan, 3.5, nan, nan)
        collected, _ = self._pump([receiver_mod.Packet(2, 2_000, payload)])
        gps_msg = [m for m in collected if m[0] == b"gps"][0]
        _, ts, republished = PhoneBridgeSource.unpack_packet(gps_msg[1])
        fix = PhoneBridgeSource.decode_gps(republished, ts)
        assert fix["latitude"] == pytest.approx(20.2478)
        assert math.isnan(fix["bearing_deg"])

    def test_device_state_survives_the_round_trip(self):
        receiver_mod = self._receiver_module()
        collected, _ = self._pump([
            receiver_mod.Packet(5, 3_000, struct.pack("<BBf", 44, 3, float("nan")))])
        msg = [m for m in collected if m[0] == b"devstate"][0]
        _, ts, payload = PhoneBridgeSource.unpack_packet(msg[1])
        state = PhoneBridgeSource.decode_device_state(payload, ts)
        assert state["battery_pct"] == 44 and state["thermal_status"] == 3

    def test_audio_payload_is_forwarded_untouched(self):
        receiver_mod = self._receiver_module()
        pcm = bytes(range(256)) * 2 + bytes(128)          # 640 bytes, one 20 ms packet
        collected, _ = self._pump([receiver_mod.Packet(4, 4_000, pcm)])
        msg = [m for m in collected if m[0] == b"audio"][0]
        _, _, payload = PhoneBridgeSource.unpack_packet(msg[1])
        assert payload == pcm
        assert len(payload) == 640

    def test_a_full_session_replays_through_the_stream_lane(self):
        """The shape `poll_streams` sees in production, minus the socket."""
        receiver_mod = self._receiver_module()
        packets = [
            receiver_mod.Packet(6, 0, json.dumps(TestRealSessionHeader.HEADER).encode()),
            receiver_mod.Packet(5, 1_000, struct.pack("<BBf", 31, 3, float("nan"))),
            receiver_mod.Packet(3, 1_100, struct.pack("<f", 1009.5)),
            receiver_mod.Packet(2, 1_200, struct.pack(
                "<dddfff", 20.2478, 85.8011, 45.0, 4.1, float("nan"), 1.3)),
        ]
        collected, _ = self._pump(packets)
        source = PhoneBridgeSource()
        for parts in collected:
            source.ingest_packet(parts[1])

        assert source.intrinsics is not None and source.intrinsics.derived is False
        assert source.governance_telemetry()["thermal"] > 85.0
        assert source.last_baro["pressure_hpa"] == pytest.approx(1009.5)
        gps = source.gps_telemetry()
        assert gps["accuracy_m"] == pytest.approx(4.1, abs=1e-4)
        assert "bearing_deg" not in gps
        assert source.status()["intrinsics_derived"] is False


# ============================================================================================
# Transport defects (BUG-50/51/52). None of these are decoder bugs, which is why they survived a
# green unit suite: each one is a property of how the two processes are wired together, and all
# three were found by running the real bridge process against a recorded session. They are pinned
# here so the next refactor of `read()` or `Republisher` cannot quietly reintroduce them.
# ============================================================================================


class _FakeFrameSocket:
    """Stands in for a zmq SUB socket. Raises the real `zmq.Again` when drained."""

    def __init__(self, messages):
        self.messages = list(messages)

    def recv_multipart(self, flags=0):
        import zmq
        if not self.messages:
            raise zmq.Again()
        return self.messages.pop(0)


class TestFrameLaneTransport:
    def test_frame_socket_is_not_conflated(self, monkeypatch):
        """BUG-50: ZMQ_CONFLATE silently discards every multipart message, and topic-plus-payload
        is multipart — the frame lane delivered nothing while every counter read zero. Newest-frame
        semantics come from the drain in `read()` instead.

        Asserted against the options the socket is actually handed, not against the source text:
        the comment explaining the removal contains the word."""
        import zmq

        applied = []

        class _RecordingSocket:
            def setsockopt(self, opt, value):
                applied.append((opt, value))

            def connect(self, endpoint):
                pass

        class _RecordingContext:
            @staticmethod
            def instance():
                return _RecordingContext()

            def socket(self, kind):
                return _RecordingSocket()

        monkeypatch.setattr(zmq, "Context", _RecordingContext)
        PhoneBridgeSource().start()

        options = [opt for opt, _ in applied]
        assert zmq.CONFLATE not in options
        assert zmq.RCVHWM in options

    def test_drain_returns_the_newest_frame_and_counts_the_rest(self):
        source = PhoneBridgeSource()
        source._frame_sock = _FakeFrameSocket([
            [b"frame", pack_packet(0, 1_000, b"old")],
            [b"frame", pack_packet(0, 2_000, b"newer")],
            [b"frame", pack_packet(0, 3_000, b"newest")],
        ])
        frame = source.read()
        assert frame.jpeg == b"newest"
        assert source.drop_counter == 2

    def test_framemeta_does_not_displace_a_frame(self):
        """BUG-52: SUB subscriptions are PREFIX matches and "framemeta" starts with "frame". A
        metadata packet arriving after a frame became the last message in the drain, so the image
        was thrown away and `read()` returned None — a dropped frame with no drop recorded."""
        source = PhoneBridgeSource()
        source._frame_sock = _FakeFrameSocket([
            [b"frame", pack_packet(0, 1_000, b"the-real-frame")],
            [b"framemeta", pack_packet(7, 1_000, b"{}")],
        ])
        frame = source.read()
        assert frame is not None
        assert frame.jpeg == b"the-real-frame"

    def test_only_framemeta_available_yields_no_frame_and_no_drop(self):
        source = PhoneBridgeSource()
        source._frame_sock = _FakeFrameSocket([[b"framemeta", pack_packet(7, 1_000, b"{}")]])
        assert source.read() is None
        assert source.drop_counter == 0

    def test_empty_queue_returns_none(self):
        source = PhoneBridgeSource()
        source._frame_sock = _FakeFrameSocket([])
        assert source.read() is None


class TestHeaderRetention:
    """BUG-51: 'published once and retained; every consumer must be able to fetch the current
    one.' Published once over PUB/SUB is neither — the header is the first packet on the wire and
    so the most likely to be lost to ZMQ's slow joiner, and a consumer attaching later never sees
    another. The session then runs with no intrinsics and reports a calibrated camera as
    unusable."""

    @staticmethod
    def _publisher():
        if not _RECEIVER_ON_PATH:
            pytest.skip("phone-bridge receiver.py not found; set PHONE_BRIDGE_REPO")
        from bridges import phone_bridge_process as bridge

        sent = []

        class _Collector:
            def send_multipart(self, parts, flags=0):
                sent.append([bytes(p) for p in parts])

        pub = bridge.Republisher.__new__(bridge.Republisher)
        pub.sock = _Collector()
        pub.endpoint = "test"
        pub.strict_intrinsics = False
        pub.header = None
        pub._header_blob = None
        pub._header_sent_at = 0.0
        pub.session_ok = True
        pub.counts = {name.decode(): 0 for name in bridge.TOPICS.values()}
        pub.dropped_frames = 0
        pub._last_state_ns = 0
        return pub, sent

    def test_header_is_republished_after_the_interval(self):
        pub, sent = self._publisher()
        pub.on_session_header(TestRealSessionHeader.HEADER)
        assert len([m for m in sent if m[0] == b"header"]) == 1

        pub._header_sent_at -= (pub.HEADER_REPUBLISH_S + 0.01)
        pub.on_barometer(1013.0, 5_000)
        assert len([m for m in sent if m[0] == b"header"]) == 2

    def test_header_is_not_republished_on_every_packet(self):
        """At 30 fps a re-announce per packet would put ~4 KB of JSON on the wire 30 times a
        second, for a value that changes once per connection."""
        pub, sent = self._publisher()
        pub.on_session_header(TestRealSessionHeader.HEADER)
        for i in range(30):
            pub.on_barometer(1013.0, i)
        assert len([m for m in sent if m[0] == b"header"]) == 1

    def test_republished_header_is_byte_identical(self):
        """It must carry the same session UUID: `ingest_header` recognises that as a replay and
        preserves tracker identity, where a new UUID would reset it twice a second."""
        pub, sent = self._publisher()
        pub.on_session_header(TestRealSessionHeader.HEADER)
        pub._header_sent_at -= (pub.HEADER_REPUBLISH_S + 0.01)
        pub.on_barometer(1013.0, 5_000)
        headers = [m for m in sent if m[0] == b"header"]
        assert headers[0][1] == headers[1][1]

        source = PhoneBridgeSource()
        source.ingest_packet(headers[0][1])
        source.ingest_packet(headers[1][1])
        assert source._session_uuid == "9f2c-real"
        assert source.intrinsics is not None

    def test_republish_is_a_no_op_before_any_header_arrives(self):
        pub, sent = self._publisher()
        pub.on_barometer(1013.0, 1)
        assert [m for m in sent if m[0] == b"header"] == []


class TestPortAllocation:
    def test_bridge_does_not_default_to_the_port_rust_owns(self):
        """The bridge repo documents `adb forward tcp:9000 tcp:9000`, but rust_governance binds
        TCP :9000 on this machine and `main.py` connects to it at startup. Following the doc
        verbatim makes the two fight for the port, and the loser is decided by boot order."""
        if not _RECEIVER_ON_PATH:
            pytest.skip("phone-bridge receiver.py not found; set PHONE_BRIDGE_REPO")
        from bridges import phone_bridge_process as bridge
        assert bridge.DEFAULT_PHONE_PORT != 9000

    def test_publish_endpoint_is_the_documented_one(self):
        if not _RECEIVER_ON_PATH:
            pytest.skip("phone-bridge receiver.py not found; set PHONE_BRIDGE_REPO")
        from bridges import phone_bridge_process as bridge
        assert bridge.DEFAULT_PUB_ENDPOINT.endswith(":5560")

    def test_topic_table_covers_all_eight_streams(self):
        if not _RECEIVER_ON_PATH:
            pytest.skip("phone-bridge receiver.py not found; set PHONE_BRIDGE_REPO")
        from bridges import phone_bridge_process as bridge
        assert set(t.decode() for t in bridge.TOPICS.values()) == set(PhoneBridgeSource.TOPICS)


# ============================================================================================
# Wiring defects (BUG-53/54). Both are "the parts exist and nothing connects them" — the decoders,
# the seam and the exclusivity guard were all real and all unreachable. Neither shows up in a
# decoder test, which is why they survived a suite that was green on 119 phone-bridge assertions.
# ============================================================================================


class TestCaptureLoopSelection:
    """BUG-53: nothing ever called `select()`, `start()` or `read()`, so `VISION_SOURCE` set a
    telemetry label and nothing else. The phone could not deliver one frame."""

    def test_phone_bridge_is_pulled_by_default(self, monkeypatch):
        """Pulling is the only way phone frames enter — there is no client pushing them."""
        monkeypatch.delenv("VISION_CAPTURE_LOOP", raising=False)
        assert VisionSourceManager.capture_loop_wanted("phone_bridge") is True

    def test_webcam_is_not_pulled_by_default(self, monkeypatch):
        """/ws/stream already supplies frames from the client's camera. Opening a local one too
        would put two live sources in the system — the AR-01 condition itself."""
        monkeypatch.delenv("VISION_CAPTURE_LOOP", raising=False)
        assert VisionSourceManager.capture_loop_wanted("webcam") is False

    def test_standalone_exe_is_not_pulled(self, monkeypatch):
        """It owns its own camera loop and pushes telemetry on UDP :5558. Nothing to pull."""
        monkeypatch.delenv("VISION_CAPTURE_LOOP", raising=False)
        assert VisionSourceManager.capture_loop_wanted("standalone_exe") is False

    def test_override_forces_the_loop_on(self, monkeypatch):
        monkeypatch.setenv("VISION_CAPTURE_LOOP", "1")
        assert VisionSourceManager.capture_loop_wanted("webcam") is True

    def test_override_forces_the_loop_off(self, monkeypatch):
        monkeypatch.setenv("VISION_CAPTURE_LOOP", "off")
        assert VisionSourceManager.capture_loop_wanted("phone_bridge") is False

    def test_select_actually_starts_the_source(self):
        """`from_env()` only registers and records a choice; `select()` is what opens sockets."""
        manager = VisionSourceManager()
        started = []

        class _FakeSource:
            name = "fake"
            is_available = False

            def start(self):
                started.append("start")

            def stop(self):
                started.append("stop")

        manager.register(_FakeSource())
        manager.select("fake")
        assert started == ["start"]
        assert manager.active == "fake"

    def test_from_env_does_not_start_anything(self, monkeypatch):
        """Explicitly pinned: constructing the manager must not open a camera as a side effect."""
        monkeypatch.setenv("VISION_SOURCE", "phone_bridge")
        manager = VisionSourceManager.from_env()
        assert manager.sources["phone_bridge"].is_available is False


class TestStandaloneExeLiveness:
    """BUG-54: `is_available` meant "a frame is in `_latest`", and nothing ever called `submit()`
    — the exe publishes scene telemetry on :5558, not JPEGs. The source reported itself dead at
    all times, so `check_exclusive()` could not detect the one overlap it was written for."""

    def test_fresh_source_is_not_live(self):
        assert StandaloneExeSource().is_available is False

    def test_telemetry_marks_it_live(self):
        source = StandaloneExeSource()
        source.mark_active()
        assert source.is_available is True

    def test_liveness_expires_after_two_missed_broadcasts(self):
        """The exe broadcasts every 5 s; 10 s of silence is the earliest point at which "stopped"
        beats "the next packet is late"."""
        source = StandaloneExeSource()
        source.mark_active()
        source.last_telemetry_ns = now_ns() - 11_000_000_000
        assert source.is_available is False

    def test_a_submitted_frame_still_counts_as_live(self):
        source = StandaloneExeSource()
        source.submit(b"jpeg")
        assert source.is_available is True

    def test_exclusivity_guard_can_now_actually_fire(self):
        """The scenario AR-01 was written for: the exe running its own camera loop while the phone
        bridge is also subscribed. Before this, the exe half was invisible and the warning was
        unreachable."""
        manager = VisionSourceManager()
        exe = StandaloneExeSource()
        phone = PhoneBridgeSource()
        manager.register(exe)
        manager.register(phone)
        manager.active = "phone_bridge"

        assert manager.check_exclusive() == ""          # only the phone is live
        exe.mark_active()
        phone._frame_sock = object()
        warning = manager.check_exclusive()
        assert "MORE THAN ONE VISION SOURCE" in warning
        assert "standalone_exe" in warning and "phone_bridge" in warning


class TestHeaderReplayIsQuiet:
    """BUG-55: the bridge re-announces the retained header twice a second so a late consumer can
    still obtain intrinsics (BUG-51). Re-running the full ingest each time printed the session
    warnings, the aspect-mismatch note and a "replayed" line at 2 Hz — ~7000 lines on a
    twenty-minute walk, burying every real warning under an unchanging one."""

    def test_identical_header_is_a_no_op_beyond_a_counter(self, capsys):
        source = PhoneBridgeSource()
        source.ingest_header(TestRealSessionHeader.HEADER)
        capsys.readouterr()

        for _ in range(20):
            source.ingest_header(TestRealSessionHeader.HEADER)
        assert capsys.readouterr().out == ""
        assert source.header_replays == 20

    def test_intrinsics_survive_the_replays(self):
        source = PhoneBridgeSource()
        source.ingest_header(TestRealSessionHeader.HEADER)
        before = source.intrinsics
        source.ingest_header(TestRealSessionHeader.HEADER)
        assert source.intrinsics is before

    def test_a_changed_header_is_re_read_and_announced(self, capsys):
        """Quiet must not mean deaf: a genuinely new header — a reconnect after the camera was
        reconfigured — has to be parsed and said out loud."""
        source = PhoneBridgeSource()
        source.ingest_header(TestRealSessionHeader.HEADER)
        capsys.readouterr()

        changed = json.loads(json.dumps(TestRealSessionHeader.HEADER))
        changed["intrinsics_output"]["fx"] = 480.0
        source.ingest_header(changed)
        assert source.intrinsics.fx == pytest.approx(480.0)
        assert "re-reading it" in capsys.readouterr().out

    def test_a_new_session_is_always_announced(self, capsys):
        source = PhoneBridgeSource()
        source.ingest_header(TestRealSessionHeader.HEADER)
        capsys.readouterr()

        other = json.loads(json.dumps(TestRealSessionHeader.HEADER))
        other["session"]["uuid"] = "a-different-session"
        source.ingest_header(other)
        assert "New phone session a-different-session" in capsys.readouterr().out

    def test_replay_count_is_visible_in_status(self):
        source = PhoneBridgeSource()
        source.ingest_header(TestRealSessionHeader.HEADER)
        source.ingest_header(TestRealSessionHeader.HEADER)
        assert source.status()["header_replays"] == 1


# ============================================================================================
# Real-device header (BUG-56/57/58). `fixtures/real_session_header.json` is the actual type-6
# packet from a Galaxy S23 FE session, not something written from the spec. Every defect in this
# block was invisible to synthetic data because the synthetic data used the key names the prose
# implies rather than the ones the app emits.
# ============================================================================================


def _real_header():
    path = os.path.join(os.path.dirname(__file__), "fixtures", "real_session_header.json")
    if not os.path.isfile(path):
        pytest.skip("real_session_header.json fixture not present")
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


class TestRealDeviceHeader:
    def test_session_id_is_read_from_the_key_the_device_actually_uses(self):
        """BUG-56: the real key is `session.id`. PROTOCOL.md's prose says "session UUID", and
        reading only `uuid`/`session_uuid` made every real session identify as None — so reconnect
        detection compared None to None and took the "same session" branch by accident."""
        source = PhoneBridgeSource()
        source.ingest_header(_real_header())
        assert source._session_uuid == "148d9851-6747-4424-9329-b04b43d855e9"

    def test_a_different_session_id_is_seen_as_a_new_session(self, capsys):
        source = PhoneBridgeSource()
        source.ingest_header(_real_header())
        capsys.readouterr()
        other = _real_header()
        other["session"]["id"] = "00000000-0000-0000-0000-000000000000"
        source.ingest_header(other)
        assert "New phone session 00000000" in capsys.readouterr().out

    def test_real_intrinsics_are_accepted_and_not_derived(self):
        source = PhoneBridgeSource()
        source.ingest_header(_real_header())
        assert source.intrinsics is not None
        assert source.intrinsics.derived is False
        assert "LENS_INTRINSIC_CALIBRATION" in source.intrinsics.source

    def test_output_intrinsics_are_used_at_the_configured_resolution(self):
        """The device reports fx=2873.6 against its 4080-wide array and fx=450.8 for the 640-wide
        output. Using the array figure on an output-resolution bbox is a 6.4x scale error on every
        distance."""
        source = PhoneBridgeSource()
        source.ingest_header(_real_header())
        assert source.intrinsics.fx == pytest.approx(450.757, abs=0.01)
        assert (source.intrinsics.width, source.intrinsics.height) == (640, 480)

    def test_invalid_output_intrinsics_are_refused(self):
        """BUG-58: the header carries `valid`. Taking fx without checking it would use output
        intrinsics the device has itself declared unusable."""
        header = _real_header()
        header["intrinsics_output"]["valid"] = False
        source = PhoneBridgeSource()
        source.ingest_header(header)
        # Falls back to rescaling the array intrinsics — which must land on the same answer.
        assert source.intrinsics.fx == pytest.approx(450.75, abs=1.0)

    def test_array_fallback_uses_the_real_key_names(self):
        """BUG-57: the real keys are `pre_correction_active_array_size` / `active_array_size`. With
        the guessed short names every lookup returned 0, the rescale was skipped as degenerate, and
        array-resolution fx was applied to a 640-wide frame — 6.4x wrong on every TTC, in the
        direction that reports hazards further away than they are."""
        header = _real_header()
        header.pop("intrinsics_output")
        source = PhoneBridgeSource()
        source.ingest_header(header)
        assert source.intrinsics.width == 640
        assert source.intrinsics.fx == pytest.approx(2873.578 * 640 / 4080, abs=0.1)

    def test_the_two_intrinsics_paths_agree_on_this_device(self):
        """A crosscheck rather than a regression: the header's own centre-crop-then-scale model and
        a plain width-ratio rescale must match when `aspect_match` is true. If they ever diverge
        here, one of the two is being read wrongly."""
        with_output = PhoneBridgeSource()
        with_output.ingest_header(_real_header())
        header = _real_header()
        header.pop("intrinsics_output")
        rescaled = PhoneBridgeSource()
        rescaled.ingest_header(header)
        assert with_output.intrinsics.fx == pytest.approx(rescaled.intrinsics.fx, rel=0.002)

    def test_clock_domains_match_on_this_device(self):
        source = PhoneBridgeSource()
        source.ingest_header(_real_header())
        assert source.clock_ok is True

    def test_brown_conrady_coefficients_are_read(self):
        source = PhoneBridgeSource()
        source.ingest_header(_real_header())
        assert source.intrinsics.distortion[0] == pytest.approx(0.08708, abs=1e-4)
        assert len(source.intrinsics.distortion) == 5

    def test_unavailable_distortion_is_not_reported_as_five_zeros(self):
        header = _real_header()
        header["distortion"] = {"available": False, "k1": 0, "k2": 0, "k3": 0, "p1": 0, "p2": 0}
        source = PhoneBridgeSource()
        source.ingest_header(header)
        assert source.intrinsics.distortion == ()

    def test_configured_output_matches_what_the_decoder_assumes(self):
        header = _real_header()
        assert header["camera"]["configured_output"]["format"] == "JPEG"
        assert header["protocol"]["packet_header_bytes"] == PhoneBridgeSource.PACKET_HEADER_SIZE
        assert header["protocol"]["endian"] == "little"


class TestSharedClockBaseline:
    """The single DeviceClock shared across streams is load-bearing, not incidental.

    Measured live: frames read 84 ms median / 104 ms p99 older than the freshest packet on the
    link. Per-stream clocks would set each baseline from that stream's own fastest packet, frames
    would measure ~0 ms old, and forward prediction would silently switch off.
    """

    def test_one_clock_serves_frames_and_streams(self):
        source = PhoneBridgeSource()
        assert source.clock is not None
        # A stream packet and a frame must both move the same estimator.
        source.ingest_packet(pack_packet(3, 1_000, struct.pack("<f", 1013.0)))
        after_stream = source.clock.samples
        source._decode_frame(pack_packet(0, 2_000, b"jpeg"))
        assert source.clock.samples == after_stream + 1

    def test_a_fresh_stream_makes_frames_measure_older(self):
        """The property itself: an IMU packet arriving with less lag lowers the baseline, and the
        frame's reported age rises to reflect how far behind the picture really is."""
        source = PhoneBridgeSource()
        host = now_ns()
        # IMU sampled 1 ms before it arrived; the frame was captured 100 ms before it arrived.
        source.clock.observe(host - 1_000_000, host_ns=host)
        frame = Frame(jpeg=b"x", capture_ns=host - 100_000_000,
                      clock_offset_ns=source.clock.offset_ns)
        age_ms = frame.age_s(reference_ns=host) * 1000.0
        assert 95.0 < age_ms < 100.0

    def test_without_the_fresh_stream_the_frame_looks_new(self):
        """The failure mode, stated as a test: with only frames feeding the clock, the fastest
        frame defines zero and the age collapses — forward_predict() becomes a no-op."""
        source = PhoneBridgeSource()
        host = now_ns()
        source.clock.observe(host - 100_000_000, host_ns=host)      # frames only
        frame = Frame(jpeg=b"x", capture_ns=host - 100_000_000,
                      clock_offset_ns=source.clock.offset_ns)
        assert frame.age_s(reference_ns=host) * 1000.0 == pytest.approx(0.0, abs=0.001)
