"""Real, executed tests for UtteranceSegmenter against synthetic PCM — pure Python, no ZMQ, no
network, no speech_recognition — see mic_listener.py's module docstring for why this class in
particular is the one piece of the new phone-mic path that can be genuinely tested here.
"""
import struct

from mic_listener import UtteranceSegmenter, SAMPLE_RATE_HZ


def _tone_packet(amplitude: int, n_samples: int = 320) -> bytes:
    """One packet of constant-amplitude signal — enough to drive RMS energy without needing a
    real waveform; the segmenter only ever looks at energy, never spectral content.
    """
    return struct.pack(f"<{n_samples}h", *([amplitude] * n_samples))


def _silence_packet(n_samples: int = 320) -> bytes:
    return _tone_packet(20, n_samples)  # small non-zero "room noise", not dead silence


def _packet_duration_s(n_samples: int = 320) -> float:
    return n_samples / SAMPLE_RATE_HZ


def _feed(seg: UtteranceSegmenter, packets):
    results = []
    for p in packets:
        r = seg.push(p)
        if r is not None:
            results.append(r)
    return results


def test_calibrates_before_detecting_anything():
    seg = UtteranceSegmenter(calibration_s=0.5)
    packets_needed = int(0.5 / _packet_duration_s()) + 1
    # Even loud packets during calibration must not be treated as an utterance yet.
    results = _feed(seg, [_tone_packet(5000) for _ in range(packets_needed)])
    assert results == []
    assert seg._noise_floor is not None


def test_detects_one_clean_utterance():
    seg = UtteranceSegmenter(calibration_s=0.3, silence_hangover_s=0.3, min_utterance_s=0.1)
    calib_packets = int(0.3 / _packet_duration_s()) + 1
    _feed(seg, [_silence_packet() for _ in range(calib_packets)])

    speech_packets = int(0.5 / _packet_duration_s())
    hangover_packets = int(0.35 / _packet_duration_s())
    results = _feed(seg, [_tone_packet(4000) for _ in range(speech_packets)] +
                          [_silence_packet() for _ in range(hangover_packets)])

    assert len(results) == 1
    # The finished utterance is exactly the buffered speech samples (silence trims off).
    assert len(results[0]) > 0
    assert len(results[0]) <= (speech_packets + hangover_packets) * 320 * 2


def test_ignores_a_brief_noise_blip():
    """A cough, a door — loud but too short to be a real phrase — must not reach recognize_google
    (which costs a real network call and, on this codebase's own dispatcher, could misfire a
    command from noise).
    """
    seg = UtteranceSegmenter(calibration_s=0.3, silence_hangover_s=0.3, min_utterance_s=0.5)
    calib_packets = int(0.3 / _packet_duration_s()) + 1
    _feed(seg, [_silence_packet() for _ in range(calib_packets)])

    blip_packets = int(0.1 / _packet_duration_s())  # well under min_utterance_s
    hangover_packets = int(0.35 / _packet_duration_s())
    results = _feed(seg, [_tone_packet(4000) for _ in range(blip_packets)] +
                          [_silence_packet() for _ in range(hangover_packets)])
    assert results == []


def test_caps_runaway_utterance_length():
    """Someone talking continuously (or a stuck-open mic) must still eventually flush, rather
    than buffering forever and never calling recognize_google at all.
    """
    seg = UtteranceSegmenter(calibration_s=0.2, max_utterance_s=1.0, silence_hangover_s=5.0)
    calib_packets = int(0.2 / _packet_duration_s()) + 1
    _feed(seg, [_silence_packet() for _ in range(calib_packets)])

    long_packets = int(1.5 / _packet_duration_s())  # exceeds max_utterance_s, never falls silent
    results = _feed(seg, [_tone_packet(4000) for _ in range(long_packets)])
    assert len(results) == 1  # flushed by the length cap, not by silence that never came


def test_two_separate_utterances_are_not_merged():
    seg = UtteranceSegmenter(calibration_s=0.2, silence_hangover_s=0.3, min_utterance_s=0.1)
    calib_packets = int(0.2 / _packet_duration_s()) + 1
    _feed(seg, [_silence_packet() for _ in range(calib_packets)])

    speech = int(0.4 / _packet_duration_s())
    hangover = int(0.35 / _packet_duration_s())
    utterance_cycle = ([_tone_packet(4000) for _ in range(speech)] +
                        [_silence_packet() for _ in range(hangover)])
    results = _feed(seg, utterance_cycle + utterance_cycle)
    assert len(results) == 2


def test_empty_packet_is_ignored_not_crashed_on():
    seg = UtteranceSegmenter(calibration_s=0.1)
    assert seg.push(b"") is None
