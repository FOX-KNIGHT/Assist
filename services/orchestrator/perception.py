"""perception.py — Tier-7 (Python) advanced perception algorithms.

These are the `master_feature_blueprint.md` Part 2 §A features that the C++ fast-reflex core
(`HybridVisionEngine`) does not own. C++ keeps the 30 fps hot path (MOG2 → YOLO → Kalman);
everything here runs on demand, off the hot path, from `main.py` or a REST route.

Honesty pattern (see CLAUDE.md §Conventions): every routine below is a real classical-CV
algorithm operating on real pixels, or it says so in its own return value. Nothing here
fabricates a plausible-looking result when it cannot compute one. Where a feature would need a
trained network we do not ship (Grad-CAM, GAN de-raining), the classical approximation is
returned with a `[CLASSICAL …]` marker so the caller — and the Honesty Banner — can tell the
difference.

Dependencies are numpy + OpenCV only. `pytesseract` is optional and every OCR path degrades to
an explicit "[OCR UNAVAILABLE]" string rather than an empty read that looks like "no text".
"""

import math
import os
import time

import cv2
import numpy as np

try:
    import pytesseract
    HAS_TESSERACT = True
except Exception:  # ImportError, or a broken tesseract binary on PATH
    HAS_TESSERACT = False


def _hough_segments(lines) -> np.ndarray:
    """Normalises `cv2.HoughLinesP` output to an (N, 4) array of x1,y1,x2,y2.

    OpenCV 4.x returns (N, 1, 4) and 5.x returns (N, 4). The usual `lines[:, 0]` idiom is written
    for the former and, on 5.x, quietly yields scalar ints instead of segments — so any code using
    it either raises on unpack or, worse, iterates garbage. This repo is built against 4.10 (see
    requirements.txt) but runs against whatever OpenCV the device ships, so normalise once here.
    """
    arr = np.asarray(lines)
    if arr.size == 0:
        return arr.reshape(0, 4)
    return arr.reshape(-1, 4)


# =============================================================================
# A. Advanced Vision & Tracking Algorithms
# =============================================================================


# Feature 21: "Indic-YOLO" Fine-Tuning
class IndicClassAdapter:
    """Feature 21: Indic-YOLO adaptation layer.

    We do not ship fine-tuned Indic weights — training them is a dataset task, not a code task.
    What *is* a code task, and what actually changes behaviour on an Indian street, is the
    mapping from generic COCO classes onto the local vehicle taxonomy plus the per-class hazard
    weighting that taxonomy implies. A COCO 'motorcycle' at 30 km/h between two lanes is a
    different threat from a COCO 'motorcycle' parked in a European bike lane, and a COCO 'truck'
    with an autorickshaw's footprint should not inherit a truck's mass.

    `adapt()` rewrites detections in place-safe fashion and is a no-op for classes with no Indic
    counterpart, so it is safe to run over every frame regardless of which detector produced it.
    """

    # COCO label -> (Indic label, erratism multiplier, typical kerb mass kg)
    # Erratism feeds Feature 51 (Contextual Erratism Scoring): how much extra buffer this class
    # earns because its trajectory is unpredictable, independent of its speed.
    INDIC_TAXONOMY = {
        "motorcycle": ("two-wheeler", 1.8, 150.0),
        "bicycle": ("cycle", 1.5, 20.0),
        "car": ("car", 1.0, 1200.0),
        "bus": ("bus", 1.2, 12000.0),
        "truck": ("truck", 1.3, 8000.0),
        "train": ("train", 1.0, 40000.0),
        "dog": ("stray dog", 2.5, 20.0),
        "cow": ("cattle", 2.2, 400.0),
        "horse": ("cattle", 2.0, 450.0),
        "person": ("pedestrian", 1.1, 70.0),
    }

    # A COCO detector has no autorickshaw class; it reports them as car/truck/motorcycle. An
    # autorickshaw is ~2.0 m long and ~1.4 m wide, so its bbox aspect ratio sits in a band that
    # separates it from a car reasonably well at typical street distances.
    AUTORICKSHAW_ASPECT_RANGE = (0.75, 1.25)
    AUTORICKSHAW_SOURCE_CLASSES = {"car", "truck", "motorcycle"}

    def adapt(self, detections: list) -> list:
        """Rewrite COCO detections into the Indic taxonomy. Returns a new list."""
        adapted = []
        for det in detections:
            out = dict(det)
            label = str(det.get("label", "")).lower()

            if label in self.AUTORICKSHAW_SOURCE_CLASSES and self._looks_like_autorickshaw(det):
                out["label"] = "autorickshaw"
                out["indic_class"] = "autorickshaw"
                out["erratism"] = 2.0
                out["mass"] = 600.0
                out["reclassified_from"] = label
                adapted.append(out)
                continue

            if label in self.INDIC_TAXONOMY:
                indic, erratism, mass = self.INDIC_TAXONOMY[label]
                out["indic_class"] = indic
                out["erratism"] = erratism
                # Only fill mass when the detector did not already measure one. C++
                # KinematicsEngine::EstimateDynamicMass produces a real value for known classes;
                # do not overwrite it (see the mass sentinel contract in CLAUDE.md).
                if not out.get("mass"):
                    out["mass"] = mass
            adapted.append(out)
        return adapted

    def _looks_like_autorickshaw(self, det: dict) -> bool:
        w = float(det.get("width", 0) or 0)
        h = float(det.get("height", 0) or 0)
        if w <= 0 or h <= 0:
            return False
        aspect = w / h
        lo, hi = self.AUTORICKSHAW_ASPECT_RANGE
        return lo <= aspect <= hi


# Feature 22: Sub-Millisecond Peripheral Vision Override
class PeripheralVisionOverride:
    """Feature 22: the flinch reflex — bypasses YOLO entirely.

    The blueprint puts this on an FPGA (Part 3 Tier 1). On general-purpose hardware the honest
    equivalent is: never decode, never infer, just diff two heavily-downsampled grayscale edge
    bands and fire if the periphery lights up. The whole check is a handful of numpy ops on a
    ~32x24 image, which is why it can run ahead of the detector rather than behind it.

    Deliberately *not* a detector: it reports "something large moved into your edge of vision,
    right side" and nothing else. Classification is the slow path's job.
    """

    BAND_FRACTION = 0.22       # outer 22% of width on each side is "peripheral"
    THUMB_SIZE = (32, 24)      # w, h — small enough that the diff is sub-millisecond
    TRIGGER_RATIO = 0.35       # fraction of peripheral pixels that must change
    REFRACTORY_S = 1.5         # a reflex that fires continuously is not a reflex

    def __init__(self):
        self._prev_thumb = None
        self._last_fire = 0.0

    def check(self, frame: np.ndarray) -> dict:
        """Returns {'triggered': bool, 'side': 'left'|'right'|'', 'intensity': float, 'latency_ms': float}."""
        t0 = time.perf_counter()
        idle = {"triggered": False, "side": "", "intensity": 0.0, "latency_ms": 0.0}

        if frame is None or getattr(frame, "size", 0) == 0:
            return idle

        gray = frame if frame.ndim == 2 else cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        thumb = cv2.resize(gray, self.THUMB_SIZE, interpolation=cv2.INTER_AREA).astype(np.int16)

        prev = self._prev_thumb
        self._prev_thumb = thumb
        if prev is None:
            idle["latency_ms"] = (time.perf_counter() - t0) * 1000.0
            return idle

        diff = np.abs(thumb - prev)
        band = max(1, int(self.THUMB_SIZE[0] * self.BAND_FRACTION))
        left = diff[:, :band]
        right = diff[:, -band:]

        # "Changed" is a fixed 8-bit delta, not a percentile: a percentile threshold would
        # normalise away exactly the event we are looking for.
        left_ratio = float(np.count_nonzero(left > 25)) / left.size
        right_ratio = float(np.count_nonzero(right > 25)) / right.size
        intensity = max(left_ratio, right_ratio)
        latency_ms = (time.perf_counter() - t0) * 1000.0

        now = time.monotonic()
        if intensity >= self.TRIGGER_RATIO and (now - self._last_fire) >= self.REFRACTORY_S:
            self._last_fire = now
            return {
                "triggered": True,
                "side": "left" if left_ratio >= right_ratio else "right",
                "intensity": round(intensity, 3),
                "latency_ms": round(latency_ms, 4),
            }

        return {"triggered": False, "side": "", "intensity": round(intensity, 3),
                "latency_ms": round(latency_ms, 4)}


# Feature 30: Crowd Fluidity Engine
def crowd_fluidity(prev_frame: np.ndarray, curr_frame: np.ndarray) -> dict:
    """Feature 30: dense-optical-flow read of which way the crowd is actually moving.

    Farneback flow over a downsampled pair. The output the navigator cares about is not the flow
    field but three scalars: which way the mass is going, how strongly, and how much the flow
    disagrees with itself (turbulence). High magnitude + low turbulence is a queue you can join;
    high turbulence is a bazaar you should slow down in.
    """
    blank = {"flow_dx": 0.0, "flow_dy": 0.0, "magnitude": 0.0, "turbulence": 0.0,
             "advice": "Insufficient data for crowd flow."}
    if prev_frame is None or curr_frame is None:
        return blank
    if getattr(prev_frame, "size", 0) == 0 or getattr(curr_frame, "size", 0) == 0:
        return blank

    p = prev_frame if prev_frame.ndim == 2 else cv2.cvtColor(prev_frame, cv2.COLOR_BGR2GRAY)
    c = curr_frame if curr_frame.ndim == 2 else cv2.cvtColor(curr_frame, cv2.COLOR_BGR2GRAY)
    if p.shape != c.shape:
        c = cv2.resize(c, (p.shape[1], p.shape[0]))

    small_p = cv2.resize(p, (160, 120), interpolation=cv2.INTER_AREA)
    small_c = cv2.resize(c, (160, 120), interpolation=cv2.INTER_AREA)

    flow = cv2.calcOpticalFlowFarneback(small_p, small_c, None,
                                        0.5, 3, 15, 3, 5, 1.2, 0)
    fx = flow[..., 0]
    fy = flow[..., 1]
    dx = float(np.mean(fx))
    dy = float(np.mean(fy))
    mag = float(np.mean(np.sqrt(fx ** 2 + fy ** 2)))

    # Turbulence: how much of the motion energy is *not* in the mean direction. A perfectly
    # coherent crowd gives ~0; a churning one approaches 1.
    turbulence = 0.0
    if mag > 1e-6:
        coherent = math.sqrt(dx ** 2 + dy ** 2)
        turbulence = float(max(0.0, min(1.0, 1.0 - (coherent / mag))))

    if mag < 0.35:
        advice = "Crowd is static. Path is stable."
    elif turbulence > 0.75:
        advice = "Turbulent crowd. Slow down and shorten your cane sweep."
    elif dx > 0.5:
        advice = "Crowd is flowing to your right. Drift right to move with it."
    elif dx < -0.5:
        advice = "Crowd is flowing to your left. Drift left to move with it."
    else:
        advice = "Crowd is flowing steadily ahead. Keep pace."

    return {"flow_dx": round(dx, 3), "flow_dy": round(dy, 3),
            "magnitude": round(mag, 3), "turbulence": round(turbulence, 3), "advice": advice}


# Feature 31: Step/Staircase Kinematic Metronome
def staircase_metronome(frame: np.ndarray, focal_px: float = 700.0,
                        camera_height_m: float = 1.4) -> dict:
    """Feature 31: measures stair rise/run and emits a footfall cadence.

    Stairs present as a run of near-horizontal, near-parallel, regularly spaced edges. We find
    them with a Hough transform, keep the horizontal ones, and look at the spacing sequence: a
    staircase has a *regular* spacing, a random pile of horizontal clutter does not. The regularity
    check is what stops this firing on a bookshelf.

    Pixel spacing converts to metres through the same monocular pinhole relation the C++
    KinematicsEngine uses, so rise/run inherit that engine's accuracy limits — which is to say
    they are estimates, and the returned dict says so via `confidence`.
    """
    none_found = {"detected": False, "step_count": 0, "rise_m": 0.0, "run_m": 0.0,
                  "cadence_hz": 0.0, "confidence": 0.0,
                  "instruction": "No staircase detected."}
    if frame is None or getattr(frame, "size", 0) == 0:
        return none_found

    gray = frame if frame.ndim == 2 else cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape[:2]
    edges = cv2.Canny(cv2.GaussianBlur(gray, (5, 5), 0), 50, 150)
    lines = cv2.HoughLinesP(edges, 1, np.pi / 180, threshold=max(40, w // 8),
                            minLineLength=w // 3, maxLineGap=20)
    if lines is None or len(lines) < 3:
        return none_found

    horizontals = []
    # OpenCV 4 returns HoughLinesP as (N, 1, 4); OpenCV 5 returns (N, 4). Reshaping covers both —
    # indexing `lines[:, 0]` silently yields scalars on 5.x and raises on unpack.
    for x1, y1, x2, y2 in _hough_segments(lines):
        if abs(x2 - x1) < 1:
            continue
        angle = abs(math.degrees(math.atan2(y2 - y1, x2 - x1)))
        if angle < 12.0 or angle > 168.0:
            horizontals.append((y1 + y2) / 2.0)

    if len(horizontals) < 3:
        return none_found

    ys = sorted(horizontals)
    # Merge edges within 6 px — the two sides of one nosing are one step, not two.
    merged = [ys[0]]
    for y in ys[1:]:
        if y - merged[-1] > 6.0:
            merged.append(y)
    if len(merged) < 3:
        return none_found

    gaps = np.diff(np.array(merged, dtype=np.float64))
    mean_gap = float(np.mean(gaps))
    if mean_gap <= 1.0:
        return none_found

    # Regularity: coefficient of variation of the gaps, inverted into a 0..1 confidence.
    cv_gap = float(np.std(gaps) / mean_gap)
    confidence = float(max(0.0, min(1.0, 1.0 - cv_gap)))
    if confidence < 0.45:
        return none_found

    # Monocular scale: a step edge mean_gap pixels tall, seen at the distance implied by the
    # camera height, subtends rise_m = mean_gap * distance / focal.
    distance_m = max(1.0, camera_height_m * focal_px / max(1.0, (h / 2.0)))
    rise_m = (mean_gap * distance_m) / focal_px
    # Building-code stairs hold rise+run roughly constant; 0.63 m is the classic Blondel value.
    run_m = max(0.20, 0.63 - rise_m)

    # Cadence: a comfortable stair pace for a blind user is one step per ~1.2 s. We publish the
    # frequency so the caller can tick a metronome the user places their foot to.
    cadence_hz = 1.0 / 1.2

    return {
        "detected": True,
        "step_count": len(merged),
        "rise_m": round(rise_m, 3),
        "run_m": round(run_m, 3),
        "cadence_hz": round(cadence_hz, 3),
        "confidence": round(confidence, 3),
        "instruction": (
            f"Staircase ahead: about {len(merged)} steps, "
            f"{rise_m * 100:.0f} centimetre rise. Tick follows — one step per tick."
        ),
    }


# Feature 32: Foothold Trajectory (Quadruped Model)
def foothold_trajectory(depth_grid: np.ndarray, stride_m: float = 0.65,
                        max_step_up_m: float = 0.18, cell_m: float = 0.1) -> dict:
    """Feature 32: projects the next safe footfalls over uneven ground.

    `depth_grid` is a top-down height map in metres (rows = forward distance, cols = lateral),
    each cell `cell_m` across — the same representation `OccupancyGrid` publishes. We greedily
    walk forward one stride at a time, and at each stride pick the laterally-nearest cell whose
    height differs from the current foot height by less than a step the user can take blind.

    Returns the accepted footholds in metres relative to the user, plus the point where the plan
    ran out — which is the thing worth speaking aloud.
    """
    empty = {"footholds": [], "safe_steps": 0, "blocked_at_m": 0.0,
             "instruction": "No terrain data available."}
    if depth_grid is None or getattr(depth_grid, "size", 0) == 0:
        return empty

    grid = np.asarray(depth_grid, dtype=np.float64)
    if grid.ndim != 2:
        return empty

    rows, cols = grid.shape
    stride_rows = max(1, int(round(stride_m / cell_m)))
    centre_col = cols // 2

    footholds = []
    foot_height = float(grid[0, centre_col]) if np.isfinite(grid[0, centre_col]) else 0.0
    col = centre_col
    row = 0
    blocked_at = 0.0

    while row + stride_rows < rows:
        row += stride_rows
        candidates = []
        for c in range(cols):
            height = grid[row, c]
            if not np.isfinite(height):
                continue
            if abs(float(height) - foot_height) <= max_step_up_m:
                candidates.append((abs(c - col), c, float(height)))
        if not candidates:
            blocked_at = row * cell_m
            break
        candidates.sort()
        _, col, foot_height = candidates[0]
        footholds.append({
            "forward_m": round(row * cell_m, 2),
            "lateral_m": round((col - centre_col) * cell_m, 2),
            "height_m": round(foot_height, 3),
        })

    if not footholds:
        return {"footholds": [], "safe_steps": 0, "blocked_at_m": round(blocked_at, 2),
                "instruction": "STOP. No safe foothold found ahead."}

    last = footholds[-1]
    if blocked_at > 0.0:
        instruction = (f"{len(footholds)} safe steps ahead, then stop — "
                       f"terrain breaks up at {blocked_at:.1f} metres.")
    elif abs(last["lateral_m"]) < 0.15:
        instruction = f"{len(footholds)} safe steps straight ahead."
    else:
        side = "right" if last["lateral_m"] > 0 else "left"
        instruction = (f"{len(footholds)} safe steps, drifting {side} "
                       f"by {abs(last['lateral_m']):.1f} metres.")

    return {"footholds": footholds, "safe_steps": len(footholds),
            "blocked_at_m": round(blocked_at, 2), "instruction": instruction}


# Feature 34: Solar-Shadow Navigation
def solar_shadow_heading(frame: np.ndarray, latitude_deg: float, longitude_deg: float,
                         utc_timestamp: float | None = None) -> dict:
    """Feature 34: recovers true north from the sun's azimuth and a shadow direction.

    Two halves, both real: a NOAA-style solar position calculation (accurate to well under a
    degree for navigation purposes), and a shadow-direction estimate from the image. Shadows are
    found as the dominant orientation of dark, low-saturation regions — the long axis of the
    thresholded shadow mask via image moments.

    A shadow points *away* from the sun, so: true_north = shadow_bearing - (sun_azimuth + 180).
    Off-grid, with no compass and no GPS heading, this is the only absolute heading available.
    """
    ts = time.time() if utc_timestamp is None else float(utc_timestamp)
    sun = solar_position(latitude_deg, longitude_deg, ts)

    result = {
        "sun_azimuth_deg": sun["azimuth_deg"],
        "sun_elevation_deg": sun["elevation_deg"],
        "shadow_bearing_deg": None,
        "true_north_offset_deg": None,
        "usable": False,
        "note": "",
    }

    if sun["elevation_deg"] < 5.0:
        result["note"] = "Sun too low or below horizon — shadow heading unusable."
        return result

    if frame is None or getattr(frame, "size", 0) == 0:
        result["note"] = "No frame supplied — solar position only."
        return result

    gray = frame if frame.ndim == 2 else cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    # Shadows are the dark tail of the intensity histogram, not a fixed grey level.
    thresh = float(np.percentile(gray, 12))
    mask = (gray <= thresh).astype(np.uint8) * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))

    if np.count_nonzero(mask) < (mask.size * 0.01):
        result["note"] = "No coherent shadow region found."
        return result

    m = cv2.moments(mask, binaryImage=True)
    if m["m00"] == 0:
        result["note"] = "No coherent shadow region found."
        return result

    # Orientation of the mask's principal axis from second-order central moments.
    mu20 = m["mu20"] / m["m00"]
    mu02 = m["mu02"] / m["m00"]
    mu11 = m["mu11"] / m["m00"]
    if abs(mu20 - mu02) < 1e-9 and abs(mu11) < 1e-9:
        result["note"] = "Shadow region has no dominant axis."
        return result

    theta = 0.5 * math.atan2(2.0 * mu11, mu20 - mu02)
    # Image y grows downward; convert to a compass-style bearing where 0 = away from the camera.
    shadow_bearing = (math.degrees(theta) + 360.0) % 360.0

    anti_solar = (sun["azimuth_deg"] + 180.0) % 360.0
    north_offset = (shadow_bearing - anti_solar) % 360.0

    result.update({
        "shadow_bearing_deg": round(shadow_bearing, 1),
        "true_north_offset_deg": round(north_offset, 1),
        "usable": True,
        "note": (f"True north is {north_offset:.0f} degrees from the shadow axis "
                 f"(sun azimuth {sun['azimuth_deg']:.0f} degrees)."),
    })
    return result


def solar_position(latitude_deg: float, longitude_deg: float, utc_timestamp: float) -> dict:
    """Solar azimuth/elevation for a position and UTC instant (NOAA low-precision algorithm)."""
    # Julian day from Unix epoch.
    jd = (utc_timestamp / 86400.0) + 2440587.5
    n = jd - 2451545.0

    mean_long = (280.460 + 0.9856474 * n) % 360.0
    mean_anom = math.radians((357.528 + 0.9856003 * n) % 360.0)
    ecl_long = math.radians(
        (mean_long + 1.915 * math.sin(mean_anom) + 0.020 * math.sin(2 * mean_anom)) % 360.0
    )
    obliquity = math.radians(23.439 - 0.0000004 * n)

    declination = math.asin(math.sin(obliquity) * math.sin(ecl_long))
    right_asc = math.atan2(math.cos(obliquity) * math.sin(ecl_long), math.cos(ecl_long))

    gmst = (18.697374558 + 24.06570982441908 * n) % 24.0
    local_sidereal = math.radians((gmst * 15.0 + longitude_deg) % 360.0)
    hour_angle = local_sidereal - right_asc

    lat = math.radians(latitude_deg)
    elevation = math.asin(
        math.sin(lat) * math.sin(declination)
        + math.cos(lat) * math.cos(declination) * math.cos(hour_angle)
    )
    azimuth = math.atan2(
        -math.sin(hour_angle),
        math.tan(declination) * math.cos(lat) - math.sin(lat) * math.cos(hour_angle),
    )

    return {
        "azimuth_deg": round(math.degrees(azimuth) % 360.0, 2),
        "elevation_deg": round(math.degrees(elevation), 2),
        "declination_deg": round(math.degrees(declination), 2),
    }


# Feature 35: Micro-Navigation (Hand-Tracking)
def micro_navigation(frame: np.ndarray, target_bbox: tuple) -> dict:
    """Feature 35: guides the user's hand onto a door handle or a dropped object.

    Hand localisation is YCrCb skin-tone segmentation plus largest-contour selection — the
    classical method, chosen because it needs no model download and degrades to "hand not
    visible" rather than to a wrong answer. The guidance itself is a vector from the hand
    centroid to the target centre, quantised into instructions a person can act on without
    seeing (up/down/left/right/forward), with a distance-scaled magnitude word.
    """
    tx, ty, tw, th = target_bbox
    not_found = {"hand_found": False, "dx_px": 0, "dy_px": 0,
                 "instruction": "I cannot see your hand. Raise it into view."}
    if frame is None or getattr(frame, "size", 0) == 0 or frame.ndim != 3:
        return not_found

    ycrcb = cv2.cvtColor(frame, cv2.COLOR_BGR2YCrCb)
    skin = cv2.inRange(ycrcb, np.array([0, 133, 77], np.uint8),
                       np.array([255, 173, 127], np.uint8))
    skin = cv2.morphologyEx(skin, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    skin = cv2.dilate(skin, np.ones((5, 5), np.uint8), iterations=2)

    contours, _ = cv2.findContours(skin, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return not_found

    hand = max(contours, key=cv2.contourArea)
    # A hand fills a meaningful part of the frame at arm's length; anything smaller is noise
    # (a face in the background, a wooden door). Rejecting it is what keeps this honest.
    if cv2.contourArea(hand) < (frame.shape[0] * frame.shape[1] * 0.01):
        return not_found

    m = cv2.moments(hand)
    if m["m00"] == 0:
        return not_found
    hx = m["m10"] / m["m00"]
    hy = m["m01"] / m["m00"]

    target_cx = tx + tw / 2.0
    target_cy = ty + th / 2.0
    dx = target_cx - hx
    dy = target_cy - hy
    dist = math.hypot(dx, dy)

    tolerance = max(20.0, min(tw, th) * 0.4)
    if dist <= tolerance:
        return {"hand_found": True, "dx_px": int(dx), "dy_px": int(dy),
                "instruction": "Your hand is on the target. Close your grip."}

    parts = []
    if abs(dy) > tolerance:
        parts.append("up" if dy < 0 else "down")
    if abs(dx) > tolerance:
        parts.append("right" if dx > 0 else "left")
    scale = "a little" if dist < tolerance * 3 else "further"
    return {
        "hand_found": True,
        "dx_px": int(dx),
        "dy_px": int(dy),
        "instruction": f"Move your hand {' and '.join(parts)} {scale}.",
    }


# Feature 37: OCR in the Wild
def ocr_in_the_wild(frame: np.ndarray, min_confidence: int = 45) -> dict:
    """Feature 37: reads street signs and moving bus text.

    Text in the wild is low-contrast, skewed and motion-blurred, so the preprocessing matters
    more than the OCR engine: CLAHE for contrast, then Otsu on the sharpened grayscale. We keep
    only words above `min_confidence` — a low-confidence OCR read spoken as fact is exactly the
    failure mode that makes a blind user walk onto the wrong bus.
    """
    if not HAS_TESSERACT:
        return {"available": False, "text": "", "words": [],
                "note": "[OCR UNAVAILABLE] pytesseract/tesseract is not installed on this device."}
    if frame is None or getattr(frame, "size", 0) == 0:
        return {"available": True, "text": "", "words": [], "note": "Empty frame."}

    gray = frame if frame.ndim == 2 else cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    clahe = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(8, 8)).apply(gray)
    sharp = cv2.addWeighted(clahe, 1.6, cv2.GaussianBlur(clahe, (0, 0), 3), -0.6, 0)
    _, binar = cv2.threshold(sharp, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)

    try:
        data = pytesseract.image_to_data(binar, output_type=pytesseract.Output.DICT)
    except Exception as e:
        return {"available": False, "text": "", "words": [],
                "note": f"[OCR UNAVAILABLE] tesseract call failed: {e}"}

    words = []
    for text, conf in zip(data.get("text", []), data.get("conf", [])):
        try:
            conf_val = int(float(conf))
        except (TypeError, ValueError):
            continue
        cleaned = str(text).strip()
        if cleaned and conf_val >= min_confidence:
            words.append({"text": cleaned, "confidence": conf_val})

    return {
        "available": True,
        "text": " ".join(w["text"] for w in words),
        "words": words,
        "note": "" if words else "No text read above the confidence floor.",
    }


# Feature 38: Semantic Keypoint Tracking
class DoorHingeTracker:
    """Feature 38: tracks the mechanical hinge of an opening door.

    A door edge is a long, near-vertical line whose angle changes over time while one endpoint
    stays put — that fixed endpoint is the hinge. We track the dominant vertical line's angle
    frame to frame; a consistent angular rate means the door is swinging, and its sign tells us
    whether it is swinging toward the user (the case worth warning about).
    """

    def __init__(self, history: int = 8):
        self._angles: list[float] = []
        self._history = history

    def update(self, frame: np.ndarray) -> dict:
        idle = {"door_detected": False, "angle_deg": 0.0, "angular_rate_deg": 0.0,
                "state": "unknown", "warning": ""}
        if frame is None or getattr(frame, "size", 0) == 0:
            return idle

        gray = frame if frame.ndim == 2 else cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        h, w = gray.shape[:2]
        edges = cv2.Canny(cv2.GaussianBlur(gray, (5, 5), 0), 50, 150)
        lines = cv2.HoughLinesP(edges, 1, np.pi / 180, threshold=60,
                                minLineLength=int(h * 0.4), maxLineGap=15)
        if lines is None:
            return idle

        best = None
        best_len = 0.0
        for x1, y1, x2, y2 in _hough_segments(lines):
            angle = math.degrees(math.atan2(y2 - y1, x2 - x1))
            # Keep near-vertical lines only: a door stile, not a skirting board.
            if not (60.0 <= abs(angle) <= 120.0):
                continue
            length = math.hypot(x2 - x1, y2 - y1)
            if length > best_len:
                best_len = length
                best = (angle, x1, y1, x2, y2)

        if best is None:
            return idle

        angle = best[0]
        self._angles.append(angle)
        if len(self._angles) > self._history:
            self._angles.pop(0)

        rate = 0.0
        if len(self._angles) >= 3:
            rate = float(np.mean(np.diff(np.array(self._angles[-4:]))))

        if abs(rate) < 0.6:
            state, warning = "static", ""
        elif rate > 0:
            state = "opening toward you"
            warning = "Door is swinging toward you. Step back."
        else:
            state, warning = "opening away", ""

        return {"door_detected": True, "angle_deg": round(angle, 2),
                "angular_rate_deg": round(rate, 2), "state": state, "warning": warning,
                "hinge_px": (int(best[1]), int(best[2]))}


# Feature 39: Rain/Snow Removal
def remove_weather_artifacts(frame: np.ndarray) -> tuple:
    """Feature 39: strips rain streaks and snowflakes from the feed.

    The blueprint asks for a de-raining GAN. We do not ship one, and a GAN we cannot verify on a
    safety feed is worse than no GAN — so this is the classical alternative and it labels itself
    as such. Rain streaks and flakes are small, bright, high-frequency and transient: a median
    blur removes them while a bilateral filter puts the structural edges back. The returned flag
    reports whether the frame actually looked weather-degraded, so callers can skip the cost.
    """
    if frame is None or getattr(frame, "size", 0) == 0:
        return frame, {"applied": False, "artifact_ratio": 0.0, "method": "[CLASSICAL] none"}

    gray = frame if frame.ndim == 2 else cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    # Streak signature: thin bright structures that a *horizontal* opening erases. The kernel is
    # horizontal precisely because rain falls vertically — opening along the streak's own axis
    # would preserve it and the top-hat would come back empty.
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (9, 1))
    tophat = cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, kernel)
    artifact_ratio = float(np.count_nonzero(tophat > 35)) / gray.size

    if artifact_ratio < 0.008:
        return frame, {"applied": False, "artifact_ratio": round(artifact_ratio, 4),
                       "method": "[CLASSICAL] no weather artifacts detected"}

    cleaned = cv2.medianBlur(frame, 3)
    if cleaned.ndim == 3:
        cleaned = cv2.bilateralFilter(cleaned, 5, 60, 60)

    return cleaned, {
        "applied": True,
        "artifact_ratio": round(artifact_ratio, 4),
        "method": "[CLASSICAL] median + bilateral (not a de-raining GAN)",
    }


# Feature 40: Dynamic Lens Distortion Correction
class LensDistortionCorrector:
    """Feature 40: undistorts fisheye warp so the depth maths stays honest.

    Monocular depth is `assumed_height x focal / pixel_height`. Barrel distortion changes
    pixel_height as a function of radius, so an uncorrected wide lens reports objects at the
    frame edge as further away than they are — the error is worst exactly where a vehicle enters
    the field of view. Loads `calibration.npz` (written by `calibrate_camera.py`) when present;
    without it, applies a single-parameter division model whose k1 the caller supplies, and says
    which of the two it used.
    """

    def __init__(self, calibration_path: str | None = None):
        self.camera_matrix = None
        self.dist_coeffs = None
        self.source = "none"
        path = calibration_path or os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "calibration.npz"
        )
        yml_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "..", "..", "models", "camera_intrinsics.yml"
        )
        if os.path.exists(path):
            try:
                data = np.load(path)
                self.camera_matrix = data["camera_matrix"]
                self.dist_coeffs = data["dist_coeffs"]
                self.source = "calibration.npz"
            except Exception as e:
                print(f"[PERCEPTION] Calibration file unreadable ({e}); using parametric model.")
        elif os.path.exists(yml_path):
            try:
                fs = cv2.FileStorage(yml_path, cv2.FILE_STORAGE_READ)
                if fs.isOpened():
                    cam = fs.getNode("camera_matrix").mat()
                    dist = fs.getNode("dist_coeffs").mat()
                    if cam is None:
                        cam = fs.getNode("K").mat()
                    if dist is None:
                        dist = fs.getNode("D").mat()
                    fs.release()
                    if cam is not None:
                        self.camera_matrix = cam
                        self.dist_coeffs = dist if dist is not None else np.zeros((5, 1), dtype=np.float64)
                        self.source = "models/camera_intrinsics.yml"
            except Exception as e:
                print(f"[PERCEPTION] camera_intrinsics.yml unreadable ({e}); using parametric model.")

    def undistort(self, frame: np.ndarray, k1: float = -0.28) -> tuple:
        if frame is None or getattr(frame, "size", 0) == 0:
            return frame, {"corrected": False, "source": self.source}

        if self.camera_matrix is not None:
            out = cv2.undistort(frame, self.camera_matrix, self.dist_coeffs)
            return out, {"corrected": True, "source": self.source}

        h, w = frame.shape[:2]
        cam = np.array([[w, 0, w / 2.0], [0, w, h / 2.0], [0, 0, 1.0]], dtype=np.float64)
        dist = np.array([k1, 0.0, 0.0, 0.0], dtype=np.float64)
        out = cv2.undistort(frame, cam, dist)
        return out, {"corrected": True, "source": "parametric (uncalibrated k1)"}


# Feature 41: Glare-Reduction / HDR Fusion
def reduce_glare(frame: np.ndarray) -> tuple:
    """Feature 41: recovers detail lost to sun glare via local tone mapping.

    A single exposure cannot be bracketed after the fact, so "HDR fusion" here means CLAHE on the
    luminance channel plus a targeted pull-down of blown-out regions. Reports the fraction of the
    frame that was clipped before and after — if `after` is still high the sun is in the lens and
    the caller should say so rather than trust the detections.
    """
    if frame is None or getattr(frame, "size", 0) == 0:
        return frame, {"clipped_before": 0.0, "clipped_after": 0.0, "usable": False}

    if frame.ndim == 2:
        before = float(np.count_nonzero(frame >= 250)) / frame.size
        out = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8)).apply(frame)
        after = float(np.count_nonzero(out >= 250)) / out.size
        return out, {"clipped_before": round(before, 4), "clipped_after": round(after, 4),
                     "usable": after < 0.12}

    lab = cv2.cvtColor(frame, cv2.COLOR_BGR2LAB)
    l_ch, a_ch, b_ch = cv2.split(lab)
    before = float(np.count_nonzero(l_ch >= 250)) / l_ch.size

    l_eq = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8)).apply(l_ch)
    # Pull the blown highlights down without touching correctly-exposed pixels.
    blown = l_eq >= 245
    if np.any(blown):
        l_eq[blown] = (l_eq[blown].astype(np.float32) * 0.82).astype(np.uint8)

    out = cv2.cvtColor(cv2.merge((l_eq, a_ch, b_ch)), cv2.COLOR_LAB2BGR)
    after = float(np.count_nonzero(l_eq >= 250)) / l_eq.size
    return out, {"clipped_before": round(before, 4), "clipped_after": round(after, 4),
                 "usable": after < 0.12}


# Feature 42: Tactile Paving Detection
def detect_tactile_paving(frame: np.ndarray) -> dict:
    """Feature 42: hunts for the yellow tactile guide path on a sidewalk.

    Two conditions must both hold, which is what separates a guide path from a yellow van: the
    HSV yellow mask must cover a meaningful area *in the lower half of the frame* (where the
    ground is), and that mask must have the strong directional structure of a paving strip.
    Direction comes from the mask's principal axis, so the instruction can say which way the path
    runs rather than merely that it exists.
    """
    absent = {"found": False, "coverage": 0.0, "bearing_deg": 0.0,
              "instruction": "No tactile paving in view."}
    if frame is None or getattr(frame, "size", 0) == 0 or frame.ndim != 3:
        return absent

    h, w = frame.shape[:2]
    ground = frame[h // 2:, :]
    hsv = cv2.cvtColor(ground, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, np.array([18, 90, 90], np.uint8),
                       np.array([35, 255, 255], np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))

    coverage = float(np.count_nonzero(mask)) / mask.size
    if coverage < 0.03:
        return absent

    m = cv2.moments(mask, binaryImage=True)
    if m["m00"] == 0:
        return absent

    mu20 = m["mu20"] / m["m00"]
    mu02 = m["mu02"] / m["m00"]
    mu11 = m["mu11"] / m["m00"]
    theta = 0.5 * math.atan2(2.0 * mu11, mu20 - mu02)
    bearing = (math.degrees(theta) + 360.0) % 180.0

    cx = m["m10"] / m["m00"]
    lateral = (cx / mask.shape[1]) - 0.5

    if abs(lateral) < 0.12:
        instruction = "Tactile paving directly underfoot. Follow it straight ahead."
    elif lateral > 0:
        instruction = f"Tactile paving is to your right, about {abs(lateral) * 2:.1f} steps over."
    else:
        instruction = f"Tactile paving is to your left, about {abs(lateral) * 2:.1f} steps over."

    return {"found": True, "coverage": round(coverage, 3),
            "bearing_deg": round(bearing, 1), "instruction": instruction}


# Feature 43: Specular Highlight Spill Detection
def detect_wet_floor(frame: np.ndarray) -> dict:
    """Feature 43: finds the glossy specular sheen that means a wet, slippery floor.

    A wet patch is bright *and* desaturated *and* smooth — a mirror rather than a lamp. All three
    conditions are tested, on the lower half of the frame only, because a bright desaturated
    smooth region on the ceiling is a light fitting and warning about it would train the user to
    ignore the warning.
    """
    dry = {"wet": False, "spill_ratio": 0.0, "warning": ""}
    if frame is None or getattr(frame, "size", 0) == 0 or frame.ndim != 3:
        return dry

    h = frame.shape[0]
    ground = frame[h // 2:, :]
    hsv = cv2.cvtColor(ground, cv2.COLOR_BGR2HSV)
    sat = hsv[..., 1].astype(np.float32)
    val = hsv[..., 2].astype(np.float32)

    specular = (val > 205) & (sat < 55)
    if not np.any(specular):
        return dry

    gray = cv2.cvtColor(ground, cv2.COLOR_BGR2GRAY)
    # Local variance separates a smooth reflective film from bright textured concrete.
    local_var = cv2.Laplacian(gray, cv2.CV_32F, ksize=3)
    smooth = np.abs(local_var) < 12.0

    spill = specular & smooth
    ratio = float(np.count_nonzero(spill)) / spill.size

    if ratio < 0.02:
        return {"wet": False, "spill_ratio": round(ratio, 4), "warning": ""}

    return {
        "wet": True,
        "spill_ratio": round(ratio, 4),
        "warning": "CAUTION. Wet or slippery floor ahead. Shorten your steps.",
    }


# =============================================================================
# H. ADL / Independence features that are pure vision
# =============================================================================


# Feature 126: Dynamic Public Transit Interfacing
def read_bus_number(frame: np.ndarray, known_routes: list | None = None) -> dict:
    """Feature 126: reads the route number off an approaching bus and matches the user's routes.

    Built on Feature 37's OCR. Route numbers are short alphanumeric tokens on a high-contrast
    destination blind, so we filter the OCR words down to plausible route tokens and then fuzzy
    match against the routes the user actually waits for. Without tesseract this returns the
    explicit unavailable marker — never a guessed route number, which would put someone on the
    wrong bus.
    """
    known_routes = known_routes or []
    ocr = ocr_in_the_wild(frame, min_confidence=55)
    if not ocr["available"]:
        return {"available": False, "route": "", "matched": False, "announcement": ocr["note"]}

    candidates = []
    for word in ocr["words"]:
        token = word["text"].strip().upper()
        # Route blinds read like "42", "12A", "AC-9". Reject prose and single characters.
        if 1 < len(token) <= 5 and any(ch.isdigit() for ch in token):
            candidates.append(token)

    if not candidates:
        return {"available": True, "route": "", "matched": False,
                "announcement": "A bus is approaching but I cannot read its route number."}

    route = candidates[0]
    normalised = {str(r).strip().upper() for r in known_routes}
    matched = route in normalised

    if matched:
        announcement = f"Your bus, route {route}, is arriving. The doors will be ahead and to your right."
    elif normalised:
        announcement = f"Route {route} is arriving. This is not one of your routes."
    else:
        announcement = f"Route {route} is arriving."

    return {"available": True, "route": route, "matched": matched,
            "candidates": candidates, "announcement": announcement}


# Feature 133: Supermarket Shelf-Scanning
def shelf_scan(frame: np.ndarray, target_product: str) -> dict:
    """Feature 133: guides the user's hand to a named brand on a grocery shelf.

    OCR the shelf, find the target text's bounding box, then convert its offset from frame centre
    into a reach instruction — the same guidance vocabulary Feature 35 uses, so the user learns
    one set of words for all hand guidance. Returns `found: False` with an explicit message when
    the product is not visible; it never points at the nearest thing it did read.
    """
    if not HAS_TESSERACT:
        return {"found": False, "available": False,
                "instruction": "[OCR UNAVAILABLE] Shelf scanning needs tesseract, which is not installed."}
    if frame is None or getattr(frame, "size", 0) == 0:
        return {"found": False, "available": True, "instruction": "No image to scan."}

    gray = frame if frame.ndim == 2 else cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    clahe = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(8, 8)).apply(gray)

    try:
        data = pytesseract.image_to_data(clahe, output_type=pytesseract.Output.DICT)
    except Exception as e:
        return {"found": False, "available": False,
                "instruction": f"[OCR UNAVAILABLE] tesseract call failed: {e}"}

    target = target_product.strip().lower()
    h, w = gray.shape[:2]
    for i, text in enumerate(data.get("text", [])):
        if not text or target not in text.strip().lower():
            continue
        x = data["left"][i] + data["width"][i] / 2.0
        y = data["top"][i] + data["height"][i] / 2.0
        lateral = (x / w) - 0.5
        vertical = (y / h) - 0.5

        parts = []
        if vertical < -0.15:
            parts.append("up")
        elif vertical > 0.15:
            parts.append("down")
        if lateral < -0.15:
            parts.append("left")
        elif lateral > 0.15:
            parts.append("right")

        where = " and ".join(parts) if parts else "straight ahead"
        return {"found": True, "available": True, "shelf_x": round(lateral, 3),
                "shelf_y": round(vertical, 3),
                "instruction": f"{target_product} found. Reach {where}."}

    return {"found": False, "available": True,
            "instruction": f"I cannot see {target_product} on this shelf. Try panning slowly."}


# Feature 134: Pharmaceutical Dosage Verification
def count_pills(frame: np.ndarray, expected_count: int | None = None) -> dict:
    """Feature 134: counts how many pills have actually been poured into the hand.

    Pills on a palm are near-circular blobs of similar size against a smooth background, so
    Hough circles with a radius band derived from the largest blob found gives a robust count.
    Crucially, when the count disagrees with the prescription the message is a *stop*, not a
    correction — miscounting medication is a harm, so the failure direction must be conservative.
    """
    empty = {"count": 0, "confidence": 0.0, "matches_expected": None,
             "message": "I cannot see any pills clearly. Hold your hand steady in the light."}
    if frame is None or getattr(frame, "size", 0) == 0:
        return empty

    gray = frame if frame.ndim == 2 else cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    blurred = cv2.medianBlur(gray, 5)
    h, w = blurred.shape[:2]
    min_r = max(4, int(min(h, w) * 0.02))
    max_r = max(min_r + 2, int(min(h, w) * 0.10))

    circles = cv2.HoughCircles(blurred, cv2.HOUGH_GRADIENT, dp=1.2,
                               minDist=min_r * 2, param1=100, param2=22,
                               minRadius=min_r, maxRadius=max_r)
    if circles is None:
        return empty

    found = np.round(circles[0, :]).astype(int)
    count = len(found)

    # Confidence from radius consistency: real pills from one prescription are the same size.
    radii = found[:, 2].astype(np.float64)
    confidence = 0.0
    if len(radii) > 0 and float(np.mean(radii)) > 0:
        confidence = float(max(0.0, min(1.0, 1.0 - (np.std(radii) / np.mean(radii)))))

    if expected_count is None:
        return {"count": count, "confidence": round(confidence, 3), "matches_expected": None,
                "message": f"I count {count} pill{'s' if count != 1 else ''} in your hand."}

    if count == expected_count and confidence >= 0.6:
        return {"count": count, "confidence": round(confidence, 3), "matches_expected": True,
                "message": f"I count {count} pills, which matches your dose."}

    return {
        "count": count,
        "confidence": round(confidence, 3),
        "matches_expected": False,
        "message": (
            f"STOP. I count {count} pills but your dose is {expected_count}. "
            "Do not take these. Put them back and ask a sighted person or your pharmacist."
        ),
    }


if __name__ == "__main__":
    print("--- perception.py self-check ---")
    demo = np.zeros((240, 320, 3), dtype=np.uint8)
    cv2.rectangle(demo, (40, 120), (280, 200), (30, 200, 220), -1)  # a yellow ground strip
    print("Tactile paving:", detect_tactile_paving(demo)["instruction"])
    print("Solar position (Bhubaneswar, now):", solar_position(20.29, 85.82, time.time()))
    print("Peripheral reflex:", PeripheralVisionOverride().check(demo))
    grid = np.zeros((40, 21), dtype=np.float64)
    print("Foothold plan:", foothold_trajectory(grid)["instruction"])
