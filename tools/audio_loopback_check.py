"""audio_loopback_check.py — prove guidance audio reaches the phone, before a walk starts.

AUDIO-08. The failure this exists for is not a crash. Every component of the guidance-audio path
fails *quietly* by design, and correctly so: `PhoneAudioClient.send_clip` returns False rather
than raising, because a phone reconnecting mid-walk is an expected event and an exception there
would take down the frame pipeline. The consequence is that a completely dead audio channel and a
perfectly healthy one look identical from every log a hurried operator will read.

The person who would notice is the blind user, and they would notice by not being warned about
something. That is not an acceptable place to discover it, so this makes the check explicit and
puts it before the walk.

It tests the real path end to end, at every layer that can independently fail:

    1. Is anything listening on the laptop-local end of the forward at all?
    2. Does the wire format this codebase sends match what GuidanceAudioPlayer.kt parses?
    3. Does a real, synthesised WAV survive the trip?
    4. Does the orchestrator itself think the link is up? (/api/audio/status)

What it cannot do is confirm a sound came out of the headphones — that needs a person. Step 3
plays an unmistakable rising tone for exactly that reason: run it, and listen.

    python tools/audio_loopback_check.py                  # full check against the phone
    python tools/audio_loopback_check.py --self-test      # no phone: verify this tool itself
    python tools/audio_loopback_check.py --host 192.168.1.42 --port 9001    # wireless mode

Exit code is non-zero if the channel is not usable, so this can gate a launch script.
"""

from __future__ import annotations

import argparse
import math
import os
import socket
import struct
import sys
import threading
import time

# Must match phone_audio_client.py and GuidanceAudioPlayer.kt. Duplicated here rather than
# imported because this tool has to work when the orchestrator's dependencies are not installed —
# that is a state it specifically needs to be able to diagnose.
FORMAT_WAV = 0
FORMAT_MP3 = 1
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 9101


def build_wav(seconds: float = 1.2, sample_rate: int = 16000) -> bytes:
    """A rising 440->880 Hz sine, as a complete PCM WAV file, built with no dependencies.

    Hand-assembled rather than via pydub because pydub pulls numpy and warns about a missing
    ffmpeg, and this tool must run on a machine where the audio stack is the thing under
    suspicion. A rising sweep rather than a flat tone so it is unmistakably this program and not,
    say, a notification sound that happened to fire at the same moment.
    """
    frames = int(seconds * sample_rate)
    samples = bytearray()
    for i in range(frames):
        t = i / sample_rate
        freq = 440.0 + (880.0 - 440.0) * (t / seconds)
        # Fade the first and last 10 ms. A sine starting instantly at full amplitude produces a
        # click that some Bluetooth codecs turn into a loud pop.
        envelope = min(1.0, t / 0.01, (seconds - t) / 0.01)
        value = int(18000 * envelope * math.sin(2 * math.pi * freq * t))
        samples += struct.pack("<h", max(-32768, min(32767, value)))

    data = bytes(samples)
    return (
        b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVE"
        + b"fmt " + struct.pack("<IHHIIHH", 16, 1, 1, sample_rate, sample_rate * 2, 2, 16)
        + b"data" + struct.pack("<I", len(data)) + data
    )


def send_clip(host: str, port: int, payload: bytes, fmt: int = FORMAT_WAV,
              timeout: float = 3.0, shared_secret: str | None = None) -> tuple[bool, str]:
    """One clip, in the exact framing the phone parses (supports optional wireless auth). Returns (ok, detail)."""
    sys.path.insert(0, os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "services", "orchestrator"))
    try:
        from phone_audio_client import PhoneAudioClient
        client = PhoneAudioClient(host=host, port=port, shared_secret=shared_secret)
        ok = client.send_clip(payload, fmt=fmt)
        err = client.last_error
        client.close()
        if ok:
            return True, f"sent {len(payload)} bytes"
        return False, err or "send failed"
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"


class LoopbackPhone:
    """A local stand-in for AudioPlaybackServer, for --self-test."""

    def __init__(self):
        self._server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._server.bind(("127.0.0.1", 0))
        self._server.listen(1)
        self.port = self._server.getsockname()[1]
        self.received: list[tuple[int, bytes]] = []
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        try:
            conn, _ = self._server.accept()
        except OSError:
            return
        with conn:
            header = self._read(conn, 5)
            if header is None:
                return
            fmt, length = struct.unpack(">BI", header)
            payload = self._read(conn, length)
            if payload is not None:
                self.received.append((fmt, payload))

    @staticmethod
    def _read(conn, count):
        buf = b""
        while len(buf) < count:
            chunk = conn.recv(count - len(buf))
            if not chunk:
                return None
            buf += chunk
        return buf

    def close(self):
        try:
            self._server.close()
        except OSError:
            pass


def check_orchestrator(base_url: str, api_key: str | None) -> tuple[bool, str]:
    """Ask the running orchestrator what IT thinks the link state is.

    A disagreement between this tool and the orchestrator is itself the finding: it means the
    orchestrator is holding a stale connection, or is pointed at a different host/port than the
    one being tested here — which on a wireless setup is an easy and completely invisible mistake.
    """
    import json
    import urllib.error
    import urllib.request

    request = urllib.request.Request(f"{base_url}/api/audio/status")
    if api_key:
        request.add_header("Authorization", f"Bearer {api_key}")
    try:
        with urllib.request.urlopen(request, timeout=3.0) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            return False, "orchestrator rejected the API key (set DASHBOARD_API_KEY)"
        return False, f"HTTP {e.code}"
    except OSError as e:
        return False, f"orchestrator not reachable at {base_url} ({type(e).__name__})"

    phone = payload.get("phone_audio", {})
    target = payload.get("audio_output_target", "?")
    detail = (f"target={target} connected={phone.get('connected')} "
              f"delivered={phone.get('clips_delivered')} failed={phone.get('clips_failed')} "
              f"endpoint={phone.get('host')}:{phone.get('port')}")
    if target == "laptop":
        return False, detail + "  <- AUDIO_OUTPUT_TARGET=laptop: the phone is never sent anything"
    return bool(phone.get("connected")), detail


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default=os.environ.get("PHONE_AUDIO_HOST", DEFAULT_HOST))
    parser.add_argument("--port", type=int,
                        default=int(os.environ.get("PHONE_AUDIO_PORT", DEFAULT_PORT)))
    parser.add_argument("--self-test", action="store_true",
                        help="Run against an in-process loopback server instead of the phone. "
                             "Verifies this tool and the wire format without a device.")
    parser.add_argument("--api-base", default=os.environ.get("API_BASE", "http://127.0.0.1:8000"))
    parser.add_argument("--secret", default=(os.environ.get("PHONE_BRIDGE_SECRET")
                                             or os.environ.get("WIRELESS_SHARED_SECRET")))
    parser.add_argument("--skip-orchestrator", action="store_true")
    args = parser.parse_args()

    print("=" * 74)
    print(" GUIDANCE AUDIO LOOPBACK CHECK")
    print("=" * 74)

    clip = build_wav()
    print(f"[ ok ] test clip      {len(clip)} bytes, 1.2 s rising 440->880 Hz WAV")

    failures = 0

    if args.self_test:
        phone = LoopbackPhone()
        print(f"[info] self-test      loopback server on 127.0.0.1:{phone.port}")
        ok, detail = send_clip("127.0.0.1", phone.port, clip)
        time.sleep(0.3)
        if ok and phone.received:
            fmt, payload = phone.received[0]
            same = payload == clip
            print(f"[ ok ] framing        format byte {fmt}, "
                  f"{len(payload)} bytes received, byte-identical: {same}")
            if not same:
                failures += 1
        else:
            print(f"[FAIL] framing        {detail}")
            failures += 1
        phone.close()
        print("-" * 74)
        print(" Self-test only proves this tool and the wire format. It says NOTHING about")
        print(" whether a phone is connected. Run without --self-test for that.")
        print("=" * 74)
        return 1 if failures else 0

    # 1. Is anything on the PHONE listening?
    #
    # AUDIO-11. This used to be `create_connection(); print("accepted a connection")`, and it was
    # wrong in the one way that mattered: `adb forward` accepts the laptop-local connection before
    # it checks the device end, so this printed [ ok ] throughout a session in which the installed
    # APK contained no audio server at all. PhoneAudioClient.probe() now requires the peer to hold
    # the connection open, which distinguishes the two — so use it rather than re-implementing a
    # weaker check here.
    try:
        sys.path.insert(0, os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "services", "orchestrator"))
        from phone_audio_client import PhoneAudioClient
        _probe_client = PhoneAudioClient(host=args.host, port=args.port, shared_secret=args.secret)
        _held = _probe_client.probe()
        _why = _probe_client.last_error
        _probe_client.close()
    except Exception as e:  # noqa: BLE001 - the tool must still run from a bare checkout
        _held, _why = False, f"could not load PhoneAudioClient: {type(e).__name__}: {e}"

    if _held:
        print(f"[ ok ] link           {args.host}:{args.port} - the phone held the connection open")
    else:
        print(f"[FAIL] link           {args.host}:{args.port} ({_why})")
        print()
        print("  Wired setup, in order:")
        print("    1. adb devices                        # the phone must be listed as 'device'")
        print("    2. Start capture IN THE APP           # :9001 binds with the capture session")
        print("                                          # (or independently when wireless audio starts)")
        print("    3. adb forward tcp:9101 tcp:9001")
        print()
        print("  Wireless setup:")
        print("    1. Enable wireless mode in the app (it then binds all interfaces)")
        print("    2. python tools/audio_loopback_check.py --host <phone-ip> --port 9001")
        print("=" * 74)
        return 1

    # 2 and 3. Does a real clip survive the trip?
    ok, detail = send_clip(args.host, args.port, clip, shared_secret=args.secret)
    if ok:
        print(f"[ ok ] delivery       {detail}")
        print()
        print("  >>> LISTEN NOW. A 1.2-second rising tone should be playing on the phone. <<<")
        print("      Delivery to the socket is all this tool can verify. Whether MediaPlayer")
        print("      decoded it, and whether the phone's media volume is above zero, only a")
        print("      person in the room can confirm.")
        print()
    else:
        print(f"[FAIL] delivery       {detail}")
        failures += 1

    # 4. Does the orchestrator agree?
    if not args.skip_orchestrator:
        agrees, detail = check_orchestrator(args.api_base,
                                            os.environ.get("DASHBOARD_API_KEY"))
        marker = "[ ok ]" if agrees else "[warn]"
        print(f"{marker} orchestrator   {detail}")
        if not agrees:
            print("       This tool reached the phone but the orchestrator does not think it is")
            print("       connected. Most often that means AUDIO_OUTPUT_TARGET is 'laptop', or")
            print("       the orchestrator was started before the forward existed and is holding")
            print("       a stale endpoint. Restarting it re-probes on startup (AUDIO-03).")

    print("=" * 74)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
