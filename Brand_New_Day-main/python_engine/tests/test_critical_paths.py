"""
test_critical_paths.py
Phase 3: Critical path unit tests for BlindAssistant Python backend.
All tests use real assertions -- no mocks that always pass.
Run with: pytest python_engine/tests/test_critical_paths.py -v
"""
import sys
import os

# Allow importing from python_engine without installation
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest
import numpy as np


# ============================================================
# Feature 1 & 118: RoutingEngine
# ============================================================

class TestRoutingEngine:
    def test_get_route_returns_nonempty_string(self):
        """RoutingEngine.get_route() must return a non-empty navigation instruction."""
        from routing import RoutingEngine
        engine = RoutingEngine()
        result = engine.get_route(
            current_location="Living Room",
            destination="Front Door",
            objective="SAFEST"
        )
        assert isinstance(result, str), "get_route must return a string"
        assert len(result) > 0, "get_route must return a non-empty string"

    def test_get_route_unknown_nodes_returns_fallback(self):
        """Unknown locations must return a fallback string, not raise an exception."""
        from routing import RoutingEngine
        engine = RoutingEngine()
        result = engine.get_route(
            current_location="Nonexistent Place",
            destination="Also Nonexistent",
            objective="FASTEST"
        )
        assert isinstance(result, str), "Fallback must still be a string"
        assert len(result) > 0, "Fallback must not be empty"

    def test_get_route_no_destination_uses_default(self):
        """Calling without destination should not crash and should return a string."""
        from routing import RoutingEngine
        engine = RoutingEngine()
        result = engine.get_route(current_location="Living Room", objective="SAFEST")
        assert isinstance(result, str)
        assert len(result) > 0


# ============================================================
# Feature 58: AudioProcessor Doppler
# ============================================================

class TestAudioProcessor:
    def test_doppler_returns_nonnegative_float(self):
        """Doppler velocity estimate must be a non-negative float."""
        from audio import AudioProcessor
        processor = AudioProcessor()
        sample_rate = 44100
        duration = 0.1  # 100ms
        t = np.linspace(0, duration, int(sample_rate * duration), endpoint=False)
        audio = np.sin(2 * np.pi * 440 * t).astype(np.float32)
        result = processor.doppler_shift_velocity_modeling(audio, sample_rate, 440.0)
        assert isinstance(result, float), "Doppler result must be a float"
        assert result >= 0.0, "Doppler velocity must be non-negative"

    def test_doppler_empty_buffer_returns_zero(self):
        """Empty buffer should return 0.0, not crash."""
        from audio import AudioProcessor
        processor = AudioProcessor()
        result = processor.doppler_shift_velocity_modeling(
            np.array([], dtype=np.float32), 44100, 440.0
        )
        assert result == 0.0


# ============================================================
# Feature 106: OOD Data Shift Detector
# ============================================================

class TestOODDetector:
    def test_degradation_when_confidence_low(self):
        """check_shift must return 'DEGRADATION' when rolling average confidence < 0.4."""
        from agents import OODDataShiftDetector
        detector = OODDataShiftDetector()
        # Push 5 very low-confidence values to drive rolling average below 0.4
        for _ in range(5):
            result = detector.check_shift(0.10, "unknown")
        assert "DEGRADATION" in result, (
            f"Expected 'DEGRADATION' when confidence is critically low, got: '{result}'"
        )

    def test_nominal_confidence_no_degradation(self):
        """Nominal confidence levels must not trigger degradation warning."""
        from agents import OODDataShiftDetector
        detector = OODDataShiftDetector()
        for _ in range(5):
            result = detector.check_shift(0.92, "unknown")
        assert "DEGRADATION" not in result, (
            f"Should NOT report degradation for high confidence, got: '{result}'"
        )


# ============================================================
# Feature 132 & 125: VLM Offline Safety (BUG-6 regression test)
# ============================================================

class TestVLMOfflineSafety:
    def test_medication_offline_message_contains_offline_marker(self):
        """When VLM is not loaded, medication verification MUST contain 'OFFLINE' or 'DEMO MODE'.
        It must NOT silently return a 'confirmed' or 'verified' response.
        This is the key regression test for BUG-6."""
        from vision import CognitiveVisionEngine
        engine = CognitiveVisionEngine()
        engine.vlm_loaded = False
        dummy_frame = np.zeros((100, 100, 3), dtype=np.uint8)
        result = engine.analyze_medication_integrity(dummy_frame, "Paracetamol")
        assert isinstance(result, str)
        contains_safety_marker = "OFFLINE" in result or "DEMO MODE" in result
        assert contains_safety_marker, (
            f"VLM offline medication check must contain 'OFFLINE' or 'DEMO MODE'. Got: '{result}'"
        )
        # Critical: must NOT imply a successful verification
        must_not_contain = ["safely confirmed", "VLM Verified", "Conf: 0.90"]
        for forbidden in must_not_contain:
            assert forbidden not in result, (
                f"VLM offline must NOT return mock-confirmed response. "
                f"Found '{forbidden}' in: '{result}'"
            )

    def test_currency_offline_message_contains_offline_marker(self):
        """When VLM is not loaded, currency auth MUST contain 'OFFLINE' or 'DEMO MODE'."""
        from vision import CognitiveVisionEngine
        engine = CognitiveVisionEngine()
        engine.vlm_loaded = False
        dummy_frame = np.zeros((100, 100, 3), dtype=np.uint8)
        result = engine.authenticate_currency(dummy_frame)
        assert isinstance(result, str)
        contains_safety_marker = "OFFLINE" in result or "DEMO MODE" in result
        assert contains_safety_marker, (
            f"VLM offline currency check must contain 'OFFLINE' or 'DEMO MODE'. Got: '{result}'"
        )


# ============================================================
# Feature 108: ExplainableAI buffer
# ============================================================

class TestExplainableAI:
    def test_query_why_returns_nonempty_after_logging(self):
        """query_why() must return a non-empty string after at least one log_reasoning() call."""
        from agents import ExplainableAI
        xai = ExplainableAI()
        xai.log_reasoning("HALT. Obstacle detected.", "C++ vision reported depthZ < 1.2m")
        result = xai.query_why()
        assert isinstance(result, str)
        assert len(result) > 0, "query_why must return a non-empty string after logging"

    def test_query_why_no_logs_returns_graceful_message(self):
        """query_why() with no prior logs must return a graceful message, not crash."""
        from agents import ExplainableAI
        xai = ExplainableAI()
        result = xai.query_why()
        assert isinstance(result, str)
        assert len(result) > 0
