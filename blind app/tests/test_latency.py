"""Tests for the latency harness logic that does not need a screen or a phone."""

from __future__ import annotations

import io
import os
import struct
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))

from tools.latency import EdgeDetector, frame_brightness, percentile  # noqa: E402


def i420(width: int, height: int, luma_value: int) -> tuple[bytes, dict]:
    y = bytes([luma_value]) * (width * height)
    chroma = bytes([128]) * (width * height // 2)
    return y + chroma, {"format": "I420", "width": width, "height": height}


class BrightnessTest(unittest.TestCase):

    def test_i420_luma_is_read_without_decoding(self) -> None:
        payload, metadata = i420(64, 48, 200)
        self.assertAlmostEqual(frame_brightness(payload, metadata), 200.0, places=3)

        payload, metadata = i420(64, 48, 10)
        self.assertAlmostEqual(frame_brightness(payload, metadata), 10.0, places=3)

    def test_i420_samples_the_centre_not_the_border(self) -> None:
        """A bright centre on a dark border must read bright."""
        width, height = 64, 48
        luma = bytearray([0]) * (width * height)
        for y in range(height // 4, 3 * height // 4):
            for x in range(width // 4, 3 * width // 4):
                luma[y * width + x] = 255
        payload = bytes(luma) + bytes([128]) * (width * height // 2)
        metadata = {"format": "I420", "width": width, "height": height}
        self.assertGreater(frame_brightness(payload, metadata), 250)

    def test_jpeg_path(self) -> None:
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow not installed")
        buffer = io.BytesIO()
        Image.new("L", (64, 48), 180).save(buffer, format="JPEG")
        value = frame_brightness(buffer.getvalue(), {"format": "JPEG"})
        self.assertIsNotNone(value)
        self.assertAlmostEqual(value, 180, delta=4)

    def test_garbage_payload_does_not_raise(self) -> None:
        self.assertIsNone(frame_brightness(b"not an image", {"format": "JPEG"}))


class EdgeDetectorTest(unittest.TestCase):

    def test_no_edges_until_there_is_contrast(self) -> None:
        detector = EdgeDetector()
        for value in (100, 101, 99, 100, 102):
            self.assertIsNone(detector.observe(value))

    def test_detects_rising_and_falling_edges(self) -> None:
        detector = EdgeDetector()
        # Establish the range first.
        detector.observe(10)
        detector.observe(240)

        edges = [detector.observe(v) for v in (10, 240, 10, 240)]
        self.assertEqual([e for e in edges if e is not None], [False, True, False, True])

    def test_midrange_noise_does_not_toggle(self) -> None:
        """Hysteresis: values near the midpoint must not produce edges."""
        detector = EdgeDetector()
        detector.observe(0)
        detector.observe(255)
        detector.observe(255)  # settle into the True state

        noisy = [detector.observe(v) for v in (130, 125, 135, 128, 120)]
        self.assertTrue(all(e is None for e in noisy))

    def test_adapts_to_low_contrast_scenes(self) -> None:
        """A dim, washed-out view of the screen still yields edges."""
        detector = EdgeDetector()
        self.assertIsNone(detector.observe(60))  # no range established yet
        self.assertIs(detector.observe(140), True)  # range now known, and this is the high end
        self.assertIs(detector.observe(60), False)
        self.assertIs(detector.observe(140), True)


class PercentileTest(unittest.TestCase):

    def test_percentiles_use_nearest_rank(self) -> None:
        values = [float(v) for v in range(1, 101)]
        self.assertEqual(percentile(values, 0.0), 1.0)
        self.assertEqual(percentile(values, 0.5), 50.0)
        self.assertEqual(percentile(values, 0.95), 95.0)
        self.assertEqual(percentile(values, 0.99), 99.0)
        self.assertEqual(percentile(values, 1.0), 100.0)

    def test_never_rounds_down_into_the_body(self) -> None:
        """Understating the tail is the one failure mode this must not have."""
        # 10 slow frames in 100: p99 must land in the slow group, not below it.
        values = [20.0] * 90 + [500.0] * 10
        self.assertEqual(percentile(values, 0.5), 20.0)
        self.assertEqual(percentile(values, 0.95), 500.0)
        self.assertEqual(percentile(values, 0.99), 500.0)

    def test_single_outlier_is_p100_not_p99(self) -> None:
        """One bad frame in a hundred is the max, and p99 says so honestly."""
        values = [20.0] * 99 + [500.0]
        self.assertEqual(percentile(values, 0.99), 20.0)
        self.assertEqual(max(values), 500.0)

    def test_empty(self) -> None:
        import math
        self.assertTrue(math.isnan(percentile([], 0.5)))


if __name__ == "__main__":
    unittest.main()
