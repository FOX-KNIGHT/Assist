"""gpu_detector.py — CUDA-backed drop-in for the C++ fast-reflex vision core.

Why this exists
---------------
`blind_vision` (the pybind11 wrapper over HybridVisionEngine) fails to import on this machine —
`ImportError: DLL load failed`, because the pip `opencv-python` wheel does not ship the
`opencv_world*.dll` the extension links against. `main.py`'s BUG-14 guard then substitutes
`MockBlindVision`, whose `process_frame` returns `([], data)`. That is a *silent total perception
outage*: every downstream feature sees zero detections forever, and nothing in the logs says the
system is blind rather than merely looking at an empty scene.

Rebuilding the C++ core needs the OpenCV SDK (see CLAUDE.md ASSET-03 — it lives in the other
checkout) and MSVC. That is worth doing, but it does not need to block having a working detector,
and the C++ path is CPU-only regardless: HybridVisionEngine.cpp:149-150 and :243-244 pin
DNN_BACKEND_OPENCV / DNN_TARGET_CPU, and its CUDA branch at :225 is unreachable with a pip OpenCV
(`cv2.cuda.getCudaEnabledDeviceCount()` returns 0 here).

So this module runs the same `models/yolo11s.onnx` through ONNX Runtime on the RTX 3050, and
reimplements the parts of the C++ pipeline that shape its output. It is deliberately a
*reimplementation of the existing contract*, not a redesign: every constant and formula below is
taken from the C++ source so that swapping engines does not silently change what "hazard_level 3"
or "depth_m" means to the twenty-odd call sites in main.py that consume them.

Provenance of each piece:
  - depth / lateral pinhole projection   KinematicsEngine.cpp:19-37
  - velocity + time-to-collision         KinematicsEngine.cpp:41-61
  - dynamic mass table                   KinematicsEngine.cpp:73-83
  - threat thresholds                    KalmanTracker.cpp:20-31 (ThreatLevel LOW=0..CRITICAL=3)
  - tracker constants                    SafetyConstants.h:27-57
  - YOLO confidence / NMS thresholds     SafetyConstants.h:14-15
  - 416x416 blob size                    HybridVisionEngine.cpp:296 (the ONNX export is pinned to
                                         this; see download_models.py's BUG-64 note)

What this does NOT reproduce: MOG2 background subtraction, the HOG/Haar full-frame fallback
scan, the 7-state Kalman filter (this uses a simpler greedy IoU tracker with the same association
constants), and the occupancy grid. Those stay the C++ core's job. This covers the YOLO ->
track -> kinematics -> threat chain that produces the detection dicts main.py actually reads.
"""

import os
import sys
import time

import cv2
import numpy as np
from env_config import env_bool, env_float, env_int   # CFG-01
from safety_contract import (
    COCO_CLASSES,
    DEFAULT_FOCAL_LENGTH_PX,
    DEFAULT_FRAME_WIDTH,
    MAX_MISSED_FRAMES,
    MAX_SPEED_CAP_MPS,
    MODEL_INPUT_SIZE,
    TRACK_IOU_THRESHOLD,
    YOLO_CONFIDENCE_THRESHOLD as _CONTRACT_YOLO_CONF,
    YOLO_NMS_IOU_THRESHOLD as _CONTRACT_NMS_IOU,
    estimate_dynamic_mass,
    evaluate_threat,
    height_is_known,
    known_physical_height_m,
)

try:
    import onnxruntime as ort
    HAS_ORT = True
except ImportError:  # pragma: no cover - environment probe
    HAS_ORT = False


# Contract constants remain overridable via environment configuration.
YOLO_CONFIDENCE_THRESHOLD = env_float("YOLO_CONF_THRESHOLD", _CONTRACT_YOLO_CONF)
YOLO_NMS_IOU_THRESHOLD = env_float("YOLO_NMS_IOU_THRESHOLD", _CONTRACT_NMS_IOU)


def _iou(a, b) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    x1, y1 = max(ax, bx), max(ay, by)
    x2, y2 = min(ax + aw, bx + bw), min(ay + ah, by + bh)
    inter = max(0, x2 - x1) * max(0, y2 - y1)
    if inter <= 0:
        return 0.0
    return inter / float(aw * ah + bw * bh - inter)


# ThreatLevel -> BGR. One table, used by BOTH the dashboard overlay and tools/detection_viewer.py,
# so a box the operator sees and a `hazard_level` in the log are always the same claim. Not a
# gradient: these map 1:1 onto the integer scale main.py branches on.
HAZARD_COLOURS = {
    0: (150, 150, 150),   # LOW      grey
    1: (0, 200, 255),     # MEDIUM   amber
    2: (0, 140, 255),     # HIGH     orange
    3: (0, 0, 255),       # CRITICAL red
}
HAZARD_NAMES = {0: "LOW", 1: "MED", 2: "HIGH", 3: "CRIT"}

# UX-06: draw detections into the frame the dashboard renders. On by default.
#
# Neither this module nor the C++ core used to draw anything: `process_frame` returned the input
# bytes untouched, `main.py` handed them to `broadcast_frame`, and the dashboard showed a plain
# video feed. So "the boxes are not appearing" was accurate and had nothing to do with detection
# quality — nothing ever drew them. Costs one JPEG re-encode per frame (~2-4 ms at 640x480);
# set DRAW_DETECTION_BOXES=0 to get the raw passthrough back.
DRAW_DETECTION_BOXES = env_bool("DRAW_DETECTION_BOXES", True)
# DEPTH-02: class-agnostic near-obstacle detection via monocular depth. On when the model is
# present; see depth_estimator.py for why YOLO alone cannot do this (COCO has no class for a
# wall, door, step or kerb).
ENABLE_DEPTH_OBSTACLES = env_bool("ENABLE_DEPTH_OBSTACLES", True)
# Deliberately ABOVE the phone's capture quality of 85, for the same reason SETUP_GUIDE_1.md gives
# for JPEG_REENCODE_QUALITY: re-encoding an already-lossy image at the same number compounds the
# loss every generation.
BOX_JPEG_QUALITY = env_int("JPEG_REENCODE_QUALITY", 95)


def draw_detections(canvas, detections) -> None:
    """Draw one labelled box per detection, coloured and thickened by hazard level.

    Shared by the orchestrator's dashboard overlay and the standalone viewer so the two can never
    disagree about what a colour means.
    """
    for det in detections:
        x, y = int(det.get("x", 0)), int(det.get("y", 0))
        w, h = int(det.get("width", 0)), int(det.get("height", 0))
        if w <= 0 or h <= 0:
            continue
        hazard = int(det.get("hazard_level", 0))
        colour = HAZARD_COLOURS.get(hazard, HAZARD_COLOURS[0])
        cv2.rectangle(canvas, (x, y), (x + w, y + h), colour, 1 + hazard)

        depth = det.get("depth_m")
        # A distance from the fallback focal length is not a measurement (DEPTH-01); mark it so
        # nobody reads it off the screen as one.
        suspect = "" if det.get("depth_from_real_intrinsics") else "!"
        # FACE-04: a recognised person is drawn by NAME, but the name lives in its own field —
        # `label` stays "person" because speech_composer declines it into an article ("a person"),
        # and overwriting it produced spoken warnings like "avoid an ayush".
        shown = det.get("person_name") or det.get("label", "?")
        label = f"{shown} {det.get('confidence', 0):.2f}"
        if isinstance(depth, (int, float)):
            label += f" {depth:.1f}m{suspect}"
        (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.45, 1)
        # Caption below the box when it would otherwise fall off the top edge — which is exactly
        # where a close overhead obstacle sits.
        ty = y - 4 if y - th - 6 >= 0 else y + h + th + 4
        cv2.rectangle(canvas, (x, ty - th - 4), (x + tw + 6, ty + 2), colour, -1)
        cv2.putText(canvas, label, (x + 3, ty - 2),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 0, 0), 1, cv2.LINE_AA)


class _Track:
    __slots__ = ("id", "bbox", "label", "confidence", "missed", "hits", "last_t",
                 "depth_z", "lateral_x", "velocity_z", "velocity_x")

    def __init__(self, track_id: int, bbox, label: str, confidence: float, t: float):
        self.id = track_id
        self.bbox = bbox
        self.label = label
        self.confidence = confidence
        self.missed = 0
        self.hits = 1
        self.last_t = t
        self.depth_z = 0.0
        self.lateral_x = 0.0
        self.velocity_z = 0.0
        self.velocity_x = 0.0


class GpuVisionEngine:
    """Drop-in replacement for `blind_vision.BlindVisionWrapper`.

    Exposes exactly `process_frame(jpeg_bytes, dt_seconds) -> (list[dict], jpeg_bytes)`, the
    2-tuple contract main.py:937 unpacks and MockBlindVision documents (BUG-15).

    Construction raises if the model is missing or ORT is absent, so `main.py`'s existing
    try/except keeps its "degrade loudly, never crash" behaviour with no new failure path.
    """

    def __init__(self, model_path: str, focal_px: float | None = None,
                 providers: "list[str] | None" = None):
        if not HAS_ORT:
            raise RuntimeError("onnxruntime is not installed")
        if not os.path.exists(model_path):
            raise FileNotFoundError(f"YOLO ONNX weights not found at {model_path}")

        # ORT >= 1.21 ships preload_dlls() to pull CUDA/cuDNN out of the `nvidia-*` pip packages
        # rather than requiring a system CUDA toolkit on PATH. There is no toolkit on this machine
        # (`nvcc` is absent), so without this the CUDA provider silently fails to register and ORT
        # falls back to CPU with no error — the exact failure mode this module was written to end.
        if hasattr(ort, "preload_dlls"):
            try:
                ort.preload_dlls()
            except Exception as e:
                print(f"[GPU_VISION] preload_dlls() failed, continuing: {type(e).__name__}: {e}")

        available = ort.get_available_providers()
        if providers is None:
            providers = []
            if "CUDAExecutionProvider" in available:
                providers.append("CUDAExecutionProvider")
            elif sys.platform == "darwin" and "CoreMLExecutionProvider" in available:
                providers.append("CoreMLExecutionProvider")
            providers.append("CPUExecutionProvider")

        opts = ort.SessionOptions()
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self.session = ort.InferenceSession(model_path, sess_options=opts, providers=providers)
        self.providers = self.session.get_providers()

        self.on_gpu = False
        self.on_coreml = False
        if "CUDAExecutionProvider" in self.providers:
            probe = np.zeros((1, 3, MODEL_INPUT_SIZE, MODEL_INPUT_SIZE), dtype=np.float32)
            try:
                self.session.run(None, {self.session.get_inputs()[0].name: probe})
                self.on_gpu = True
            except Exception as pe:
                print(f"[GPU_VISION] CUDA provider registered but failed on a probe inference "
                      f"({type(pe).__name__}: {str(pe)[:160]}). Rebuilding on CPU.")
                self.session = ort.InferenceSession(model_path, sess_options=opts,
                                                    providers=["CPUExecutionProvider"])
                self.providers = self.session.get_providers()
        elif "CoreMLExecutionProvider" in self.providers:
            probe = np.zeros((1, 3, MODEL_INPUT_SIZE, MODEL_INPUT_SIZE), dtype=np.float32)
            try:
                self.session.run(None, {self.session.get_inputs()[0].name: probe})
                self.on_coreml = True
            except Exception as pe:
                print(f"[GPU_VISION] CoreML provider registered but failed probe "
                      f"({type(pe).__name__}: {str(pe)[:160]}). Rebuilding on CPU.")
                self.session = ort.InferenceSession(model_path, sess_options=opts,
                                                    providers=["CPUExecutionProvider"])
                self.providers = self.session.get_providers()

        if self.on_gpu:
            print(f"[GPU_VISION] YOLO11s on CUDAExecutionProvider. Providers: {self.providers}")
        elif self.on_coreml:
            print(f"[GPU_VISION] YOLO11s on CoreMLExecutionProvider (Apple Neural Engine / Metal). Providers: {self.providers}")
        else:
            print(f"[GPU_VISION] WARNING: Hardware acceleration unavailable, running on CPU. "
                  f"Available providers: {available}")

        self.privacy_mode = env_bool("PRIVACY_MODE", False)

        self._inp = self.session.get_inputs()[0].name

        # DEPTH-01: real intrinsics, when the source has them.
        #
        # `DEFAULT_FOCAL_LENGTH_PX` (520) is the C++ core's fallback constant, and using it on the
        # phone path is exactly the mistake CameraIntrinsics' own docstring warns about — "with a
        # guessed fx every distance, and therefore every TTC, is wrong in a way that still looks
        # plausible". It is not a small error here: the S23 FE reports fx 2873.58 on its 4080x3060
        # active array, which rescales to **450.76** at 640x480. Depth is linear in focal length,
        # so 520 against a real 450.76 overstates every distance by ~15% — a hazard at 2.0 m is
        # reported at 2.3 m, which is enough to drop it below `evaluate_threat`'s 2.2 m MEDIUM
        # threshold and out of the warning path entirely. That is the wrong direction to be wrong
        # in, and it matches the reported symptom of near objects not registering as threats.
        #
        # fx and fy are tracked separately rather than collapsed to one "focal": depth comes from
        # a HEIGHT ratio so it wants fy, lateral offset is horizontal so it wants fx. The C++ uses
        # a single focal for both, which is only correct for square pixels.
        self.focal_x = float(focal_px or DEFAULT_FOCAL_LENGTH_PX)
        self.focal_y = self.focal_x
        self.principal_x: "float | None" = None
        self.intrinsics_are_real = False
        self._tracks: list[_Track] = []
        self._next_id = 1

        # main.py decodes the same JPEG again a few lines after calling us (its "Decode once and
        # share" block). Publishing our decode lets that reuse it instead of paying a second
        # cv2.imdecode per frame. Callers that don't know about it are unaffected.
        # DEPTH-02: optional monocular-depth obstacle finder. Absent model or ORT failure is a
        # degradation, not an error — YOLO detection carries on exactly as before.
        self.depth = None
        self._depth_frame = 0
        self._depth_obstacles: list = []
        if ENABLE_DEPTH_OBSTACLES:
            try:
                from depth_estimator import DepthEstimator, DEPTH_EVERY_N
                from model_paths import DEPTH_MODEL
                self.depth = DepthEstimator(DEPTH_MODEL)
                self._depth_every_n = max(1, DEPTH_EVERY_N)
            except Exception as e:
                print(f"[GPU_VISION] Depth obstacles unavailable ({type(e).__name__}: {e}). "
                      f"Unnamed obstacles (walls, doors, steps) will NOT be detected — YOLO can "
                      f"only report COCO classes.")
        self.last_frame_bgr: "np.ndarray | None" = None
        self._frame_w: int = int(DEFAULT_FRAME_WIDTH)
        self._frame_h: int = 0
        self.last_inference_ms: float = 0.0

    # -- inference ---------------------------------------------------------------------------

    def _letterbox(self, img):
        """Aspect-preserving resize into MODEL_INPUT_SIZE with grey padding.

        A plain resize (which `cv::dnn::blobFromImage` does) distorts a 4:3 frame into a square
        and shifts every box. The C++ gets away with it because it trained expectations around
        the same distortion; going through a letterbox here and undoing it exactly on the way out
        keeps boxes correct in original-frame pixels, which is what the pinhole depth needs.
        """
        h, w = img.shape[:2]
        scale = min(MODEL_INPUT_SIZE / w, MODEL_INPUT_SIZE / h)
        nw, nh = int(round(w * scale)), int(round(h * scale))
        resized = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_LINEAR)
        canvas = np.full((MODEL_INPUT_SIZE, MODEL_INPUT_SIZE, 3), 114, dtype=np.uint8)
        dx, dy = (MODEL_INPUT_SIZE - nw) // 2, (MODEL_INPUT_SIZE - nh) // 2
        canvas[dy:dy + nh, dx:dx + nw] = resized
        return canvas, scale, dx, dy

    def _infer(self, frame):
        canvas, scale, dx, dy = self._letterbox(frame)
        blob = cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
        blob = np.ascontiguousarray(blob.transpose(2, 0, 1)[None])

        t0 = time.perf_counter()
        out = self.session.run(None, {self._inp: blob})[0]
        self.last_inference_ms = (time.perf_counter() - t0) * 1000.0

        # YOLOv8/v11 ONNX export is (1, 4+nc, anchors); transpose to per-anchor rows.
        pred = np.squeeze(out, 0)
        if pred.ndim == 1:
            pred = pred[None, :]
        expected_cols = 4 + len(COCO_CLASSES)
        if pred.shape[0] == expected_cols and pred.shape[1] != expected_cols:
            pred = pred.transpose()
        elif pred.shape[0] < pred.shape[1]:
            pred = pred.transpose()

        scores_all = pred[:, 4:]
        if scores_all.shape[1] == 0:
            return []
        class_ids = scores_all.argmax(axis=1)
        confidences = scores_all[np.arange(scores_all.shape[0]), class_ids]
        keep = confidences >= YOLO_CONFIDENCE_THRESHOLD
        if not np.any(keep):
            return []

        pred, class_ids, confidences = pred[keep], class_ids[keep], confidences[keep]
        cx, cy, bw, bh = pred[:, 0], pred[:, 1], pred[:, 2], pred[:, 3]

        # Undo the letterbox: subtract the pad, then divide by the scale.
        x = (cx - bw / 2 - dx) / scale
        y = (cy - bh / 2 - dy) / scale
        w = bw / scale
        h = bh / scale

        boxes = np.stack([x, y, w, h], axis=1)
        # Class-aware batched NMS: offset each box by cid * stride so cross-class overlapping
        # detections (e.g. a person in front of a car) do not suppress each other.
        max_stride = max(frame.shape[0], frame.shape[1]) + 128
        offsets = class_ids.astype(np.float32) * float(max_stride)
        nms_boxes = boxes.copy()
        nms_boxes[:, 0] += offsets
        nms_boxes[:, 1] += offsets
        idx = cv2.dnn.NMSBoxes(nms_boxes.tolist(), confidences.tolist(),
                               YOLO_CONFIDENCE_THRESHOLD, YOLO_NMS_IOU_THRESHOLD)
        if len(idx) == 0:
            return []
        idx = np.asarray(idx).flatten()

        fh, fw = frame.shape[:2]
        dets = []
        for i in idx:
            bx, by, bwi, bhi = boxes[i]
            # Clamp to the frame edges cleanly by computing clamped (x1, y1, x2, y2) before
            # width/height so left/top clamping never shifts right/bottom outwards.
            x1 = max(0.0, float(bx))
            y1 = max(0.0, float(by))
            x2 = min(float(fw), float(bx) + float(bwi))
            y2 = min(float(fh), float(by) + float(bhi))
            c_w, c_h = x2 - x1, y2 - y1
            if c_w <= 1 or c_h <= 1:
                continue
            cid = int(class_ids[i])
            dets.append({
                "bbox": (int(x1), int(y1), int(c_w), int(c_h)),
                "label": COCO_CLASSES[cid] if cid < len(COCO_CLASSES) else f"class_{cid}",
                "confidence": float(confidences[i]),
            })
        return dets

    def set_privacy_mode(self, enabled: bool) -> None:
        self.privacy_mode = bool(enabled)

    # -- tracking ----------------------------------------------------------------------------

    def _associate(self, dets, t: float, dt_fallback: float = 0.033):
        """Strictly 1-to-1 greedy IoU association across frames."""
        for tr in self._tracks:
            tr.missed += 1

        candidates = []
        for di, det in enumerate(dets):
            for ti, tr in enumerate(self._tracks):
                if tr.label != det["label"]:
                    continue
                score = _iou(det["bbox"], tr.bbox)
                if score > TRACK_IOU_THRESHOLD:
                    candidates.append((score, di, ti))

        candidates.sort(key=lambda item: item[0], reverse=True)
        matched_dets = set()
        matched_tracks = set()
        for _score, di, ti in candidates:
            if di in matched_dets or ti in matched_tracks:
                continue
            matched_dets.add(di)
            matched_tracks.add(ti)
            self._update_track(self._tracks[ti], dets[di], t, dt_fallback=dt_fallback)

        for di, det in enumerate(dets):
            if di in matched_dets:
                continue
            tr = _Track(self._next_id, det["bbox"], det["label"], det["confidence"], t)
            self._next_id += 1
            self._measure(tr, first=True, frame_width=self._frame_w)
            self._tracks.append(tr)

        self._tracks = [tr for tr in self._tracks if tr.missed <= MAX_MISSED_FRAMES]

    def set_intrinsics(self, fx: float, fy: float, cx: float, frame_width: int) -> None:
        """Adopt the camera's real intrinsics and invalidate cached monocular scale."""
        if fy <= 0 or fx <= 0:
            return
        if (
            self.intrinsics_are_real
            and abs(fy - self.focal_y) < 1e-6
            and abs(fx - self.focal_x) < 1e-6
            and (self.principal_x is not None and abs(cx - self.principal_x) < 1e-6)
        ):
            return
        self.focal_x, self.focal_y, self.principal_x = float(fx), float(fy), float(cx)
        self.intrinsics_are_real = True
        if self.depth is not None:
            self.depth.scale_k = None
        print(f"[GPU_VISION] Real intrinsics adopted: fx={fx:.2f} fy={fy:.2f} cx={cx:.2f} "
              f"at {frame_width}px wide (was the {DEFAULT_FOCAL_LENGTH_PX:.0f} px fallback — "
              f"every depth and TTC before this point was scaled by "
              f"{DEFAULT_FOCAL_LENGTH_PX / fy:.2f}x).", flush=True)

    def _measure(self, tr: _Track, first: bool = False, dt: float = 0.0,
                 frame_width: "int | None" = None):
        """KinematicsEngine.cpp:19-61 — pinhole depth/lateral, then velocity and TTC."""
        x, y, w, h = tr.bbox
        height_m = known_physical_height_m(tr.label)
        box_h = max(1.0, float(h))

        prev_depth, prev_lateral = tr.depth_z, tr.lateral_x
        tr.depth_z = (height_m * self.focal_y) / box_h
        # Use the real principal point when we have one. The C++ assumes the optical axis is the
        # frame centre; on a real lens it is not exactly, and cx is measured for us.
        centre_x = (self.principal_x if self.principal_x is not None
                    else (float(frame_width) if frame_width else DEFAULT_FRAME_WIDTH) * 0.5)
        offset_x_px = (x + w * 0.5) - centre_x
        tr.lateral_x = (offset_x_px * tr.depth_z) / self.focal_x

        if first or dt <= 0.0:
            tr.velocity_z = 0.0
            tr.velocity_x = 0.0
            return
        vz = (tr.depth_z - prev_depth) / dt
        vx = (tr.lateral_x - prev_lateral) / dt
        tr.velocity_z = float(np.clip(vz, -MAX_SPEED_CAP_MPS, MAX_SPEED_CAP_MPS))
        tr.velocity_x = float(np.clip(vx, -MAX_SPEED_CAP_MPS, MAX_SPEED_CAP_MPS))

    def _update_track(self, tr: _Track, det, t: float, dt_fallback: float = 0.033):
        elapsed = t - tr.last_t
        if elapsed < 0.005 and 0.005 <= dt_fallback <= 0.5:
            dt = dt_fallback
        else:
            dt = max(0.005, min(0.5, elapsed))
        tr.bbox = det["bbox"]
        tr.confidence = det["confidence"]
        tr.missed = 0
        tr.hits += 1
        tr.last_t = t
        self._measure(tr, first=False, dt=dt, frame_width=self._frame_w)

    # -- public contract ---------------------------------------------------------------------

    def process_frame(self, data: bytes, latency: float = 0.033):
        """Returns `(detections, frame_bytes)` matching the C++ wrapper schema."""
        frame = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if frame is None:
            return ([], data)
        self.last_frame_bgr = frame
        self._frame_w = frame.shape[1]
        self._frame_h = frame.shape[0]

        now = time.monotonic()
        raw = self._infer(frame)
        self._associate(raw, now, dt_fallback=latency)

        backend_name = "CUDA" if self.on_gpu else ("CoreML" if self.on_coreml else "CPU-Fallback")
        out = []
        for tr in self._tracks:
            if tr.missed > 0:
                continue  # only report tracks seen in this frame

            if tr.velocity_z < -0.15 and tr.depth_z > 0.1:
                ttc = tr.depth_z / abs(tr.velocity_z)
            else:
                ttc = 99.9

            x, y, w, h = tr.bbox
            _h_known = height_is_known(tr.label)
            speed_mps = float(np.hypot(tr.velocity_x, tr.velocity_z))
            out.append({
                "id": tr.id,
                "track_id": tr.id,
                "label": tr.label,
                "x": int(x), "y": int(y), "width": int(w), "height": int(h),
                "confidence": float(tr.confidence),
                "velocity": (float(tr.velocity_x), 0.0, float(tr.velocity_z)),
                "lateral_velocity": float(tr.velocity_x),
                "speed": speed_mps,
                "hazard_level": evaluate_threat(ttc, tr.depth_z, tr.lateral_x,
                                                depth_is_trustworthy=_h_known),
                "depth_from_assumed_height": not _h_known,
                "depth_is_trustworthy": _h_known,
                "depth_is_relative": False,
                "time_to_collision": float(ttc),
                "ttc_s": float(ttc),
                "mass": estimate_dynamic_mass(tr.label),
                "depth_m": float(tr.depth_z),
                "lateral_m": float(tr.lateral_x),
                "backend": backend_name,
                "depth_from_real_intrinsics": self.intrinsics_are_real,
            })

        if self.depth is not None:
            self._depth_frame += 1
            if self._depth_frame % self._depth_every_n == 0:
                try:
                    disparity = self.depth.infer(frame)
                    self.depth.calibrate(disparity, out, frame.shape[1], frame.shape[0])
                    self._depth_obstacles = self.depth.find_obstacles(
                        disparity,
                        frame.shape[1],
                        frame.shape[0],
                        existing=out,
                        focal_x=self.focal_x,
                        principal_x=self.principal_x,
                    )
                except Exception as e:
                    print(f"[GPU_VISION] Depth pass failed: {type(e).__name__}: {e}")
                    self._depth_obstacles = []
            out = out + self._depth_obstacles

        need_blur = self.privacy_mode and any(d.get("label") == "person" for d in out)
        if (DRAW_DETECTION_BOXES and out) or need_blur:
            try:
                annotated = frame.copy()
                if self.privacy_mode:
                    fh, fw = annotated.shape[:2]
                    for det in out:
                        if det.get("label") == "person":
                            px = max(0, int(det.get("x", 0)))
                            py = max(0, int(det.get("y", 0)))
                            pw = min(fw - px, int(det.get("width", 0)))
                            ph = min(fh - py, int(det.get("height", 0)))
                            if pw > 2 and ph > 2:
                                roi = annotated[py:py + ph, px:px + pw]
                                cv2.GaussianBlur(roi, (51, 51), 0, dst=roi)
                if DRAW_DETECTION_BOXES and out:
                    draw_detections(annotated, out)
                ok, buf = cv2.imencode(".jpg", annotated,
                                       [int(cv2.IMWRITE_JPEG_QUALITY), BOX_JPEG_QUALITY])
                if ok:
                    return (out, buf.tobytes())
            except Exception as e:
                print(f"[GPU_VISION] Box overlay failed, sending the raw frame: "
                      f"{type(e).__name__}: {e}")

        return (out, data)
