"""VOICE-04: why "Hey Assistant" was not heard on the real device.

Two independent defects in `UtteranceSegmenter`, either of which alone can make the system
permanently deaf for a whole session:

1. `noise_floor = max(50.0, mean(calibration_energies))`, computed ONCE over the first 1.5 s and
   never revisited.

   * `max(50.0, ...)` is a FLOOR. In a quiet room it RAISES the bar to 50 -> threshold 125, above
     the true ambient level, for no measured reason. 50.0 was an arbitrary literal.
   * A `mean` is dragged up by any transient in the calibration window, and there is a loud one
     available by construction: the assistant's own spoken introduction, played out of the same
     phone whose microphone is calibrating. A floor learned from the system's own voice sits in
     the thousands, and nothing the user says afterwards ever crosses it.

2. The two most important diagnostic lines both read `_speech_s_accum` *after* it was reset to
   0.0, so every utterance printed "0.00s". Anyone debugging this saw "0.00s < min 0.30s" for
   every phrase and concluded the VAD was capturing nothing.

The fix is a robust estimator, a CAP, and continuous re-estimation — not a lowered threshold.
"""
import struct

import pytest

import mic_listener as ml
from mic_listener import UtteranceSegmenter

RATE = ml.SAMPLE_RATE_HZ


def pcm(amplitude: int, seconds: float = 0.1) -> bytes:
    """A constant-amplitude block, so RMS is exactly `amplitude`."""
    n = int(RATE * seconds)
    return struct.pack(f"<{n}h", *([amplitude] * n))


def calibrate(seg: UtteranceSegmenter, amplitude: int, seconds: float = 2.0) -> None:
    for _ in range(int(seconds / 0.1)):
        seg.push(pcm(amplitude))


class TestTheQuietRoom:
    """Defect 1a: an arbitrary minimum raising the bar in a quiet room."""

    def test_a_quiet_room_calibrates_below_the_old_hardcoded_floor(self):
        seg = UtteranceSegmenter()
        calibrate(seg, 20)
        assert seg._noise_floor < 50.0, (
            "the old max(50.0, ...) pinned this at 50 and set the threshold to 125 "
            "for no measured reason"
        )
        assert seg._noise_floor >= ml.NOISE_FLOOR_MIN

    def test_ordinary_speech_is_detected_in_a_quiet_room(self):
        seg = UtteranceSegmenter()
        calibrate(seg, 20)
        seg.push(pcm(600))
        assert seg._speaking is True

    def test_the_floor_is_never_below_its_minimum(self):
        """Digital silence must not drive the threshold to zero and make every sample 'speech'."""
        seg = UtteranceSegmenter()
        calibrate(seg, 0)
        assert seg._noise_floor >= ml.NOISE_FLOOR_MIN
        seg.push(pcm(1))
        assert seg._speaking is False


class TestThePoisonedCalibrationWindow:
    """Defect 1b: the assistant's own voice setting the bar against the user."""

    def test_a_single_loud_transient_does_not_set_the_floor(self):
        """A mean would be dragged up by it; a median ignores it."""
        seg = UtteranceSegmenter()
        for i in range(20):
            seg.push(pcm(4000 if i == 5 else 25))
        assert seg._noise_floor < 200.0, "one loud packet must not define the session"

    def test_the_floor_is_capped_even_if_calibration_is_entirely_loud(self):
        """The worst case: the greeting plays through the whole calibration window."""
        seg = UtteranceSegmenter()
        calibrate(seg, 6000)
        assert seg._noise_floor <= ml.NOISE_FLOOR_MAX
        assert seg._noise_floor * 2.5 < 6000, (
            "an uncapped floor learned from the system's own voice makes the user inaudible "
            "for the rest of the session"
        )

    def test_a_bad_calibration_self_corrects_once_the_room_goes_quiet(self):
        """Continuous re-estimation is what turns a poisoned start into a temporary problem."""
        seg = UtteranceSegmenter()
        calibrate(seg, 6000)
        poisoned = seg._noise_floor
        for _ in range(4000):
            seg.push(pcm(25))
        assert seg._noise_floor < poisoned / 2, "the floor must track the room"
        seg.push(pcm(600))
        assert seg._speaking is True, "and the user must become audible again"

    def test_the_users_own_voice_never_raises_the_floor_against_them(self):
        seg = UtteranceSegmenter()
        calibrate(seg, 25)
        before = seg._noise_floor
        for _ in range(50):
            seg.push(pcm(3000))
        assert seg._noise_floor <= before + 1e-6, (
            "adaptation must only ever use packets NOT classified as speech"
        )


class TestSegmentation:
    def test_a_complete_utterance_is_returned(self):
        seg = UtteranceSegmenter()
        calibrate(seg, 25)
        out = None
        for _ in range(8):
            out = seg.push(pcm(800)) or out
        for _ in range(12):
            out = seg.push(pcm(25)) or out
        assert out is not None and len(out) > 0

    def test_a_cough_is_discarded(self):
        seg = UtteranceSegmenter()
        calibrate(seg, 25)
        seg.push(pcm(2000, seconds=0.1))
        out = None
        for _ in range(12):
            out = seg.push(pcm(25)) or out
        assert out is None, "shorter than min_utterance_s — not a phrase"


class TestTheDiagnosticsToldTheTruth:
    """Defect 2. A diagnostic that lies is worse than no diagnostic."""

    def test_utterance_duration_is_reported_not_zero(self, monkeypatch, capsys):
        seen = []
        monkeypatch.setattr(ml, "WAKE_DEBUG", True)
        monkeypatch.setattr(ml, "_dbg", lambda stage, detail="": seen.append((stage, detail)))

        seg = UtteranceSegmenter()
        calibrate(seg, 25)
        for _ in range(8):
            seg.push(pcm(800))
        for _ in range(12):
            seg.push(pcm(25))

        utt = [d for s, d in seen if s == "vad.utterance"]
        assert utt, "no utterance diagnostic emitted"
        assert not utt[0].startswith("0.00s"), (
            "this read _speech_s_accum two statements after it was zeroed, so it always "
            "printed 0.00s and sent debugging in the wrong direction"
        )

    def test_too_short_reports_the_real_duration(self, monkeypatch):
        seen = []
        monkeypatch.setattr(ml, "WAKE_DEBUG", True)
        monkeypatch.setattr(ml, "_dbg", lambda stage, detail="": seen.append((stage, detail)))

        seg = UtteranceSegmenter()
        calibrate(seg, 25)
        seg.push(pcm(2000, seconds=0.1))
        for _ in range(12):
            seg.push(pcm(25))

        short = [d for s, d in seen if s == "vad.too_short"]
        assert short and not short[0].startswith("0.00s")
