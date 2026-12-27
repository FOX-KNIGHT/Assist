"""phone_bridge_process.py — the standalone process that carries the Android sensor bridge into
the orchestrator.

    phone --USB--> adb forward --> THIS PROCESS --ZMQ PUB :5560--> orchestrator (VISION_SOURCE=phone_bridge)

WHY IT IS A SEPARATE PROCESS (bridge INTEGRATION.md, "Shape of the integration")

The phone sheds camera frames when its outbound queue fills. If the receiver lived inside the
orchestrator, a slow vision engine would back up the TCP socket and the phone would start dropping
frames *because of laptop-side load* — capture rate silently governed by inference speed, two
failure domains coupled that have no business touching. Kept separate, this process can also be
restarted without restarting the orchestrator, and the phone reconnects without interrupting either
capture or its own local log.

WHAT CROSSES THE BOUNDARY

Each packet is republished with its 13-byte protocol header *intact*, so the ZMQ lane is a faithful
re-frame rather than a second wire format:

    [topic][13-byte <BQI header>][payload]                      all streams
    [b"frame"][13-byte <BQI header>][jpeg/i420][metadata json]   type 0, with its paired type-7

Nothing is re-encoded and no timestamp is rewritten, which is the point: `PhoneBridgeSource` decodes
against PROTOCOL.md directly, and there is no intermediate format for the two repos to drift on.

The type-7 metadata is attached here rather than downstream because `receiver.py` has already done
the pairing *by timestamp* — the only safe way, since a frame shed under backpressure would
otherwise leave its metadata to be bound to the next image, and wrong exposure and ISO on a picture
is worse than none.

RUNNING IT

    # NOTE the local port. Rust governance owns :9000 on this machine (see --help).
    adb forward tcp:9100 tcp:9000
    python bridges/phone_bridge_process.py                 # live
    python bridges/phone_bridge_process.py --replay walk.bin --realtime

`receiver.py` lives in the phone-bridge repo and is deliberately not vendored here; PROTOCOL.md
says that repo wins where the two disagree, and a vendored copy is a copy that silently goes stale.
It is located at import time — see `_load_receiver`.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time


# The bridge repo's default is `adb forward tcp:9000 tcp:9000`, and on this system that port is
# already taken: rust_governance binds TCP :9000 on loopback for the heartbeat, and `main.py`
# connects to it during startup. `adb forward` would either fail to bind or — worse, depending on
# start order — take the port and leave the orchestrator's heartbeat connecting to a phone that
# answers in a wire format it cannot parse. Forward to 9100 instead and leave 9000 to Rust.
DEFAULT_PHONE_PORT = 9100
DEFAULT_PUB_ENDPOINT = "tcp://127.0.0.1:5560"

TOPICS = {0: b"frame", 1: b"imu", 2: b"gps", 3: b"baro",
          4: b"audio", 5: b"devstate", 6: b"header", 7: b"framemeta"}


def _load_receiver():
    """Import `receiver.py` from the phone-bridge repo.

    Searched in order: an explicit `PHONE_BRIDGE_REPO`, whatever is already on `sys.path`, then the
    sibling checkouts the two repos normally sit in. Fails with the actual paths tried rather than a
    bare ImportError, because "no module named receiver" is not a useful thing to read at 2am when
    the fix is one environment variable.
    """
    tried = []

    override = os.environ.get("PHONE_BRIDGE_REPO")
    candidates = [override] if override else []
    try:
        import receiver as _probe            # already importable
        return _probe
    except ImportError:
        pass

    here = os.path.dirname(os.path.abspath(__file__))
    repo_root = os.path.dirname(os.path.dirname(os.path.dirname(here)))
    candidates += [
        os.path.join(repo_root, "apps", "sensor_bridge"),
        os.path.join(repo_root, "blind app"),
        os.path.join(repo_root, "blind_app"),
        os.path.join(repo_root, "blind_sensor_bridge"),
        os.path.join(os.path.dirname(repo_root), "blind app"),
    ]

    for path in candidates:
        if not path:
            continue
        tried.append(path)
        if os.path.isfile(os.path.join(path, "receiver.py")):
            sys.path.insert(0, path)
            import receiver
            return receiver

    raise SystemExit(
        "Could not find the phone bridge's receiver.py.\n"
        "Set PHONE_BRIDGE_REPO to the bridge checkout, e.g.\n"
        "    set PHONE_BRIDGE_REPO=C:\\Users\\you\\Documents\\blind\\blind app\n"
        "Tried:\n  " + "\n  ".join(tried or ["(nothing)"])
    )


class Republisher:
    """Turns `Receiver` callbacks into ZMQ PUB messages, and refuses a session it cannot support."""

    def __init__(self, endpoint: str = DEFAULT_PUB_ENDPOINT, strict_intrinsics: bool = True):
        import zmq
        self.ctx = zmq.Context.instance()
        self.sock = self.ctx.socket(zmq.PUB)
        # Bounded, and frames-first-to-go matches what the phone itself does under pressure. An
        # unbounded PUB queue would hide a slow orchestrator until memory ran out.
        self.sock.setsockopt(zmq.SNDHWM, 200)
        self.sock.setsockopt(zmq.LINGER, 0)
        self.sock.bind(endpoint)
        self.endpoint = endpoint

        self.strict_intrinsics = strict_intrinsics

        self.header: dict | None = None
        self._header_blob: bytes | None = None
        self._header_sent_at = 0.0
        self.session_ok = False
        self.counts = {name.decode(): 0 for name in TOPICS.values()}
        self.dropped_frames = 0
        self._last_state_ns = 0

        print(f"[phone-bridge] Publishing on {endpoint}. "
              f"Set VISION_SOURCE=phone_bridge in the orchestrator to consume it.")

    # -- publishing --------------------------------------------------------------------------

    # BUG-51. INTEGRATION.md: the session header is "published once and retained; every consumer
    # must be able to fetch the current one". Publishing it once over PUB/SUB satisfies neither
    # half. ZMQ discards messages sent before a subscriber's connection handshake completes — the
    # slow-joiner problem — and the header is the FIRST packet on the wire, so it is the single
    # packet most likely to be lost. It is also never re-sent for a consumer that attaches later;
    # the phone re-sends only when the *phone* reconnects, which is a different event. Either way
    # the orchestrator runs with no intrinsics, correctly refuses the distance path, and reports a
    # fully calibrated session as unusable — a total loss of the distance path with no error
    # anywhere. Observed on the first replay run: every stream arrived except the one that decides
    # whether the others mean anything.
    #
    # The retained header is therefore re-announced on this interval. It is ~4 KB against ~45 KB
    # frames at 30/s, so twice a second costs about half a percent of the frame bandwidth and
    # bounds a late consumer's blind window at that interval. Re-announcing on the next packet
    # instead would not help: the next packet is microseconds later, still inside the same
    # handshake window.
    HEADER_REPUBLISH_S = 0.5

    def _publish(self, ptype: int, timestamp_ns: int, payload: bytes, extra: bytes | None = None):
        if ptype != 6:
            self._maybe_republish_header()
        self._send(ptype, timestamp_ns, payload, extra)

    def _send(self, ptype: int, timestamp_ns: int, payload: bytes, extra: bytes | None = None):
        import struct
        topic = TOPICS[ptype]
        blob = struct.pack("<BQI", ptype, timestamp_ns, len(payload)) + payload
        parts = [topic, blob] if extra is None else [topic, blob, extra]
        try:
            import zmq
            self.sock.send_multipart(parts, flags=zmq.NOBLOCK)
            self.counts[topic.decode()] += 1
        except Exception:
            # PUB with a full HWM drops rather than blocks, which is the correct trade for frames
            # and is why this process never applies backpressure to the phone.
            self.dropped_frames += 1

    # -- callbacks ---------------------------------------------------------------------------

    def _maybe_republish_header(self) -> None:
        """Re-announce the retained header for consumers that attached after it first arrived.

        Carries the same session UUID, which `PhoneBridgeSource.ingest_header` recognises as a
        replay — tracker identity is preserved rather than reset once a second.
        """
        if self._header_blob is None:
            return
        now = time.monotonic()
        if now - self._header_sent_at < self.HEADER_REPUBLISH_S:
            return
        self._header_sent_at = now
        self._send(6, self._header_stamp(self.header or {}), self._header_blob)

    def on_session_header(self, header: dict) -> None:
        """PROTOCOL.md type 6. Re-sent in full on every reconnection, so this fires more than once
        per session and must be idempotent."""
        self.header = header
        self._header_blob = json.dumps(header).encode("utf-8")
        self._header_sent_at = time.monotonic()
        self._audit_header(header)
        self._send(6, self._header_stamp(header), self._header_blob)

    @staticmethod
    def _header_stamp(header: dict) -> int:
        session = header.get("session") or {}
        return int(session.get("elapsed_realtime_ns") or 0)

    def _audit_header(self, header: dict) -> None:
        """INTEGRATION.md "Before going live" — the three checks that decide whether anything
        downstream can be believed. Printed here, at the boundary, because this is the process that
        sees the header first and the only one that can refuse the session."""
        intr = header.get("intrinsics") or {}
        source = str(intr.get("source", "unavailable"))
        derived = bool(intr.get("derived", True))
        clock = header.get("clock") or {}
        matches = clock.get("camera_matches_sensors")

        if source == "unavailable" or intr.get("fx") is None:
            self.session_ok = False
            print("[phone-bridge] INTRINSICS UNAVAILABLE — this session cannot support metric "
                  "distance. Every time-to-collision downstream would run on a guessed focal "
                  "length.", file=sys.stderr)
            if self.strict_intrinsics:
                raise SystemExit(
                    "Refusing the session (INTEGRATION.md: a session with "
                    "intrinsics.source == 'unavailable' should be refused outright).\n"
                    "Pass --allow-no-intrinsics to stream anyway; the distance path stays "
                    "disabled and the dashboard will say so.")
        elif derived:
            self.session_ok = True
            print("[phone-bridge] INTRINSICS ARE DERIVED (from focal length and sensor size, not "
                  "LENS_INTRINSIC_CALIBRATION). Usable, but they must not be presented as "
                  "calibrated. The banner should not read REAL INTRINSICS.", file=sys.stderr)
        else:
            self.session_ok = True
            fx = intr.get("fx")
            fy = intr.get("fy")
            fx_s = f"{fx:.1f}" if isinstance(fx, (int, float)) else str(fx)
            fy_s = f"{fy:.1f}" if isinstance(fy, (int, float)) else str(fy)
            print(f"[phone-bridge] REAL INTRINSICS - fx={fx_s} fy={fy_s} ({source}).")

        if matches is False:
            print("[phone-bridge] CLOCK MISMATCH: camera timestamps are not in the sensor clock "
                  "domain. Frame-to-IMU fusion is silently wrong on this session — do not collect "
                  "data with it.", file=sys.stderr)
        elif matches is None:
            print("[phone-bridge] Header does not report clock.camera_matches_sensors; fusion "
                  "correctness is unverified.", file=sys.stderr)

        for warning in header.get("warnings") or []:
            print(f"[phone-bridge] session warning: {warning}", file=sys.stderr)

    def on_frame(self, payload: bytes, timestamp_ns: int, metadata: dict | None) -> None:
        """PROTOCOL.md types 0 and 7. `metadata` is None when the timestamp pairing did not hold —
        forwarded as an empty part rather than as `{}`, so the consumer can tell "no metadata" from
        "metadata that happens to be empty"."""
        extra = json.dumps(metadata).encode("utf-8") if metadata else b""
        self._publish(0, timestamp_ns, payload, extra)

    def on_frame_metadata(self, metadata: dict, timestamp_ns: int) -> None:
        # Published for observers (phone_viewer, recorders). The orchestrator gets its copy
        # attached to the frame, so it never has to redo the pairing.
        self._publish(7, timestamp_ns, json.dumps(metadata).encode("utf-8"))

    def on_imu(self, samples) -> None:
        """Re-encodes the batch rather than forwarding the raw payload, because `Receiver` hands
        over decoded samples. The encoding is byte-identical to PROTOCOL.md type 1 — the round trip
        is verified by `tests/test_phone_bridge.py::TestWireFormat`."""
        import struct
        if not samples:
            return
        out = bytearray(struct.pack("<H", len(samples)))
        for s in samples:
            out += struct.pack("<BQfff", s.sensor_id, s.timestamp_ns, s.x, s.y, s.z)
            if s.sensor_id == 2:
                out += struct.pack("<f", s.w if s.w is not None else float("nan"))
        self._publish(1, samples[0].timestamp_ns, bytes(out))

    def on_gps(self, fix) -> None:
        import struct
        self._publish(2, fix.timestamp_ns, struct.pack(
            "<dddfff", fix.lat, fix.lon, fix.alt, fix.accuracy_m, fix.bearing_deg, fix.speed_mps))

    def on_barometer(self, hpa: float, timestamp_ns: int) -> None:
        import struct
        self._publish(3, timestamp_ns, struct.pack("<f", hpa))

    def on_audio(self, pcm: bytes, timestamp_ns: int) -> None:
        self._publish(4, timestamp_ns, pcm)

    def on_device_state(self, state) -> None:
        import math, struct
        self._last_state_ns = time.monotonic_ns()
        raw_t = state.cpu_temp_c
        temp = float(raw_t) if isinstance(raw_t, (int, float)) and math.isfinite(raw_t) else float("nan")
        self._publish(5, state.timestamp_ns, struct.pack(
            "<BBf", state.battery_pct, state.thermal_status, temp))

    # -- status ------------------------------------------------------------------------------

    def summary(self) -> str:
        counted = " ".join(f"{k}={v}" for k, v in self.counts.items() if v)
        return f"[phone-bridge] {counted} dropped={self.dropped_frames}"


def bind_callbacks(receiver, pub: Republisher) -> None:
    receiver.on_session_header = pub.on_session_header
    receiver.on_frame = pub.on_frame
    receiver.on_frame_metadata = pub.on_frame_metadata
    receiver.on_imu = pub.on_imu
    receiver.on_gps = pub.on_gps
    receiver.on_barometer = pub.on_barometer
    receiver.on_audio = pub.on_audio
    receiver.on_device_state = pub.on_device_state


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Republish the Android sensor bridge to the orchestrator over ZMQ.",
        epilog="Port note: the bridge repo documents `adb forward tcp:9000 tcp:9000`, but "
               "rust_governance owns :9000 on this machine. Use `adb forward tcp:9100 tcp:9000` "
               "and leave the default here alone.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--wireless-secret", default=os.environ.get("WIRELESS_SHARED_SECRET"),
                         help="Feature-request addition. Same meaning as receiver.py's own "
                              "--wireless-secret in the companion repo — required only when "
                              "--host points at a phone running in wireless mode; no effect on "
                              "a wired/adb-forward connection.")
    parser.add_argument("--port", type=int, default=DEFAULT_PHONE_PORT,
                        help=f"local end of the adb forward (default {DEFAULT_PHONE_PORT})")
    parser.add_argument("--publish", default=os.environ.get("PHONE_BRIDGE_ENDPOINT",
                                                            DEFAULT_PUB_ENDPOINT))
    parser.add_argument("--replay", metavar="FILE.bin",
                        help="replay a recorded session instead of connecting to the phone")
    parser.add_argument("--realtime", action="store_true",
                        help="with --replay, pace playback by device timestamps")
    parser.add_argument("--record", metavar="FILE.bin",
                        help="tee the live stream to a file, byte for byte")
    parser.add_argument("--allow-no-intrinsics", action="store_true",
                        help="stream a session with no camera intrinsics (distance stays disabled)")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    receiver_mod = _load_receiver()
    receiver = receiver_mod.Receiver()
    pub = Republisher(args.publish, strict_intrinsics=not args.allow_no_intrinsics)
    bind_callbacks(receiver, pub)
    last_print = 0.0

    def tick():
        nonlocal last_print
        if args.quiet:
            return
        now = time.monotonic()
        if now - last_print > 1.0:
            last_print = now
            print(pub.summary(), end="\r", flush=True)

    import signal as _signal
    _stop = False

    def _on_term(_sig, _frame):
        nonlocal _stop
        _stop = True

    try:
        _signal.signal(_signal.SIGTERM, _on_term)
    except (ValueError, OSError):
        pass

    try:
        while not _stop:
            if args.replay:
                source = receiver_mod.FileSource(args.replay, realtime=args.realtime)
                print(f"[phone-bridge] Replaying {args.replay} "
                      f"({'paced by device clock' if args.realtime else 'as fast as consumers take it'}).")
            else:
                source = receiver_mod.SocketSource(args.host, args.port, shared_secret=args.wireless_secret)
                hint = (f"iproxy {args.port} 9000" if sys.platform == "darwin"
                        else f"adb forward tcp:{args.port} tcp:9000")
                print(f"[phone-bridge] Connecting to {args.host}:{args.port} ({hint})...")

            try:
                with source as src:
                    receiver.run(src, record_to=args.record, on_packet=tick)
            except (ConnectionRefusedError, ConnectionResetError, OSError) as e:
                if args.replay or _stop:
                    break
                print(f"[phone-bridge] Connection failed ({type(e).__name__}: {e}); retrying...")
                time.sleep(1.5)
                continue

            if args.replay or _stop:
                break
            time.sleep(1.0)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            pub.sock.close(linger=0)
        except Exception:
            pass
        print("\n" + pub.summary())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
