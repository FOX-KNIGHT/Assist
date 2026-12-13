"""Real, executed tests for phone_audio_client.py against an actual local TCP server standing
in for the phone — this module has no Android dependency, so unlike the Kotlin side it talks to,
it can genuinely be run in CI/this sandbox, not just hand-verified. See that module's docstring.
"""
import socket
import struct
import threading
import time

import pytest

from phone_audio_client import PhoneAudioClient, FORMAT_MP3, FORMAT_WAV


class _FakePhone:
    """A minimal stand-in for AudioPlaybackServer + GuidanceAudioPlayer: accepts one connection,
    records every frame it receives using the identical wire format, byte for byte.
    """

    def __init__(self):
        self.received = []
        self._server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server.bind(("127.0.0.1", 0))
        self._server.listen(1)
        self.port = self._server.getsockname()[1]
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._stop = False
        self._thread.start()

    def _accept_loop(self):
        # Everything in this method touches self._server, which close() (below) can slam shut
        # from the main thread at any point, including before this thread has run its first
        # line — thread creation does not guarantee the new thread runs before the next line in
        # the one that started it. A pytest run surfaced exactly that: settimeout() itself
        # raising "Bad file descriptor" because close() had already landed before this thread's
        # first instruction. Wrapping the whole body, not just the accept() call, is what
        # actually closes the race rather than moving it to a different line.
        try:
            self._server.settimeout(0.5)
            while not self._stop:
                try:
                    conn, _ = self._server.accept()
                except socket.timeout:
                    continue
                conn.settimeout(2.0)
                with conn:
                    while True:
                        header = self._recv_exact(conn, 5)
                        if header is None:
                            break
                        fmt, length = struct.unpack(">BI", header)
                        payload = self._recv_exact(conn, length)
                        if payload is None:
                            break
                        self.received.append((fmt, payload))
        except OSError:
            # The socket closing out from under this thread (see close(), below) is the normal
            # way this loop ends — from any line in the try above, not just accept() — so this is
            # a clean-shutdown signal whenever self._stop asked for one, not a bug to surface.
            if not self._stop:
                raise

    @staticmethod
    def _recv_exact(conn, n):
        buf = b""
        while len(buf) < n:
            try:
                chunk = conn.recv(n - len(buf))
            except socket.timeout:
                return None
            if not chunk:
                return None
            buf += chunk
        return buf

    def close(self):
        self._stop = True
        self._server.close()


@pytest.fixture
def fake_phone():
    phone = _FakePhone()
    yield phone
    phone.close()


def test_send_clip_delivers_exact_bytes(fake_phone):
    client = PhoneAudioClient(host="127.0.0.1", port=fake_phone.port)
    ok = client.send_clip(b"fake mp3 bytes here", fmt=FORMAT_MP3)
    time.sleep(0.2)
    assert ok is True
    assert fake_phone.received == [(FORMAT_MP3, b"fake mp3 bytes here")]
    client.close()


def test_send_clip_reuses_connection(fake_phone):
    """Two sends over one connection — proves this isn't reconnecting (and re-triggering
    GuidanceAudioPlayer's "last connection wins, stop the previous playback" behaviour) on
    every single utterance, which would cut off whatever the phone was already speaking.
    """
    client = PhoneAudioClient(host="127.0.0.1", port=fake_phone.port)
    client.send_clip(b"first clip", fmt=FORMAT_WAV)
    client.send_clip(b"second clip", fmt=FORMAT_WAV)
    time.sleep(0.2)
    assert fake_phone.received == [(FORMAT_WAV, b"first clip"), (FORMAT_WAV, b"second clip")]
    client.close()


def test_send_clip_reconnects_after_phone_drops(fake_phone):
    """The phone disconnecting (session ended, app backgrounded) must not permanently break
    the client — the next utterance should reconnect and still be delivered.
    """
    client = PhoneAudioClient(host="127.0.0.1", port=fake_phone.port)
    assert client.send_clip(b"before drop", fmt=FORMAT_MP3) is True
    time.sleep(0.1)
    client._close()  # simulate the transport dying without the caller knowing yet
    assert client.send_clip(b"after drop", fmt=FORMAT_MP3) is True
    time.sleep(0.2)
    assert (FORMAT_MP3, b"before drop") in fake_phone.received
    assert (FORMAT_MP3, b"after drop") in fake_phone.received
    client.close()


def test_send_clip_returns_false_when_phone_unreachable():
    """No server at all (phone not connected / adb forward not running) — must return False,
    not raise, so a caller in TTSMixer's worker thread never crashes the speech pump over this.
    """
    client = PhoneAudioClient(host="127.0.0.1", port=1)  # port 1 refuses immediately
    assert client.send_clip(b"anything", fmt=FORMAT_MP3) is False
    client.close()


def test_send_clip_rejects_unknown_format(fake_phone):
    client = PhoneAudioClient(host="127.0.0.1", port=fake_phone.port)
    assert client.send_clip(b"data", fmt=99) is False
    time.sleep(0.1)
    assert fake_phone.received == []
    client.close()


def test_send_clip_rejects_empty_payload(fake_phone):
    client = PhoneAudioClient(host="127.0.0.1", port=fake_phone.port)
    assert client.send_clip(b"", fmt=FORMAT_MP3) is False
    client.close()


class _FalseAcceptingPhone:
    """Stands in for `adb forward` with nothing listening on the phone.

    This is not a contrived edge case. It is the exact shape of the failure that made this
    system report a healthy audio link, and count clips as delivered, for an entire session in
    which the installed APK contained no AudioPlaybackServer at all: adb accepts the
    laptop-local connection before checking the device end, then closes it once it finds
    nothing there. Every laptop-side check passed; the user heard silence.
    """

    def __init__(self):
        self.connections_accepted = 0
        self._server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server.bind(("127.0.0.1", 0))
        self._server.listen(1)
        self.port = self._server.getsockname()[1]
        self._stop = False
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._thread.start()

    def _accept_loop(self):
        try:
            self._server.settimeout(0.5)
            while not self._stop:
                try:
                    conn, _ = self._server.accept()
                except socket.timeout:
                    continue
                self.connections_accepted += 1
                conn.close()  # the false accept: taken, then dropped immediately
        except OSError:
            if not self._stop:
                raise

    def close(self):
        self._stop = True
        try:
            self._server.close()
        except OSError:
            pass
        self._thread.join(timeout=2.0)


@pytest.fixture
def false_accepting_phone():
    phone = _FalseAcceptingPhone()
    yield phone
    phone.close()


def test_probe_fails_when_peer_accepts_then_drops(false_accepting_phone):
    """AUDIO-11 regression. The old probe() called connect() and returned True — which is why
    '[TTS] Phone guidance-audio link UP' was printed against an app that could not play audio."""
    client = PhoneAudioClient(host="127.0.0.1", port=false_accepting_phone.port)
    assert client.probe() is False
    assert false_accepting_phone.connections_accepted >= 1, "the peer must really have accepted"
    assert client.is_connected is False
    assert client.status()["peer_verified"] is False
    assert "peer" in (client.last_error or "").lower()


def test_probe_succeeds_against_a_peer_that_holds_the_connection(fake_phone):
    client = PhoneAudioClient(host="127.0.0.1", port=fake_phone.port)
    assert client.probe() is True
    assert client.status()["peer_verified"] is True
    client.close()
    assert client.status()["peer_verified"] is False, "verification must not outlive its socket"


def test_send_clip_does_not_count_a_delivery_to_a_false_accepting_peer(false_accepting_phone):
    """The count is what a caregiver reads to decide the channel is working, so a phantom
    increment here is worse than no counter at all."""
    client = PhoneAudioClient(host="127.0.0.1", port=false_accepting_phone.port)
    assert client.send_clip(b"RIFFfake-wav-bytes", FORMAT_WAV) is False
    assert client.clips_delivered == 0
    assert client.clips_failed == 1
