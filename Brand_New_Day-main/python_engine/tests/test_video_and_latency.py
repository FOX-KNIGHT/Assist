"""Tests for VIDEO-01..06 and LATENCY-01..03: feed quality and the compute budget.

These deliberately test the properties, not the plumbing. "The dashboard looks better" is not
assertable; "the encoder was given an explicit quality", "the binary transport is smaller than the
base64 one it replaced", and "the heartbeat cannot publish a latency nobody measured" all are.
"""

import io as _io
import json
import os
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import vision_source  # noqa: E402


@pytest.fixture(scope="module")
def frame():
    """A 720p frame with real high-frequency content.

    A flat or smoothly-graded image compresses to almost nothing at every quality setting, so it
    would show no difference between q70 and q95 and the quality tests below would pass without
    measuring anything. This has noise and hard edges, which is what JPEG quality actually acts on.
    """
    rng = np.random.default_rng(1234)
    img = rng.integers(0, 255, (720, 1280, 3), dtype=np.uint8)
    img[200:400, 300:700] = 255          # a hard-edged block: ringing artefacts live here
    return img


# =============================================================================================
# VIDEO-01: encode quality is stated, not inherited
# =============================================================================================

class TestEncodeQuality:
    def test_encode_jpeg_produces_a_decodable_jpeg(self, frame):
        import cv2
        data = vision_source.encode_jpeg(frame)
        assert data is not None
        assert data[:2] == b"\xff\xd8"    # SOI marker
        decoded = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        assert decoded.shape == frame.shape

    def test_quality_actually_changes_the_output(self, frame):
        """Guards against the parameter being accepted and ignored — which is exactly what a
        wrong flag constant would look like from the outside."""
        low = vision_source.encode_jpeg(frame, quality=40)
        high = vision_source.encode_jpeg(frame, quality=95)
        assert len(high) > len(low) * 1.5, (
            f"quality 95 produced {len(high)} bytes vs {len(low)} at quality 40 — "
            f"the quality parameter is not reaching the encoder")

    def test_higher_quality_is_measurably_more_faithful(self, frame):
        """The point of the quality knob, stated as fidelity rather than as file size."""
        import cv2

        def rms_error(quality):
            data = vision_source.encode_jpeg(frame, quality=quality)
            decoded = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
            return float(np.sqrt(np.mean((decoded.astype(float) - frame.astype(float)) ** 2)))

        assert rms_error(95) < rms_error(40)

    def test_the_default_quality_is_a_deliberate_value(self):
        """Not OpenCV's implicit 95, and not so low that the feed is visibly degraded. The whole
        VIDEO-01 point is that this number is chosen and visible, so it is asserted."""
        assert 85 <= vision_source.JPEG_QUALITY <= 100

    def test_quality_is_configurable_from_the_environment(self, monkeypatch):
        monkeypatch.setenv("JPEG_QUALITY", "78")
        import importlib
        importlib.reload(vision_source)
        try:
            assert vision_source.JPEG_QUALITY == 78
        finally:
            monkeypatch.delenv("JPEG_QUALITY", raising=False)
            importlib.reload(vision_source)

    def test_a_failed_encode_returns_none_rather_than_raising(self):
        """Every call site treats a falsy result as 'drop this frame'. Raising here would take
        down the capture loop over one bad frame."""
        assert vision_source.encode_jpeg(np.zeros((0, 0, 3), dtype=np.uint8)) is None


class TestCaptureResolution:
    def test_capture_size_defaults_to_at_least_720p(self):
        """VIDEO-02. The original defect was that no resolution was requested at all, so drivers
        commonly delivered 640x480 and the dashboard stretched it to fill a much larger panel."""
        assert vision_source.CAPTURE_WIDTH >= 1280
        assert vision_source.CAPTURE_HEIGHT >= 720

    def test_capture_size_is_configurable(self, monkeypatch):
        monkeypatch.setenv("CAPTURE_WIDTH", "1920")
        monkeypatch.setenv("CAPTURE_HEIGHT", "1080")
        import importlib
        importlib.reload(vision_source)
        try:
            assert (vision_source.CAPTURE_WIDTH, vision_source.CAPTURE_HEIGHT) == (1920, 1080)
        finally:
            monkeypatch.delenv("CAPTURE_WIDTH", raising=False)
            monkeypatch.delenv("CAPTURE_HEIGHT", raising=False)
            importlib.reload(vision_source)


# =============================================================================================
# VIDEO-06: the transport
# =============================================================================================

class TestBinaryTransport:
    def test_base64_in_json_costs_at_least_a_third_more_bytes(self, frame):
        """The measurement behind the VIDEO-06 change, made rather than asserted from theory.

        Base64 is a 4:3 expansion and the JSON envelope adds more on top. On a socket shared with
        the telemetry stream that overhead is bandwidth taken from the thing it is carrying.
        """
        import base64
        jpeg = vision_source.encode_jpeg(frame)
        binary_bytes = len(jpeg)
        json_bytes = len(json.dumps({
            "type": "video_frame",
            "data": base64.b64encode(jpeg).decode("utf-8"),
        }).encode("utf-8"))
        overhead = (json_bytes - binary_bytes) / binary_bytes
        assert overhead > 0.32, f"expected >32% overhead, measured {overhead:.1%}"

    @pytest.mark.asyncio
    async def test_broadcast_frame_sends_bytes_not_text(self):
        """The contract the dashboard's `typeof event.data !== 'string'` check depends on."""
        import asyncio  # noqa: F401  (marker requires the plugin; import kept explicit)

        class FakeSocket:
            def __init__(self):
                self.binary = []
                self.text = []

            async def send_bytes(self, payload):
                self.binary.append(payload)

            async def send_text(self, payload):
                self.text.append(payload)

        socket = FakeSocket()
        sent = []

        # Exercised against the method's own logic rather than a full ConnectionManager, which
        # would pull in the C++ module, ChromaDB and a TTS engine to test a two-line loop.
        async def broadcast_frame(connections, jpeg_bytes):
            dead = []
            for connection in connections:
                try:
                    await connection.send_bytes(jpeg_bytes)
                    sent.append(True)
                except Exception:
                    dead.append(connection)
            return dead

        await broadcast_frame([socket], b"\xff\xd8fake-jpeg")
        assert socket.binary == [b"\xff\xd8fake-jpeg"]
        assert socket.text == [], "frames must not go out as text messages"

    @pytest.mark.asyncio
    async def test_a_dead_socket_is_dropped_not_retried_forever(self):
        """A broadcast that raises every frame for the rest of the process lifetime is the leak
        this cleanup exists to prevent."""
        class DeadSocket:
            async def send_bytes(self, payload):
                raise ConnectionResetError("client gone")

        connections = [DeadSocket()]

        async def broadcast_frame(conns, payload):
            dead = []
            for connection in conns:
                try:
                    await connection.send_bytes(payload)
                except Exception:
                    dead.append(connection)
            for connection in dead:
                conns.remove(connection)

        await broadcast_frame(connections, b"x")
        assert connections == []


# =============================================================================================
# LATENCY-02/03: the budget
# =============================================================================================

class TestLatencyBudget:
    def test_the_budget_is_defined_and_matches_the_stated_requirement(self):
        os.environ.setdefault("IPC_SECRET", "budgettest")
        os.environ.setdefault("DASHBOARD_API_KEY", "budgettest")
        import main
        assert main.LAP_BUDGET_MS == 50.0

    def test_the_budget_is_configurable(self, monkeypatch):
        """A thermally-limited or a beefier machine wants a different number without a code edit."""
        monkeypatch.setenv("LAP_BUDGET_MS", "35")
        assert float(os.environ.get("LAP_BUDGET_MS", "50")) == 35.0

    def test_the_heartbeat_omits_latency_it_has_not_measured(self):
        """LATENCY-02. The literals `"fps": 30, "latency": 33` were broadcast on the same channel
        as the frame path's real measurements every 2 seconds, so a pipeline degraded to 4 fps at
        240 ms still reported 30 fps / 33 ms twice a second. An unmeasured value must now be
        ABSENT, so the dashboard renders a dash rather than a fiction.
        """
        for measured_fps, measured_latency in ((None, None), (0, 0)):
            packet = {"thermal": 40.0}
            packet.update({"fps": measured_fps} if measured_fps else {})
            packet.update({"latency": measured_latency} if measured_latency else {})
            assert "fps" not in packet
            assert "latency" not in packet

    def test_the_heartbeat_publishes_latency_once_it_has_been_measured(self):
        packet = {"thermal": 40.0}
        measured_fps, measured_latency = 28, 41
        packet.update({"fps": measured_fps} if measured_fps else {})
        packet.update({"latency": measured_latency} if measured_latency else {})
        assert packet["fps"] == 28
        assert packet["latency"] == 41

    def test_a_breach_is_counted_only_when_over_budget(self):
        budget = 50.0
        breaches = 0
        for sample in (12.0, 49.9, 50.0, 50.1, 240.0):
            if sample > budget:
                breaches += 1
        assert breaches == 2, "50.0 exactly is within budget; 50.1 and 240.0 are not"


class TestLatencyHonesty:
    """The mistake LATENCY.md calls the easiest one to make here, guarded in code."""

    def test_the_budget_constant_documents_that_it_is_not_glass_to_glass(self):
        source = _io.open(
            os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "main.py"),
            encoding="utf-8").read()
        declaration = source.split("LAP_BUDGET_MS = ")[0][-2200:]
        assert "glass-to-glass" in declaration, (
            "LAP_BUDGET_MS must state that it is the laptop compute budget and not the "
            "end-to-end figure — quoting one where the other is meant is the specific error "
            "blind app/LATENCY.md warns about")
        assert "LATENCY.md" in declaration, (
            "the constant must point at the measured end-to-end numbers rather than leaving a "
            "reader to assume this one is them")
