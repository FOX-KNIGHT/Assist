"""Feature-request addition: STRICT PHONE AUDIO ROUTING — the laptop side of the new
laptop-to-phone audio channel. The phone side is `GuidanceAudioPlayer.kt` /
`AudioPlaybackServer.kt` in the blind-app repo (the phone-bridge / sensor-bridge checkout,
kept separate from this one for the same reasons `receiver.py` is — see
bridges/phone_bridge_process.py's module docstring).

WIRE FORMAT (must match GuidanceAudioPlayer.kt exactly):

    [1 byte]  format: 0 = WAV, 1 = MP3
    [4 bytes] payload length, big-endian unsigned int32
    [N bytes] complete, self-contained audio file of that length

PORT: the phone binds its own 127.0.0.1:9001 (new, phone-internal, distinct from the existing
sensor-stream port). On the laptop side, reach it with:

    adb forward tcp:9101 tcp:9001

...not tcp:9001 tcp:9001 — the same reasoning bridges/phone_bridge_process.py already gives for
using tcp:9100 rather than tcp:9000 for the sensor stream applies here: keep the laptop-local end
of every phone `adb forward` in the 91xx range so a future service claiming a low port number on
this machine can never collide with one of these mappings by coincidence.

VERIFICATION STATUS: this module is pure Python sockets with no Android/Kotlin dependency, so —
unlike the phone-side files it talks to — it genuinely can be, and has been, tested end-to-end in
this sandbox against a real local TCP server standing in for the phone. See
tests/test_phone_audio_client.py. What that cannot prove is that the *phone* correctly receives
and plays what this sends; only real hardware running the actual Kotlin code can confirm that.
"""
from __future__ import annotations

import hashlib
import ipaddress
import logging
import queue
import socket
import struct
import threading

logger = logging.getLogger(__name__)

FORMAT_WAV = 0
FORMAT_MP3 = 1
FORMAT_CANCEL = 2
MAX_CLIP_BYTES = 5 * 1024 * 1024  # Match GuidanceAudioPlayer.kt MAX_CLIP_BYTES
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 9101  # laptop-local end of `adb forward tcp:9101 tcp:9001` — see module docstring
CONNECT_TIMEOUT_S = 0.5
AUTH_TIMEOUT_S = 3.0
SEND_TIMEOUT_S = 2.0

# AUDIO-11. How long to watch a newly-opened connection to see whether the peer immediately drops
# it. `adb forward` accepts the laptop-LOCAL connection before it has checked that anything is
# listening on the phone, and closes it milliseconds later when nothing is; over USB that round
# trip is single-digit milliseconds, so 300ms is generous. Paid once per connection, never per
# clip — see _verify_peer_held.
PEER_HOLD_CHECK_S = 0.3

# AUDIO-01. Wi-Fi is a first-class topology for this channel, not an afterthought: the phone's
# WirelessConfig binds AudioPlaybackServer to all interfaces when wireless mode is on, and in that
# mode there is no `adb forward` at all — the laptop dials the phone's LAN address directly. Both
# ends have always supported it; only the laptop side had no way to be *told* about it, so every
# deployment was silently forced through USB. Host/port now come from the environment.
ENV_HOST = "PHONE_AUDIO_HOST"
ENV_PORT = "PHONE_AUDIO_PORT"


class PhoneAudioClient:
    """One persistent connection to the phone's guidance-audio port, reconnecting lazily."""

    def __init__(self, host: str | None = None, port: int | None = None,
                 shared_secret: str | None = None):
        import os
        self.host = host if host is not None else os.environ.get(ENV_HOST, DEFAULT_HOST).strip()
        if port is not None:
            self.port = port
        else:
            try:
                self.port = int(os.environ.get(ENV_PORT, DEFAULT_PORT))
            except ValueError:
                logger.warning(f"[PhoneAudio] {ENV_PORT} is not an integer; using {DEFAULT_PORT}.")
                self.port = DEFAULT_PORT
        if shared_secret is not None:
            self.shared_secret = shared_secret.strip() or None
        else:
            env_secret = os.environ.get("PHONE_BRIDGE_SECRET") or os.environ.get("WIRELESS_SHARED_SECRET")
            self.shared_secret = env_secret.strip() if env_secret and env_secret.strip() else None
        self._sock: "socket.socket | None" = None
        self._verified = False
        self._lock = threading.Lock()
        self._cancel_pending = threading.Event()
        self._cancel_sock_lock = threading.Lock()
        self.clips_delivered = 0
        self.clips_failed = 0
        self.last_error: "str | None" = None

    def _is_loopback(self) -> bool:
        h = self.host.strip().lower()
        if h in ("localhost", "127.0.0.1", "::1"):
            return True
        try:
            return ipaddress.ip_address(h).is_loopback
        except ValueError:
            return False

    @property
    def is_connected(self) -> bool:
        """Whether a socket to the phone is currently open. Not a guarantee that audio is
        *audible* — only the device can know that — but a False here is always a real fault."""
        return self._sock is not None

    def probe(self) -> bool:
        """Open (or reuse) the link without sending audio, and report whether it came up.

        AUDIO-03. Called once at startup by TTSMixer so the operator learns the phone channel is
        down at boot, next to every other startup check, instead of discovering it from the first
        missed obstacle warning. Deliberately not retried in a loop: send_clip() already
        reconnects lazily on every utterance, so a phone that connects later needs no help here.

        AUDIO-11: "it came up" now means the peer HELD the connection, not merely that connect()
        returned. See _verify_peer_held for why that distinction is the whole point of this
        method.
        """
        with self._lock:
            try:
                self._ensure_connected()
                return self._verified
            except OSError as e:
                self.last_error = f"{type(e).__name__}: {e}"
                self._close()
                return False

    def _verify_peer_held(self, sock: socket.socket) -> "tuple[bool, str]":
        """`(held, why)` — did the peer keep this freshly-opened connection open?

        AUDIO-11. A successful `connect()` on this channel proves almost nothing. Under
        `adb forward tcp:9101 tcp:9001`, adb accepts the laptop-local connection *before* it
        checks that anything on the phone is listening on 9001; when nothing is, it accepts and
        then closes within milliseconds. `sendall()` into that socket also succeeds, into a buffer
        adb then discards.

        That is not hypothetical. This client reported "Phone guidance-audio link UP" and counted
        clips as delivered for an entire session in which the installed APK contained no audio
        server at all — no AudioPlaybackServer class, not one clip played. Every laptop-side check
        passed while the user heard nothing.

        The phone never replies on this socket (GuidanceAudioPlayer.kt's wire format is one-way),
        so there is no acknowledgement to wait for. What separates the two cases is what happens
        next: a real listener leaves the connection open and a read times out, while an adb
        false-accept yields EOF or a reset almost immediately.

        Limits, stated rather than glossed: this proves the socket reached something on the phone
        that is holding it open. It does NOT prove MediaPlayer decoded anything, that media volume
        is above zero, or that a human heard it. Those remain unprovable from this end — but they
        were never what the old check falsely asserted.
        """
        previous = sock.gettimeout()
        try:
            sock.settimeout(PEER_HOLD_CHECK_S)
            peek_flags = getattr(socket, "MSG_PEEK", 0)
            data = sock.recv(1, peek_flags)
        except socket.timeout:
            return True, "peer held the connection open"
        except OSError as e:
            return False, f"peer dropped the connection ({type(e).__name__}: {e})"
        else:
            if data == b"":
                return False, ("peer closed the connection immediately - nothing is listening on "
                               "the phone (adb forward accepts locally before checking the "
                               "device end)")
            logger.warning(f"[PhoneAudio] Unexpected incoming bytes on a one-way channel; "
                           f"treating the link as up.")
            return True, "peer is alive"
        finally:
            try:
                sock.settimeout(previous)
            except OSError:
                pass

    @staticmethod
    def _recv_exact(sock: socket.socket, n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            chunk = sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("peer closed connection during authentication")
            buf.extend(chunk)
        return bytes(buf)

    def _authenticate(self, sock: socket.socket) -> None:
        """Client half of ConnectionAuthenticator.kt SHA-256(nonce || secret) challenge."""
        assert self.shared_secret is not None
        prev_timeout = sock.gettimeout()
        sock.settimeout(AUTH_TIMEOUT_S)
        try:
            nonce_len = struct.unpack(">I", self._recv_exact(sock, 4))[0]
            if nonce_len <= 0 or nonce_len > 1024:
                raise ConnectionError(f"invalid auth nonce length {nonce_len}")
            nonce = self._recv_exact(sock, nonce_len)
            digest = hashlib.sha256(nonce + self.shared_secret.encode("utf-8")).digest()
            sock.sendall(struct.pack(">I", len(digest)) + digest)
        finally:
            try:
                sock.settimeout(prev_timeout)
            except OSError:
                pass

    def status(self) -> dict:
        """Machine-readable link state for telemetry and /api/audio/status."""
        return {
            "host": self.host,
            "port": self.port,
            "connected": self.is_connected,
            # AUDIO-11. Distinct from "connected" on purpose: a caregiver reading this needs to
            # know the difference between "a socket exists" and "the phone held it open". They
            # are now the same thing here, and this field is what says so out loud.
            "peer_verified": self._verified,
            "clips_delivered": self.clips_delivered,
            "clips_failed": self.clips_failed,
            "last_error": self.last_error,
        }

    def cancel_playback(self) -> bool:
        """Non-blocking barge-in cancellation so emergency alerts never stall the event loop."""
        self._cancel_pending.set()
        if self._lock.acquire(blocking=False):
            try:
                if self._sock is None:
                    return False
                try:
                    self._sock.sendall(struct.pack(">BI", FORMAT_CANCEL, 0))
                    self._cancel_pending.clear()
                    return True
                except OSError as e:
                    self.last_error = f"{type(e).__name__}: {e}"
                    self._close()
                    return False
            finally:
                self._lock.release()
        # _speech_thread currently holds _lock inside send_clip(); it will check _cancel_pending
        # immediately before/after writing and emit FORMAT_CANCEL without blocking the caller.
        return True

    def send_clip(self, audio_bytes: bytes, fmt: int) -> bool:
        """Send one complete clip. Rejects unknown formats and clips exceeding MAX_CLIP_BYTES."""
        if fmt == FORMAT_CANCEL:
            return self.cancel_playback()
        if not audio_bytes:
            return False
        if len(audio_bytes) > MAX_CLIP_BYTES:
            logger.warning(f"[PhoneAudio] Clip size {len(audio_bytes)} exceeds MAX_CLIP_BYTES ({MAX_CLIP_BYTES}); dropping.")
            return False
        if fmt not in (FORMAT_WAV, FORMAT_MP3):
            logger.warning(f"[PhoneAudio] Unknown format {fmt}; clip not sent.")
            return False

        header = struct.pack(">BI", fmt, len(audio_bytes))
        with self._lock:
            for attempt in (1, 2):  # one retry after a fresh connect, not an unbounded loop
                try:
                    sock = self._ensure_connected()
                    if self._cancel_pending.is_set():
                        self._cancel_pending.clear()
                        sock.sendall(struct.pack(">BI", FORMAT_CANCEL, 0))
                    sock.sendall(header + audio_bytes)
                    self.clips_delivered += 1
                    self.last_error = None
                    return True
                except OSError as e:
                    logger.info(f"[PhoneAudio] Send failed (attempt {attempt}): "
                                f"{type(e).__name__}: {e}")
                    self.last_error = f"{type(e).__name__}: {e}"
                    self._close()
            self.clips_failed += 1
            return False

    def close(self):
        with self._lock:
            self._close()

    def _ensure_connected(self) -> socket.socket:
        if self._sock is not None:
            return self._sock
        # Fail closed on non-loopback wireless targets without a shared secret.
        if not self._is_loopback() and not self.shared_secret:
            raise ConnectionError(
                f"Refusing unauthenticated remote phone-audio connection to {self.host}:{self.port}; "
                "set WIRELESS_SHARED_SECRET / PHONE_BRIDGE_SECRET."
            )
        sock = socket.create_connection((self.host, self.port), timeout=CONNECT_TIMEOUT_S)
        sock.settimeout(SEND_TIMEOUT_S)
        try:
            if self.shared_secret:
                self._authenticate(sock)
            held, why = self._verify_peer_held(sock)
            if not held:
                raise ConnectionError(why)
        except Exception as e:
            try:
                sock.close()
            except OSError:
                pass
            self._verified = False
            raise ConnectionError(str(e)) from e
        self._verified = True
        self._sock = sock
        logger.info(f"[PhoneAudio] Connected to phone guidance-audio channel at "
                    f"{self.host}:{self.port} ({why}).")
        return sock

    def _close(self):
        self._verified = False
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
