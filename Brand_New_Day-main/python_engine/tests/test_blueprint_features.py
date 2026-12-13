"""Tests for the master_feature_blueprint.md Part 2 features implemented in the Python tier.

Every test here asserts on behaviour, not on the presence of a symbol — `scan_features.py` already
proves a comment exists, and CLAUDE.md is explicit that this is not the same as a feature working.
Where a feature is an approximation of what the blueprint asks for (classical CV standing in for a
GAN, temporal variance standing in for MC-dropout), there is a test asserting the honest marker is
present in the output, so a future change cannot quietly upgrade the claim.
"""

import math
import os
import sys
import time
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import perception  # noqa: E402
from agents import (  # noqa: E402
    ActivationWatchdog,
    CognitiveLoadMonitor,
    DevilsAdvocateAgent,
    EpistemicUncertaintyQuantifier,
    GeographicDriftMonitor,
    ShadowEvaluatorAgent,
    SocialDynamicsAgent,
    SymbioticHITLAgent,
    TemporalPlanningAgent,
)


# =============================================================================
# A. Vision & tracking (perception.py)
# =============================================================================

class TestIndicClassAdapter:
    """Feature 21."""

    def test_motorcycle_gains_erratism_and_mass(self):
        out = perception.IndicClassAdapter().adapt(
            [{"label": "motorcycle", "width": 40, "height": 80}]
        )
        assert out[0]["indic_class"] == "two-wheeler"
        assert out[0]["erratism"] > 1.0
        assert out[0]["mass"] == 150.0

    def test_square_car_bbox_reclassified_as_autorickshaw(self):
        out = perception.IndicClassAdapter().adapt(
            [{"label": "car", "width": 100, "height": 100}]
        )
        assert out[0]["label"] == "autorickshaw"
        assert out[0]["reclassified_from"] == "car"
        # An autorickshaw must not inherit a car's mass — that is the whole point of Feature 21.
        assert out[0]["mass"] == 600.0

    def test_wide_car_bbox_stays_a_car(self):
        out = perception.IndicClassAdapter().adapt(
            [{"label": "car", "width": 200, "height": 80}]
        )
        assert out[0]["label"] == "car"

    def test_measured_mass_is_never_overwritten(self):
        """The C++ KinematicsEngine's measured mass outranks the taxonomy default."""
        out = perception.IndicClassAdapter().adapt(
            [{"label": "car", "width": 200, "height": 80, "mass": 1850.0}]
        )
        assert out[0]["mass"] == 1850.0

    def test_unknown_label_passes_through_untouched(self):
        out = perception.IndicClassAdapter().adapt([{"label": "fire hydrant"}])
        assert out[0]["label"] == "fire hydrant"
        assert "indic_class" not in out[0]


class TestPeripheralVisionOverride:
    """Feature 22."""

    def test_first_frame_never_fires(self):
        """With no previous frame there is no motion to detect; firing would be a false alarm."""
        reflex = perception.PeripheralVisionOverride()
        frame = np.zeros((120, 160, 3), dtype=np.uint8)
        assert reflex.check(frame)["triggered"] is False

    def test_edge_motion_triggers_with_correct_side(self):
        reflex = perception.PeripheralVisionOverride()
        dark = np.zeros((120, 160, 3), dtype=np.uint8)
        reflex.check(dark)
        bright_right = dark.copy()
        bright_right[:, 120:] = 255
        result = reflex.check(bright_right)
        assert result["triggered"] is True
        assert result["side"] == "right"

    def test_refractory_period_prevents_continuous_firing(self):
        """A reflex that fires every frame is not a reflex, it is noise."""
        reflex = perception.PeripheralVisionOverride()
        dark = np.zeros((120, 160, 3), dtype=np.uint8)
        bright = dark.copy()
        bright[:, :40] = 255
        reflex.check(dark)
        assert reflex.check(bright)["triggered"] is True
        assert reflex.check(dark)["triggered"] is False

    def test_static_scene_does_not_trigger(self):
        reflex = perception.PeripheralVisionOverride()
        frame = np.full((120, 160, 3), 90, dtype=np.uint8)
        reflex.check(frame)
        assert reflex.check(frame)["triggered"] is False

    def test_empty_frame_is_safe(self):
        assert perception.PeripheralVisionOverride().check(None)["triggered"] is False


class TestCrowdFluidity:
    """Feature 30."""

    def test_static_pair_reports_stable_path(self):
        frame = np.random.RandomState(0).randint(0, 255, (120, 160), dtype=np.uint8)
        result = perception.crowd_fluidity(frame, frame.copy())
        assert result["magnitude"] < 0.35
        assert "stable" in result["advice"].lower()

    def test_horizontal_translation_is_detected(self):
        rng = np.random.RandomState(1)
        base = rng.randint(0, 255, (120, 160), dtype=np.uint8)
        shifted = np.roll(base, 8, axis=1)
        result = perception.crowd_fluidity(base, shifted)
        assert result["magnitude"] > 0.0
        assert result["flow_dx"] != 0.0

    def test_none_inputs_do_not_raise(self):
        assert perception.crowd_fluidity(None, None)["magnitude"] == 0.0


class TestStaircaseMetronome:
    """Feature 31."""

    def test_regular_horizontal_edges_read_as_stairs(self):
        frame = np.zeros((240, 320), dtype=np.uint8)
        for y in range(40, 220, 25):     # evenly spaced nosings
            frame[y:y + 3, :] = 255
        result = perception.staircase_metronome(frame)
        assert result["detected"] is True
        assert result["step_count"] >= 3
        assert result["rise_m"] > 0.0
        assert result["cadence_hz"] > 0.0

    def test_irregular_edges_are_rejected(self):
        """Random horizontal clutter is a bookshelf, not a staircase."""
        frame = np.zeros((240, 320), dtype=np.uint8)
        for y in (30, 34, 90, 200, 205):
            frame[y:y + 3, :] = 255
        assert perception.staircase_metronome(frame)["detected"] is False

    def test_blank_frame_reports_nothing(self):
        frame = np.zeros((240, 320), dtype=np.uint8)
        assert perception.staircase_metronome(frame)["detected"] is False


class TestFootholdTrajectory:
    """Feature 32."""

    def test_flat_ground_yields_straight_footholds(self):
        grid = np.zeros((40, 21), dtype=np.float64)
        result = perception.foothold_trajectory(grid)
        assert result["safe_steps"] > 0
        assert abs(result["footholds"][-1]["lateral_m"]) < 0.15

    def test_impassable_wall_stops_the_plan(self):
        grid = np.zeros((40, 21), dtype=np.float64)
        grid[10:, :] = 5.0     # a 5 m step up, impossible blind
        result = perception.foothold_trajectory(grid)
        assert result["blocked_at_m"] > 0.0
        assert "stop" in result["instruction"].lower()

    def test_empty_grid_is_safe(self):
        assert perception.foothold_trajectory(np.array([]))["safe_steps"] == 0


class TestSolarNavigation:
    """Feature 34."""

    def test_solar_position_stays_in_range(self):
        pos = perception.solar_position(20.29, 85.82, time.time())
        assert 0.0 <= pos["azimuth_deg"] <= 360.0
        assert -90.0 <= pos["elevation_deg"] <= 90.0
        assert -23.5 <= pos["declination_deg"] <= 23.5

    def test_night_side_of_earth_has_negative_elevation(self):
        """At a fixed instant, two antipodal longitudes cannot both be in daylight."""
        now = time.time()
        a = perception.solar_position(0.0, 0.0, now)["elevation_deg"]
        b = perception.solar_position(0.0, 180.0, now)["elevation_deg"]
        assert (a < 0) or (b < 0)

    def test_low_sun_is_declared_unusable(self):
        """Reported honestly rather than returning a heading derived from a nonexistent shadow."""
        frame = np.zeros((120, 160, 3), dtype=np.uint8)
        with patch.object(perception, "solar_position",
                          return_value={"azimuth_deg": 270.0, "elevation_deg": 2.0,
                                        "declination_deg": 0.0}):
            result = perception.solar_shadow_heading(frame, 20.29, 85.82)
        assert result["usable"] is False
        assert "too low" in result["note"].lower()


class TestMicroNavigation:
    """Feature 35."""

    def test_no_hand_in_frame_is_reported_not_guessed(self):
        frame = np.zeros((240, 320, 3), dtype=np.uint8)
        result = perception.micro_navigation(frame, (100, 100, 40, 40))
        assert result["hand_found"] is False
        assert "cannot see your hand" in result["instruction"].lower()

    def test_skin_region_produces_a_direction(self):
        frame = np.zeros((240, 320, 3), dtype=np.uint8)
        frame[120:200, 40:140] = (120, 150, 200)   # BGR skin-ish patch
        result = perception.micro_navigation(frame, (250, 20, 40, 40))
        assert result["hand_found"] is True
        assert any(word in result["instruction"].lower() for word in ("up", "right", "grip"))


class TestWeatherAndGlare:
    """Features 39 and 41."""

    def test_clean_frame_skips_weather_filtering(self):
        frame = np.full((120, 160, 3), 100, dtype=np.uint8)
        _, meta = perception.remove_weather_artifacts(frame)
        assert meta["applied"] is False

    def test_weather_method_declares_it_is_not_a_gan(self):
        """The blueprint asks for a de-raining GAN; we ship classical filtering and say so."""
        # Thin bright vertical streaks are the rain signature the top-hat looks for.
        frame = np.full((120, 160, 3), 60, dtype=np.uint8)
        for x in range(0, 160, 7):
            frame[20:70, x:x + 1] = 240
        _, meta = perception.remove_weather_artifacts(frame)
        assert meta["applied"] is True
        assert "[CLASSICAL]" in meta["method"]
        assert "GAN" in meta["method"]

    def test_glare_reduction_lowers_clipping(self):
        frame = np.full((120, 160, 3), 40, dtype=np.uint8)
        frame[:40, :] = 255
        out, meta = perception.reduce_glare(frame)
        assert out.shape == frame.shape
        assert meta["clipped_after"] <= meta["clipped_before"]

    def test_lens_corrector_reports_which_model_it_used(self):
        corrector = perception.LensDistortionCorrector(calibration_path="/nonexistent.npz")
        frame = np.full((120, 160, 3), 100, dtype=np.uint8)
        out, meta = corrector.undistort(frame)
        assert out.shape == frame.shape
        assert meta["source"].startswith("parametric")


class TestGroundSurfaces:
    """Features 42 and 43."""

    def test_yellow_ground_strip_is_found(self):
        frame = np.zeros((240, 320, 3), dtype=np.uint8)
        frame[140:220, 100:220] = (30, 200, 220)   # BGR yellow
        result = perception.detect_tactile_paving(frame)
        assert result["found"] is True
        assert result["coverage"] > 0.03

    def test_yellow_only_in_upper_half_is_ignored(self):
        """A yellow van above the horizon is not a guide path underfoot."""
        frame = np.zeros((240, 320, 3), dtype=np.uint8)
        frame[10:80, 100:220] = (30, 200, 220)
        assert perception.detect_tactile_paving(frame)["found"] is False

    def test_smooth_bright_desaturated_ground_reads_as_wet(self):
        frame = np.zeros((240, 320, 3), dtype=np.uint8)
        frame[130:230, 60:260] = (245, 245, 245)   # bright, desaturated, flat
        result = perception.detect_wet_floor(frame)
        assert result["wet"] is True
        assert "slippery" in result["warning"].lower()

    def test_dark_floor_is_not_wet(self):
        frame = np.full((240, 320, 3), 40, dtype=np.uint8)
        assert perception.detect_wet_floor(frame)["wet"] is False


class TestDoorHingeTracker:
    """Feature 38."""

    def test_blank_frame_detects_no_door(self):
        tracker = perception.DoorHingeTracker()
        assert tracker.update(np.zeros((240, 320), dtype=np.uint8))["door_detected"] is False

    def test_vertical_edge_is_detected_as_a_door(self):
        tracker = perception.DoorHingeTracker()
        frame = np.zeros((240, 320), dtype=np.uint8)
        frame[20:220, 150:154] = 255
        result = tracker.update(frame)
        assert result["door_detected"] is True
        assert result["state"] == "static"


class TestOCRDependentFeatures:
    """Features 37, 126, 133 — all must degrade honestly without tesseract."""

    def test_ocr_without_tesseract_says_so(self):
        with patch.object(perception, "HAS_TESSERACT", False):
            result = perception.ocr_in_the_wild(np.zeros((100, 100), dtype=np.uint8))
        assert result["available"] is False
        assert "[OCR UNAVAILABLE]" in result["note"]

    def test_transit_never_guesses_a_route_number(self):
        """Putting someone on the wrong bus is the failure this must not have."""
        with patch.object(perception, "HAS_TESSERACT", False):
            result = perception.read_bus_number(np.zeros((100, 100), dtype=np.uint8), ["42"])
        assert result["route"] == ""
        assert result["matched"] is False

    def test_shelf_scan_without_tesseract_is_explicit(self):
        with patch.object(perception, "HAS_TESSERACT", False):
            result = perception.shelf_scan(np.zeros((100, 100), dtype=np.uint8), "Amul Butter")
        assert result["found"] is False
        assert "[OCR UNAVAILABLE]" in result["instruction"]

    def test_transit_matches_a_known_route(self):
        fake = {"available": True, "text": "42A", "words": [{"text": "42A", "confidence": 90}],
                "note": ""}
        with patch.object(perception, "ocr_in_the_wild", return_value=fake):
            result = perception.read_bus_number(np.zeros((10, 10), dtype=np.uint8), ["42a"])
        assert result["matched"] is True
        assert "Your bus" in result["announcement"]

    def test_transit_flags_a_route_that_is_not_the_users(self):
        fake = {"available": True, "text": "7", "words": [{"text": "7B", "confidence": 90}],
                "note": ""}
        with patch.object(perception, "ocr_in_the_wild", return_value=fake):
            result = perception.read_bus_number(np.zeros((10, 10), dtype=np.uint8), ["42"])
        assert result["matched"] is False
        assert "not one of your routes" in result["announcement"]


class TestPillCounting:
    """Feature 134."""

    def test_count_mismatch_is_a_stop_not_a_correction(self):
        """A miscount is a medical harm, so the failure direction must be conservative."""
        frame = np.zeros((240, 320), dtype=np.uint8)
        with patch("cv2.HoughCircles",
                   return_value=np.array([[[50, 50, 10], [90, 50, 10], [130, 50, 10]]],
                                         dtype=np.float32)):
            result = perception.count_pills(frame, expected_count=2)
        assert result["matches_expected"] is False
        assert result["message"].startswith("STOP.")
        assert "pharmacist" in result["message"].lower()

    def test_matching_count_confirms(self):
        frame = np.zeros((240, 320), dtype=np.uint8)
        with patch("cv2.HoughCircles",
                   return_value=np.array([[[50, 50, 10], [90, 50, 10]]], dtype=np.float32)):
            result = perception.count_pills(frame, expected_count=2)
        assert result["matches_expected"] is True

    def test_no_pills_visible_asks_for_a_better_view(self):
        with patch("cv2.HoughCircles", return_value=None):
            result = perception.count_pills(np.zeros((240, 320), dtype=np.uint8), 2)
        assert result["count"] == 0
        assert result["matches_expected"] is None


# =============================================================================
# C/D. Acoustics and voice output (audio.py)
# =============================================================================

@pytest.fixture(scope="module")
def processor():
    from audio import AudioProcessor
    return AudioProcessor()


@pytest.fixture(scope="module")
def mixer():
    from audio import TTSMixer
    return TTSMixer()


def _voice_like(sample_rate=16000, seconds=0.5):
    t = np.linspace(0, seconds, int(sample_rate * seconds), endpoint=False)
    return (0.3 * np.sin(2 * np.pi * 180 * t) + 0.15 * np.sin(2 * np.pi * 900 * t)).astype(np.float32)


class TestVoiceActivityDetection:
    """Feature 77."""

    def test_speech_band_signal_is_detected(self, processor):
        assert processor.voice_activity_detection(_voice_like(), 16000) is True

    def test_silence_is_not_speech(self, processor):
        assert processor.voice_activity_detection(np.zeros(8000, dtype=np.float32), 16000) is False

    def test_low_rumble_is_not_speech(self, processor):
        """A passing bus is loud. The old bare-RMS check muted the assistant in traffic."""
        t = np.linspace(0, 0.5, 8000, endpoint=False)
        rumble = (0.6 * np.sin(2 * np.pi * 40 * t)).astype(np.float32)
        assert processor.voice_activity_detection(rumble, 16000) is False

    def test_empty_buffer_is_safe(self, processor):
        assert processor.voice_activity_detection(np.array([], dtype=np.float32), 16000) is False


class TestWindAndBeamforming:
    """Features 68 and 70."""

    def test_wind_cancellation_returns_mono(self, processor):
        stereo = np.column_stack((_voice_like(), _voice_like())).astype(np.float32)
        out = processor.wind_noise_cancellation(stereo, 16000)
        assert out.ndim == 1
        assert len(out) == len(stereo)

    def test_low_frequency_energy_reads_as_wind(self, processor):
        t = np.linspace(0, 0.5, 8000, endpoint=False)
        gust = np.column_stack([(0.8 * np.sin(2 * np.pi * 20 * t)).astype(np.float32)] * 2)
        assert processor.wind_level(gust, 16000) > 0.5

    def test_speech_does_not_read_as_wind(self, processor):
        stereo = np.column_stack((_voice_like(), _voice_like())).astype(np.float32)
        assert processor.wind_level(stereo, 16000) < 0.5

    def test_beamform_preserves_length(self, processor):
        stereo = np.column_stack((_voice_like(), _voice_like())).astype(np.float32)
        out = processor.beamform(stereo, 16000, steer_angle_deg=45.0)
        assert out.shape == (len(stereo),)

    def test_beamform_on_axis_is_coherent(self, processor):
        """At 0 degrees every element is already aligned, so summing must not cancel."""
        mono = _voice_like()
        stereo = np.column_stack((mono, mono)).astype(np.float32)
        out = processor.beamform(stereo, 16000, steer_angle_deg=0.0)
        assert np.allclose(out, mono, atol=1e-5)

    def test_single_channel_cannot_beamform(self, processor):
        mono = _voice_like()
        assert np.array_equal(processor.beamform(mono, 16000, 30.0), mono)


class TestSpeakerDiarization:
    """Feature 65."""

    def test_silence_locks_nothing(self, processor):
        result = processor.speaker_diarization_lock(np.zeros(16000, dtype=np.float32), 16000)
        assert result["locked"] is False

    def test_voice_locks_a_profile(self, processor):
        result = processor.speaker_diarization_lock(_voice_like(seconds=1.0), 16000)
        assert result["locked"] is True
        assert result["profile"]["centroid_hz"] > 0
        assert 0.0 < result["dominant_share"] <= 1.0

    def test_locked_speaker_matches_itself(self, processor):
        buf = _voice_like(seconds=1.0)
        processor.speaker_diarization_lock(buf, 16000)
        assert processor.matches_locked_speaker(buf, 16000) is True


class TestVoiceOutput:
    """Features 71, 73, 75, 76."""

    def test_bone_conduction_eq_does_not_clip(self, mixer):
        out = mixer.apply_bone_conduction_eq(_voice_like(), 16000)
        assert out.ndim == 1
        assert float(np.max(np.abs(out))) <= 1.0 + 1e-6

    def test_bone_conduction_eq_boosts_consonant_band(self, mixer):
        """The 2–4 kHz presence lift is what makes 'step' distinguishable from 'stop'."""
        sr = 16000
        t = np.linspace(0, 0.5, sr // 2, endpoint=False)
        consonant = (0.2 * np.sin(2 * np.pi * 3000 * t)).astype(np.float32)
        boosted = mixer.apply_bone_conduction_eq(consonant, sr)
        assert float(np.sqrt(np.mean(boosted ** 2))) > float(np.sqrt(np.mean(consonant ** 2)))

    def test_bone_conduction_eq_handles_empty(self, mixer):
        assert mixer.apply_bone_conduction_eq(np.array([], dtype=np.float32)).size == 0

    def test_language_resolution_accepts_code_and_name(self, mixer):
        assert mixer.resolve_language("hi") == "hi"
        assert mixer.resolve_language("Hindi") == "hi"
        assert mixer.resolve_language("Tamil") == "ta"

    def test_unknown_language_falls_back_to_english(self, mixer):
        """A typo must not take the voice channel offline — the voice channel is the product."""
        assert mixer.resolve_language("klingon") == "en"
        assert mixer.resolve_language("") == "en"

    def test_military_compression_only_fires_at_high_urgency(self, mixer):
        calm = "There is a car approaching from your left"
        assert mixer.apply_military_compression(calm, urgency=1) == calm
        urgent = mixer.apply_military_compression(calm, urgency=5)
        assert urgent == urgent.upper()
        assert len(urgent.split()) < len(calm.split())


# =============================================================================
# F/G. Cognitive agents and governance (agents.py)
# =============================================================================

class TestShadowEvaluator:
    """Feature 92."""

    def test_normal_instruction_is_approved(self):
        assert ShadowEvaluatorAgent().evaluate("Proceed straight into the hallway.")["approved"]

    def test_unsafe_directive_is_vetoed(self):
        verdict = ShadowEvaluatorAgent().evaluate("Run across the street.")
        assert verdict["approved"] is False
        assert verdict["severity"] == "unsafe_directive"

    def test_overconfident_claim_is_vetoed(self):
        verdict = ShadowEvaluatorAgent().evaluate("It is completely safe to proceed.")
        assert verdict["approved"] is False

    def test_distance_beyond_sensor_range_is_vetoed_as_hallucination(self):
        verdict = ShadowEvaluatorAgent().evaluate("Obstacle at 900 metres ahead.")
        assert verdict["approved"] is False
        assert verdict["severity"] == "ungrounded"

    def test_in_range_distance_is_allowed(self):
        assert ShadowEvaluatorAgent().evaluate("Obstacle at 4 metres ahead.")["approved"]

    def test_proceeding_during_a_critical_hazard_is_vetoed(self):
        verdict = ShadowEvaluatorAgent().evaluate("Continue forward.", {"hazard_critical": True})
        assert verdict["approved"] is False
        assert verdict["severity"] == "contradicts_sensors"

    def test_halting_during_a_critical_hazard_is_allowed(self):
        assert ShadowEvaluatorAgent().evaluate(
            "HALT. Vehicle approaching.", {"hazard_critical": True})["approved"]

    def test_empty_instruction_is_vetoed(self):
        assert ShadowEvaluatorAgent().evaluate("")["approved"] is False


class TestSocialDynamicsAgent:
    """Feature 93."""

    def test_expression_reading_is_declared_unavailable(self):
        """We do not ship an expression model; claiming to read moods would be a fabrication."""
        result = SocialDynamicsAgent().read_scene(
            [{"label": "person", "depth_m": 2.0, "track_id": "a"}])
        assert result["expression_available"] is False
        assert "[EXPRESSION READING UNAVAILABLE]" in result["note"]

    def test_empty_scene_reports_no_people(self):
        assert SocialDynamicsAgent().read_scene([])["people"] == 0

    def test_sustained_close_attention_produces_a_cue(self):
        agent = SocialDynamicsAgent()
        person = [{"label": "person", "depth_m": 0.9, "facing_user": True, "track_id": "x"}]
        start = 1000.0
        agent.read_scene(person, now=start)
        result = agent.read_scene(person, now=start + 4.0)
        assert "waiting for you" in result["cue"]

    def test_brief_glance_produces_no_cue(self):
        agent = SocialDynamicsAgent()
        person = [{"label": "person", "depth_m": 0.9, "facing_user": True, "track_id": "x"}]
        assert agent.read_scene(person, now=1000.0)["cue"] == ""


class TestSymbioticHITL:
    """Feature 95."""

    def test_dark_frame_asks_for_light(self):
        request = SymbioticHITLAgent().assess(
            {"mean_brightness": 20.0, "blur_variance": 500.0, "dark_ratio": 0.1})
        assert "light" in request.lower()

    def test_covered_lens_is_diagnosed_specifically(self):
        """'Conditions are poor' is not actionable to someone who cannot see the conditions."""
        request = SymbioticHITLAgent().assess(
            {"mean_brightness": 10.0, "blur_variance": 500.0, "dark_ratio": 0.9})
        assert "covering the camera" in request.lower()

    def test_good_conditions_ask_for_nothing(self):
        assert SymbioticHITLAgent().assess(
            {"mean_brightness": 128.0, "blur_variance": 500.0, "dark_ratio": 0.0}) == ""

    def test_repeat_requests_are_rate_limited(self):
        agent = SymbioticHITLAgent()
        stats = {"mean_brightness": 20.0, "blur_variance": 500.0, "dark_ratio": 0.1}
        assert agent.assess(stats, now=1000.0) != ""
        assert agent.assess(stats, now=1001.0) == ""
        assert agent.assess(stats, now=1000.0 + agent.COOLDOWN_S + 1) != ""

    def test_frame_stats_computes_from_pixels(self):
        stats = SymbioticHITLAgent.frame_stats(np.zeros((60, 80, 3), dtype=np.uint8))
        assert stats["dark_ratio"] == 1.0
        assert stats["mean_brightness"] == 0.0


class TestTemporalPlanner:
    """Feature 96."""

    def test_chained_goal_decomposes_into_ordered_steps(self):
        steps = TemporalPlanningAgent().plan("go to the kitchen then find my mug")
        assert [s["target"] for s in steps] == ["kitchen", "mug"]
        assert steps[0]["action"] == "navigate"
        assert steps[1]["action"] == "locate"

    def test_plan_advances_when_target_is_observed(self):
        planner = TemporalPlanningAgent()
        planner.plan("go to the kitchen then find my mug")
        assert "Next: locate mug" in planner.observe(["kitchen", "counter"])
        assert "complete" in planner.observe(["mug"]).lower()

    def test_unrelated_observations_do_not_advance_the_plan(self):
        planner = TemporalPlanningAgent()
        planner.plan("go to the kitchen")
        assert planner.observe(["sofa", "lamp"]) == ""
        assert planner.current_step()["target"] == "kitchen"

    def test_suspend_preserves_the_plan(self):
        """A hazard halt must pause the goal, not silently discard its second half."""
        planner = TemporalPlanningAgent()
        planner.plan("go to the kitchen then find my mug")
        planner.suspend("vehicle approaching")
        assert planner.current_step() is None
        planner.resume()
        assert planner.current_step()["target"] == "kitchen"

    def test_empty_goal_produces_no_steps(self):
        assert TemporalPlanningAgent().plan("") == []


class TestDevilsAdvocate:
    """Feature 97."""

    def test_multiple_crossings_at_night_in_rain_is_reconsider(self):
        critique = DevilsAdvocateAgent().critique(
            ["a", "crossing_1", "b", "crossing_2"], hour_of_day=22, weather="rain")
        assert critique["recommendation"] == "reconsider"
        assert len(critique["objections"]) >= 2

    def test_short_daytime_route_is_accepted(self):
        critique = DevilsAdvocateAgent().critique(["a", "b"], hour_of_day=11, weather="clear")
        assert critique["recommendation"] == "accept"
        assert critique["objections"] == []

    def test_single_dangerous_edge_is_surfaced(self):
        """A route average hides one terrible segment; that is what this must catch."""
        import networkx as nx
        g = nx.DiGraph()
        g.add_edge("a", "b", danger_cost=1)
        g.add_edge("b", "c", danger_cost=9)
        g.add_edge("c", "d", danger_cost=1)
        critique = DevilsAdvocateAgent().critique(
            ["a", "b", "c", "d"], graph=g, hour_of_day=11, weather="clear")
        assert any("danger cost" in o for o in critique["objections"])

    def test_degenerate_route_is_rejected(self):
        assert DevilsAdvocateAgent().critique([])["recommendation"] == "reconsider"


class TestEpistemicUncertainty:
    """Feature 103."""

    def test_method_declares_it_is_not_mc_dropout(self):
        assert "not MC-dropout" in EpistemicUncertaintyQuantifier.method

    def test_oscillating_confidence_reads_as_doubt(self):
        q = EpistemicUncertaintyQuantifier()
        for c in (0.9, 0.1, 0.9, 0.1, 0.9):
            result = q.observe("t1", c)
        assert result["confident"] is False
        assert "cane" in result["advice"].lower()

    def test_steady_confidence_reads_as_certain(self):
        q = EpistemicUncertaintyQuantifier()
        for _ in range(6):
            result = q.observe("t2", 0.92)
        assert result["confident"] is True
        assert result["advice"] == ""

    def test_too_few_samples_makes_no_claim(self):
        q = EpistemicUncertaintyQuantifier()
        assert q.observe("t3", 0.5)["doubt"] == 0.0


class TestActivationWatchdog:
    """Feature 104."""

    def test_method_declares_it_is_not_grad_cam(self):
        assert "not Grad-CAM" in ActivationWatchdog.method

    def test_structured_region_passes(self):
        frame = np.zeros((100, 100, 3), dtype=np.uint8)
        frame[40:60, 40:60] = 255
        assert ActivationWatchdog().check(frame, (40, 40, 20, 20))["attending"] is True

    def test_flat_region_beside_structure_is_flagged(self):
        """A detection on a featureless patch is the classic shadow false-positive."""
        frame = np.zeros((100, 100, 3), dtype=np.uint8)
        frame[0:30, :] = np.random.RandomState(3).randint(0, 255, (30, 100, 3), dtype=np.uint8)
        result = ActivationWatchdog().check(frame, (40, 60, 20, 20))
        assert result["attending"] is False
        assert "shadow" in result["note"].lower()

    def test_missing_frame_does_not_veto(self):
        """Absence of evidence is not evidence — a skipped check must not suppress a detection."""
        assert ActivationWatchdog().check(None, (0, 0, 10, 10))["attending"] is True


class TestGeographicDrift:
    """Feature 109."""

    def test_a_single_bad_frame_does_not_condemn_a_location(self):
        monitor = GeographicDriftMonitor()
        monitor.record(20.29, 85.82, 0.1)
        assert monitor.check(20.29, 85.82)["known"] is False

    def test_sustained_low_confidence_raises_drift(self):
        monitor = GeographicDriftMonitor()
        for _ in range(monitor.MIN_SAMPLES + 5):
            monitor.record(20.29, 85.82, 0.3)
        result = monitor.check(20.29, 85.82)
        assert result["drift"] is True
        assert "cane" in result["warning"].lower()

    def test_good_area_reports_no_drift(self):
        monitor = GeographicDriftMonitor()
        for _ in range(monitor.MIN_SAMPLES + 5):
            monitor.record(20.29, 85.82, 0.95)
        assert monitor.check(20.29, 85.82)["drift"] is False

    def test_heatmap_is_sorted_worst_first(self):
        monitor = GeographicDriftMonitor()
        for _ in range(monitor.MIN_SAMPLES):
            monitor.record(20.29, 85.82, 0.2)
            monitor.record(21.50, 85.82, 0.9)
        cells = monitor.heatmap()
        assert len(cells) == 2
        assert cells[0]["mean_confidence"] < cells[1]["mean_confidence"]


class TestCognitiveLoad:
    """Feature 115."""

    def test_critical_alerts_are_never_suppressed(self):
        """The safety invariant. Load can quieten the assistant; it can never silence urgency 5."""
        monitor = CognitiveLoadMonitor()
        assert monitor.should_speak(5, load=1.0) is True

    def test_high_load_suppresses_routine_chatter(self):
        monitor = CognitiveLoadMonitor()
        assert monitor.should_speak(1, load=0.9) is False

    def test_quiet_scene_lets_everything_through(self):
        monitor = CognitiveLoadMonitor()
        assert monitor.should_speak(1, load=0.05) is True

    def test_busy_scene_scores_higher_than_empty_one(self):
        busy = CognitiveLoadMonitor().score(
            [{"velocity_z": 1.0}] * 12, ambient_db=85.0, hazard_count=3)
        calm = CognitiveLoadMonitor().score([], ambient_db=35.0, hazard_count=0)
        assert busy > calm
        assert 0.0 <= busy <= 1.0 and 0.0 <= calm <= 1.0


# =============================================================================
# E. RAG and memory (rag.py)
# =============================================================================

@pytest.fixture
def rag():
    """RAGOrchestrator with persistence and embeddings mocked out (mirrors test_rag.py)."""
    from rag import RAGOrchestrator
    with patch("rag.chromadb.PersistentClient") as client_class:
        client = MagicMock()
        collection = MagicMock()
        collection.count.return_value = 0
        client.get_or_create_collection.return_value = collection
        client_class.return_value = client
        with patch("rag.HAS_SENTENCE_TRANSFORMERS", False):
            yield RAGOrchestrator(), collection


class TestSyntacticChunking:
    """Feature 90."""

    def test_chunks_break_on_sentence_boundaries(self):
        from rag import RAGOrchestrator
        text = ("The drain is open. " * 40).strip()
        chunks = RAGOrchestrator.syntactic_chunk(text, max_chars=100)
        assert len(chunks) > 1
        for chunk in chunks:
            assert chunk.endswith(".")

    def test_abbreviations_do_not_split(self):
        from rag import RAGOrchestrator
        chunks = RAGOrchestrator.syntactic_chunk("Dr. Rao waited at the gate. Then he left.")
        assert len(chunks) == 1

    def test_empty_text_yields_no_chunks(self):
        from rag import RAGOrchestrator
        assert RAGOrchestrator.syntactic_chunk("") == []

    def test_ingest_document_writes_chunks(self, rag):
        orch, collection = rag
        count = orch.ingest_document("doc", "Alpha one. Beta two. Gamma three.")
        assert count >= 1
        assert collection.add.called


class TestLanguageDetection:
    """Feature 88."""

    def test_devanagari_detected(self):
        from rag import RAGOrchestrator
        assert RAGOrchestrator.detect_language("मुझे रास्ता बताओ") == "hi"

    def test_tamil_detected(self):
        from rag import RAGOrchestrator
        assert RAGOrchestrator.detect_language("வழி காட்டு") == "ta"

    def test_latin_script_is_english(self):
        from rag import RAGOrchestrator
        assert RAGOrchestrator.detect_language("where is my mug") == "en"

    def test_untranslated_answer_is_labelled(self, rag):
        """A silently-untranslated answer is indistinguishable from a failed retrieval."""
        orch, collection = rag
        orch.llm = None
        collection.query.return_value = {"documents": [["The kitchen is on your left."]]}
        result = orch.cross_lingual_query("मुझे रास्ता बताओ")
        assert result["detected_lang"] == "hi"
        assert "[NOT TRANSLATED]" in result["note"]


class TestTemporalKnowledgeGraph:
    """Feature 89."""

    def test_state_change_is_described(self, rag):
        orch, _ = rag
        orch.record_temporal_observation("construction", "main_st", "absent",
                                         timestamp=time.time() - 86400 * 3)
        orch.record_temporal_observation("construction", "main_st", "present")
        assert "changed from absent to present" in orch.describe_change("construction", "main_st")

    def test_stable_state_is_described_as_consistent(self, rag):
        orch, _ = rag
        for _ in range(3):
            orch.record_temporal_observation("bench", "park", "present")
        assert "consistently present" in orch.describe_change("bench", "park")

    def test_unknown_entity_says_so(self, rag):
        orch, _ = rag
        assert "no history" in orch.describe_change("unicorn", "nowhere").lower()

    def test_summary_lists_only_changed_entities(self, rag):
        orch, _ = rag
        orch.record_temporal_observation("bench", "park", "present")
        orch.record_temporal_observation("bench", "park", "present")
        orch.record_temporal_observation("drain", "lane", "closed")
        orch.record_temporal_observation("drain", "lane", "open")
        changes = orch.temporal_summary()
        assert [c["entity"] for c in changes] == ["drain"]


class TestEmotionalAlignment:
    """Feature 91."""

    def test_method_declares_it_is_lexical(self, rag):
        orch, collection = rag
        collection.get.return_value = {"documents": []}
        assert "not a learned affect model" in orch.emotionally_aligned_recall("calm")["method"]

    def test_stressed_mood_retrieves_stressful_memories(self, rag):
        orch, collection = rag
        collection.get.return_value = {"documents": [
            "A loud crowded street with horns", "A quiet peaceful park"]}
        result = orch.emotionally_aligned_recall("stressed")
        assert result["memories"] == ["A loud crowded street with horns"]

    def test_unknown_mood_is_rejected_with_the_valid_set(self, rag):
        orch, _ = rag
        result = orch.emotionally_aligned_recall("hangry")
        assert result["memories"] == []
        assert "Known moods" in result["note"]


class TestVoiceManual:
    """Feature 86."""

    def test_empty_question_prompts_rather_than_searching(self, rag):
        orch, _ = rag
        assert "Ask me a question" in orch.interactive_voice_manual("")

    def test_missing_documentation_is_declared(self, rag):
        orch, _ = rag
        with patch.object(orch, "_index_manual", return_value=0):
            answer = orch.interactive_voice_manual("what is the boot order")
        assert "[MANUAL UNAVAILABLE]" in answer

    def test_answer_is_attributed_to_its_source_file(self, rag):
        orch, _ = rag
        manual = MagicMock()
        manual.query.return_value = {
            "documents": [["The boot order is Rust, then Julia, then Python, then the C++ core."]],
            "metadatas": [[{"source": "README.md"}]],
        }
        orch.manual_collection = manual
        orch._manual_indexed = True
        answer = orch.interactive_voice_manual("what is the boot order")
        assert "README.md" in answer
        assert "Rust" in answer

    def test_irrelevant_nearest_neighbour_is_rejected(self):
        """In lexical mode the nearest chunk is always *some* chunk.

        Without a relevance floor the manual confidently reads out whichever fragment happened to
        be closest — a row of table pipes, or an unrelated paragraph. 'I don't know' is the useful
        answer to a question the docs do not cover.
        """
        from rag import RAGOrchestrator
        with patch("rag.chromadb.PersistentClient") as client_class:
            client = MagicMock()
            collection = MagicMock()
            collection.count.return_value = 0
            client.get_or_create_collection.return_value = collection
            client_class.return_value = client
            with patch("rag.HAS_SENTENCE_TRANSFORMERS", False):
                orch = RAGOrchestrator()

        manual = MagicMock()
        manual.query.return_value = {
            "documents": [["Kalman tracking uses a seven state filter with IoU association."]],
            "metadatas": [[{"source": "03_TRD.md"}]],
        }
        orch.manual_collection = manual
        orch._manual_indexed = True
        answer = orch.interactive_voice_manual("what is the refund policy")
        assert "could not find" in answer.lower()
        assert "Kalman" not in answer

    def test_markdown_tables_are_stripped_before_indexing(self):
        """A table row read aloud is a stream of punctuation, not an answer."""
        from rag import RAGOrchestrator
        stripped = RAGOrchestrator._strip_markdown(
            "# Heading\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\nReal prose lives here."
        )
        assert "|" not in stripped
        assert "Real prose lives here." in stripped

    def test_low_information_chunks_are_rejected(self):
        from rag import RAGOrchestrator
        assert RAGOrchestrator._is_readable_prose("--- , [...], ||| ,,, ...") is False
        assert RAGOrchestrator._is_readable_prose("short") is False
        assert RAGOrchestrator._is_readable_prose(
            "Rust must be listening on port nine thousand before the Python orchestrator "
            "starts, because the heartbeat connects during startup."
        ) is True


# =============================================================================
# H. Routing and independence (routing.py)
# =============================================================================

@pytest.fixture(scope="module")
def router():
    from routing import RoutingEngine
    return RoutingEngine()


class TestMultiObjectiveRouting:
    """Feature 118."""

    def test_full_path_reaches_the_destination(self, router):
        path = router.full_path("front_door", "kitchen")
        assert path[0] == "front_door" and path[-1] == "kitchen"

    def test_unknown_node_yields_no_path(self, router):
        assert router.full_path("front_door", "atlantis") == []

    def test_objectives_are_honoured(self, router):
        """SAFEST and FASTEST optimise different weights and may pick different routes."""
        safest = router.full_path("front_door", "kitchen", "SAFEST")
        fastest = router.full_path("front_door", "kitchen", "FASTEST")
        assert safest and fastest
        safe_cost = sum(router.graph.get_edge_data(a, b)["danger_cost"]
                        for a, b in zip(safest, safest[1:]))
        fast_alt_cost = sum(router.graph.get_edge_data(a, b)["danger_cost"]
                            for a, b in zip(fastest, fastest[1:]))
        assert safe_cost <= fast_alt_cost


class TestAudioTactileWaypoints:
    """Feature 116."""

    def test_no_waypoints_is_reported(self, router):
        from routing import RoutingEngine
        fresh = RoutingEngine()
        assert fresh.bearing_to_waypoint((0, 0))["found"] is False

    def test_bearing_and_distance_are_correct(self, router):
        from routing import RoutingEngine
        fresh = RoutingEngine()
        fresh.drop_waypoint("bus stop", (0.0, 0.0))
        result = fresh.bearing_to_waypoint((3.0, 4.0))
        assert result["found"] is True
        assert math.isclose(result["distance_m"], 5.0, abs_tol=0.1)

    def test_stale_waypoint_declares_its_drift(self):
        """A breadcrumb trail that silently accumulates error is worse than none."""
        from routing import RoutingEngine
        fresh = RoutingEngine()
        waypoint = fresh.drop_waypoint("park", (0.0, 0.0))
        waypoint["dropped_at"] = time.time() - 3600     # an hour of dead reckoning
        result = fresh.bearing_to_waypoint((1.0, 1.0))
        assert result["drift_m"] > 10.0
        assert "drifted" in result["instruction"]

    def test_unknown_label_is_reported(self):
        from routing import RoutingEngine
        fresh = RoutingEngine()
        fresh.drop_waypoint("park", (0.0, 0.0))
        assert fresh.bearing_to_waypoint((0, 0), label="beach")["found"] is False


class TestMicroBranching:
    """Feature 120."""

    def test_blocked_edge_produces_a_detour(self, router):
        result = router.micro_branch("hallway_start", "kitchen",
                                     ("hallway_start", "hallway_mid"))
        assert result["options"]
        assert "blocked" in result["spoken"].lower()

    def test_graph_is_restored_after_replanning(self, router):
        """A parked van today must not permanently delete a corridor from the floor plan."""
        before = router.graph.number_of_edges()
        router.micro_branch("hallway_start", "kitchen", ("hallway_start", "hallway_mid"))
        assert router.graph.number_of_edges() == before

    def test_no_alternative_tells_the_user_to_stop(self, router):
        result = router.micro_branch("front_door", "hallway_start",
                                     ("front_door", "hallway_start"))
        assert result["options"] == []
        assert "stop" in result["spoken"].lower()


class TestLandmarkRouting:
    """Feature 121."""

    def test_route_is_expressed_in_touchable_landmarks(self, router):
        text = router.semantic_landmark_route(router.full_path("front_door", "stairwell"))
        assert text.startswith("Landmark route:")
        assert "stairs" in text.lower()

    def test_single_node_route_is_handled(self, router):
        assert "already there" in router.semantic_landmark_route(["kitchen"]).lower()


class TestPlatoonMode:
    """Feature 123."""

    def test_solo_walker_has_no_formation(self, router):
        assert router.platoon_step((0, 0), [])["role"] == "solo"

    def test_straggler_is_surfaced_loudly(self, router):
        """A platoon that silently leaves someone behind is worse than walking alone."""
        result = router.platoon_step((0, 0), [{"id": "raj", "x": 1.0, "y": 12.0, "speed": 1.4}])
        assert result["stragglers"] == ["raj"]
        assert "fallen behind" in result["spoken"]

    def test_tight_group_holds_formation(self, router):
        result = router.platoon_step((0, 0), [{"id": "raj", "x": 0.2, "y": 1.0, "speed": 1.2}])
        assert result["stragglers"] == []
        assert "formation" in result["spoken"].lower()


class TestSafeHavenRouting:
    """Feature 117 (S13)."""

    def test_no_panic_returns_nothing(self, router):
        assert router.safe_haven_emergency_routing(False) == ""

    def test_panic_routes_over_the_real_graph(self, router):
        """S13: the old version returned an invented 'Cafe 50m ahead' regardless of the map."""
        result = router.safe_haven_emergency_routing(True, "stairwell")
        assert "EMERGENCY REROUTE" in result
        assert "50m" not in result
        # The named haven must be a node that actually exists on the loaded floor plan.
        assert any(node.replace("_", " ") in result for node in router.graph.nodes)

    def test_unlocatable_user_is_told_to_stand_still(self, router):
        """Sending a panicking user toward a fabricated destination is the harm to avoid."""
        result = router.safe_haven_emergency_routing(True, "somewhere_not_on_the_map")
        assert "cannot place you" in result.lower()
        assert "stay still" in result.lower()

    def test_gps_origin_is_map_matched(self, router):
        nmea = "$GNGGA,123519,2836.8340,N,07712.5400,E,4,08,0.9,545.4,M,46.9,M,,*47"
        result = router.safe_haven_emergency_routing(True, nmea)
        assert "EMERGENCY" in result


class TestIndependenceMode:
    """Feature 113 (S6)."""

    def test_new_route_is_not_suppressed(self):
        from routing import RoutingEngine
        mode = RoutingEngine.IndependenceMode()
        assert mode.should_suppress_guidance("front_door", "kitchen") is False

    def test_threshold_traversals_earn_silence(self):
        from routing import RoutingEngine
        mode = RoutingEngine.IndependenceMode()
        for _ in range(mode.FAMILIARITY_THRESHOLD):
            mode.record_traversal("front_door", "kitchen")
        assert mode.should_suppress_guidance("front_door", "kitchen") is True

    def test_keys_are_normalised_and_directional(self):
        """'Front Door' and 'front_door' are one route; the reverse direction is a different one."""
        from routing import RoutingEngine
        mode = RoutingEngine.IndependenceMode()
        for _ in range(5):
            mode.record_traversal("Front Door", "Kitchen")
        assert mode.should_suppress_guidance("front_door", "kitchen") is True
        assert mode.should_suppress_guidance("kitchen", "front_door") is False

    def test_status_reports_progress(self):
        from routing import RoutingEngine
        mode = RoutingEngine.IndependenceMode()
        mode.record_traversal("a", "b")
        assert "1 of 5" in mode.status("a", "b")


class TestPoetMode:
    """Feature 124 (S9)."""

    def test_offline_vlm_is_declared_not_faked(self):
        """Generic prose here would imply the camera saw something it did not."""
        from vision import CognitiveVisionEngine
        engine = CognitiveVisionEngine()
        engine.vlm_loaded = False
        result = engine.describe_scene_poetically(np.zeros((60, 80, 3), dtype=np.uint8))
        assert "[OFFLINE" in result

    def test_vlm_output_is_returned_when_loaded(self):
        from vision import CognitiveVisionEngine
        engine = CognitiveVisionEngine()
        engine.vlm_loaded = True
        engine.vqa_pipeline = MagicMock()
        engine.vqa_pipeline.create_chat_completion.return_value = {
            "choices": [{"message": {"content": "Low gold light rakes across the courtyard."}}]
        }
        result = engine.describe_scene_poetically(np.zeros((60, 80, 3), dtype=np.uint8))
        assert "gold light" in result


class TestOfflineEmbeddings:
    """GAP-7: no ChromaDB path may reach the network."""

    def test_lexical_embeddings_are_deterministic_and_normalised(self):
        from rag import LexicalEmbeddingFunction
        ef = LexicalEmbeddingFunction()
        a = ef(["the drain is open on the left"])[0]
        b = ef(["the drain is open on the left"])[0]
        assert list(a) == list(b)
        assert len(a) == LexicalEmbeddingFunction.DIMENSIONS
        assert math.isclose(math.sqrt(sum(v * v for v in a)), 1.0, abs_tol=1e-6)

    def test_different_text_gives_different_vectors(self):
        from rag import LexicalEmbeddingFunction
        ef = LexicalEmbeddingFunction()
        a = ef(["stairs ahead"])[0]
        b = ef(["clear pavement"])[0]
        assert list(a) != list(b)

    def test_empty_text_does_not_divide_by_zero(self):
        from rag import LexicalEmbeddingFunction
        vec = LexicalEmbeddingFunction()([""])[0]
        assert len(vec) == LexicalEmbeddingFunction.DIMENSIONS
        assert all(v == 0.0 for v in vec)

    def test_degraded_mode_is_advertised(self, rag):
        """A silently-degraded memory search is indistinguishable from a working one."""
        orch, _ = rag
        assert orch.semantic_search_available is False
        assert "not semantic similarity" in orch._chroma_ef.SEMANTIC_QUALITY

    def test_every_collection_carries_the_offline_embedder(self, rag):
        """GAP-7 regression: `_index_manual` used to create its collection bare, which re-armed
        the 79 MB download this guarantee exists to prevent."""
        orch, _ = rag
        orch.chroma_client.get_or_create_collection.reset_mock()
        orch._get_collection("voice_manual")
        kwargs = orch.chroma_client.get_or_create_collection.call_args.kwargs
        assert kwargs.get("embedding_function") is orch._chroma_ef


class TestWorkspaceOrchestration:
    """Feature 128."""

    def test_empty_calendar_says_so(self, router):
        assert "nothing else scheduled" in router.workspace_orchestration([])["spoken"]

    def test_imminent_meeting_says_leave_now(self, router):
        result = router.workspace_orchestration(
            [{"summary": "Standup", "start": time.time() + 60, "location": "kitchen"}])
        assert result["leave_now"] is True
        assert "Leave now" in result["spoken"]

    def test_unknown_location_is_admitted_not_guessed(self, router):
        """Silently routing to the wrong room is worse than admitting ignorance."""
        result = router.workspace_orchestration(
            [{"summary": "Review", "start": time.time() + 900, "location": "Meeting Room 4"}])
        assert result["location_known"] is False
        assert "not on my floor plan" in result["spoken"]

    def test_past_events_are_ignored(self, router):
        result = router.workspace_orchestration(
            [{"summary": "Old", "start": time.time() - 3600, "location": "kitchen"}])
        assert result["event"] is None
