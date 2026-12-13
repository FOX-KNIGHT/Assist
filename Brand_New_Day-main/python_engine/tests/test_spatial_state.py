"""ADMIN-05: the operator's aerial view must not invent geometry.

This module's whole risk is that a clean diagram is far more persuasive than a sentence. An
operator looking at a tidy 3D scene will believe metre-accurate positions are being tracked, so
every field here has to be either measured or absent.

The data is real and was already being discarded: every tracked detection carries `depth_m`
(forward) and `lateral_m` (sideways) in metres relative to the camera, which is a bird's-eye
position in the user's own frame. No new model, no second pipeline — a reshape of what the tracker
already produced.
"""
import time

import pytest

import spatial_state as sp
from spatial_state import build_spatial_state, object_from_detection


def det(**kw):
    base = {"track_id": 7, "label": "person", "confidence": 0.9, "hazard_level": 1,
            "depth_m": 3.0, "lateral_m": 1.0, "velocity": (0.0, 0.0, -1.5),
            "depth_from_real_intrinsics": True, "depth_is_trustworthy": True}
    base.update(kw)
    return base


class TestMeasuredGeometry:
    def test_a_measured_object_carries_a_position(self):
        o = object_from_detection(det())
        assert o["relative_x_m"] == 1.0 and o["relative_z_m"] == 3.0
        assert o["distance_m"] == pytest.approx(3.16, abs=0.01)
        assert o["depth_confidence"] == sp.DEPTH_MEASURED

    def test_bearing_is_positive_to_the_right(self):
        """Matches `speech_composer._side_of`, so the operator's 'right' and the user's are the
        same thing."""
        assert object_from_detection(det(lateral_m=1.0))["bearing_deg"] > 0
        assert object_from_detection(det(lateral_m=-1.0))["bearing_deg"] < 0
        assert object_from_detection(det(lateral_m=0.0))["bearing_deg"] == 0.0

    def test_closing_speed_is_positive_when_approaching(self):
        """C++ reports velocityZ < 0 for closing; the operator is shown a positive closing speed,
        the same convention main.py negates into for the Julia dispatch."""
        assert object_from_detection(det(velocity=(0.0, 0.0, -2.0)))["closing_speed_mps"] == 2.0
        assert object_from_detection(det(velocity=(0.0, 0.0, 1.0)))["closing_speed_mps"] == -1.0


class TestItRefusesToInventGeometry:
    def test_a_relative_depth_obstacle_gets_no_range(self):
        """The depth model has no metric scale at all. A plausible-looking metre value here is
        the exact fabrication this module exists to avoid."""
        o = object_from_detection(det(depth_is_relative=True, depth_m=2.0))
        assert o["depth_confidence"] == sp.DEPTH_RELATIVE
        assert o["distance_m"] is None
        assert o["relative_z_m"] is None

    def test_a_relative_depth_obstacle_still_gets_a_direction(self):
        """Bearing is real even when range is not — that is what makes it drawable at all."""
        o = object_from_detection(det(depth_is_relative=True, lateral_m=1.0))
        assert o["bearing_deg"] is not None

    def test_an_assumed_height_is_typed_as_assumed(self):
        """The number that once turned a toothbrush into an 11-metre closing hazard."""
        o = object_from_detection(det(depth_is_trustworthy=False))
        assert o["depth_confidence"] == sp.DEPTH_ASSUMED
        assert o["distance_m"] is not None, "still shown, but labelled"

    def test_a_missing_lateral_offset_does_not_become_zero(self):
        """0.0 is a claim of 'directly ahead', which is a claim about a hazard."""
        o = object_from_detection(det(lateral_m=None))
        assert o["relative_x_m"] is None

    def test_heading_is_none_when_the_device_did_not_report_it(self):
        """An invented heading rotates the operator's entire scene."""
        st = build_spatial_state([det()], heading_deg=None)
        assert st["user"]["heading_deg"] is None
        assert st["user"]["heading_source"] is None

    def test_heading_is_reported_when_it_is_real(self):
        st = build_spatial_state([det()], heading_deg=91.25)
        assert st["user"]["heading_deg"] == 91.2 or st["user"]["heading_deg"] == 91.3
        assert st["user"]["heading_source"] == "device"

    def test_no_gps_means_no_coordinates(self):
        st = build_spatial_state([det()], gps=None)
        assert st["user"]["latitude"] is None and st["user"]["longitude"] is None


class TestFreshness:
    def test_age_is_computed_from_the_capture_stamp(self):
        st = build_spatial_state([det()], capture_ts=100.0, now_ts=100.25)
        assert st["age_ms"] == pytest.approx(250.0, abs=1)

    def test_age_is_none_without_provenance_not_zero(self):
        """Zero would read as perfectly fresh."""
        assert build_spatial_state([det()])["age_ms"] is None

    def test_a_ttl_is_published_so_the_client_can_expire_objects(self):
        st = build_spatial_state([det()])
        assert st["object_ttl_ms"] == sp.OBJECT_TTL_MS

    def test_the_frame_id_travels_with_every_object(self):
        st = build_spatial_state([det(), det(track_id=8)], frame_id=4812)
        assert st["source_frame_id"] == 4812
        assert all(o["source_frame_id"] == 4812 for o in st["objects"])


class TestScene:
    def test_an_empty_scene_is_empty_not_absent(self):
        st = build_spatial_state([])
        assert st["objects"] == [] and st["counts"]["total"] == 0

    def test_multiple_objects_are_all_present(self):
        st = build_spatial_state([det(track_id=i) for i in range(5)])
        assert len(st["objects"]) == 5
        assert [o["object_id"] for o in st["objects"]] == list(range(5))

    def test_counts_separate_metric_from_bearing_only(self):
        st = build_spatial_state([det(), det(depth_is_relative=True), det()])
        assert st["counts"] == {"total": 3, "metric": 2, "bearing_only": 1}

    def test_the_session_id_is_carried_for_synchronisation(self):
        st = build_spatial_state([det()], session_id="abc-123")
        assert st["session_id"] == "abc-123"

    def test_the_schema_is_versioned(self):
        assert build_spatial_state([])["schema"] == sp.SPATIAL_SCHEMA_VERSION

    def test_a_recognised_person_is_named(self):
        o = object_from_detection(det(person_name="Rahul"))
        assert o["person_name"] == "Rahul"

    def test_assistant_state_travels_so_the_operator_knows_what_the_user_is_doing(self):
        st = build_spatial_state([], navigation_active=True, assistant_state="navigation_active")
        assert st["user"]["navigation_active"] is True
        assert st["user"]["assistant_state"] == "navigation_active"


class TestItIsCheap:
    """PART 19: visualisation must never cost the safety path."""

    def test_a_full_scene_costs_far_less_than_a_frame_budget(self):
        dets = [det(track_id=i) for i in range(40)]
        t0 = time.perf_counter()
        for _ in range(200):
            build_spatial_state(dets, frame_id=1, capture_ts=1.0, now_ts=1.1)
        per_call_ms = (time.perf_counter() - t0) * 1000.0 / 200
        assert per_call_ms < 1.0, (
            f"{per_call_ms:.3f} ms per call against a 27.8 ms frame budget — if this ever "
            f"approaches a millisecond it belongs off the frame path entirely"
        )

    def test_it_performs_no_io(self):
        from pathlib import Path
        src = (Path(__file__).resolve().parents[1] / "spatial_state.py").read_text(encoding="utf-8")
        for banned in ("import requests", "import httpx", "import zmq", "import cv2",
                       "import numpy", "open(", "time.sleep"):
            assert banned not in src, f"spatial_state.py must stay pure: found {banned!r}"

    def test_it_does_not_copy_image_data(self):
        """It reshapes detection dicts. If it ever touches `frame` or `jpeg` it has become part
        of the frame cost rather than a view of it."""
        from pathlib import Path
        src = (Path(__file__).resolve().parents[1] / "spatial_state.py").read_text(encoding="utf-8")
        assert "jpeg" not in src.lower() and "frame_bgr" not in src


class TestAgeIsInTheRightClockDomain:
    """BUG-49, rediscovered. `capture_ns` is the PHONE's elapsedRealtimeNanos, counted from ITS
    boot. Differencing it against `time.time()` subtracts two unrelated epochs.

    Caught only in live telemetry, where it read `age_ms = 1788310883296` — about 56 years — which
    would have left the operator's freshness indicator permanently wrong while looking plausible
    in every unit test that passed its own consistent numbers in.
    """

    def test_a_phone_epoch_stamp_produces_an_absurd_age(self):
        """The shape of the bug, pinned so the reason for the fix is not lost."""
        import time as _t
        phone_boot_ns = 122_084_109_760_114          # a real value from this device
        st = build_spatial_state([], capture_ts=phone_boot_ns / 1e9, now_ts=_t.time())
        assert st["age_ms"] > 1e9, "precondition: mixing epochs really is this wrong"

    def test_an_age_derived_from_last_frame_age_s_is_sane(self):
        """What main.py now passes: `time.time() - last_frame_age_s`, already clock-corrected."""
        import time as _t
        now = _t.time()
        st = build_spatial_state([], capture_ts=now - 0.097, now_ts=now)
        assert 90 <= st["age_ms"] <= 110

    def test_main_does_not_difference_the_raw_capture_stamp(self):
        from pathlib import Path
        src = (Path(__file__).resolve().parents[1] / "main.py").read_text(encoding="utf-8")
        # BOTH call sites: the spatial scene AND the speech provenance. The second one is why
        # this test earned its keep — it found a mixed-epoch `capture_ts` on the TTS path that
        # had been silently making the `[TTS] Speaking ... frame_age=` instrumentation nonsense.
        assert src.count("self.last_frame_capture_ns / 1e9") == 0, (
            "that is the mixed-epoch form; use last_frame_age_s, which is already corrected"
        )
