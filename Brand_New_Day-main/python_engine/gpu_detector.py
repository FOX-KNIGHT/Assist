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
import time

import cv2
import numpy as np
from env_config import env_bool, env_float, env_int   # CFG-01

try:
    import onnxruntime as ort
    HAS_ORT = True
except ImportError:  # pragma: no cover - environment probe
    HAS_ORT = False


# --------------------------------------------------------------------------------------------
# Constants lifted from the C++ core. Changing one here without changing it there reintroduces
# exactly the cross-engine drift this module exists to avoid.
# --------------------------------------------------------------------------------------------
# SafetyConstants.h:14. Overridable because 0.50 is tuned for "don't cry wolf about a distant
# car", and the head-mounted phone case is the opposite problem: an object close enough to walk
# into fills much of the frame, is often cut off by the frame edge, and is seen from an angle
# under-represented in COCO — all of which push confidence DOWN exactly when the object matters
# most. Lowering to ~0.35 surfaces those at the cost of more false positives. Changing a safety
# threshold is a judgement call, so it is configuration rather than a new default.
YOLO_CONFIDENCE_THRESHOLD = env_float("YOLO_CONF_THRESHOLD", 0.50)
YOLO_NMS_IOU_THRESHOLD = 0.45         # SafetyConstants.h:15
MAX_MISSED_FRAMES = 5                 # SafetyConstants.h:30
TRACK_IOU_THRESHOLD = 0.25            # SafetyConstants.h:31
DEFAULT_FOCAL_LENGTH_PX = 520.0       # SafetyConstants.h:5
DEFAULT_FRAME_WIDTH = 640.0           # SafetyConstants.h:6
MODEL_INPUT_SIZE = 416                # HybridVisionEngine.cpp:296

# Speed cap from SafetyConstants.h:57. A monocular depth estimate that jitters by a few pixels
# produces enormous apparent closing velocities on small boxes; the C++ core caps them and so
# must this, or Julia gets handed a 900 m/s pedestrian and returns a TTC of nearly zero.
MAX_SPEED_CAP_MPS = 25.0

COCO_CLASSES = [
    "person", "bicycle", "car", "motorcycle", "airplane", "bus", "train", "truck", "boat",
    "traffic light", "fire hydrant", "stop sign", "parking meter", "bench", "bird", "cat",
    "dog", "horse", "sheep", "cow", "elephant", "bear", "zebra", "giraffe", "backpack",
    "umbrella", "handbag", "tie", "suitcase", "frisbee", "skis", "snowboard", "sports ball",
    "kite", "baseball bat", "baseball glove", "skateboard", "surfboard", "tennis racket",
    "bottle", "wine glass", "cup", "fork", "knife", "spoon", "bowl", "banana", "apple",
    "sandwich", "orange", "broccoli", "carrot", "hot dog", "pizza", "donut", "cake", "chair",
    "couch", "potted plant", "bed", "dining table", "toilet", "tv", "laptop", "mouse", "remote",
    "keyboard", "cell phone", "microwave", "oven", "toaster", "sink", "refrigerator", "book",
    "clock", "vase", "scissors", "teddy bear", "hair drier", "toothbrush",
]


def known_physical_height_m(label: str) -> float:
    """KinematicsEngine.cpp:19-28, substring matching and default included.

    The substring semantics matter and are not incidental: the C++ uses `find(...) != npos`, so
    "motorbike" matches the "bike" arm and Feature 21's rewritten "two-wheeler" matches nothing
    and takes the 1.5 default. Reproducing `find` rather than equality keeps the two engines
    agreeing on labels the Indic adapter invents.
    """
    lower = label.lower()
    if "car" in lower:
        return 1.4
    if "truck" in lower:
        return 2.8
    if "bus" in lower:
        return 3.2
    if "motorcycle" in lower or "bike" in lower:
        return 1.1
    if "dog" in lower or "animal" in lower:
        return 0.6
    if "overhang" in lower or "branch" in lower:
        return 0.3
    if "drop-off" in lower or "pothole" in lower:
        return 0.1
    return 1.5  # C++ default, commented there as "Default for person"


# HAZARD-01: the labels whose assumed height is a REAL entry above, not the 1.5 m catch-all.
#
# Monocular depth is `assumed_height * fy / box_height_px`. For a class in the table that is an
# estimate; for everything else it is arithmetic on a number nobody chose for that object, and its
# time-derivative (velocity, and therefore TTC) is worse than useless.
#
# Measured on a real desk scene: a toothbrush ~60 px tall is assumed 1.5 m and so read as 11.2 m
# away. Five pixels of ordinary box jitter on the next frame moved it to 10.4 m — an implied
# closing speed of 26 m/s, TTC 0.45 s, hazard_level 3 (CRITICAL). The user got
# "STOP. TOOTHBRUSH AHEAD.", AI confidence collapsed, and the Rust guardian dispatched an SOS.
# Nothing had moved. The chain is entirely manufactured by dividing by a guessed height.
#
# "person" is deliberately in this set: 1.5 m IS the C++ table's entry for a person (the default
# exists for that class), so a person's depth is as principled as a car's.
_KNOWN_HEIGHT_LABELS = ("car", "truck", "bus", "motorcycle", "bike", "dog", "animal",
                        "overhang", "branch", "drop-off", "pothole",
                        "person", "pedestrian")


def height_is_known(label: str) -> bool:
    """True when `known_physical_height_m` had a real entry for this label, rather than falling
    through to the catch-all. Substring matching, to match the C++ `find()` semantics."""
    lower = (label or "").lower()
    return any(k in lower for k in _KNOWN_HEIGHT_LABELS)


def estimate_dynamic_mass(label: str) -> float:
    """KinematicsEngine.cpp:73-83. 0.0 means unknown — main.py passes it to Julia as
    'estimate it from bbox volume' (see its A2 comment at the TTC dispatch)."""
    lower = label.lower()
    if "car" in lower:
        return 1500.0
    if "truck" in lower:
        return 3000.0
    if "bus" in lower:
        return 5000.0
    if "motorcycle" in lower or "bike" in lower:
        return 200.0
    if "dog" in lower or "animal" in lower:
        return 20.0
    if "person" in lower or "pedestrian" in lower:
        return 75.0
    return 0.0


def evaluate_threat(ttc: float, depth_z: float, lateral_x: float,
                   depth_is_trustworthy: bool = True) -> int:
    """KalmanTracker.cpp:20-31. Returns the ThreatLevel enum's integer value.

    ThreatLevel is LOW=0, MEDIUM=1, HIGH=2, CRITICAL=3 (KalmanTracker.h:12-17). main.py tests
    `hazard_level >= 3`, i.e. CRITICAL only — getting this scale wrong by one silently changes
    how much traffic reaches the Julia physics dispatch.
    """
    # HAZARD-01: both escalation rules below are driven by TTC, and TTC is depth divided by the
    # rate of change of depth. When the depth came from a GUESSED object height, both terms are
    # fiction and their quotient is confident fiction. Such a detection is capped at MEDIUM —
    # still spoken, still shown, still on the map, but it cannot trigger a STOP or an SOS.
    #
    # This is the same rule DEPTH-01 applies to intrinsics: a number the system cannot support is
    # not allowed to drive a safety decision. It does NOT silence anything — it stops an unknown
    # object from claiming a certainty the sensor never had.
    if not depth_is_trustworthy:
        return 1 if abs(lateral_x) <= 0.75 else 0

    if ttc <= 1.5 and abs(lateral_x) <= 0.6:
        return 3   # CRITICAL
    if ttc <= 3.0 and abs(lateral_x) <= 0.85:
        return 2   # HIGH
    if depth_z <= 2.2 and abs(lateral_x) <= 0.75:
        return 1   # MEDIUM
    return 0       # LOW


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
            providers.append("CPUExecutionProvider")

        opts = ort.SessionOptions()
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self.session = ort.InferenceSession(model_path, sess_options=opts, providers=providers)
        self.providers = self.session.get_providers()

        # `get_providers()` is NOT proof the GPU is running the graph. When a CUDA kernel fails to
        # initialise — a cuDNN version ORT's frontend cannot drive is the usual cause — ORT logs
        # "EP Error ... Falling back to CPUExecutionProvider and retrying", silently rebuilds the
        # session on CPU, and *still* lists CUDAExecutionProvider here. Observed on this machine
        # with cuDNN 9.25 against ORT 1.22. Reporting "on GPU" off that list would recreate the
        # exact silent-degradation bug this module was written to eliminate, so prove it with a
        # real inference instead of trusting the advertised list.
        self.on_gpu = False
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

        if not self.on_gpu:
            # Loud, because a silent CPU fallback here is worth ~10x and is the whole point of
            # this module. It still runs — a degraded detector beats no detector — but nobody
            # should have to guess which one they got.
            print(f"[GPU_VISION] WARNING: CUDA provider unavailable, running on CPU. "
                  f"Available providers: {available}")
        else:
            print(f"[GPU_VISION] YOLO11s on CUDAExecutionProvider. Providers: {self.providers}")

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
        if pred.shape[0] < pred.shape[1]:
            pred = pred.transpose()

        scores_all = pred[:, 4:]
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
        idx = cv2.dnn.NMSBoxes(boxes.tolist(), confidences.tolist(),
                               YOLO_CONFIDENCE_THRESHOLD, YOLO_NMS_IOU_THRESHOLD)
        if len(idx) == 0:
            return []
        idx = np.asarray(idx).flatten()

        fh, fw = frame.shape[:2]
        dets = []
        for i in idx:
            bx, by, bwi, bhi = boxes[i]
            # Clamp to the frame: a box running off the edge yields a truncated height, and the
            # pinhole depth divides by that height. An uncorrected 3px sliver at the frame edge
            # reads as a car 240 m away, which is wrong in the safe-looking direction.
            bx, by = max(0.0, bx), max(0.0, by)
            bwi = min(bwi, fw - bx)
            bhi = min(bhi, fh - by)
            if bwi <= 1 or bhi <= 1:
                continue
            cid = int(class_ids[i])
            dets.append({
                "bbox": (int(bx), int(by), int(bwi), int(bhi)),
                "label": COCO_CLASSES[cid] if cid < len(COCO_CLASSES) else f"class_{cid}",
                "confidence": float(confidences[i]),
            })
        return dets

    # -- tracking ----------------------------------------------------------------------------

    def _associate(self, dets, t: float):
        """Greedy IoU association using the C++ tracker's constants.

        Not a Kalman filter — the C++ KalmanTracker's 7-state filter stays where it is. What this
        must reproduce is *stable track ids across frames*, because main.py keys epistemic
        uncertainty (Feature 103) off `track_id` and forward-predicts depth off `velocity`. Ids
        that churn every frame would make both silently useless rather than visibly broken.
        """
        for tr in self._tracks:
            tr.missed += 1

        unmatched = []
        for det in dets:
            best, best_iou = None, TRACK_IOU_THRESHOLD
            for tr in self._tracks:
                if tr.label != det["label"]:
                    continue
                score = _iou(det["bbox"], tr.bbox)
                if score > best_iou:
                    best, best_iou = tr, score
            if best is None:
                unmatched.append(det)
            else:
                self._update_track(best, det, t)

        for det in unmatched:
            tr = _Track(self._next_id, det["bbox"], det["label"], det["confidence"], t)
            self._next_id += 1
            self._measure(tr, first=True, frame_width=self._frame_w)
            self._tracks.append(tr)

        self._tracks = [tr for tr in self._tracks if tr.missed <= MAX_MISSED_FRAMES]

    def set_intrinsics(self, fx: float, fy: float, cx: float, frame_width: int) -> None:
        """Adopt the camera's real intrinsics, already rescaled to the frame being processed.

        Idempotent and cheap — the caller may hand the same values in on every frame. Logs once
        on change so the switch from the fallback constant is visible in the boot log rather than
        being something you have to infer from distances looking different.
        """
        if fy <= 0 or fx <= 0:
            return
        if self.intrinsics_are_real and abs(fy - self.focal_y) < 1e-6:
            return
        self.focal_x, self.focal_y, self.principal_x = float(fx), float(fy), float(cx)
        self.intrinsics_are_real = True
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

    def _update_track(self, tr: _Track, det, t: float):
        dt = max(0.0, t - tr.last_t)
        tr.bbox = det["bbox"]
        tr.confidence = det["confidence"]
        tr.missed = 0
        tr.hits += 1
        tr.last_t = t
        self._measure(tr, first=False, dt=dt, frame_width=self._frame_w)

    # -- public contract ---------------------------------------------------------------------

    def process_frame(self, data: bytes, latency: float = 0.033):
        """Returns `(detections, frame_bytes)` — the same 2-tuple the C++ wrapper returns.

        `latency` is accepted for signature compatibility with the C++ wrapper; timing here comes
        from the wall clock between calls, which is what the velocity estimate actually needs.
        """
        frame = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if frame is None:
            return ([], data)
        self.last_frame_bgr = frame
        self._frame_w = frame.shape[1]
        self._frame_h = frame.shape[0]

        now = time.monotonic()
        raw = self._infer(frame)
        self._associate(raw, now)

        out = []
        for tr in self._tracks:
            if tr.missed > 0:
                continue  # only report tracks seen in this frame

            # KinematicsEngine.cpp:52-61 verbatim, including the 99.9 sentinel that main.py's
            # Julia dispatch and the C++ both read as "not closing".
            if tr.velocity_z < -0.15 and tr.depth_z > 0.1:
                ttc = tr.depth_z / abs(tr.velocity_z)
            else:
                ttc = 99.9

            x, y, w, h = tr.bbox
            _h_known = height_is_known(tr.label)
            out.append({
                "id": tr.id,
                "label": tr.label,
                "x": int(x), "y": int(y), "width": int(w), "height": int(h),
                "confidence": float(tr.confidence),
                "velocity": (float(tr.velocity_x), 0.0, float(tr.velocity_z)),
                # HAZARD-01: an object whose real height we do not know cannot escalate past
                # MEDIUM, because both its depth and the velocity derived from it are fiction.
                "hazard_level": evaluate_threat(ttc, tr.depth_z, tr.lateral_x,
                                                depth_is_trustworthy=_h_known),
                "depth_from_assumed_height": not _h_known,
                "time_to_collision": float(ttc),
                "mass": estimate_dynamic_mass(tr.label),
                "depth_m": float(tr.depth_z),
                "lateral_m": float(tr.lateral_x),
                "backend": "CUDA" if self.on_gpu else "CPU-Fallback",
                # DEPTH-01: downstream must be able to tell a measured distance from
                # one derived off the fallback focal length. Same honesty contract as
                # the session header's own `derived` flag.
                "depth_from_real_intrinsics": self.intrinsics_are_real,
            })

        # DEPTH-02: add class-agnostic obstacles YOLO has no vocabulary for.
        #
        # Cadence-gated and cached between runs: walls and doorframes do not move between two
        # consecutive frames at 30 fps, so re-running an 11 ms model on every one buys nothing.
        # Calibration is attempted every time the pass runs, because the scale is affine-invariant
        # and drifts — a stale k would quietly turn into a wrong distance.
        if self.depth is not None:
            self._depth_frame += 1
            if self._depth_frame % self._depth_every_n == 0:
                try:
                    disparity = self.depth.infer(frame)
                    self.depth.calibrate(disparity, out, frame.shape[1], frame.shape[0])
                    self._depth_obstacles = self.depth.find_obstacles(
                        disparity, frame.shape[1], frame.shape[0], existing=out)
                except Exception as e:
                    print(f"[GPU_VISION] Depth pass failed: {type(e).__name__}: {e}")
                    self._depth_obstacles = []
            out = out + self._depth_obstacles

        # UX-06: draw the boxes into the frame the dashboard will render. Returning the input
        # bytes untouched (what this used to do, and what MockBlindVision does) is why the feed
        # never showed a single box. Re-encode only when there is something to draw, so an empty
        # scene costs nothing.
        if DRAW_DETECTION_BOXES and out:
            try:
                annotated = frame.copy()
                draw_detections(annotated, out)
                ok, buf = cv2.imencode(".jpg", annotated,
                                       [int(cv2.IMWRITE_JPEG_QUALITY), BOX_JPEG_QUALITY])
                if ok:
                    return (out, buf.tobytes())
            except Exception as e:
                # An overlay failure must never cost the caller its detections.
                print(f"[GPU_VISION] Box overlay failed, sending the raw frame: "
                      f"{type(e).__name__}: {e}")

        # Privacy blur is the C++ core's other job for this return value; the real blur belongs
        # with the PRIVACY_ON/OFF command path, not on every frame.
        return (out, data)
