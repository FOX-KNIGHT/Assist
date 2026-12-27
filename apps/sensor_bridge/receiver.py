#!/usr/bin/env python3
"""BLIND Sensor Bridge receiver.

Parses the phone's packet stream — live over the ADB-forwarded socket, or
replayed from a recorded .bin log — and hands each stream to a callback.

The live path and the replay path go through the identical decode and dispatch
code, so downstream algorithm code cannot tell one from the other. That is
deliberate: most iteration should happen against recorded sessions rather than
by re-walking a corridor for every change.

Usage:
    adb forward tcp:9000 tcp:9000
    python receiver.py                        # live
    python receiver.py --replay session.bin   # replay as fast as possible
    python receiver.py --replay session.bin --realtime
    python receiver.py --header-only          # print the session header, exit
    python receiver.py --record capture.bin   # tee the live stream to disk

No third-party dependencies.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import socket
import struct
import sys
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator, Sequence

# --- wire format ------------------------------------------------------------

PACKET_HEADER = struct.Struct("<BQI")  # type, timestamp_ns, payload_length
PACKET_HEADER_SIZE = PACKET_HEADER.size  # 13

TYPE_CAMERA_FRAME = 0
TYPE_IMU_BATCH = 1
TYPE_GPS_FIX = 2
TYPE_BAROMETER = 3
TYPE_AUDIO = 4
TYPE_DEVICE_STATE = 5
TYPE_SESSION_HEADER = 6
TYPE_FRAME_METADATA = 7

TYPE_NAMES = {
    TYPE_CAMERA_FRAME: "camera_frame",
    TYPE_IMU_BATCH: "imu_batch",
    TYPE_GPS_FIX: "gps_fix",
    TYPE_BAROMETER: "barometer",
    TYPE_AUDIO: "audio",
    TYPE_DEVICE_STATE: "device_state",
    TYPE_SESSION_HEADER: "session_header",
    TYPE_FRAME_METADATA: "frame_metadata",
}

SENSOR_GYRO = 0
SENSOR_ACCEL = 1
SENSOR_ROTATION_VECTOR = 2
SENSOR_NAMES = {
    SENSOR_GYRO: "gyro",
    SENSOR_ACCEL: "accel",
    SENSOR_ROTATION_VECTOR: "rotation_vector",
}

_IMU_XYZ = struct.Struct("<BQfff")
_IMU_W = struct.Struct("<f")
_GPS = struct.Struct("<dddfff")
_BARO = struct.Struct("<f")
_DEVICE_STATE = struct.Struct("<BBf")

# A payload larger than this means we have lost framing sync rather than
# received a genuinely enormous packet.
MAX_PAYLOAD_BYTES = 64 * 1024 * 1024


class ProtocolError(Exception):
    """Framing or payload could not be parsed."""


# --- decoded records --------------------------------------------------------


@dataclass(frozen=True)
class ImuSample:
    sensor_id: int
    timestamp_ns: int
    x: float
    y: float
    z: float
    w: float | None = None

    @property
    def sensor(self) -> str:
        return SENSOR_NAMES.get(self.sensor_id, f"unknown({self.sensor_id})")


@dataclass(frozen=True)
class GpsFix:
    timestamp_ns: int
    lat: float
    lon: float
    alt: float
    accuracy_m: float
    bearing_deg: float
    speed_mps: float


@dataclass(frozen=True)
class DeviceState:
    timestamp_ns: int
    battery_pct: int
    thermal_status: int
    cpu_temp_c: float  # NaN when the device does not report it


@dataclass(frozen=True)
class Packet:
    type: int
    timestamp_ns: int
    payload: bytes

    @property
    def type_name(self) -> str:
        return TYPE_NAMES.get(self.type, f"unknown({self.type})")


# --- packet sources ---------------------------------------------------------


class ConnectionAuthenticator:
    """Feature-request addition: the client half of the wireless-mode handshake. Mirrors
    `ConnectionAuthenticator.kt` in the Android app exactly (SHA-256 of server-nonce || secret) —
    kept as its own class here, rather than inlined into SocketSource, so the two halves of one
    handshake are each a single, small, independently-readable unit on their own side of the
    wire, matching how the Kotlin side is factored out of TcpPacketServer/AudioPlaybackServer.

    stdlib only (hashlib, struct) — this file states "No third-party dependencies" in its own
    module docstring above, and this addition keeps that true.
    """

    TIMEOUT_S = 3.0

    @staticmethod
    def response_for(nonce: bytes, secret: str) -> bytes:
        return hashlib.sha256(nonce + secret.encode("utf-8")).digest()


class SocketSource:
    """Live stream from the phone through `adb forward` (wired, default) or a direct
    connection to the phone's Wi-Fi IP (wireless, opt-in).

    Feature-request addition: `shared_secret`. Wired mode's security is the USB cable itself —
    `adb forward` cannot be reached over the network, so no handshake was ever needed. Wireless
    mode has no such physical boundary: anyone on the same Wi-Fi can open a socket to the phone's
    real IP. When `shared_secret` is set, this performs the matching half of the handshake in
    the companion app's `ConnectionAuthenticator.kt` (SHA-256 of a server-issued nonce plus the
    secret) before treating the connection as real. Wired connections should simply not set this
    — the phone's server only demands it when *it* is in wireless mode (see WirelessConfig.kt),
    so a wired connection with no secret configured is exactly today's unchanged behaviour.
    """

    def __init__(self, host: str = "127.0.0.1", port: int = 9100, connect_timeout: float = 5.0,
                 shared_secret: str | None = None):
        self.host = host
        self.port = port
        self.connect_timeout = connect_timeout
        stripped = shared_secret.strip() if shared_secret else ""
        self.shared_secret = stripped or None
        self._sock: socket.socket | None = None

    def __enter__(self) -> "SocketSource":
        self._sock = socket.create_connection((self.host, self.port), self.connect_timeout)
        self._sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        if self.shared_secret:
            self._authenticate()
        self._sock.settimeout(None)
        return self

    def _authenticate(self) -> None:
        """Client half of ConnectionAuthenticator.kt's handshake. Raises ConnectionError on any
        failure — an unauthenticated wireless connection must never silently fall through to
        being treated as a working one.
        """
        assert self._sock is not None
        self._sock.settimeout(ConnectionAuthenticator.TIMEOUT_S)
        try:
            nonce_len = struct.unpack(">I", self._recv_exact(4))[0]
            if not (1 <= nonce_len <= 1024):
                raise ConnectionError(f"implausible nonce length {nonce_len}")
            nonce = self._recv_exact(nonce_len)
            response = ConnectionAuthenticator.response_for(nonce, self.shared_secret)
            self._sock.sendall(struct.pack(">I", len(response)) + response)
        except (socket.timeout, struct.error, ConnectionError) as e:
            raise ConnectionError(f"Wireless authentication failed: {e}") from e

    def _recv_exact(self, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = self._sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("socket closed during authentication handshake")
            buf += chunk
        return buf

    def __exit__(self, *exc: object) -> None:
        if self._sock is not None:
            self._sock.close()
            self._sock = None

    def packets(self) -> Iterator[Packet]:
        assert self._sock is not None, "use SocketSource as a context manager"
        buffer = bytearray()
        while True:
            while len(buffer) < PACKET_HEADER_SIZE:
                chunk = self._sock.recv(65536)
                if not chunk:
                    return
                buffer += chunk

            ptype, timestamp_ns, length = PACKET_HEADER.unpack_from(buffer, 0)
            if length > MAX_PAYLOAD_BYTES:
                raise ProtocolError(
                    f"payload length {length} for type {ptype} is implausible; framing lost"
                )

            total = PACKET_HEADER_SIZE + length
            while len(buffer) < total:
                chunk = self._sock.recv(65536)
                if not chunk:
                    return
                buffer += chunk

            payload = bytes(buffer[PACKET_HEADER_SIZE:total])
            del buffer[:total]
            yield Packet(ptype, timestamp_ns, payload)


class FileSource:
    """Replay from a recorded .bin log, in the identical wire format."""

    def __init__(self, path: str, realtime: bool = False, strict: bool = False):
        """[strict] raises on a truncated trailing packet instead of stopping.

        A session that ended in a crash, a pulled battery or a killed recorder
        leaves a partial packet at the tail. That is normal for an interrupted
        recording rather than corruption, so by default the tail is reported and
        dropped and every complete packet before it still replays.
        """
        self.path = path
        self.realtime = realtime
        self.strict = strict
        self.truncated_tail_bytes = 0
        self._file = None

    def __enter__(self) -> "FileSource":
        self._file = open(self.path, "rb")
        return self

    def __exit__(self, *exc: object) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None

    def _note_truncation(self, nbytes: int, what: str) -> None:
        self.truncated_tail_bytes = nbytes
        print(
            f"\n[truncated log] dropped {nbytes} trailing bytes: incomplete {what}. "
            "The recording was interrupted; everything before this replayed normally.",
            file=sys.stderr,
        )

    def packets(self) -> Iterator[Packet]:
        assert self._file is not None, "use FileSource as a context manager"
        first_device_ns: int | None = None
        start_wall = time.monotonic()

        while True:
            head = self._file.read(PACKET_HEADER_SIZE)
            if not head:
                return
            if len(head) < PACKET_HEADER_SIZE:
                if self.strict:
                    raise ProtocolError(f"truncated packet header ({len(head)} bytes) at end of log")
                self._note_truncation(len(head), "packet header")
                return

            ptype, timestamp_ns, length = PACKET_HEADER.unpack(head)
            if length > MAX_PAYLOAD_BYTES:
                raise ProtocolError(f"payload length {length} is implausible; log is corrupt")

            payload = self._file.read(length)
            if len(payload) < length:
                if self.strict:
                    raise ProtocolError(
                        f"truncated payload: wanted {length} bytes, got {len(payload)}"
                    )
                self._note_truncation(
                    PACKET_HEADER_SIZE + len(payload),
                    f"{TYPE_NAMES.get(ptype, ptype)} payload ({len(payload)} of {length} bytes)",
                )
                return

            if self.realtime:
                if first_device_ns is None:
                    first_device_ns = timestamp_ns
                target = (timestamp_ns - first_device_ns) / 1e9
                lag = target - (time.monotonic() - start_wall)
                if lag > 0:
                    time.sleep(lag)

            yield Packet(ptype, timestamp_ns, payload)


# --- decoding ---------------------------------------------------------------


def decode_imu_batch(payload: bytes) -> list[ImuSample]:
    if len(payload) < 2:
        raise ProtocolError("IMU batch shorter than its sample count")
    (count,) = struct.unpack_from("<H", payload, 0)
    offset = 2
    samples: list[ImuSample] = []
    for index in range(count):
        if offset + _IMU_XYZ.size > len(payload):
            raise ProtocolError(f"IMU batch truncated at sample {index} of {count}")
        sensor_id, ts, x, y, z = _IMU_XYZ.unpack_from(payload, offset)
        offset += _IMU_XYZ.size
        if sensor_id not in (SENSOR_GYRO, SENSOR_ACCEL, SENSOR_ROTATION_VECTOR):
            raise ProtocolError(f"unknown IMU sensor_id {sensor_id} at sample {index}")
        w = None
        if sensor_id == SENSOR_ROTATION_VECTOR:
            if offset + _IMU_W.size > len(payload):
                raise ProtocolError(f"rotation vector sample {index} missing its w component")
            (w,) = _IMU_W.unpack_from(payload, offset)
            offset += _IMU_W.size
        samples.append(ImuSample(sensor_id, ts, x, y, z, w))
    return samples


def decode_gps(payload: bytes, timestamp_ns: int) -> GpsFix:
    if len(payload) < _GPS.size:
        raise ProtocolError(f"GPS payload is {len(payload)} bytes, expected {_GPS.size}")
    lat, lon, alt, accuracy, bearing, speed = _GPS.unpack_from(payload, 0)
    return GpsFix(timestamp_ns, lat, lon, alt, accuracy, bearing, speed)


def decode_barometer(payload: bytes) -> float:
    if len(payload) < _BARO.size:
        raise ProtocolError("barometer payload too short")
    return _BARO.unpack_from(payload, 0)[0]


def decode_device_state(payload: bytes, timestamp_ns: int) -> DeviceState:
    if len(payload) < _DEVICE_STATE.size:
        raise ProtocolError(f"device state payload is {len(payload)} bytes, expected {_DEVICE_STATE.size}")
    battery, thermal, temp = _DEVICE_STATE.unpack_from(payload, 0)
    return DeviceState(timestamp_ns, battery, thermal, temp)


def decode_json(payload: bytes) -> dict[str, Any]:
    return json.loads(payload.decode("utf-8"))


# --- receiver ---------------------------------------------------------------


@dataclass
class Stats:
    started: float = field(default_factory=time.monotonic)
    frames: int = 0
    imu_samples: int = 0
    gps_fixes: int = 0
    audio_packets: int = 0
    packets: int = 0
    payload_bytes: int = 0
    protocol_errors: int = 0
    frame_bytes: int = 0
    metadata_mismatches: int = 0

    # Device and host clocks are unrelated, so the raw difference is meaningless.
    # The smallest difference seen is our best estimate of a zero-queueing packet;
    # everything above it is transport latency.
    _min_offset_ns: int | None = None
    latency_ns: float = 0.0

    def note_latency(self, device_ns: int, host_ns: int) -> None:
        offset = host_ns - device_ns
        if self._min_offset_ns is None or offset < self._min_offset_ns:
            self._min_offset_ns = offset
        self.latency_ns = offset - self._min_offset_ns


class Receiver:
    """Decodes a packet source and dispatches to per-stream callbacks.

    Callbacks fire in arrival order with no added buffering delay. A separate
    time-ordered ring buffer is maintained alongside for code that needs to look
    at a window of history sorted by device timestamp — the two are independent
    so that ordering never costs latency.
    """

    def __init__(self, ring_size: int = 4096, verbose: bool = False):
        self.on_session_header: Callable[[dict[str, Any]], None] | None = None
        self.on_frame: Callable[[bytes, int, dict[str, Any] | None], None] | None = None
        self.on_frame_metadata: Callable[[dict[str, Any], int], None] | None = None
        self.on_imu: Callable[[Sequence[ImuSample]], None] | None = None
        self.on_gps: Callable[[GpsFix], None] | None = None
        self.on_barometer: Callable[[float, int], None] | None = None
        self.on_audio: Callable[[bytes, int], None] | None = None
        self.on_device_state: Callable[[DeviceState], None] | None = None

        self.session_header: dict[str, Any] | None = None
        self.stats = Stats()
        self.verbose = verbose

        self.ring: deque[tuple[int, int, Any]] = deque(maxlen=ring_size)
        self._pending_metadata: tuple[int, dict[str, Any]] | None = None

    def window(self, t0_ns: int, t1_ns: int) -> list[tuple[int, int, Any]]:
        """Ring-buffer contents in [t0, t1], sorted by device timestamp."""
        selected = [item for item in self.ring if t0_ns <= item[0] <= t1_ns]
        selected.sort(key=lambda item: item[0])
        return selected

    def run(
        self,
        source: SocketSource | FileSource,
        record_to: str | None = None,
        on_packet: Callable[[], None] | None = None,
    ) -> None:
        """Drain [source] until it ends, dispatching every packet.

        [record_to] tees the raw stream to a file byte-for-byte, so a live
        session can be re-run later through this same method. [on_packet] is a
        presentation hook — it must not do real work.
        """
        sink = open(record_to, "wb") if record_to else None
        try:
            for packet in source.packets():
                if sink is not None:
                    sink.write(PACKET_HEADER.pack(packet.type, packet.timestamp_ns, len(packet.payload)))
                    sink.write(packet.payload)
                self.stats.packets += 1
                self.stats.payload_bytes += len(packet.payload) + PACKET_HEADER_SIZE
                self.stats.note_latency(packet.timestamp_ns, time.monotonic_ns())
                try:
                    self._dispatch(packet)
                except ProtocolError as exc:
                    self.stats.protocol_errors += 1
                    print(f"\n[protocol error] {packet.type_name}: {exc}", file=sys.stderr)
                if on_packet is not None:
                    on_packet()
        finally:
            if sink is not None:
                sink.close()

    def _dispatch(self, packet: Packet) -> None:
        ptype = packet.type
        ts = packet.timestamp_ns

        if ptype == TYPE_SESSION_HEADER:
            header = decode_json(packet.payload)
            self.session_header = header
            self.ring.append((ts, ptype, header))
            if self.on_session_header:
                self.on_session_header(header)

        elif ptype == TYPE_FRAME_METADATA:
            metadata = decode_json(packet.payload)
            self._pending_metadata = (ts, metadata)
            self.ring.append((ts, ptype, metadata))
            if self.on_frame_metadata:
                self.on_frame_metadata(metadata, ts)

        elif ptype == TYPE_CAMERA_FRAME:
            # Metadata and frame carry the same SENSOR_TIMESTAMP. Matching on it
            # rather than on arrival order means a frame shed under backpressure
            # cannot leave its metadata behind to be misattributed to the next
            # frame — wrong exposure and ISO on an image is worse than none.
            pending = self._pending_metadata
            self._pending_metadata = None
            if pending is not None and pending[0] == ts:
                metadata = pending[1]
            else:
                metadata = None
                if pending is not None:
                    self.stats.metadata_mismatches += 1
            self.stats.frames += 1
            self.stats.frame_bytes += len(packet.payload)
            self.ring.append((ts, ptype, len(packet.payload)))
            if self.on_frame:
                self.on_frame(packet.payload, ts, metadata)

        elif ptype == TYPE_IMU_BATCH:
            samples = decode_imu_batch(packet.payload)
            self.stats.imu_samples += len(samples)
            for sample in samples:
                self.ring.append((sample.timestamp_ns, ptype, sample))
            if self.on_imu:
                self.on_imu(samples)

        elif ptype == TYPE_GPS_FIX:
            fix = decode_gps(packet.payload, ts)
            self.stats.gps_fixes += 1
            self.ring.append((ts, ptype, fix))
            if self.on_gps:
                self.on_gps(fix)

        elif ptype == TYPE_BAROMETER:
            hpa = decode_barometer(packet.payload)
            self.ring.append((ts, ptype, hpa))
            if self.on_barometer:
                self.on_barometer(hpa, ts)

        elif ptype == TYPE_AUDIO:
            self.stats.audio_packets += 1
            self.ring.append((ts, ptype, len(packet.payload)))
            if self.on_audio:
                self.on_audio(packet.payload, ts)

        elif ptype == TYPE_DEVICE_STATE:
            state = decode_device_state(packet.payload, ts)
            self.ring.append((ts, ptype, state))
            if self.on_device_state:
                self.on_device_state(state)

        else:
            raise ProtocolError(f"unknown packet type {ptype}")

        if self.verbose:
            print(f"{ts:>20} {packet.type_name:<16} {len(packet.payload):>8} B")


# --- header presentation ----------------------------------------------------


def format_session_header(header: dict[str, Any]) -> str:
    lines: list[str] = []
    add = lines.append

    session = header.get("session", {})
    device = header.get("device", {})
    camera = header.get("camera", {})
    clock = header.get("clock", {})
    intrinsics = header.get("intrinsics", {})
    output = header.get("intrinsics_output", {})
    distortion = header.get("distortion", {})
    warnings = header.get("warnings", [])

    add("=" * 72)
    add("SESSION HEADER")
    add("=" * 72)
    add(f"  session      {session.get('session_id') or session.get('id', '?')}")
    add(f"  started      {session.get('wall_clock_utc_iso') or session.get('start_iso', '?')}  "
        f"(device clock {session.get('elapsed_realtime_ns', '?')} ns)")
    platform = device.get("platform")
    os_ver = device.get("os_version") or device.get("android_release", "?")
    if platform and str(platform).lower() == "ios":
        os_desc = f"iOS {os_ver}"
    else:
        os_desc = f"Android {os_ver} (SDK {device.get('sdk_int', '?')})"
    add(f"  device       {device.get('manufacturer', '?')} {device.get('model', '?')}  {os_desc}")
    add(f"  app          {device.get('app_version', '?')} (build {device.get('app_build', '?')})")
    add("")

    add("  CLOCK")
    matches = clock.get("camera_matches_sensors")
    if matches is None:
        matches = clock.get("matches_sensor_clock")
    verdict = "OK — frames and IMU share a clock" if matches else "MISMATCH"
    add(f"    camera timestamp source  {clock.get('camera_timestamp_source', '?')}   [{verdict}]")
    add(f"    realtime - uptime        {clock.get('realtime_minus_uptime_ns', '?')} ns")
    if not matches:
        add(f"    !! {clock.get('correction_note', 'camera timestamps need correction')}")
    add("")

    add("  CAMERA")
    add(f"    id {camera.get('id', '?')}   facing {camera.get('lens_facing') or camera.get('facing', '?')}   "
        f"orientation {camera.get('sensor_orientation', '?')}deg   "
        f"level {camera.get('hardware_level', '?')}")
    active = camera.get("active_array_size") or {}
    add(f"    active array   {active.get('width', '?')} x {active.get('height', '?')}")
    configured = camera.get("configured_output") or camera
    add(f"    output         {configured.get('width', '?')} x {configured.get('height', '?')} "
        f"@ {configured.get('target_fps', '?')} fps  {configured.get('format', '?')}")
    add("")

    derived = intrinsics.get("derived")
    source = intrinsics.get("source", "?")
    if source == "unavailable":
        banner = "!!! NO INTRINSICS — DOWNSTREAM DISTANCE MATH IS UNGROUNDED !!!"
    elif derived:
        banner = "!!  DERIVED INTRINSICS — no factory calibration on this device  !!"
    else:
        banner = "REAL INTRINSICS (factory calibration)"
    add(f"  INTRINSICS   {banner}")
    add(f"    source   {source}")
    add(f"    frame    {intrinsics.get('reference_frame', '?')}")
    add(f"    fx {_num(intrinsics.get('fx'))}   fy {_num(intrinsics.get('fy'))}   "
        f"cx {_num(intrinsics.get('cx'))}   cy {_num(intrinsics.get('cy'))}   "
        f"skew {_num(intrinsics.get('skew'))}")

    if output.get("valid"):
        add(f"    scaled to {output.get('width')}x{output.get('height')}  "
            f"(x{_num(output.get('scale'))}, aspect_match={output.get('aspect_match')})")
        add(f"      fx {_num(output.get('fx'))}   fy {_num(output.get('fy'))}   "
            f"cx {_num(output.get('cx'))}   cy {_num(output.get('cy'))}")
    else:
        add(f"    scaled: unavailable ({output.get('reason', '?')})")
    add("")

    add("  DISTORTION")
    if distortion.get("available"):
        add(f"    model {distortion.get('model')} via {distortion.get('source')}")
        if "k1" in distortion:
            add(f"    k1 {_num(distortion.get('k1'))}  k2 {_num(distortion.get('k2'))}  "
                f"k3 {_num(distortion.get('k3'))}  p1 {_num(distortion.get('p1'))}  "
                f"p2 {_num(distortion.get('p2'))}")
        else:
            add(f"    coefficients {distortion.get('coefficients')}")
    else:
        add("    none reported — treat the lens as pinhole")
    add("")

    add("  SENSORS")
    for sensor in header.get("sensors", []):
        if not sensor.get("present"):
            add(f"    {sensor.get('stream', '?'):<16} ABSENT")
            continue
        add(f"    {sensor.get('stream', '?'):<16} {sensor.get('name', '?')}")
        add(f"    {'':<16} max {_num(sensor.get('max_rate_hz'))} Hz, "
            f"requested {sensor.get('requested_rate_hz')} Hz, "
            f"fifo {sensor.get('fifo_max_event_count')}")

    if warnings:
        add("")
        add("  WARNINGS")
        for warning in warnings:
            add(f"    - {warning}")

    add("=" * 72)
    return "\n".join(lines)


def _num(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, (int, float)):
        return f"{value:.4f}".rstrip("0").rstrip(".")
    return str(value)


# --- live stats line --------------------------------------------------------


class StatsPrinter:
    def __init__(self, receiver: Receiver, interval: float = 0.5):
        self.receiver = receiver
        self.interval = interval
        self._last = time.monotonic()
        self._last_frames = 0
        self._last_imu = 0
        self._last_bytes = 0

    def maybe_print(self) -> None:
        now = time.monotonic()
        elapsed = now - self._last
        if elapsed < self.interval:
            return

        stats = self.receiver.stats
        fps = (stats.frames - self._last_frames) / elapsed
        imu_hz = (stats.imu_samples - self._last_imu) / elapsed
        rate = (stats.payload_bytes - self._last_bytes) / elapsed

        self._last = now
        self._last_frames = stats.frames
        self._last_imu = stats.imu_samples
        self._last_bytes = stats.payload_bytes

        kb_per_frame = (stats.frame_bytes / stats.frames / 1024) if stats.frames else 0.0
        line = (
            f"\r{fps:6.1f} fps | {imu_hz:7.1f} IMU Hz | "
            f"{rate / 1024:8.1f} KB/s | {kb_per_frame:5.1f} KB/frame | "
            f"lat {stats.latency_ns / 1e6:6.1f} ms | "
            f"pkts {stats.packets:>8} | gps {stats.gps_fixes:>4} | "
            f"err {stats.protocol_errors:>3} | md! {stats.metadata_mismatches:>3}"
        )
        sys.stdout.write(line.ljust(130))
        sys.stdout.flush()


# --- entry point ------------------------------------------------------------


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="BLIND Sensor Bridge receiver")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9100)
    parser.add_argument("--wireless-secret", default=os.environ.get("WIRELESS_SHARED_SECRET"),
                         help="Required when connecting to a phone in wireless mode (see "
                              "WirelessConfig.kt); must match the value configured on the phone. "
                              "Leave unset for wired/adb-forward connections — that mode has no "
                              "handshake and setting this has no effect on it.")
    parser.add_argument("--replay", metavar="LOG.bin", help="replay a recorded log instead of connecting")
    parser.add_argument("--realtime", action="store_true", help="pace replay by device timestamps")
    parser.add_argument("--record", metavar="OUT.bin", help="tee the live stream to a file")
    parser.add_argument("--header-only", action="store_true", help="print the session header and exit")
    parser.add_argument("--verbose", action="store_true", help="log every packet")
    parser.add_argument("--no-stats", action="store_true", help="suppress the live stats line")
    args = parser.parse_args(argv)

    receiver = Receiver(verbose=args.verbose)
    printer = StatsPrinter(receiver)

    class _Done(Exception):
        pass

    def show_header(header: dict[str, Any]) -> None:
        print(format_session_header(header))
        if args.header_only:
            raise _Done

    receiver.on_session_header = show_header

    show_stats = not (args.no_stats or args.verbose or args.header_only)

    source: SocketSource | FileSource
    if args.replay:
        source = FileSource(args.replay, realtime=args.realtime)
        print(f"replaying {args.replay}" + (" (realtime)" if args.realtime else " (as fast as possible)"))
    else:
        source = SocketSource(args.host, args.port, shared_secret=args.wireless_secret)
        print(f"connecting to {args.host}:{args.port} "
              f"(run `adb forward tcp:{args.port} tcp:{args.port}` first)")

    try:
        with source as opened:
            receiver.run(
                opened,
                record_to=args.record,
                on_packet=printer.maybe_print if show_stats else None,
            )
    except _Done:
        return 0
    except ConnectionRefusedError:
        print(
            f"\nconnection refused on {args.host}:{args.port}.\n"
            "  - is the app capturing?\n"
            f"  - did you run `adb forward tcp:{args.port} tcp:{args.port}`?",
            file=sys.stderr,
        )
        return 1
    except FileNotFoundError as exc:
        print(f"\n{exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        pass
    finally:
        print()

    stats = receiver.stats
    duration = time.monotonic() - stats.started
    print(
        f"{stats.packets} packets, {stats.frames} frames, {stats.imu_samples} IMU samples, "
        f"{stats.payload_bytes / 1e6:.1f} MB in {duration:.1f}s "
        f"({stats.protocol_errors} protocol errors)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
