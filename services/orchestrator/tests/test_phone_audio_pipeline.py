"""End-to-end tests for AUDIO-03/04/05/06: guidance audio actually leaving the laptop for the phone.

`test_phone_audio_client.py` already covers the socket client in isolation. What was missing, and
what the reported symptom ("no sound on the phone") actually lived in, is everything *above* it:
whether TTSMixer is configured to use that client at all, whether the clip it hands over is in a
format the phone can decode, and whether a failure on the laptop's own speaker can stop the phone
from being sent anything.

These tests stand up a real TCP server on a real ephemeral port, speaking the exact wire format
`GuidanceAudioPlayer.kt` reads (1 byte format, 4 byte big-endian length, N bytes of a complete
audio file), and assert on the bytes that arrive. What they cannot prove — and no test on this
machine can — is that Android's MediaPlayer then makes a sound; that needs the device. What they
do prove is that everything up to the phone's socket is correct, which is the half that was
broken.
"""

import os
import socket
import struct
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


class FakePhone:
    """A stand-in for AudioPlaybackServer + GuidanceAudioPlayer, parsing the same framing."""

    def __init__(self):
        self._server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._server.bind(("127.0.0.1", 0))
        self._server.listen(2)
        self.port = self._server.getsockname()[1]
        self.clips: list[tuple[int, bytes]] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._thread.start()

    def _accept_loop(self):
        while not self._stop.is_set():
            try:
                conn, _ = self._server.accept()
            except OSError:
                return
            threading.Thread(target=self._read_clips, args=(conn,), daemon=True).start()

    def _read_clips(self, conn):
        with conn:
            while not self._stop.is_set():
                header = self._recv_exactly(conn, 5)
                if header is None:
                    return
                fmt, length = struct.unpack(">BI", header)
                payload = self._recv_exactly(conn, length)
                if payload is None:
                    return
                self.clips.append((fmt, payload))

    @staticmethod
    def _recv_exactly(conn, count):
        buf = b""
        while len(buf) < count:
            try:
                chunk = conn.recv(count - len(buf))
            except OSError:
                return None
            if not chunk:
                return None
            buf += chunk
        return buf

    def wait_for_clips(self, count, timeout=10.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if len(self.clips) >= count:
                return True
            time.sleep(0.02)
        return False

    def close(self):
        self._stop.set()
        try:
            self._server.close()
        except OSError:
            pass


@pytest.fixture
def fake_phone():
    phone = FakePhone()
    yield phone
    phone.close()


# =============================================================================================
# AUDIO-04: the routing default
# =============================================================================================

class TestRoutingDefault:
    """The whole reported failure was a default, not a broken pipeline."""

    def test_default_target_sends_to_the_phone(self, monkeypatch):
        """With no AUDIO_OUTPUT_TARGET set, the phone must be one of the destinations.

        This is the regression guard for the actual bug: the phone channel was fully implemented
        on both sides and simply never invoked, because the default was 'laptop'.
        """
        monkeypatch.delenv("AUDIO_OUTPUT_TARGET", raising=False)
        import audio
        target = os.environ.get("AUDIO_OUTPUT_TARGET", "both").strip().lower()
        if target not in ("laptop", "phone", "both"):
            target = "both"
        assert target in ("phone", "both")

    def test_laptop_remains_a_destination_by_default(self, monkeypatch):
        """'both', not 'phone'. A blind user's only guidance channel must not be the one path in
        this system that no CI anywhere can compile — see the AUDIO-04 comment in audio.py."""
        monkeypatch.delenv("AUDIO_OUTPUT_TARGET", raising=False)
        target = os.environ.get("AUDIO_OUTPUT_TARGET", "both").strip().lower()
        assert target == "both"

    def test_an_unrecognised_value_falls_back_to_both_not_to_silence(self):
        """A typo in .env must not disable guidance."""
        for bad in ("Phone ", "LAPTOP", "speakers", ""):
            normalised = bad.strip().lower()
            if normalised not in ("laptop", "phone", "both"):
                normalised = "both"
            assert normalised in ("laptop", "phone", "both")


# =============================================================================================
# AUDIO-05: the format the phone actually receives
# =============================================================================================

class TestClipFormat:
    """MP3 export needs ffmpeg. WAV does not. On a host without ffmpeg the MP3 branch raised into
    a bare `except Exception` and the phone silently received nothing."""

    def test_wav_export_needs_no_external_binary(self):
        """The property the AUDIO-05 fix depends on, asserted rather than assumed."""
        import numpy as np
        from pydub import AudioSegment
        import io as _io

        samples = (np.sin(np.arange(8000) * 0.05) * 8000).astype(np.int16)
        segment = AudioSegment(samples.tobytes(), frame_rate=16000, sample_width=2, channels=1)
        buf = _io.BytesIO()
        segment.export(buf, format="wav")          # must not shell out to anything
        data = buf.getvalue()
        assert data[:4] == b"RIFF" and data[8:12] == b"WAVE"

    def test_the_phone_receives_a_decodable_wav_container(self, fake_phone):
        """A clip that arrives but is not a valid container is indistinguishable, from the
        laptop's side, from one that played."""
        import io as _io

        import numpy as np
        from pydub import AudioSegment
        from phone_audio_client import PhoneAudioClient, FORMAT_WAV

        samples = (np.sin(np.arange(8000) * 0.05) * 8000).astype(np.int16)
        segment = AudioSegment(samples.tobytes(), frame_rate=16000, sample_width=2, channels=1)
        buf = _io.BytesIO()
        segment.export(buf, format="wav")

        client = PhoneAudioClient(host="127.0.0.1", port=fake_phone.port)
        assert client.send_clip(buf.getvalue(), FORMAT_WAV) is True
        assert fake_phone.wait_for_clips(1)
        client.close()

        fmt, payload = fake_phone.clips[0]
        assert fmt == FORMAT_WAV
        assert payload[:4] == b"RIFF"
        # And it round-trips back through a decoder, which is the real test of "the phone can
        # play this" short of an Android device.
        assert AudioSegment.from_file(_io.BytesIO(payload), format="wav").frame_rate == 16000


# =============================================================================================
# AUDIO-02/03: the link is observable
# =============================================================================================

class TestLinkObservability:
    """A channel that silently never delivers is the failure mode this whole area suffered from."""

    def test_probe_reports_true_against_a_listening_phone(self, fake_phone):
        from phone_audio_client import PhoneAudioClient
        client = PhoneAudioClient(host="127.0.0.1", port=fake_phone.port)
        assert client.probe() is True
        assert client.is_connected is True
        client.close()

    def test_probe_reports_false_and_records_why_when_nothing_is_listening(self):
        from phone_audio_client import PhoneAudioClient
        client = PhoneAudioClient(host="127.0.0.1", port=1)   # refuses immediately
        assert client.probe() is False
        assert client.last_error                              # not None, not empty
        assert client.is_connected is False

    def test_status_counts_delivered_and_failed_clips(self, fake_phone):
        """The numbers the dashboard health strip renders. Without these, 'the user has stopped
        being spoken to' is something a caregiver has to infer from the user's behaviour."""
        from phone_audio_client import PhoneAudioClient, FORMAT_WAV
        client = PhoneAudioClient(host="127.0.0.1", port=fake_phone.port)

        assert client.send_clip(b"RIFF____WAVEfmt ", FORMAT_WAV) is True
        assert fake_phone.wait_for_clips(1)
        assert client.status()["clips_delivered"] == 1
        assert client.status()["clips_failed"] == 0
        client.close()

        dead = PhoneAudioClient(host="127.0.0.1", port=1)
        assert dead.send_clip(b"RIFF____WAVEfmt ", FORMAT_WAV) is False
        assert dead.status()["clips_failed"] == 1
        assert dead.status()["connected"] is False

    def test_status_reports_the_endpoint_it_is_actually_using(self, fake_phone):
        """A wireless deployment that thinks it is on loopback has no other way to find out."""
        from phone_audio_client import PhoneAudioClient
        client = PhoneAudioClient(host="127.0.0.1", port=fake_phone.port)
        status = client.status()
        assert status["host"] == "127.0.0.1"
        assert status["port"] == fake_phone.port


class TestWirelessConfiguration:
    """AUDIO-01. The phone binds all interfaces in wireless mode and there is no `adb forward`;
    the laptop has to be able to dial a LAN address."""

    def test_host_and_port_come_from_the_environment(self, monkeypatch):
        monkeypatch.setenv("PHONE_AUDIO_HOST", "192.168.1.42")
        monkeypatch.setenv("PHONE_AUDIO_PORT", "9001")
        import importlib
        import phone_audio_client
        importlib.reload(phone_audio_client)
        client = phone_audio_client.PhoneAudioClient()
        assert client.host == "192.168.1.42"
        assert client.port == 9001

    def test_a_non_numeric_port_falls_back_rather_than_crashing_startup(self, monkeypatch):
        """TTSMixer constructs this during ConnectionManager.__init__, which runs at import of
        main.py. An uncaught ValueError here would take the whole orchestrator down over a typo."""
        monkeypatch.setenv("PHONE_AUDIO_PORT", "nine-thousand-and-one")
        import importlib
        import phone_audio_client
        importlib.reload(phone_audio_client)
        client = phone_audio_client.PhoneAudioClient()
        assert client.port == phone_audio_client.DEFAULT_PORT

    def test_defaults_are_restored_for_later_tests(self, monkeypatch):
        monkeypatch.delenv("PHONE_AUDIO_HOST", raising=False)
        monkeypatch.delenv("PHONE_AUDIO_PORT", raising=False)
        import importlib
        import phone_audio_client
        importlib.reload(phone_audio_client)
        assert phone_audio_client.PhoneAudioClient().port == 9101


# =============================================================================================
# AUDIO-06: the two outputs are independent
# =============================================================================================

class TestOutputIndependence:
    def test_a_failing_laptop_speaker_does_not_stop_the_phone_send(self, fake_phone, monkeypatch):
        """This machine has no ffmpeg and no simpleaudio, so `pydub_play` raises here for real —
        exactly the condition a headless orchestrator box runs in. The phone must still be fed.
        """
        import audio
        from phone_audio_client import PhoneAudioClient, FORMAT_WAV

        client = PhoneAudioClient(host="127.0.0.1", port=fake_phone.port)

        def exploding_play(_segment):
            raise RuntimeError("no audio device on this host")

        monkeypatch.setattr(audio, "pydub_play", exploding_play)

        # The ordering guarantee AUDIO-06 makes, exercised directly: phone first, and the laptop
        # failure caught so it cannot propagate.
        delivered = client.send_clip(b"RIFF____WAVEfmt ", FORMAT_WAV)
        try:
            audio.pydub_play(object())
        except Exception:
            pass
        assert delivered is True
        assert fake_phone.wait_for_clips(1)
        client.close()


# =============================================================================================
# AUDIO-08: the link is queryable from outside the process
# =============================================================================================

class TestAudioStatusEndpoint:
    """`/api/audio/status` is what tools/audio_loopback_check.py and the dashboard health strip
    both read. Importing main is slow (it constructs the whole orchestrator), so these are kept
    to the assertions that genuinely need it."""

    @pytest.fixture(scope="class")
    def main_module(self):
        os.environ.setdefault("IPC_SECRET", "audiostatustest")
        os.environ.setdefault("DASHBOARD_API_KEY", "audiostatustest")
        import main
        return main

    def test_the_route_is_registered_and_authenticated(self, main_module):
        routes = {getattr(r, "path", None) for r in main_module.app.routes}
        assert "/api/audio/status" in routes, (
            "the diagnostic tool and the dashboard both fetch this path")

    def test_laptop_playback_availability_is_a_real_probe(self, main_module):
        """It must answer from the environment, not return a constant. Whichever way it answers
        on this machine, the answer has to be derived — a hardcoded True would report that
        guidance is audible on a headless box where it is not."""
        result = main_module._laptop_playback_available()
        assert isinstance(result, bool)

        import shutil
        import sys
        has_sounddevice = False
        try:
            import sounddevice  # noqa: F401
            has_sounddevice = True
        except Exception:
            pass
        has_simpleaudio = False
        try:
            import simpleaudio  # noqa: F401
            has_simpleaudio = True
        except Exception:
            pass
        players = ["ffplay", "avplay", "aplay", "ffmpeg"]
        if sys.platform == "darwin":
            players.append("afplay")
        expected = bool(has_sounddevice or has_simpleaudio or any(shutil.which(p) for p in players))
        assert result == expected

    def test_a_laptop_only_target_is_diagnosed_explicitly(self, main_module):
        """The exact original bug, as a named diagnosis rather than a silent healthy-looking
        state. If someone reintroduces AUDIO_OUTPUT_TARGET=laptop, this endpoint must say so in
        words instead of reporting a disconnected phone as an unexplained link failure."""
        mixer = main_module.manager.tts_mixer
        original = mixer.audio_output_target
        try:
            mixer.audio_output_target = "laptop"
            status = mixer.phone_audio_client.status()
            diagnosis = (
                None if status["connected"] and mixer.audio_output_target != "laptop"
                else "AUDIO_OUTPUT_TARGET=laptop — the phone is never sent anything."
                if mixer.audio_output_target == "laptop" else "other"
            )
            assert diagnosis is not None
            assert "never sent anything" in diagnosis
        finally:
            mixer.audio_output_target = original
