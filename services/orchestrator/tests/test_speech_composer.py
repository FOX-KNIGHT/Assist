"""SPEECH-01/02 — what the user hears, and what they can change by voice.

The bug these guard against is not a wording bug. Speech and telemetry were ONE string, so every
diagnostic any stage appended landed in a blind user's ear. Wording fixes would not have held;
these tests hold the structural fix instead: speech is composed from structured detections, and
nothing numeric may cross into it.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest

import speech_composer as sc


class TestTheSemanticRule:
    """[Immediate safe direction] + [Object identification]."""

    def test_obstacle_on_the_left_sends_the_user_right(self):
        out = sc.compose([{"label": "chair", "lateral_m": -0.6, "depth_m": 2.0,
                           "hazard_level": 1}])
        assert out == "Move slightly right to avoid a chair."

    def test_obstacle_on_the_right_sends_the_user_left(self):
        out = sc.compose([{"label": "chair", "lateral_m": 1.4, "depth_m": 2.0,
                           "hazard_level": 1}])
        assert out.startswith("Move left")
        assert "chair" in out

    def test_dead_ahead_still_gets_a_direction(self):
        """'There is a chair ahead' is an observation. The user needs an instruction."""
        out = sc.compose([{"label": "chair", "lateral_m": 0.05, "depth_m": 1.2,
                           "hazard_level": 1}])
        assert out.startswith("Move left") or out.startswith("Move right")
        assert "avoid a chair" in out

    def test_critical_hazard_says_stop_and_names_it(self):
        out = sc.compose([{"label": "car", "lateral_m": 0.2, "depth_m": 1.1,
                           "hazard_level": 3}])
        assert out.startswith("Stop.")
        assert "car" in out

    def test_clear_scene_says_so(self):
        assert sc.compose([]) == "Path clear."

    def test_reflex_outranks_everything(self):
        """Feature 22 fires before classification: it knows something moved fast, not what."""
        out = sc.compose([{"label": "car", "lateral_m": 0.1, "hazard_level": 2}],
                         reflex="FLINCH")
        assert out == "Stop."

    def test_only_one_obstacle_is_narrated(self):
        """Listing three is how a warning becomes noise, and by the third the first has moved."""
        out = sc.compose([
            {"label": "chair", "lateral_m": -0.6, "depth_m": 2.0, "hazard_level": 1},
            {"label": "person", "lateral_m": 0.8, "depth_m": 1.2, "hazard_level": 3},
            {"label": "bench", "lateral_m": 1.9, "depth_m": 3.0, "hazard_level": 0},
        ])
        assert "person" in out           # worst threat wins
        assert "chair" not in out and "bench" not in out


class TestNoNumbersReachTheEar:

    @pytest.mark.parametrize("dets", [
        [],
        [{"label": "chair", "lateral_m": -1.234, "depth_m": 2.567, "hazard_level": 1}],
        [{"label": "car", "lateral_m": 0.0, "depth_m": 0.9, "hazard_level": 3}],
        [{"label": "obstacle", "lateral_m": 0.0, "depth_m": None,
          "depth_is_relative": True, "hazard_level": 1}],
        [{"label": "person", "lateral_m": 12.5, "depth_m": 40.0, "hazard_level": 0}],
    ])
    def test_output_never_contains_a_digit(self, dets):
        sc.assert_speakable(sc.compose(dets))

    def test_the_guard_actually_catches_a_leak(self):
        with pytest.raises(ValueError):
            sc.assert_speakable("Chair, 1.2 meters ahead")
        with pytest.raises(ValueError):
            sc.assert_speakable("[Julia Physics: TTC=1.3s, Lethality=0.42]")

    def test_relative_depth_makes_no_proximity_claim(self):
        """A depth-model obstacle is genuinely close but has no metric scale, so the sentence
        must not imply one."""
        out = sc.compose([{"label": "obstacle", "lateral_m": 0.0, "depth_m": None,
                           "depth_is_relative": True, "hazard_level": 1}])
        assert "ahead" not in out
        assert "something" in out          # and it does not pretend to name it


class TestUnknownsDegradeHonestly:

    def test_missing_lateral_is_treated_as_ahead_not_as_zero(self):
        out = sc.compose([{"label": "chair", "depth_m": 2.0, "hazard_level": 1}])
        assert out.startswith("Move ")

    def test_missing_depth_does_not_promote_to_most_urgent(self):
        """An absent distance must sort as far away. Treating it as 0 would make every unknown
        the most urgent thing in the scene."""
        out = sc.compose([
            {"label": "bench", "lateral_m": -0.6, "hazard_level": 1},            # no depth
            {"label": "chair", "lateral_m": -0.6, "depth_m": 1.0, "hazard_level": 1},
        ])
        assert "chair" in out

    def test_unnamed_object_is_called_something(self):
        assert "something" in sc.compose(
            [{"label": "obstacle", "lateral_m": -0.6, "hazard_level": 1}])

    def test_indic_labels_get_readable_names(self):
        """Feature 21 rewrites COCO labels; 'a two-wheeler' is not what a person says."""
        out = sc.compose([{"label": "two-wheeler", "lateral_m": 1.4, "depth_m": 4.0,
                           "hazard_level": 1}])
        assert "motorbike" in out


class TestWiring:

    def test_tts_is_given_the_composed_sentence_not_the_telemetry_line(self):
        import inspect
        import main
        src = inspect.getsource(main.ConnectionManager._process_video_frame_inner)
        body = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
        assert "generate_speech(spoken_text" in body, \
            "TTS is back on output_text; telemetry will leak into the ear again"
        assert "speech_composer.compose(" in body

    def test_output_text_keeps_its_diagnostics(self):
        """The websocket reply and dashboard WANT the detail. Only the ear is protected."""
        import inspect
        import main
        src = inspect.getsource(main.ConnectionManager._process_video_frame_inner)
        assert 'Vision Detected: {len(cpp_detections)} hazards' in src

    def test_a_leak_degrades_to_stop_rather_than_speaking_it(self):
        import inspect
        import main
        src = inspect.getsource(main.ConnectionManager._process_video_frame_inner)
        assert "assert_speakable" in src
        assert 'spoken_text = "Stop."' in src


class TestVoiceSettings:
    """SPEECH-02: the settings a user is most likely to want changed while walking."""

    def _intents(self, code_only=False):
        import inspect
        import main
        src = inspect.getsource(main.voice_query)
        if not code_only:
            return src
        # Comments explain WHY an intent is absent, and naming it there would otherwise satisfy
        # a grep looking for its absence.
        return "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))

    def test_speed_is_adjustable_by_voice(self):
        src = self._intents()
        for phrase in ("speak faster", "slow down"):
            assert phrase in src

    def test_speed_is_relative_not_absolute(self):
        """'Speak slower' is a thing a person says; 'set rate to 130 wpm' is not."""
        src = self._intents()
        assert "base_speech_rate" in src and "step" in src

    def test_speed_is_clamped_to_an_intelligible_range(self):
        src = self._intents()
        assert "max(90, min(260" in src

    def test_verbosity_is_adjustable_by_voice(self):
        src = self._intents()
        for phrase in ("be brief", "more detail"):
            assert phrase in src

    def test_no_pitch_intent_is_offered(self):
        """SAPI5 exposes no pitch property, so a 'deeper voice' command could only pretend."""
        src = self._intents(code_only=True)
        assert "deeper voice" not in src and "lower pitch" not in src


# =================================================================================================
# BUG-73 — the Doppler estimator must not report a vehicle when there is no sound
# =================================================================================================

class TestDopplerFalsePositives:
    """Third fix to this function, and each previous one closed a different way of reporting a
    lorry on a quiet desk:

      BUG-72       argmax over the whole spectrum -> ~335 m/s (the speed of sound) on noise.
      deep-scan    1024-sample FFT -> only 'no shift' or 'near the cap' were representable.
      BUG-73       both gates are RELATIVE, so an empty band's own leakage passes them.

    The pattern is worth naming: every one of these produced a confident number from a buffer
    containing no tone at all, and a guidance system that cries lorry is one the user learns to
    ignore.
    """

    RATE = 44100

    def _run(self, gen, chunks=20, baseline=400.0):
        import numpy as np
        from audio import AudioProcessor
        ap = AudioProcessor()
        vel = 0.0
        for i in range(chunks):
            t = (np.arange(1024) + i * 1024) / self.RATE
            vel = ap.doppler_shift_velocity_modeling(
                gen(t).astype(np.float32), self.RATE, baseline)
        return vel

    def test_dc_offset_is_not_a_vehicle(self):
        """A constant 1e-4 DC offset is inaudible and is not a sound. It reported 36.7 m/s."""
        import numpy as np
        assert self._run(lambda t: np.full_like(t, 1e-4)) == 0.0

    def test_silence_and_noise_stay_silent(self):
        import numpy as np
        assert self._run(lambda t: np.zeros_like(t)) == 0.0
        assert self._run(lambda t: np.random.randn(len(t)) * 0.05) == 0.0

    def test_mains_hum_is_not_a_vehicle(self):
        import numpy as np
        assert self._run(
            lambda t: 0.3 * sum(np.sin(2 * np.pi * 50 * k * t) / k for k in range(1, 12))) == 0.0

    def test_a_real_approaching_horn_is_still_detected(self):
        """The gate must not buy silence at the cost of missing the thing it exists for."""
        import numpy as np
        vel = self._run(lambda t: 0.5 * np.sin(2 * np.pi * 440 * t))
        assert 28.0 < vel < 34.0, f"440 Hz against a 400 Hz baseline should be ~31 m/s, got {vel}"

    def test_a_quiet_distant_horn_still_registers(self):
        """An absolute floor set too high would silently drop exactly the early warning that is
        most useful — the horn that is still far away."""
        import numpy as np
        vel = self._run(lambda t: 0.05 * np.sin(2 * np.pi * 440 * t))
        assert vel > 5.0, f"a quiet but real horn must not be gated out, got {vel}"

    def test_speed_scales_with_the_shift(self):
        """A smaller shift must give a smaller speed — not just any non-zero number."""
        import numpy as np
        slow = self._run(lambda t: 0.5 * np.sin(2 * np.pi * 420 * t))
        fast = self._run(lambda t: 0.5 * np.sin(2 * np.pi * 440 * t))
        assert 0 < slow < fast


# =================================================================================================
# HAZARD-01 / LATENCY-10 — the false-alarm cascade that dispatched an SOS from a desk
# =================================================================================================

class TestGuessedHeightCannotEscalate:
    """A toothbrush triggered "STOP. TOOTHBRUSH AHEAD.", collapsed AI confidence and made the Rust
    guardian dispatch an SOS. Nothing had moved."""

    def test_unknown_objects_are_flagged(self):
        from gpu_detector import height_is_known
        assert height_is_known("toothbrush") is False
        assert height_is_known("tv") is False
        assert height_is_known("book") is False
        # These have real entries in the C++ table (1.5 m IS the person entry).
        assert height_is_known("person") is True
        assert height_is_known("car") is True
        assert height_is_known("motorbike") is True      # substring, like the C++ find()

    def test_guessed_height_cannot_reach_critical(self):
        """The exact reproduction: a ~60 px toothbrush assumed 1.5 m reads 11.2 m; five pixels of
        box jitter implies -26 m/s and TTC 0.45 s."""
        from gpu_detector import evaluate_threat
        assert evaluate_threat(0.45, 11.2, 0.1, depth_is_trustworthy=False) <= 1
        assert evaluate_threat(0.10, 2.0, 0.0, depth_is_trustworthy=False) <= 1

    def test_known_objects_keep_full_escalation(self):
        """The gate must not buy silence by disarming the hazards that matter."""
        from gpu_detector import evaluate_threat
        assert evaluate_threat(0.45, 11.2, 0.1, depth_is_trustworthy=True) == 3
        assert evaluate_threat(1.2, 2.0, 0.2, depth_is_trustworthy=True) == 3
        assert evaluate_threat(2.5, 5.0, 0.8, depth_is_trustworthy=True) == 2

    def test_detector_marks_which_depths_were_assumed(self):
        import inspect
        import gpu_detector
        src = inspect.getsource(gpu_detector.GpuVisionEngine.process_frame)
        assert "depth_from_assumed_height" in src
        assert "depth_is_trustworthy=_h_known" in src


class TestExpensiveModelWorkIsGated:
    """Third instance of one pattern: LATENCY-05 (blocking), LATENCY-09 (competing), LATENCY-10
    (per-frame LLM dispatch). Each queued unbounded model work from the frame path."""

    def test_chain_of_thought_is_not_dispatched_per_frame(self):
        import inspect
        import main
        src = inspect.getsource(main.ConnectionManager._process_video_frame_inner)
        body = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
        assert "asyncio.to_thread(self.rag_orchestrator.evaluate_and_log_scene" not in body, \
            "the CoT LLM is back on an ungated per-frame to_thread dispatch"
        assert "_cot_inflight" in body
        assert "COT_MIN_INTERVAL_S" in body

    def test_chain_of_thought_stays_off_the_detector_pool(self):
        import inspect
        import main
        src = inspect.getsource(main.ConnectionManager._process_video_frame_inner)
        # Comments explain the OLD dispatch by name, so grep the executable lines only or the
        # window lands in the explanation rather than the code.
        body = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
        idx = body.index("evaluate_and_log_scene")
        window = body[max(0, idx - 400):idx]
        assert "_cot_executor" in window, "an LLM generation must not share the frame path's pool"

    def test_cot_interval_is_a_real_floor(self):
        import main
        assert main.COT_MIN_INTERVAL_S >= 5.0
