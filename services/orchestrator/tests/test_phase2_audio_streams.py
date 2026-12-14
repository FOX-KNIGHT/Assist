"""Step 5 regression tests: audio preemption, wireless :9001 auth, startup floor release, and stream safety."""

import hashlib
import math
import os
import queue
import socket
import struct
import sys
import threading

import numpy as np
import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE = os.path.dirname(HERE)
sys.path.insert(0, ENGINE)


def test_drop_queued_below_preserves_interaction_and_barge_in_places_critical_first():
    import speech_arbiter as sa
    from audio import TTSMixer

    m = TTSMixer.__new__(TTSMixer)
    m._speech_queue = queue.Queue(maxsize=32)
    m._arbiter = sa.Arbiter()
    m._queue_lock = threading.RLock()

    assert m.play_spatial_audio("What name should I save?", urgency=2, kind=sa.INTERACTION) is True
    assert m.play_spatial_audio("Chair to the left", urgency=1, kind=sa.NAVIGATION) is True
    assert m.play_spatial_audio("Stop. Vehicle ahead.", urgency=5, kind=sa.CRITICAL) is True

    queued = []
    while not m._speech_queue.empty():
        queued.append(m._speech_queue.get_nowait())

    # NAVIGATION dropped, INTERACTION survived, CRITICAL placed at head ahead of INTERACTION
    texts = [q[0] for q in queued]
    assert texts == ["Stop. Vehicle ahead.", "What name should I save?"]


def test_phone_audio_client_rejects_oversized_clip_and_authenticates_socket(monkeypatch):
    from phone_audio_client import PhoneAudioClient, MAX_CLIP_BYTES, FORMAT_WAV, FORMAT_CANCEL

    client = PhoneAudioClient(host="127.0.0.1", port=9101, shared_secret="s3cret")
    assert client.send_clip(b"x" * (MAX_CLIP_BYTES + 1), FORMAT_WAV) is False

    # Exercise exact ConnectionAuthenticator challenge-response handshake in-memory without loopback TCP
    nonce = b"\xaa" * 16
    sent_chunks = []

    class _FakeSock:
        def __init__(self):
            self._rx = bytearray(struct.pack(">I", len(nonce)) + nonce)
            self._timeout = 1.0

        def gettimeout(self):
            return self._timeout

        def settimeout(self, t):
            self._timeout = t

        def recv(self, n, flags=0):
            if not self._rx:
                raise socket.timeout("held")
            out = bytes(self._rx[:n])
            if not (flags & getattr(socket, "MSG_PEEK", 0)):
                del self._rx[:n]
            return out

        def sendall(self, data):
            sent_chunks.append(bytes(data))

        def close(self):
            pass

    fake = _FakeSock()
    monkeypatch.setattr(socket, "create_connection", lambda *_a, **_kw: fake)
    assert client.probe() is True
    expected_digest = hashlib.sha256(nonce + b"s3cret").digest()
    assert sent_chunks[0] == struct.pack(">I", len(expected_digest)) + expected_digest
    assert client.cancel_playback() is True
    assert sent_chunks[1] == struct.pack(">BI", FORMAT_CANCEL, 0)
    client.close()


def test_startup_listening_releases_floor_after_timeout_without_starting_navigation():
    import assistant_state as st

    t = [1000.0]
    sm = st.AssistantStateMachine(clock=lambda: t[0])
    sm.begin()
    sm.intro_spoken()
    assert sm.state == st.STARTUP_LISTENING
    assert sm.holds_floor is True

    t[0] += st.STARTUP_TIMEOUT_S + 5.0
    assert sm.state == st.STARTUP_LISTENING
    assert sm.navigation_running is False
    assert sm.holds_floor is False


def test_vision_source_sanitizes_inf_and_resets_clock_on_new_session():
    from vision_source import PhoneBridgeSource

    src = PhoneBridgeSource()
    src.ingest_header({"session": {"id": "sess-1"}})
    src.clock.observe(1_000_000_000, host_ns=5_000_000_000)
    assert src.clock.is_estimated is True

    # Re-ingest SAME session: clock preserved
    src.ingest_header({"session": {"id": "sess-1"}, "warnings": ["reconnected"]})
    assert src.clock.is_estimated is True

    # New session UUID: clock & session buffers reset cleanly
    src.ingest_header({"session": {"id": "sess-2"}})
    assert src.clock.is_estimated is False
    assert src.clock.samples == 0

    src.ingest_device_state({"timestamp_ns": 100, "battery_pct": 90, "thermal_status": 0, "cpu_temp_c": float("nan")})
    assert "cpu_temp_c" not in src.governance_telemetry()
    src.ingest_device_state({"timestamp_ns": 101, "battery_pct": 90, "thermal_status": 0, "cpu_temp_c": float("inf")})
    assert "cpu_temp_c" not in src.governance_telemetry()


def test_speech_composer_consumes_non_yolo_hazards_without_digits():
    import speech_composer as sc

    out = sc.compose([], hazards=["Overhang Hazard (Head-Level)"])
    assert "Overhead" in out
    sc.assert_speakable(out)


def test_motion_state_marks_stale_accelerometer_unknown():
    import motion_state as ms

    clf = ms.ActivityClassifier()
    samples = [
        {"timestamp_ns": int(i * 5_000_000), "x": 0.0, "y": 9.81 + 3.0 * math.sin(i * 0.2), "z": 0.0}
        for i in range(400)
    ]
    clf.add_samples(samples)
    assert clf.classify()["state"] in ("walking", "moving")
    # Simulate phone stream silence > STALE_STREAM_TIMEOUT_S (5s)
    clf._last_ingest_mono -= 6.0
    assert clf.classify()["state"] == "unknown"


def test_vocal_panic_noise_gate_ignores_silence():
    from audio import AudioProcessor

    ap = AudioProcessor()
    quiet = np.random.default_rng(7).normal(0.0, 1e-4, 2048).astype(np.float32)
    assert ap.user_bio_vocal_panic_detection(quiet, 16000) is False
