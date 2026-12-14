"""vision_source.py — the single seam every camera frame enters the orchestrator through.

WHY THIS EXISTS (PHONE_BRIDGE_INTEGRATION.md §"Critical: do not create a third vision path")

Two independent paths already carry vision into Python, and they behave differently — the
in-process `blind_vision` pybind11 module called from `process_video_frame()`, and the standalone
`BlindAssistant.exe` publishing UDP telemetry on :5558. That duplication is logged as AR-01, and
it is the reason the two paths disagree about face blurring (TRD debt #7).

The Android phone bridge is a *drop-in surrogate for the C++ vision rig*, not a third input. This
module is the abstraction all three route through, so:

  - exactly one source can be active at a time, and the system says loudly if that is violated;
  - every frame carries the timestamp it was captured at, not the moment Python saw it;
  - switching between webcam, standalone exe and phone is configuration, not a code change.

TIMESTAMPS ARE THE POINT. `Frame.capture_ns` is in the *device* clock domain and is never
re-stamped on arrival. IMU arrives ~1 ms old and camera frames ~100 ms old; anything that fuses
them by arrival order has head pose leading the visual scene by ~100 ms, which points spatial
audio at where the hazard was rather than where it is. See `frame_age_s()` and the
forward-prediction helper in `main.py`.
"""

from __future__ import annotations

import math
import os
import struct
import threading
import time
from collections import deque
from dataclasses import dataclass, field


# `time.monotonic_ns()` is Python's closest analogue to Android's `elapsedRealtimeNanos` — both
# count from an arbitrary origin and never jump backwards. Sources that supply a real device
# timestamp must pass it through untouched; only sources with no clock of their own (a local
# webcam) may stamp with this.
# VIDEO-01. Every `cv2.imencode(".jpg", frame)` in this file and in main.py omitted the
# quality parameter, so OpenCV's default of 95 applied — which is not the problem people assume,
# but the *absence of a stated number* is: nothing declared what the pipeline was targeting, so
# nobody could tell an intentional 95 from an accidental one, and there was no single place to
# raise it. Both are now named constants, settable per deployment.
#
# The real quality loss on the phone path is generational, not this: the phone encodes JPEG at
# quality 85, the orchestrator decodes it, the C++ engine draws on it and re-encodes. A second
# lossy pass over an already-lossy image is where visible blocking comes from, which is why
# VIDEO-03 raises the re-encode quality above the capture quality rather than matching it —
# re-encoding at the same number compounds the loss instead of preserving what arrived.
JPEG_QUALITY = int(os.environ.get("JPEG_QUALITY", "92"))

# VIDEO-02. Requested capture size for locally-attached cameras. 1280x720 was already requested
# here (deep-scan fix) but hardcoded; a monitoring station on a 4K panel wants to ask for more,
# and a thermally-limited laptop wants to ask for less. `set()` stays best-effort — the driver
# clamps to its nearest supported mode.
CAPTURE_WIDTH = int(os.environ.get("CAPTURE_WIDTH", "1280"))
CAPTURE_HEIGHT = int(os.environ.get("CAPTURE_HEIGHT", "720"))


def encode_jpeg(frame, quality: int = JPEG_QUALITY):
    """One place that turns a BGR array into JPEG bytes, at a stated quality.

    Returns None on failure rather than raising, matching every existing call site's handling:
    `WebcamSource.read()` returns None for the frame, and the capture loop treats that as "nothing
    ready yet" and moves on.

    The try/except is not defensive padding — `cv2.imencode` does NOT return `ok=False` for a
    malformed input, it raises `cv2.error` ("Assertion failed: !_img.empty()"). Confirmed by
    writing the `ok, buf = ...` version first and having tests/test_video_and_latency.py's
    `test_a_failed_encode_returns_none_rather_than_raising` fail against it. Without this the
    function's contract and its behaviour disagreed, and a single bad frame would propagate out
    of `read()` — recoverable in the capture loop, which catches broadly, but only by accident.
    """
    import cv2
    try:
        ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
    except cv2.error as e:
        print(f"[VisionSource] JPEG encode failed: {e}")
        return None
    return buf.tobytes() if ok else None


def now_ns() -> int:
    return time.monotonic_ns()


class DeviceClock:
    """Translates a phone's `elapsedRealtimeNanos` into this host's monotonic clock.

    BUG-49. Without this, `Frame.age_s()` was subtracting two unrelated epochs — the phone's time
    since *its* boot from the laptop's time since *its* boot. The result is not merely imprecise,
    it is meaningless: whichever machine booted first produces the larger number, so the age came
    out either hugely negative (clamped to 0.0, disabling the forward prediction that
    PHONE_BRIDGE_INTEGRATION.md calls the single highest-impact change) or hours large (making
    every track extrapolate to infinity). It never happened to be right, and it never said so.

    The estimator is the one `receiver.py` already uses for its `lat` column: track the smallest
    `host - device` difference ever seen, and treat that packet as the one that queued for zero
    time. Every packet's age is then measured against it. This is a *relative* figure — it cannot
    see a delay common to every packet, which is why LATENCY.md insists the ~105 ms glass-to-glass
    number comes from `tools/latency.py` and not from here. What it does give is the thing the
    forward predictor needs: how much older this frame is than the freshest one the link can
    deliver.

    Monotonic: the offset only ever ratchets downward, so a burst of queueing cannot inflate the
    baseline and quietly report every subsequent frame as fresh.

    ONE CLOCK FOR ALL STREAMS, DELIBERATELY. Every packet type feeds the same estimator, so the
    baseline is set by the freshest stream on the link — IMU, which arrives within a few
    milliseconds of its sample. A frame's age is then its lag *beyond that baseline*, which is the
    quantity forward prediction actually wants: how stale the picture is relative to the best
    available estimate of now. Measured on a live link this reads 84 ms median / 104 ms p99, which
    is what LATENCY.md's "IMU is two orders of magnitude fresher than video" looks like as a number.

    Giving frames their own DeviceClock would look tidier and would break this: the baseline would
    be set by the fastest *frame*, every frame would measure ~0 ms old, and `forward_predict()`
    would quietly become a no-op — the exact failure BUG-49 already caused once by a different
    route, and one that reports hazards further away than they are.
    """

    def __init__(self):
        self._min_offset_ns: int | None = None
        self.samples = 0

    def observe(self, device_ns: int, host_ns: int | None = None) -> None:
        if device_ns <= 0:
            return
        host = now_ns() if host_ns is None else host_ns
        offset = host - device_ns
        if self._min_offset_ns is None or offset < self._min_offset_ns:
            self._min_offset_ns = offset
        self.samples += 1

    @property
    def offset_ns(self) -> int:
        """Device-to-host offset, or 0 while unknown.

        Zero is the honest default rather than a guess: with no observation, a Frame falls back to
        treating its device stamp as host-domain, which is exactly what a directly-attached camera
        does and is the only behaviour that cannot invent an age.
        """
        return self._min_offset_ns or 0

    @property
    def is_estimated(self) -> bool:
        return self._min_offset_ns is not None

    def to_host_ns(self, device_ns: int) -> int:
        return device_ns + self.offset_ns


def quaternion_yaw_deg(q) -> float:
    """Yaw in degrees around world Z from normalized `(w, x, y, z)`, resilient to tilt/gimbal."""
    w, x, y, z = q
    norm = math.sqrt(w * w + x * x + y * y + z * z)
    if norm <= 1e-8:
        return 0.0
    w, x, y, z = w / norm, x / norm, y / norm, z / norm
    # Project device forward (+Y / optical axis in Android portrait, rotated stably on horizontal XY)
    # Using full quaternion yaw invariant when pitch ~ +/- 90 deg
    siny_cosp = 2.0 * (w * z + x * y)
    cosy_cosp = 1.0 - 2.0 * (y * y + z * z)
    return math.degrees(math.atan2(siny_cosp, cosy_cosp))


def slerp(q0, q1, t: float):
    """Spherical linear interpolation between two `(w, x, y, z)` quaternions.

    Used to reconstruct head pose at a frame's capture instant. Linear interpolation would be
    cheaper and is wrong in the direction that matters: it cuts the chord rather than following the
    arc, so it under-rotates most during a fast head turn — precisely when the correction is
    largest and an error puts the cue on the wrong side of the user.
    """
    t = min(1.0, max(0.0, t))
    dot = sum(a * b for a, b in zip(q0, q1))
    if dot < 0.0:                       # take the shorter arc
        q1 = tuple(-c for c in q1)
        dot = -dot
    if dot > 0.9995:                    # nearly parallel: lerp is numerically safer here
        out = tuple(a + (b - a) * t for a, b in zip(q0, q1))
    else:
        theta = math.acos(max(-1.0, min(1.0, dot)))
        sin_theta = math.sin(theta)
        s0 = math.sin((1.0 - t) * theta) / sin_theta
        s1 = math.sin(t * theta) / sin_theta
        out = tuple(a * s0 + b * s1 for a, b in zip(q0, q1))
    norm = math.sqrt(sum(c * c for c in out)) or 1.0
    return tuple(c / norm for c in out)


@dataclass
class CameraIntrinsics:
    """Real camera intrinsics, required before any distance estimate is allowed.

    Monocular depth is `assumed_height x fx / pixel_height`. With a guessed fx every distance —
    and therefore every TTC — is wrong in a way that still looks plausible, which is worse than
    refusing to answer. `derived` is carried through from the phone's session header: it means
    the intrinsics were computed from focal length and sensor size rather than read from
    LENS_INTRINSIC_CALIBRATION, and the dashboard is expected to surface it.
    """

    fx: float
    fy: float
    cx: float
    cy: float
    width: int
    height: int
    derived: bool = False
    distortion: tuple = ()
    source: str = "unknown"

    def rescaled_to(self, width: int, height: int) -> "CameraIntrinsics":
        """Rescale to a different output resolution.

        The active sensor array and the configured output resolution usually differ. Intrinsics
        are expressed in pixels, so using array-resolution fx against an output-resolution
        bounding box is a silent scale error on every distance.
        """
        if self.width <= 0 or self.height <= 0:
            return self
        sx = width / float(self.width)
        sy = height / float(self.height)
        return CameraIntrinsics(
            fx=self.fx * sx, fy=self.fy * sy,
            cx=self.cx * sx, cy=self.cy * sy,
            width=width, height=height,
            derived=self.derived, distortion=self.distortion,
            source=f"{self.source} (rescaled {self.width}x{self.height}->{width}x{height})",
        )


@dataclass
class Frame:
    """One camera frame plus the metadata every downstream consumer needs.

    `jpeg` is the encoded payload the existing pipeline already expects, so a Frame drops into
    `process_video_frame(data)` unchanged.
    """

    jpeg: bytes
    capture_ns: int                       # device clock domain — NEVER re-stamped on arrival
    sequence: int = 0
    intrinsics: CameraIntrinsics | None = None
    rotation_quaternion: tuple | None = None   # (w, x, y, z) head pose at capture time
    source: str = "unknown"
    extra: dict = field(default_factory=dict)

    # BUG-49. `capture_ns` is in the *device's* epoch and stays that way — it is what IMU samples,
    # frame metadata and the ring buffer are keyed on, and re-stamping it is the one thing the
    # bridge spec forbids outright. Ages therefore cannot be taken against it directly; this is
    # the device-to-host translation `DeviceClock` estimates, carried alongside as metadata so
    # the raw stamp survives untouched. 0 means "same domain", which is true of a local webcam.
    clock_offset_ns: int = 0

    def host_capture_ns(self) -> int:
        """`capture_ns` expressed in this host's monotonic clock. For age arithmetic only —
        anything that pairs a frame with a sensor sample must use `capture_ns` itself."""
        return self.capture_ns + self.clock_offset_ns

    def age_s(self, reference_ns: int | None = None) -> float:
        """How old this frame is, in seconds. This is not a diagnostic — it is an input.

        Measured end-to-end latency on the phone bridge is ~102–109 ms median and 130–160 ms at
        p99. At 1.4 m/s that is 14–22 cm of travel, always in the dangerous direction: an
        un-aged detection reports obstacles further away than they are.

        What this returns for a network source is a *relative* age, measured against the freshest
        packet the link has ever delivered (see `DeviceClock`). LATENCY.md is emphatic that the
        real glass-to-glass figure comes from `tools/latency.py` and that quoting one where the
        other is meant is the easiest mistake to make here.
        """
        ref = now_ns() if reference_ns is None else reference_ns
        return max(0.0, (ref - self.host_capture_ns()) / 1e9)


class VisionSource:
    """Base class. A source yields Frames and knows its own intrinsics."""

    name = "base"

    def start(self) -> None: ...

    def stop(self) -> None: ...

    def read(self) -> Frame | None:
        """Newest available frame, or None. Must never block."""
        raise NotImplementedError

    @property
    def intrinsics(self) -> CameraIntrinsics | None:
        return None

    @property
    def is_available(self) -> bool:
        return False


class WebcamSource(VisionSource):
    """Local camera via OpenCV. The fallback the orchestrator degrades to.

    Has no clock of its own, so it stamps with `now_ns()` at grab time. That is honest for a
    directly-attached camera — capture and receipt are the same instant to within a millisecond —
    and it is exactly what a network source must NOT do.

    Intrinsics are unknown unless a `calibration.npz` exists (written by `calibrate_camera.py`),
    and unknown intrinsics mean the distance path stays disabled rather than guessing.
    """

    name = "webcam"

    def __init__(self, device_index: int = 0, calibration_path: str | None = None):
        self.device_index = device_index
        self._capture = None
        self._sequence = 0
        self._intrinsics = self._load_calibration(calibration_path)

    @staticmethod
    def _load_calibration(path: str | None) -> CameraIntrinsics | None:
        import numpy as np
        path = path or os.path.join(os.path.dirname(os.path.abspath(__file__)), "calibration.npz")
        if not os.path.exists(path):
            return None
        try:
            data = np.load(path)
            m = data["camera_matrix"]
            return CameraIntrinsics(
                fx=float(m[0, 0]), fy=float(m[1, 1]),
                cx=float(m[0, 2]), cy=float(m[1, 2]),
                width=int(data["width"]) if "width" in data else 0,
                height=int(data["height"]) if "height" in data else 0,
                distortion=tuple(data["dist_coeffs"].ravel().tolist())
                if "dist_coeffs" in data else (),
                source="calibration.npz",
            )
        except Exception as e:
            print(f"[VisionSource] calibration.npz unreadable ({e}); distance path stays disabled.")
            return None

    def start(self) -> None:
        import cv2
        # P2-1: CAP_ANY, not CAP_DSHOW. DSHOW compiles on Linux and then silently fails to open
        # a camera, which is the whole ARM-port hazard in one line.
        self._capture = cv2.VideoCapture(self.device_index, cv2.CAP_ANY)
        if not self._capture.isOpened():
            print(f"[VisionSource] Webcam {self.device_index} would not open.")
            self._capture = None
            return
        # Deep-scan fix: nothing here ever requested a capture resolution, so the camera driver's
        # own default applied — commonly a conservative 640x480 rather than whatever the hardware
        # actually supports, which is a real, direct cause of "the video looks low quality" on the
        # dashboard: the CSS displays it at `width/height: 100%`, which stretches whatever
        # resolution arrives to fill a much larger panel. `set()` is best-effort — the driver
        # clamps to its nearest supported mode, so this is safe to request even on a camera that
        # cannot deliver 720p; it will simply keep its own maximum instead.
        self._capture.set(cv2.CAP_PROP_FRAME_WIDTH, CAPTURE_WIDTH)
        self._capture.set(cv2.CAP_PROP_FRAME_HEIGHT, CAPTURE_HEIGHT)
        # VIDEO-04. MJPG, not the driver's default. On Windows/DirectShow and on most UVC cameras
        # the default negotiated format is raw YUY2, whose USB 2.0 bandwidth ceiling forces the
        # driver to silently fall back to a lower resolution or frame rate than the one just
        # requested above — the request "succeeds", `get()` reports the number back, and the
        # camera delivers 640x480 anyway. MJPG is compressed on the sensor board, so 720p30 fits
        # the same bus. Requested before the size so the size request is negotiated against it.
        try:
            self._capture.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
            self._capture.set(cv2.CAP_PROP_FRAME_WIDTH, CAPTURE_WIDTH)
            self._capture.set(cv2.CAP_PROP_FRAME_HEIGHT, CAPTURE_HEIGHT)
        except Exception as e:
            print(f"[VisionSource] MJPG negotiation unavailable ({type(e).__name__}); "
                  f"continuing with the driver's default format.")
        # LATENCY-01. A capture buffer queue is pure added age: OpenCV hands back the OLDEST
        # buffered frame, so a depth-4 queue at 30 fps means every frame this pipeline reasons
        # about is up to 132 ms older than the scene in front of the user, with no way to tell
        # from inside. Depth 1 makes read() return the newest frame. Unsupported on some
        # backends, where it is a documented no-op rather than an error.
        try:
            self._capture.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        except Exception:
            pass
        actual_w = self._capture.get(cv2.CAP_PROP_FRAME_WIDTH)
        actual_h = self._capture.get(cv2.CAP_PROP_FRAME_HEIGHT)
        print(f"[VisionSource] Webcam {self.device_index} opened at {actual_w:.0f}x{actual_h:.0f} "
              f"(requested {CAPTURE_WIDTH}x{CAPTURE_HEIGHT}; the camera may have clamped to its "
              f"own maximum). JPEG quality {JPEG_QUALITY}.")

    def stop(self) -> None:
        if self._capture is not None:
            self._capture.release()
            self._capture = None

    def read(self) -> Frame | None:
        import cv2
        if self._capture is None:
            return None
        ok, frame = self._capture.read()
        if not ok:
            return None
        stamp = now_ns()
        jpeg = encode_jpeg(frame)          # VIDEO-01: stated quality, not OpenCV's default
        if jpeg is None:
            return None
        self._sequence += 1
        return Frame(jpeg=jpeg, capture_ns=stamp, sequence=self._sequence,
                     intrinsics=self._intrinsics, source=self.name)

    @property
    def intrinsics(self) -> CameraIntrinsics | None:
        return self._intrinsics

    @property
    def is_available(self) -> bool:
        return self._capture is not None


class StandaloneExeSource(VisionSource):
    """The existing `BlindAssistant.exe` path (UDP :5558).

    Registered here so it is visible to the mutual-exclusion check rather than being a hidden
    second input. The exe pushes rather than being polled, so `read()` returns whatever the UDP
    handler last deposited via `submit()`.
    """

    name = "standalone_exe"

    # The exe broadcasts telemetry every 5 s, so silence for twice that is the earliest point at
    # which "it has stopped" is a safer conclusion than "the next packet is late".
    LIVENESS_NS = 10_000_000_000

    def __init__(self):
        self._latest: Frame | None = None
        self._lock = threading.Lock()
        self.last_telemetry_ns = 0

    def submit(self, jpeg: bytes, capture_ns: int | None = None) -> None:
        with self._lock:
            self._latest = Frame(jpeg=jpeg, capture_ns=capture_ns or now_ns(),
                                 source=self.name)

    def mark_active(self) -> None:
        """Record that `BlindAssistant.exe` is publishing on UDP :5558.

        BUG-54. `is_available` used to mean "a frame is sitting in `_latest`", and nothing ever
        called `submit()` — the exe publishes scene *telemetry* on :5558, not JPEGs, so there was
        never a frame to deposit. This source therefore reported itself dead at all times, and
        `check_exclusive()` — whose entire purpose is to catch the exe running alongside another
        source (AR-01) — could not detect the one configuration it was written for. Liveness is
        what the check actually needs, and the telemetry stream is the evidence for it.
        """
        self.last_telemetry_ns = now_ns()

    def read(self) -> Frame | None:
        with self._lock:
            frame, self._latest = self._latest, None
            return frame

    @property
    def is_available(self) -> bool:
        if self._latest is not None:
            return True
        if not self.last_telemetry_ns:
            return False
        return (now_ns() - self.last_telemetry_ns) < self.LIVENESS_NS


class PhoneBridgeSource(VisionSource):
    """Android phone over the bridge process's ZMQ PUB socket (:5560).

    The receiver runs as a SEPARATE PROCESS (`bridges/phone_bridge_process.py`) and republishes;
    it is deliberately not imported. The reason is backpressure coupling: the phone sheds camera
    frames when its outbound queue fills, so an in-process receiver would let a slow vision engine
    throttle *capture* — making frame rate silently governed by inference speed. Two failure
    domains that must not touch. (bridge INTEGRATION.md, "Shape of the integration".)

    Frames use CONFLATE (a stale frame is worthless, always take the newest). Trajectory streams —
    IMU, GPS, barometer, audio — must NOT be conflated; gaps corrupt them, so they carry a bounded
    high-water mark and a drop counter instead.

    WIRE FORMAT. The bridge repo's PROTOCOL.md is authoritative. The ZMQ lane re-frames each packet
    *unchanged*: what arrives on a topic is literally the 13-byte protocol header (`<BQI`: u8 type,
    u64 timestamp_ns, u32 payload_length) followed by that packet's payload. Nothing is re-encoded,
    so a decoder written against PROTOCOL.md works on either lane and the ZMQ hop cannot introduce
    a format of its own that then has to be kept in sync. The one addition is a third message part
    on `frame`, carrying the type-7 metadata JSON the bridge already paired *by timestamp* — empty
    when the pairing did not hold.
    """

    name = "phone_bridge"

    TOPICS = ("frame", "imu", "gps", "baro", "audio", "devstate", "header", "framemeta")
    HWM_TRAJECTORY = 1000
    HWM_FRAMES = int(os.environ.get("PHONE_FRAME_HWM", "1"))

    # PROTOCOL.md "Framing" — little-endian, no padding, no alignment.
    PACKET_HEADER = struct.Struct("<BQI")
    PACKET_HEADER_SIZE = 13

    # PROTOCOL.md "Packet types".
    TYPE_FRAME, TYPE_IMU, TYPE_GPS, TYPE_BARO = 0, 1, 2, 3
    TYPE_AUDIO, TYPE_DEVSTATE, TYPE_HEADER, TYPE_FRAMEMETA = 4, 5, 6, 7

    # PROTOCOL.md "Type 1 — IMU batch".
    SENSOR_GYRO, SENSOR_ACCEL, SENSOR_ROTATION_VECTOR = 0, 1, 2
    _IMU_XYZ = struct.Struct("<BQfff")     # 21 bytes
    _IMU_W = struct.Struct("<f")           # +4 for the rotation vector
    _GPS = struct.Struct("<dddfff")        # 36 bytes
    _BARO = struct.Struct("<f")
    _DEVICE_STATE = struct.Struct("<BBf")  # 6 bytes

    # PROTOCOL.md "Type 5" / INTEGRATION.md "Treat silence as a fault".
    STALL_NS = 200_000_000

    def __init__(self, endpoint: str = "tcp://127.0.0.1:5560",
                 topics: tuple = TOPICS):
        self.endpoint = endpoint
        self.topics = topics
        self._ctx = None
        self._frame_sock = None
        self._stream_sock = None
        self._intrinsics: CameraIntrinsics | None = None
        self._session_uuid: str | None = None
        self._sequence = 0
        self.drop_counter = 0

        # GYRO-01: observability counters for the gyroscope lane.
        #
        # These exist because "the gyro is being sent" was an assumption nobody could check.
        # Reading the source proves only that transmission is INTENDED; these counters are what
        # make it possible to state, from a running system, whether it actually arrives.
        #
        # Cost is deliberately O(1) per sample with no allocation and no logging: an int
        # increment and three float stores on a lane that runs at up to 200 Hz. Anything heavier
        # here — a log line, a list append, a timestamp formatted for humans — would be
        # instrumentation that changes the thing it measures.
        self.gyro_samples = 0            # gyro samples decoded out of IMU batches
        self.gyro_batches = 0            # IMU batches that contained at least one gyro sample
        self.imu_parse_failures = 0      # batches that could not be decoded at all
        self._gyro_last_device_ns = 0    # phone clock, from the sample itself
        self._gyro_last_host_ns = 0      # this host's clock, at ingest
        self._gyro_last_xyz = (0.0, 0.0, 0.0)
        self._gyro_rate_hz = 0.0         # EWMA, updated per batch not per sample
        self._gyro_rate_window_ns = 0
        self._gyro_rate_window_count = 0
        self.last_packet_ns = 0

        # Device clock -> host clock. Without this every frame age is nonsense; see DeviceClock.
        self.clock = DeviceClock()

        # MOTION-01: accelerometer samples awaiting a drain_accel_samples() call.
        self._accel_pending: list = []

        # Newest value per non-frame stream, kept for the consumers in main.py. Each retains the
        # DEVICE timestamp it arrived with so a consumer can tell how old it is.
        self.device_state: dict | None = None
        self.last_gps: dict | None = None
        self.last_baro: dict | None = None
        self.header_warnings: list = []
        self.header_replays = 0
        self._header_fingerprint = None
        self.clock_ok: bool | None = None
        self.metadata_unpaired = 0

        # Rotation-vector history for head-pose correction. Samsung's fused rotation vector has
        # 30-65 ms dropouts (INTEGRATION.md), so consumers interpolate rather than assume cadence.
        self._rotation_history: deque = deque(maxlen=256)
        self._audio_packets = 0

    # -- lifecycle ---------------------------------------------------------------------------

    def start(self) -> None:
        import zmq
        self._ctx = zmq.Context.instance()

        # Frames: keep only the newest — a frame we are 300 ms behind on is not worth decoding.
        #
        # BUG-50: this used ZMQ_CONFLATE, which does exactly that in one socket option and is the
        # obvious choice. It is also silently incompatible with multipart messages: a CONFLATE
        # socket drops every multipart message it receives, and topic-plus-payload is multipart, so
        # the frame lane delivered NOTHING while every other stream worked and the drop counters
        # all read zero. Found by running a real bridge process against a recorded session; no unit
        # test can see it, because the fault is in libzmq's queueing rather than in either decoder.
        # Draining to the newest by hand costs one loop and keeps the faithful re-framing.
        self._frame_sock = self._ctx.socket(zmq.SUB)
        self._frame_sock.setsockopt(zmq.RCVHWM, self.HWM_FRAMES)
        self._frame_sock.setsockopt(zmq.SUBSCRIBE, b"frame")
        self._frame_sock.connect(self.endpoint)

        # Everything else: bounded queue, never conflated — these are trajectories.
        self._stream_sock = self._ctx.socket(zmq.SUB)
        self._stream_sock.setsockopt(zmq.RCVHWM, self.HWM_TRAJECTORY)
        for topic in self.topics:
            if topic != "frame":
                self._stream_sock.setsockopt(zmq.SUBSCRIBE, topic.encode())
        self._stream_sock.connect(self.endpoint)

        print(f"[VisionSource] Phone bridge subscribed on {self.endpoint} "
              f"(topics: {', '.join(self.topics)}).")

    def stop(self) -> None:
        for sock in (self._frame_sock, self._stream_sock):
            if sock is not None:
                sock.close()
        self._frame_sock = self._stream_sock = None

    # -- framing -----------------------------------------------------------------------------

    @classmethod
    def unpack_packet(cls, blob: bytes) -> tuple:
        """Split one re-framed packet into `(type, timestamp_ns, payload)`.

        Raises ValueError rather than returning a partial read: a packet whose length prefix
        disagrees with its payload means the lane is desynchronised, and decoding the bytes that
        happen to be present would turn framing noise into sensor readings.
        """
        if len(blob) < cls.PACKET_HEADER_SIZE:
            raise ValueError(f"packet is {len(blob)} bytes, shorter than the 13-byte header")
        ptype, timestamp_ns, length = cls.PACKET_HEADER.unpack_from(blob, 0)
        payload = blob[cls.PACKET_HEADER_SIZE:cls.PACKET_HEADER_SIZE + length]
        if len(payload) != length:
            raise ValueError(f"type {ptype} declares {length} payload bytes, got {len(payload)}")
        return ptype, timestamp_ns, payload

    # -- frame lane --------------------------------------------------------------------------

    def read(self) -> Frame | None:
        """Newest available frame, or None. Never blocks.

        Drains the queue and decodes only the last message: everything behind it is already stale,
        and decoding a backlog would spend inference time on the past while the present queues up
        behind it. Skipped frames are counted, not hidden — a rising `drops` next to a healthy
        publisher count is how a too-slow consumer shows itself.
        """
        import zmq
        if self._frame_sock is None:
            return None

        newest = None
        while True:
            try:
                parts = self._frame_sock.recv_multipart(flags=zmq.NOBLOCK)
            except zmq.Again:
                break
            except Exception as e:
                print(f"[VisionSource] Phone frame recv failed: {type(e).__name__}: {e}")
                break
            self.last_packet_ns = now_ns()

            # BUG-52: ZMQ SUB subscriptions are PREFIX matches, and "framemeta" starts with
            # "frame". Subscribing the frame lane to b"frame" therefore also delivers every
            # type-7 metadata packet, and because the drain below keeps the *last* message, a
            # metadata packet arriving after a frame silently displaced that frame — the image was
            # discarded and `read()` returned None. Exact-match the topic; the prefix semantics are
            # libzmq's and are not going to change.
            if not parts or parts[0] != b"frame":
                continue
            if newest is not None:
                self.drop_counter += 1      # superseded before we ever decoded it
            newest = parts

        if newest is None:
            return None
        if len(newest) < 2:
            self.drop_counter += 1
            return None
        metadata_blob = newest[2] if len(newest) > 2 else b""
        return self._decode_frame(newest[1], metadata_blob)

    def _decode_frame(self, blob: bytes, metadata_blob: bytes = b"") -> "Frame | None":
        """PROTOCOL.md type 0 (camera frame) + type 7 (frame metadata).

        Refuses to fabricate a capture timestamp. A frame whose device timestamp we cannot read is
        unusable for fusion, and stamping it on arrival would reintroduce exactly the network
        jitter the timestamp exists to exclude.
        """
        import json
        try:
            ptype, capture_ns, payload = self.unpack_packet(blob)
        except ValueError as e:
            self.drop_counter += 1
            print(f"[VisionSource] Phone frame framing error: {e}")
            return None

        if ptype != self.TYPE_FRAME:
            self.drop_counter += 1
            print(f"[VisionSource] Phone frame lane carried packet type {ptype}, expected 0.")
            return None
        if not payload or capture_ns <= 0:
            self.drop_counter += 1
            return None

        self.clock.observe(capture_ns)

        meta = {}
        if metadata_blob:
            try:
                meta = json.loads(metadata_blob.decode("utf-8"))
            except (ValueError, UnicodeDecodeError) as e:
                # Metadata is optional; a frame with no exposure/ISO is still usable. Wrong
                # metadata bound to an image would not be, which is why this never guesses.
                print(f"[VisionSource] Phone frame metadata unreadable ({e}); treating as absent.")
                meta = {}
        else:
            self.metadata_unpaired += 1

        # PROTOCOL.md: format is JPEG, or raw tightly-packed I420 when configured. The pipeline
        # downstream expects an encoded frame, so raw mode is converted here rather than handed on
        # as bytes every consumer would have to know the layout of.
        fmt = str(meta.get("format", "jpeg")).lower()
        if fmt in ("i420", "yuv420", "yuv_420_888", "raw"):
            converted = self._i420_to_jpeg(payload, meta)
            if converted is None:
                return None
            payload = converted

        self._sequence += 1
        number = meta.get("frame_number")
        return Frame(
            jpeg=payload,
            capture_ns=capture_ns,
            clock_offset_ns=self.clock.offset_ns,
            sequence=int(number) if number is not None else self._sequence,
            intrinsics=self._intrinsics,
            rotation_quaternion=self.rotation_at(capture_ns),
            source=self.name,
            extra=meta,
        )

    def _i420_to_jpeg(self, payload: bytes, meta: dict) -> "bytes | None":
        """PROTOCOL.md "Type 0": tightly packed I420 — full Y plane, then U, then V, no row padding.

        The exact-length check matters. Android delivers `YUV_420_888` with arbitrary row and pixel
        strides and the app repacks it; if a repack were ever short, reshaping to the declared size
        yields a sheared image that still looks like a photograph and detects like nonsense.
        """
        width, height = meta.get("width"), meta.get("height")
        if not width or not height:
            print("[VisionSource] Raw frame carries no dimensions; type-7 metadata is required in "
                  "I420 mode. Dropping.")
            self.drop_counter += 1
            return None
        expected = int(width) * int(height) * 3 // 2
        if len(payload) != expected:
            print(f"[VisionSource] I420 frame is {len(payload)} bytes, expected {expected} for "
                  f"{width}x{height}. Dropping rather than reshaping a short buffer.")
            self.drop_counter += 1
            return None
        try:
            import cv2
            import numpy as np
            plane = np.frombuffer(payload, dtype=np.uint8).reshape(
                int(height) * 3 // 2, int(width))
            bgr = cv2.cvtColor(plane, cv2.COLOR_YUV2BGR_I420)
            # VIDEO-05. This is the ONE path in the system carrying pixels that have never been
            # through a lossy codec — the phone sent raw I420 precisely to avoid that. Encoding it
            # at OpenCV's unstated default threw away that advantage silently. Encoded at
            # JPEG_QUALITY like everything else, but now visibly so.
            return encode_jpeg(bgr)
        except Exception as e:
            print(f"[VisionSource] I420 conversion failed: {type(e).__name__}: {e}")
            self.drop_counter += 1
            return None

    # -- trajectory lane ---------------------------------------------------------------------

    def poll_streams(self, budget: int = 64) -> int:
        """Drain up to `budget` non-frame packets into the retained state. Never blocks.

        Bounded on purpose: this runs inside the orchestrator's loop, and an unbounded drain of a
        backed-up queue would hand the frame path a stall of exactly the kind the separate bridge
        process exists to prevent.
        """
        import zmq
        if self._stream_sock is None:
            return 0
        handled = 0
        for _ in range(budget):
            try:
                parts = self._stream_sock.recv_multipart(flags=zmq.NOBLOCK)
            except zmq.Again:
                break
            except Exception as e:
                print(f"[VisionSource] Phone stream recv failed: {type(e).__name__}: {e}")
                break
            if len(parts) < 2:
                continue
            self.last_packet_ns = now_ns()
            try:
                self.ingest_packet(parts[1])
                handled += 1
            except ValueError as e:
                self.drop_counter += 1
                print(f"[VisionSource] Phone stream framing error: {e}")
        return handled

    def ingest_packet(self, blob: bytes) -> None:
        """Route one re-framed packet to its decoder.

        The single entry point for the non-frame lane, so live streaming and `.bin` replay share
        exactly one code path — which is the property that makes replay a trustworthy substitute
        for re-walking a corridor.
        """
        import json
        ptype, timestamp_ns, payload = self.unpack_packet(blob)
        if ptype != self.TYPE_HEADER:
            # The session header carries the connect instant rather than a sample time; letting it
            # into the clock estimate would drag the offset by the whole connection setup.
            self.clock.observe(timestamp_ns)

        if ptype == self.TYPE_IMU:
            # GYRO-01: count a batch that fails to decode rather than letting it vanish. A rising
            # parse-failure count with a healthy packet count is the signature of a wire-format
            # mismatch between the phone build and this one, which otherwise looks identical to
            # "the sensor is not sending".
            try:
                _samples = self.decode_imu_batch(payload)
            except Exception:
                self.imu_parse_failures += 1
                return
            _gyro_before = self.gyro_samples
            self.ingest_imu(_samples)
            if self.gyro_samples > _gyro_before:
                self.gyro_batches += 1
                self._note_gyro_rate(self.gyro_samples - _gyro_before)
        elif ptype == self.TYPE_GPS:
            self.ingest_gps(self.decode_gps(payload, timestamp_ns))
        elif ptype == self.TYPE_BARO:
            self.last_baro = {"pressure_hpa": self.decode_barometer(payload),
                              "timestamp_ns": timestamp_ns}
        elif ptype == self.TYPE_AUDIO:
            self.ingest_audio(payload, timestamp_ns)
        elif ptype == self.TYPE_DEVSTATE:
            self.ingest_device_state(self.decode_device_state(payload, timestamp_ns))
        elif ptype == self.TYPE_HEADER:
            self.ingest_header(json.loads(payload.decode("utf-8")))
        elif ptype == self.TYPE_FRAMEMETA:
            pass    # Paired to its frame by the bridge process, by timestamp. Nothing to do here.
        else:
            raise ValueError(f"unknown packet type {ptype}")

    # -- payload decoders (PROTOCOL.md) ---------------------------------------------------------

    @classmethod
    def decode_imu_batch(cls, payload: bytes) -> list:
        """PROTOCOL.md "Type 1". Each sample carries its OWN timestamp; the batch header's stamp is
        when the batch was framed and is not the one to use."""
        if len(payload) < 2:
            raise ValueError("IMU batch shorter than its sample count")
        (count,) = struct.unpack_from("<H", payload, 0)
        offset, samples = 2, []
        for index in range(count):
            if offset + cls._IMU_XYZ.size > len(payload):
                raise ValueError(f"IMU batch truncated at sample {index} of {count}")
            sensor_id, ts, x, y, z = cls._IMU_XYZ.unpack_from(payload, offset)
            offset += cls._IMU_XYZ.size
            w = None
            if sensor_id == cls.SENSOR_ROTATION_VECTOR:
                if offset + cls._IMU_W.size > len(payload):
                    raise ValueError(f"rotation vector sample {index} missing its w component")
                (w,) = cls._IMU_W.unpack_from(payload, offset)
                offset += cls._IMU_W.size
            samples.append({"sensor_id": sensor_id, "timestamp_ns": ts,
                            "x": x, "y": y, "z": z, "w": w})
        return samples

    @classmethod
    def decode_gps(cls, payload: bytes, timestamp_ns: int) -> dict:
        """PROTOCOL.md "Type 2". 36 bytes. Absent components are NaN, never zero — a receiver has
        to be able to tell "no bearing reported" from "heading due north"."""
        if len(payload) < cls._GPS.size:
            raise ValueError(f"GPS payload is {len(payload)} bytes, expected {cls._GPS.size}")
        lat, lon, alt, accuracy, bearing, speed = cls._GPS.unpack_from(payload, 0)
        return {"timestamp_ns": timestamp_ns, "latitude": lat, "longitude": lon,
                "altitude_m": alt, "accuracy_m": accuracy,
                "bearing_deg": bearing, "speed_mps": speed}

    @classmethod
    def decode_barometer(cls, payload: bytes) -> float:
        if len(payload) < cls._BARO.size:
            raise ValueError("barometer payload too short")
        return cls._BARO.unpack_from(payload, 0)[0]

    @classmethod
    def decode_device_state(cls, payload: bytes, timestamp_ns: int) -> dict:
        """PROTOCOL.md "Type 5". Also the heartbeat — emitted at least every 5 s."""
        if len(payload) < cls._DEVICE_STATE.size:
            raise ValueError(f"device state payload is {len(payload)} bytes, "
                             f"expected {cls._DEVICE_STATE.size}")
        battery, thermal, temp = cls._DEVICE_STATE.unpack_from(payload, 0)
        return {"timestamp_ns": timestamp_ns, "battery_pct": battery,
                "thermal_status": thermal, "cpu_temp_c": temp}

    # -- stream consumers -------------------------------------------------------------------------

    def ingest_imu(self, samples) -> None:
        """Retain rotation-vector samples for head-pose correction, and accelerometer samples for
        motion-state sensing.

        MOTION-01. The docstring this replaces said accel and gyro "belong to
        `bridges/imu_bridge.py`'s dead-reckoning path" — but that bridge reads its own serial
        MPU6050 and emits a mock random walk when there isn't one; it has never seen a single
        sample from this stream. So the phone's 200 Hz accelerometer was decoded correctly by
        `decode_imu_batch` and then dropped on this line, and the two consumers that needed it
        (`motion_state.ActivityClassifier`, and Rust's Feature 111 energy manager, which parses a
        `variance` field nothing has ever sent) both went without.

        Accel is drained by the caller rather than accumulated indefinitely — see
        `drain_accel_samples`. The rotation history stays a bounded deque because head pose is
        looked up by timestamp and needs the past kept; accel is consumed once and discarded.
        """
        for sample in samples:
            sid = sample["sensor_id"]
            if sid == self.SENSOR_ROTATION_VECTOR and sample["w"] is not None:
                self._rotation_history.append(
                    (sample["timestamp_ns"],
                     (sample["w"], sample["x"], sample["y"], sample["z"])))
            elif sid == self.SENSOR_GYRO:
                # GYRO-01. Retained for OBSERVABILITY ONLY.
                #
                # Nothing in navigation, safety, TTC or threat evaluation reads this, and this
                # branch does not change that — it exists so the question "is the gyro actually
                # arriving?" has an answer that is not a guess. Before it, gyro samples were
                # decoded correctly by `decode_imu_batch` and then fell through this if/elif
                # chain and were discarded, exactly as the accelerometer was before MOTION-01
                # rescued it (see this method's docstring, and motion_state.py's).
                #
                # If gyro is ever wanted for navigation — rate-of-turn gating, or de-rotating the
                # optical flow between frames — this is where the history would be kept. It is
                # deliberately NOT kept now: an unused 200 Hz history is memory pressure in
                # exchange for nothing.
                self.gyro_samples += 1
                self._gyro_last_device_ns = sample["timestamp_ns"]
                self._gyro_last_host_ns = now_ns()
                self._gyro_last_xyz = (sample["x"], sample["y"], sample["z"])
            elif sid == self.SENSOR_ACCEL:
                self._accel_pending.append(sample)
                # Bounded against a consumer that stops draining (a stalled frame loop) so this
                # can never become an unbounded buffer on a process meant to run for hours. Two
                # seconds at 200 Hz; anything older than that is useless to a 3 s classifier
                # window anyway, so dropping the oldest is the correct loss.
                if len(self._accel_pending) > 400:
                    del self._accel_pending[:-400]

    def drain_accel_samples(self) -> list:
        """Hand over every accelerometer sample received since the last call, and clear.

        Drain-on-read rather than a retained window: `ActivityClassifier` owns the window and its
        eviction policy, and two components keeping their own idea of "the last three seconds"
        is how they end up disagreeing about whether the user is walking.
        """
        pending, self._accel_pending = self._accel_pending, []
        return pending

    def _note_gyro_rate(self, new_samples: int) -> None:
        """Windowed sample-rate estimate, updated once per BATCH (not per sample).

        A batch arrives every `imuBatchIntervalMs`, so this runs a few times a second rather than
        200 times — the arithmetic below is irrelevant at that cadence and would be worth avoiding
        at sample cadence.
        """
        now = now_ns()
        if self._gyro_rate_window_ns == 0:
            self._gyro_rate_window_ns = now
            self._gyro_rate_window_count = 0
            return
        self._gyro_rate_window_count += new_samples
        elapsed = now - self._gyro_rate_window_ns
        # Recompute over a ~1 s window: long enough that batching does not make the figure jump,
        # short enough that a stall is visible quickly.
        if elapsed >= 1_000_000_000:
            self._gyro_rate_hz = self._gyro_rate_window_count / (elapsed / 1e9)
            self._gyro_rate_window_ns = now
            self._gyro_rate_window_count = 0

    def gyro_telemetry(self) -> dict:
        """GYRO-01. Everything known about the gyroscope lane, as measured — never as assumed.

        Called at telemetry cadence (the 2 s governance heartbeat), NOT per frame and NOT per
        sample, so nothing here is on the safety path.

        `used_by_navigation` is hard-coded False on purpose, and must stay False until something
        actually consumes gyro. The whole point of this dict is to let a UI say "received" without
        letting anyone infer "used" — those are different claims and conflating them is how a
        diagnostics panel becomes a lie.
        """
        now = now_ns()
        age_ms = ((now - self._gyro_last_host_ns) / 1e6) if self._gyro_last_host_ns else None
        if age_ms is None:
            freshness = "NO DATA"
        elif age_ms < 500:
            freshness = "GOOD"
        elif age_ms < 3000:
            freshness = "STALE"
        else:
            freshness = "DISCONNECTED"
        x, y, z = self._gyro_last_xyz
        return {
            "samples": self.gyro_samples,
            "batches": self.gyro_batches,
            "parse_failures": self.imu_parse_failures,
            "rate_hz": round(self._gyro_rate_hz, 1),
            "age_ms": None if age_ms is None else round(age_ms, 1),
            "freshness": freshness,
            "last_device_ns": self._gyro_last_device_ns,
            "last_host_ns": self._gyro_last_host_ns,
            "x": x, "y": y, "z": z,
            # Distinct from the frame clock check the session header carries; this says whether an
            # offset has been ESTIMATED at all, which is what makes `age_ms` meaningful.
            "clock_estimated": self.clock.is_estimated,
            "clock_offset_ns": self.clock.offset_ns,
            "used_by_navigation": False,
        }

    def ingest_gps(self, fix: dict) -> None:
        """PROTOCOL.md: NaN means "not reported". Zeroing it here would make an indoor fix with no
        bearing indistinguishable from one heading due north, and a missing altitude read as sea
        level. The NaN is carried through; `gps_telemetry()` drops the key instead."""
        self.last_gps = fix

    def ingest_audio(self, pcm: bytes, timestamp_ns: int) -> None:
        """PROTOCOL.md "Type 4": int16 LE PCM, mono, 16 kHz, 320 samples per 20 ms packet.

        Counted, not buffered. The microphone consumer (`mic_listener.py`) owns audio; a second
        ring buffer in the vision seam would give two components a different idea of what the user
        just said.
        """
        self._audio_packets += 1

    def ingest_device_state(self, state: dict) -> None:
        """PROTOCOL.md "Type 5" / INTEGRATION.md "Consume `thermal_status`".

        A phone throttling itself is a governance input, not a diagnostic. `governance_telemetry()`
        maps it into the heartbeat fields Rust already parses.
        """
        self.device_state = state

    # -- head pose --------------------------------------------------------------------------------

    def rotation_at(self, timestamp_ns: int) -> "tuple | None":
        """Head orientation at a DEVICE timestamp, as `(w, x, y, z)`.

        Interpolates between the bracketing samples. The fused rotation vector has 30-65 ms
        dropouts on this hardware (INTEGRATION.md), so a nearest-sample lookup can be half a
        dropout wrong; and frames are ~100 ms old, so "the latest sample" is wrong by construction
        — that is the pose the head is in now, not the pose it was in when the picture was taken.
        """
        history = list(self._rotation_history)
        if not history:
            return None
        if timestamp_ns <= history[0][0]:
            return history[0][1]
        if timestamp_ns >= history[-1][0]:
            return history[-1][1]
        for i in range(len(history) - 1):
            t0, q0 = history[i]
            t1, q1 = history[i + 1]
            if t0 <= timestamp_ns <= t1:
                span = t1 - t0
                return q0 if span <= 0 else slerp(q0, q1, (timestamp_ns - t0) / span)
        return history[-1][1]

    def head_yaw_delta_deg(self, capture_ns: int) -> float:
        """How far the head has turned between a frame's capture and the newest pose.

        This is the correction spatial audio needs. An azimuth computed from a 100 ms old frame is
        expressed in the camera frame of 100 ms ago; at 90 deg/s — an ordinary glance — that is
        9 degrees of error, enough to move a "vehicle on your left" cue in front of the user.
        Returns 0.0 when there is no pose history, so the caller degrades to the uncorrected
        azimuth rather than to a fabricated rotation.
        """
        then = self.rotation_at(capture_ns)
        if then is None or not self._rotation_history:
            return 0.0
        now_q = self._rotation_history[-1][1]
        delta = quaternion_yaw_deg(now_q) - quaternion_yaw_deg(then)
        return (delta + 180.0) % 360.0 - 180.0

    # -- session header ---------------------------------------------------------------------------

    def ingest_header(self, header: dict) -> None:
        """PROTOCOL.md "Type 6 — Session header": *the most important packet in the protocol*.

        Sent once on connect and re-sent in full on every reconnection. A reconnect replays it with
        the SAME session UUID; that must not be treated as a new session or used to reset tracker
        state, or track identity would be discarded every time ADB hiccuped.

        Accepts the real nested layout and the flat one the earlier provisional decoder used, so
        `tools/phone_viewer.py` and existing callers keep working.
        """
        session = header.get("session") or {}
        # BUG-56. The real header names this `session.id`. PROTOCOL.md's prose calls it "session
        # UUID", and reading only `uuid`/`session_uuid` meant every real session identified itself
        # as `None` — so a reconnect (which replays the header with the same id) compared None to
        # None, took the "same session" branch by accident, and a genuinely NEW session would have
        # done the same. Session identity was uniformly absent rather than occasionally wrong,
        # which is why nothing downstream complained. Found against a recorded device session.
        uuid = (header.get("session_uuid") or session.get("id")
                or session.get("uuid") or session.get("session_uuid"))

        # BUG-55. The bridge re-announces the retained header twice a second (BUG-51) so a late
        # consumer can still obtain intrinsics. Re-running the whole ingest each time printed the
        # session warnings, the aspect-mismatch note and a "replayed" line at 2 Hz — on a
        # twenty-minute walk that is ~7000 lines burying every real warning under an unchanging
        # one, which is how an operator learns to stop reading the log. An identical header is now
        # a no-op beyond a counter; only a genuine change re-parses and re-announces.
        fingerprint = (uuid, len(header), repr(sorted(header.items(), key=lambda kv: kv[0])))
        if self._header_fingerprint == fingerprint:
            self.header_replays += 1
            return
        self._header_fingerprint = fingerprint

        if self._session_uuid and uuid == self._session_uuid:
            self.header_replays += 1
            print("[VisionSource] Phone header changed within session "
                  f"{uuid} — re-reading it; tracker state preserved.")
        else:
            if self._session_uuid is not None and uuid != self._session_uuid:
                # Reset DeviceClock and stale session state when a brand-new phone session begins.
                self.clock = DeviceClock()
                self._rotation_history.clear()
                self._accel_pending.clear()
                self.last_gps = None
                self.last_baro = None
                self.device_state = None
                self.metadata_unpaired = 0
                self.clock_ok = None
            self._session_uuid = uuid
            print(f"[VisionSource] New phone session {uuid}.")

        self.header_warnings = list(header.get("warnings") or [])
        for warning in self.header_warnings:
            print(f"[VisionSource] Phone session warning: {warning}")

        # INTEGRATION.md "Before going live": if the camera and the IMU are not on the same clock,
        # every fusion below is silently wrong and nothing downstream can recover it.
        clock = header.get("clock") or {}
        if "camera_matches_sensors" in clock:
            self.clock_ok = bool(clock["camera_matches_sensors"])
            if not self.clock_ok:
                print("[VisionSource] PHONE CLOCK MISMATCH: camera timestamps are NOT in the "
                      "sensor clock domain. Frame-to-IMU fusion is unreliable on this session; "
                      "head-pose correction and forward prediction cannot be trusted.")

        self._intrinsics = self._intrinsics_from_header(header)

    def _intrinsics_from_header(self, header: dict) -> "CameraIntrinsics | None":
        """PROTOCOL.md "Intrinsics semantics".

        Three rules from the spec, each of which fails silently rather than loudly if skipped:
          - `source == "unavailable"` means the session cannot support metric distance at all;
            INTEGRATION.md says refuse it outright rather than run the distance path on nothing.
          - `derived: true` must never be treated as calibrated.
          - prefer `intrinsics_output` over rescaling `intrinsics` by hand: it already applies the
            centre-crop-then-scale model, and flags `aspect_match: false` for exactly the cases
            where a naive width-ratio rescale would have been wrong.
        """
        intr = header.get("intrinsics")
        if not isinstance(intr, dict):
            intr = header if "fx" in header else None     # flat provisional layout
        if not intr:
            print("[VisionSource] Phone header carries no intrinsics. "
                  "Distance estimation stays DISABLED.")
            return None

        source = str(intr.get("source", "unknown"))
        if source == "unavailable" or intr.get("fx") is None:
            print("[VisionSource] Phone reports intrinsics UNAVAILABLE. Refusing the distance path "
                  "for this session — every TTC would otherwise run on a guessed focal length.")
            return None

        out = header.get("intrinsics_output")
        camera = header.get("camera") or {}
        configured = camera.get("configured_output") or {}
        out_w = int(configured.get("width") or header.get("output_width") or 0)
        out_h = int(configured.get("height") or header.get("output_height") or 0)

        # BUG-58. The real header carries `intrinsics_output.valid`. Taking `fx` without checking
        # it would use output intrinsics the device itself has declared unusable — the one case
        # where falling back to rescaling `intrinsics` by hand is right rather than wrong.
        out_usable = (isinstance(out, dict) and out.get("fx") is not None
                      and out.get("valid") is not False)

        if out_usable:
            if out.get("aspect_match") is False:
                print("[VisionSource] Phone output aspect differs from the sensor array; using the "
                      "header's cropped intrinsics_output (a width-ratio rescale would be wrong "
                      "here).")
            chosen = out
            width = int(out.get("width") or out_w or 0)
            height = int(out.get("height") or out_h or 0)
            rescale_to = (out_w, out_h) if out_w and out_h else None
        else:
            if isinstance(out, dict) and out.get("valid") is False:
                print("[VisionSource] Phone marked intrinsics_output invalid; rescaling the array "
                      "intrinsics instead.")
            chosen = intr
            # BUG-57. These are the REAL key names — `active_array_size` and
            # `pre_correction_active_array_size`, not the shortened forms guessed from PROTOCOL.md's
            # prose. The bug was latent because `intrinsics_output` is present on this device and
            # takes the branch above; on a device that omits it, every lookup here returned 0, the
            # rescale was skipped as degenerate, and array-resolution fx (2873) was applied to a
            # 640-wide frame — a 6.4x error on every distance and therefore every time-to-collision,
            # in the direction that reports hazards as further away than they are.
            pre = camera.get("pre_correction_active_array_size") or {}
            act = camera.get("active_array_size") or camera.get("pixel_array_size") or {}
            width = int(header.get("array_width") or pre.get("width") or act.get("width")
                        or header.get("width") or 0)
            height = int(header.get("array_height") or pre.get("height") or act.get("height")
                         or header.get("height") or 0)
            rescale_to = (out_w, out_h) if out_w and out_h else None

        try:
            result = CameraIntrinsics(
                fx=float(chosen["fx"]), fy=float(chosen["fy"]),
                cx=float(chosen["cx"]), cy=float(chosen["cy"]),
                width=width, height=height,
                derived=bool(intr.get("derived", header.get("derived", False))),
                distortion=self._distortion_from_header(header),
                source=f"phone session header ({source})",
            )
        except (KeyError, TypeError, ValueError) as e:
            print(f"[VisionSource] Phone header intrinsics unreadable ({e}). "
                  "Distance estimation stays DISABLED.")
            return None

        if rescale_to and (rescale_to[0] != result.width or rescale_to[1] != result.height):
            result = result.rescaled_to(*rescale_to)

        if result.derived:
            print("[VisionSource] Phone intrinsics are DERIVED (computed from focal length and "
                  "sensor size, not read from LENS_INTRINSIC_CALIBRATION). They must not be "
                  "presented as calibrated; distance accuracy is reduced.")
        return result

    @staticmethod
    def _distortion_from_header(header: dict) -> tuple:
        """PROTOCOL.md "distortion": Brown-Conrady k1..k3, p1, p2 when the device reports them."""
        dist = header.get("distortion")
        if isinstance(dist, dict):
            # The real header carries `available`; when false the coefficient keys may still be
            # present as zeros, and reporting five zeros as measured distortion is a claim the
            # device never made.
            if dist.get("available") is False:
                return ()
            values = [dist.get(k) for k in ("k1", "k2", "k3", "p1", "p2")]
            return tuple(float(v) for v in values if v is not None)
        if isinstance(dist, (list, tuple)):
            return tuple(dist)
        return ()

    # -- governance --------------------------------------------------------------------------------

    # PROTOCOL.md "Type 5": PowerManager thermal buckets, 0 NONE .. 6 SHUTDOWN. The Rust heartbeat
    # compares `thermal` against a 85.0 threshold (rust_governance/src/main.rs:150), so passing the
    # raw 0-6 ordinal through would mean the phone could report SHUTDOWN and never trigger a
    # throttle. These express the ordinals on the scale the consumer already uses, chosen so that
    # SEVERE (3) — the first bucket Android defines as requiring action — is the first to cross it.
    THERMAL_SCALE = {0: 35.0, 1: 55.0, 2: 75.0, 3: 88.0, 4: 95.0, 5: 100.0, 6: 105.0}

    def governance_telemetry(self) -> dict:
        """The phone's device state, in the fields the Rust heartbeat already parses.

        Returns `{}` when no device-state packet has arrived, so the caller falls back to its own
        psutil readings rather than asserting a battery level that does not exist (S3).
        """
        state = self.device_state
        if not state:
            return {}
        out = {
            "battery": float(state["battery_pct"]),
            "thermal": self.THERMAL_SCALE.get(int(state["thermal_status"]), 40.0),
            "thermal_status": int(state["thermal_status"]),
            "thermal_source": "phone PowerManager",
        }
        temp = state.get("cpu_temp_c")
        if temp is not None and math.isfinite(float(temp)):
            out["cpu_temp_c"] = float(temp)
        return out

    def gps_telemetry(self) -> dict:
        """The newest fix with NaN/Inf components dropped rather than zeroed."""
        fix = self.last_gps
        if not fix:
            return {}
        if not (math.isfinite(float(fix["latitude"])) and math.isfinite(float(fix["longitude"]))):
            return {}
        out = {"timestamp_ns": fix["timestamp_ns"],
               "latitude": float(fix["latitude"]), "longitude": float(fix["longitude"])}
        for key in ("altitude_m", "accuracy_m", "bearing_deg", "speed_mps"):
            value = fix.get(key)
            if value is not None and math.isfinite(float(value)):
                out[key] = float(value)
        # INTEGRATION.md and the RTK honesty rule: a phone GNSS fix is 3-5 m and must never be
        # presented with the accuracy of the ZED-F9P the same parser also handles.
        out["fix_type"] = "phone GNSS"
        out["is_rtk_fixed"] = False
        return out

    # -- status ------------------------------------------------------------------------------------

    @property
    def intrinsics(self) -> "CameraIntrinsics | None":
        return self._intrinsics

    @property
    def is_available(self) -> bool:
        return self._frame_sock is not None

    @property
    def is_stalled(self) -> bool:
        """No packets for 200 ms is a fault, per INTEGRATION.md's failure-mode table.

        Measured across ALL streams, not frames alone. Camera frames are the first thing shed under
        backpressure and stop entirely when another app takes the camera, while IMU, GPS, barometer
        and device state are never dropped — so a frames-only stall check reports a busy camera and
        an unplugged USB cable identically.
        """
        if not self.last_packet_ns:
            return False
        return (now_ns() - self.last_packet_ns) > self.STALL_NS

    def status(self) -> dict:
        """What the dashboard needs in order to show whether this session can be trusted."""
        intr = self._intrinsics
        return {
            "session_uuid": self._session_uuid,
            "intrinsics_available": intr is not None,
            "intrinsics_derived": bool(intr and intr.derived),
            "intrinsics_source": intr.source if intr else "unavailable",
            "camera_matches_sensors": self.clock_ok,
            "clock_offset_ns": self.clock.offset_ns,
            "clock_samples": self.clock.samples,
            "stalled": self.is_stalled,
            "drops": self.drop_counter,
            "metadata_unpaired": self.metadata_unpaired,
            "audio_packets": self._audio_packets,
            "warnings": self.header_warnings,
            "header_replays": self.header_replays,
            "device_state": self.device_state,
        }

class VisionSourceManager:
    """Owns which source is active, and enforces that exactly one is.

    The mutual-exclusion check is the whole point: AR-01 exists because two paths were live at
    once and nothing said so. Selecting a source logs the change; detecting more than one active
    logs loudly rather than silently preferring one.
    """

    def __init__(self):
        self.sources: dict[str, VisionSource] = {}
        self.active: str | None = None

    def register(self, source: VisionSource) -> None:
        self.sources[source.name] = source

    def select(self, name: str) -> VisionSource:
        if name not in self.sources:
            raise KeyError(f"Unknown vision source '{name}'. "
                           f"Registered: {', '.join(sorted(self.sources)) or 'none'}")
        if self.active and self.active != name:
            print(f"[VisionSource] Switching active source {self.active} -> {name}.")
            self.sources[self.active].stop()
        self.active = name
        source = self.sources[name]
        source.start()
        return source

    def current(self) -> VisionSource | None:
        return self.sources.get(self.active) if self.active else None

    def check_exclusive(self) -> str:
        """Returns a warning string if more than one source is live, else ''."""
        live = [n for n, s in self.sources.items() if s.is_available]
        if len(live) > 1:
            return (f"[VisionSource] MORE THAN ONE VISION SOURCE IS ACTIVE: {', '.join(live)}. "
                    f"They disagree on privacy behaviour and timestamps (AR-01). "
                    f"Active selection is '{self.active}'.")
        return ""

    @staticmethod
    def capture_loop_wanted(name: str) -> bool:
        """Whether the orchestrator should PULL frames from this source itself.

        BUG-53. Registering a source and setting `active` does not make it run: nothing called
        `select()`, `start()` or `read()` anywhere, so `VISION_SOURCE=phone_bridge` relabelled one
        telemetry field and changed nothing else. The phone could not reach the pipeline at all,
        and the seam's own promise — "switching between webcam, standalone exe and phone is
        configuration, not a code change" — was false for the two sources that need pulling.

        `auto` is per-source because the three differ in who drives them:

          - `phone_bridge` — pulling is the ONLY way its frames enter. Always on.
          - `webcam` — `/ws/stream` is how frames normally arrive, from the client's own camera.
            Opening a local camera as well would put two live sources in the system, which is the
            AR-01 condition this module exists to prevent. Opt in with `VISION_CAPTURE_LOOP=1`.
          - `standalone_exe` — pushes telemetry on UDP :5558 and owns its own camera loop. There
            is nothing to pull.

        `VISION_CAPTURE_LOOP=1|0` overrides the decision in either direction.
        """
        mode = os.environ.get("VISION_CAPTURE_LOOP", "auto").strip().lower()
        if mode in ("1", "true", "on", "yes"):
            return True
        if mode in ("0", "false", "off", "no"):
            return False
        return name == "phone_bridge"

    @classmethod
    def from_env(cls) -> "VisionSourceManager":
        """Build from VISION_SOURCE (webcam | phone_bridge | standalone_exe). Default: webcam.

        Note that this only *registers* the sources and records which one is selected — it does
        not start anything. `vision_capture_loop()` in `main.py` calls `select()`, which is what
        actually opens the camera or the ZMQ sockets.
        """
        manager = cls()
        manager.register(WebcamSource())
        manager.register(StandaloneExeSource())
        manager.register(PhoneBridgeSource(
            endpoint=os.environ.get("PHONE_BRIDGE_ENDPOINT", "tcp://127.0.0.1:5560")))
        requested = os.environ.get("VISION_SOURCE", "webcam").strip().lower()
        if requested not in manager.sources:
            print(f"[VisionSource] Unknown VISION_SOURCE='{requested}'; using webcam.")
            requested = "webcam"
        manager.active = requested
        return manager


def forward_predict(position_m: tuple, velocity_ms: tuple, age_s: float) -> tuple:
    """Extrapolate a track to present time before anyone reasons about it.

    PHONE_BRIDGE_INTEGRATION.md calls this the single highest-impact change in the document, and
    the reason is directional: a detection describes the world one stride ago, so without this
    every obstacle is reported *further away than it is*. At ~105 ms median latency and 1.4 m/s
    that is ~15 cm, and over 20 cm in the p99 tail.

    Applied to tracker state before it is handed to Julia's TTC computation.
    """
    if age_s <= 0.0:
        return tuple(position_m)
    return tuple(p + v * age_s for p, v in zip(position_m, velocity_ms))
