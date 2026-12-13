"""depth_estimator.py — class-agnostic near-obstacle detection (DEPTH-02).

Why this exists
---------------
`yolo11s.onnx` is trained on COCO's 80 classes, and that list was assembled for photo captioning,
not mobility. Checked explicitly against 28 common navigation hazards — wall, door, doorway,
stairs, step, kerb, pole, lamppost, signpost, pothole, branch, overhang, glass door, ledge,
drop-off, gate, fence, escalator, handrail, puddle, barrier, bollard and more — **none of them is
a COCO class**. The detector can name furniture, vehicles, animals and people; it cannot name the
things a white cane is for. No confidence threshold changes that, because there is no class to
lower a threshold on.

The C++ core had a partial answer — MOG2 background subtraction gave it a *class-agnostic* blob
signal — but that is motion-based, which on a head-mounted camera means the entire frame, and it
is exactly what made the CPU path collapse to 1-6 fps (LATENCY-08). `gpu_detector` dropped it, so
until now nothing in the GPU path could see an unnamed obstacle at all.

This module fills that gap with monocular depth instead of motion: Depth Anything V2 Small on the
GPU, ~11 ms at 252x252. It answers "is there something solid close in front of me", which is
class-independent and works on a wall.

What its numbers mean, and what they do not
-------------------------------------------
The model emits **relative inverse depth** (disparity-like): larger means NEARER. Verified rather
than assumed — on a street photo the bottom strip (road, close) reads 4.12 and the top strip (sky,
far) reads 0.81. It is *affine-invariant*: it does not know metres, and its scale changes from
frame to frame.

So a metre value is only produced when something in the frame can supply scale. When YOLO has
detected an object whose metric depth was computed from real camera intrinsics, that pairing —
a known metric depth and the disparity at the same pixels — fixes the scale factor `k` in
`Z = k / disparity`. With no such reference the module reports proximity **without inventing a
distance**, and flags it: `depth_is_relative: True`, `depth_m: None`. That is the repo's honesty
pattern (see CLAUDE.md Conventions) rather than a plausible-looking number, and it matters here
because every downstream consumer — the Julia TTC dispatch, the threat thresholds, the spoken
warning — treats `depth_m` as metres.
"""

import os

import cv2
import numpy as np
from env_config import env_bool, env_float, env_int   # CFG-01

try:
    import onnxruntime as ort
    HAS_ORT = True
except ImportError:  # pragma: no cover - environment probe
    HAS_ORT = False

# Multiples of 14 only (the ViT patch size); the model reshapes to 14*floor(size/14). Measured on
# an RTX 3050: 126 -> 6.2 ms, 252 -> 11.0 ms, 364 -> 22.1 ms, 518 -> 49.5 ms. 252 is the knee —
# ample for "is there a wall in front of me", and it leaves room inside the 50 ms frame budget.
DEPTH_INPUT_SIZE = env_int("DEPTH_INPUT_SIZE", 252)

# Run the depth pass every Nth frame. Structure (walls, doors, kerbs) does not move between
# consecutive frames at 30 fps, so a lower cadence costs nothing in practice and buys headroom.
DEPTH_EVERY_N = env_int("DEPTH_EVERY_N", 2)

# ImageNet normalisation, which is what this checkpoint was trained with.
_MEAN = np.array([0.485, 0.456, 0.406], np.float32)
_STD = np.array([0.229, 0.224, 0.225], np.float32)

# The walking corridor as a fraction of the frame: the middle horizontally, and the lower part
# vertically. Obstacles you are about to walk into are there; the upper corners are sky, ceiling
# and things you will pass to the side. Deliberately generous horizontally (a doorframe you are
# about to clip is not centred) and stopping short of the very bottom, which on a head-mounted
# phone is often the user's own body or the ground immediately underfoot.
CORRIDOR_X = (env_float("CORRIDOR_X0", 0.25), env_float("CORRIDOR_X1", 0.75))
CORRIDOR_Y = (env_float("CORRIDOR_Y0", 0.35), env_float("CORRIDOR_Y1", 0.92))

# A blob must occupy at least this fraction of the corridor before it is called an obstacle.
# Below it, the "obstacle" is depth-map noise or a texture edge, and narrating those is how a
# guidance system teaches its user to ignore it.
MIN_BLOB_FRACTION = env_float("DEPTH_MIN_BLOB_FRACTION", 0.04)

# The percentile used to ask "what is the nearest thing in this corridor at all". Deliberately
# very high rather than a selection threshold: see NEAR_RATIO for why selecting BY percentile was
# wrong.
NEAR_PERCENTILE = env_float("DEPTH_NEAR_PERCENTILE", 99.0)

# An obstacle is a region meaningfully NEARER than the corridor's own median depth. This ratio,
# not a percentile, is what selects it — and the distinction matters twice over.
#
# Selecting by percentile ("take the nearest 15%") is wrong in BOTH directions:
#   * it always selects something, so it reported an obstacle in 1108 of 1107 real frames — an
#     alarm that never stops is the same as no alarm, and worse, because it teaches the user to
#     ignore the voice;
#   * and it CANNOT see a small object, because the percentile only lands inside the near region
#     once that region exceeds 15% of the corridor. A thin pole or a doorframe edge a metre ahead
#     is a few percent of the corridor — precisely the hazard this module exists for, and
#     precisely what a percentile selector silently drops.
#
# A ratio against the median is independent of how much area the obstacle occupies, so a narrow
# pole and a whole wall are both caught. An empty corridor or a flat far wall has a near band only
# marginally above its own median (~1.0-1.1) and stays silent.
NEAR_RATIO = env_float("DEPTH_NEAR_RATIO", 1.35)

# When a metric scale IS available, an absolute ceiling as well: something 8 m away is not a
# near-obstacle warning however much it stands out from its surroundings.
MAX_OBSTACLE_M = env_float("DEPTH_MAX_OBSTACLE_M", 3.0)


class DepthEstimator:
    """Monocular relative-depth obstacle finder. Construction raises if the model is missing."""

    def __init__(self, model_path: str, providers: "list[str] | None" = None):
        if not HAS_ORT:
            raise RuntimeError("onnxruntime is not installed")
        if not os.path.exists(model_path):
            raise FileNotFoundError(f"Depth model not found at {model_path}")

        if hasattr(ort, "preload_dlls"):
            try:
                ort.preload_dlls()
            except Exception:
                pass

        available = ort.get_available_providers()
        if providers is None:
            providers = (["CUDAExecutionProvider"] if "CUDAExecutionProvider" in available else [])
            providers.append("CPUExecutionProvider")

        self.session = ort.InferenceSession(model_path, providers=providers)
        self.providers = self.session.get_providers()

        # Same lesson as GPU-01: `get_providers()` lists what was registered, not what actually
        # ran. Prove it, or a silent CPU fallback turns an 11 ms stage into a budget-eating one.
        self.on_gpu = False
        if "CUDAExecutionProvider" in self.providers:
            probe = np.zeros((1, 3, DEPTH_INPUT_SIZE, DEPTH_INPUT_SIZE), dtype=np.float32)
            try:
                self.session.run(None, {self.session.get_inputs()[0].name: probe})
                self.on_gpu = True
            except Exception as e:
                print(f"[DEPTH] CUDA registered but failed a probe inference "
                      f"({type(e).__name__}: {str(e)[:140]}). Rebuilding on CPU.")
                self.session = ort.InferenceSession(model_path,
                                                    providers=["CPUExecutionProvider"])
                self.providers = self.session.get_providers()

        self._inp = self.session.get_inputs()[0].name
        self.last_inference_ms = 0.0
        self.scale_k: "float | None" = None      # Z = scale_k / disparity, when calibrated
        print(f"[DEPTH] Depth Anything V2 Small on {self.providers[0]} "
              f"at {DEPTH_INPUT_SIZE}x{DEPTH_INPUT_SIZE}"
              f"{'' if self.on_gpu else ' (CPU — expect ~5x the latency)'}")

    # -- inference ---------------------------------------------------------------------------

    def infer(self, frame_bgr) -> np.ndarray:
        """Relative inverse depth at the model's resolution. Larger = nearer."""
        import time
        small = cv2.resize(frame_bgr, (DEPTH_INPUT_SIZE, DEPTH_INPUT_SIZE),
                           interpolation=cv2.INTER_AREA)
        x = cv2.cvtColor(small, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
        x = (x - _MEAN) / _STD
        x = np.ascontiguousarray(x.transpose(2, 0, 1)[None])
        t0 = time.perf_counter()
        out = self.session.run(None, {self._inp: x})[0]
        self.last_inference_ms = (time.perf_counter() - t0) * 1000.0
        return np.squeeze(out)

    # -- metric scale ------------------------------------------------------------------------

    def calibrate(self, disparity: np.ndarray, detections, frame_w: int, frame_h: int) -> bool:
        """Fit `Z = k / disparity` from YOLO boxes whose metric depth is trustworthy.

        Only uses detections whose depth came from REAL camera intrinsics — calibrating against a
        distance that was itself derived from a guessed focal length would launder a guess into
        something that looks measured. Returns True if a scale was established this frame.
        """
        dh, dw = disparity.shape[:2]
        samples = []
        for det in detections:
            if not det.get("depth_from_real_intrinsics"):
                continue
            z = det.get("depth_m")
            if not isinstance(z, (int, float)) or z <= 0.2 or z > 30.0:
                continue
            # Map the box into disparity-map coordinates and sample its middle, avoiding the
            # border pixels where the box overlaps background.
            x0 = int((det.get("x", 0) + det.get("width", 0) * 0.3) / max(1, frame_w) * dw)
            x1 = int((det.get("x", 0) + det.get("width", 0) * 0.7) / max(1, frame_w) * dw)
            y0 = int((det.get("y", 0) + det.get("height", 0) * 0.3) / max(1, frame_h) * dh)
            y1 = int((det.get("y", 0) + det.get("height", 0) * 0.7) / max(1, frame_h) * dh)
            x0, x1 = max(0, min(x0, dw - 1)), max(1, min(x1, dw))
            y0, y1 = max(0, min(y0, dh - 1)), max(1, min(y1, dh))
            if x1 <= x0 or y1 <= y0:
                continue
            patch = disparity[y0:y1, x0:x1]
            if patch.size == 0:
                continue
            v = float(np.median(patch))
            if v > 1e-3:
                samples.append(z * v)

        if not samples:
            return False
        # Median over objects: one mis-sized box (a truncated person at the frame edge) should not
        # rescale the whole map.
        self.scale_k = float(np.median(samples))
        return True

    # -- obstacles ---------------------------------------------------------------------------

    def find_obstacles(self, disparity: np.ndarray, frame_w: int, frame_h: int,
                       existing=(), max_obstacles: int = 3) -> list:
        """Near blobs in the walking corridor that YOLO did not already name.

        Returns detection dicts in the SAME shape `gpu_detector` produces, so everything
        downstream — hazard sorting, the Julia dispatch, the spoken warning, the box overlay —
        consumes them with no special casing.
        """
        dh, dw = disparity.shape[:2]
        cx0, cx1 = int(CORRIDOR_X[0] * dw), int(CORRIDOR_X[1] * dw)
        cy0, cy1 = int(CORRIDOR_Y[0] * dh), int(CORRIDOR_Y[1] * dh)
        corridor = disparity[cy0:cy1, cx0:cx1]
        if corridor.size == 0:
            return []

        # "Near" is relative to this frame's own corridor, not an absolute value: the model's
        # scale drifts frame to frame, so a fixed threshold would flicker on and off.
        corridor_median = float(np.median(corridor))
        if corridor_median <= 1e-3:
            return []
        # Is there anything meaningfully near at all? p99 rather than max, so one hot pixel of
        # model noise cannot open the gate on its own.
        nearest = float(np.percentile(corridor, NEAR_PERCENTILE))
        if (nearest / corridor_median) < NEAR_RATIO:
            # An empty corridor or a flat far wall. Silence here is the difference between a
            # warning and a running commentary.
            return []
        # Select by ratio, NOT by percentile — this is what lets a small-but-close object through.
        threshold = corridor_median * NEAR_RATIO
        mask = (corridor >= threshold).astype(np.uint8)
        # Close small holes so one obstacle is one blob rather than a constellation.
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))

        n, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
        min_area = MIN_BLOB_FRACTION * corridor.size
        sx, sy = frame_w / float(dw), frame_h / float(dh)

        out = []
        for i in range(1, n):
            area = stats[i, cv2.CC_STAT_AREA]
            if area < min_area:
                continue
            bx, by = stats[i, cv2.CC_STAT_LEFT], stats[i, cv2.CC_STAT_TOP]
            bw, bh = stats[i, cv2.CC_STAT_WIDTH], stats[i, cv2.CC_STAT_HEIGHT]
            blob = corridor[by:by + bh, bx:bx + bw]
            if blob.size == 0:
                continue
            # The nearest part of the blob is what you would hit, so take a high percentile.
            v = float(np.percentile(blob, 90))
            # Per-blob check as well as the corridor-wide one above: one genuinely close object
            # raises the corridor's own threshold, and the other blobs it drags along with it are
            # not themselves close.
            if v / corridor_median < NEAR_RATIO:
                continue

            # Back to full-frame pixels.
            fx0 = int((cx0 + bx) * sx)
            fy0 = int((cy0 + by) * sy)
            fw = int(bw * sx)
            fh = int(bh * sy)

            # Skip anything a YOLO box already covers — the user does not need "obstacle" narrated
            # on top of "person", and a duplicate box makes the overlay unreadable.
            if _overlaps_any((fx0, fy0, fw, fh), existing, 0.45):
                continue

            depth_m = (self.scale_k / v) if (self.scale_k and v > 1e-3) else None
            if depth_m is not None and depth_m > MAX_OBSTACLE_M:
                continue
            det = {
                "id": -1,
                "label": "obstacle",
                "x": fx0, "y": fy0, "width": fw, "height": fh,
                # Not a classifier score. Area within the corridor is the only confidence-like
                # quantity here, and calling it that would overstate what it is.
                "confidence": float(min(1.0, area / float(corridor.size) * 4.0)),
                "velocity": (0.0, 0.0, 0.0),
                "time_to_collision": 99.9,
                "mass": 0.0,
                "lateral_m": 0.0,
                "backend": "depth-anything-v2-small",
                "source": "depth",
                "depth_from_real_intrinsics": False,
                # The flag downstream must honour: with no scale reference in frame this is a
                # proximity ranking, not a distance.
                "depth_is_relative": depth_m is None,
                "relative_proximity": v,
            }
            if depth_m is not None:
                det["depth_m"] = float(depth_m)
                from gpu_detector import evaluate_threat
                det["hazard_level"] = evaluate_threat(99.9, float(depth_m), 0.0)
            else:
                det["depth_m"] = None
                # Without metres there is no principled threat level. MEDIUM says "something is
                # close in your path" without claiming a distance it cannot support.
                det["hazard_level"] = 1
            out.append(det)

        out.sort(key=lambda d: -d["relative_proximity"])
        return out[:max_obstacles]


def _overlaps_any(box, others, threshold: float) -> bool:
    """True when `box` is mostly inside one of `others` — intersection over BOX area, not IoU.

    IoU is the wrong test here: a small depth blob sitting on a large person box has a low IoU but
    is entirely explained by that person.
    """
    bx, by, bw, bh = box
    barea = float(max(1, bw * bh))
    for o in others:
        ox, oy = o.get("x", 0), o.get("y", 0)
        ow, oh = o.get("width", 0), o.get("height", 0)
        ix = max(0, min(bx + bw, ox + ow) - max(bx, ox))
        iy = max(0, min(by + bh, oy + oh) - max(by, oy))
        if ix * iy / barea >= threshold:
            return True
    return False
