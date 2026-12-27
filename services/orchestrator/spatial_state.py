"""spatial_state.py — the operator's aerial view, built only from what is actually measured.

ADMIN-05.

What this is
------------
`admin_app`'s spatial view needs to show where things are AROUND the user, not where the user is
on a street map. The data for that already exists and was being thrown away: every tracked
detection carries `depth_m` (forward) and `lateral_m` (sideways) in metres, relative to the
camera. That is a bird's-eye position in the user's own frame, which is exactly what an aerial
operational view is.

So this module adds no perception, no model and no second pipeline. It reshapes detections the
tracker already produced into a schema the Flutter client can draw, and it is a **pure function**
so it can neither block the frame path nor be tested only through a UI.

The rule that governs every field
---------------------------------
**Never emit a number the system did not measure.** This module's whole risk is that a confident
diagram is far more persuasive than a confident sentence — an operator looking at a clean 3D scene
will believe metre-accurate positions are being tracked. So:

* `distance_m` and `relative_z_m` are present ONLY when depth came from real camera intrinsics.
* A depth-model obstacle (no metric scale at all) gets a bearing and NO range, and is typed
  `relative` so the client can draw it as a direction rather than a point.
* A distance derived from an ASSUMED object height is typed `assumed` and carries its own
  warning — it is the number that once turned a toothbrush into an 11-metre closing hazard.
* `heading_deg` is None unless the device genuinely reported orientation. An invented heading
  rotates the entire scene and would be the single most misleading thing this view could do.
* Everything carries `source_frame_id` and `age_ms`, so the client can grey out a scene that has
  stopped updating instead of showing a frozen diagram as live.
"""

from __future__ import annotations

import math

# Schema version. The client refuses a payload it does not understand rather than half-drawing it,
# so bump this whenever a field's MEANING changes (adding a field does not require a bump).
SPATIAL_SCHEMA_VERSION = 1

# Depth provenance, most trustworthy first. These are the words the client renders differently.
DEPTH_MEASURED = "measured"   # real camera intrinsics + a known object height
DEPTH_ASSUMED = "assumed"     # real intrinsics, but the object's height was a table fallback
DEPTH_RELATIVE = "relative"   # depth model only: direction is real, range does not exist

# Past this an object is no longer drawn as present. Deliberately short: the view exists to show
# what is around the user NOW, and a stale box in a spatial diagram reads as a real obstacle.
OBJECT_TTL_MS = 1500.0


def _is_finite_num(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(float(x))


def _bearing_deg(lateral_m: float, depth_m: float) -> "float | None":
    """Bearing from straight ahead, degrees, positive to the right.

    Needs both components. Returns None rather than 0.0 when it cannot be computed, because 0.0 is
    a claim of "directly ahead" and that is a claim about a hazard.
    """
    if not (_is_finite_num(lateral_m) and _is_finite_num(depth_m)):
        return None
    if depth_m <= 0.0 and lateral_m == 0.0:
        return None
    return round(math.degrees(math.atan2(lateral_m, max(depth_m, 1e-6))), 1)


def _depth_kind(det: dict) -> str:
    if det.get("depth_is_relative"):
        return DEPTH_RELATIVE
    if det.get("depth_from_real_intrinsics"):
        # `depth_is_trustworthy` is false when the object's height came from the 1.5 m catch-all
        # rather than the table. Same intrinsics, much weaker number.
        return DEPTH_MEASURED if det.get("depth_is_trustworthy", True) else DEPTH_ASSUMED
    return DEPTH_ASSUMED


def object_from_detection(det: dict, *, frame_id: int | None = None) -> dict:
    """One detection -> one spatial object. Pure; no clock, no I/O."""
    kind = _depth_kind(det)
    depth = det.get("depth_m")
    lateral = det.get("lateral_m")
    metric = kind in (DEPTH_MEASURED, DEPTH_ASSUMED) and _is_finite_num(depth) and float(depth) >= 0.0

    vel = det.get("velocity") or ()
    closing = None
    if isinstance(vel, (list, tuple)) and len(vel) >= 3 and _is_finite_num(vel[2]):
        # C++ reports velocityZ < 0 for closing; report a POSITIVE closing speed, matching the
        # sign convention main.py already negates into for the Julia dispatch.
        closing = round(-float(vel[2]), 2)

    conf_raw = det.get("confidence", 0.0)
    out = {
        "object_id": det.get("track_id"),
        "object_class": det.get("label", "unknown"),
        "confidence": round(float(conf_raw), 3) if _is_finite_num(conf_raw) else 0.0,
        "threat_level": int(det.get("hazard_level", 0) or 0),
        "depth_confidence": kind,
        # Bearing is the one geometric fact available for every object with a lateral offset,
        # including those with no range at all.
        "bearing_deg": _bearing_deg(lateral, depth if metric else 1.0),
        "source_frame_id": frame_id,
    }

    if metric:
        lat_val = float(lateral) if _is_finite_num(lateral) else None
        out["relative_x_m"] = round(lat_val, 2) if lat_val is not None else None
        out["relative_z_m"] = round(float(depth), 2)
        out["distance_m"] = round(math.hypot(lat_val or 0.0, float(depth)), 2)
    else:
        # A relative-depth obstacle is a DIRECTION, not a point. Emitting a plausible-looking
        # metre value here is exactly the fabrication this module exists to avoid.
        out["relative_x_m"] = None
        out["relative_z_m"] = None
        out["distance_m"] = None

    if closing is not None:
        out["closing_speed_mps"] = closing
    ttc = det.get("ttc_s")
    if _is_finite_num(ttc) and float(ttc) > 0:
        out["ttc_s"] = round(float(ttc), 2)
    name = det.get("person_name")
    if name:
        out["person_name"] = name
    return out


def build_spatial_state(
    detections,
    *,
    frame_id: int | None = None,
    capture_ts: float | None = None,
    now_ts: float | None = None,
    session_id: str | None = None,
    heading_deg: float | None = None,
    gps: dict | None = None,
    navigation_active: bool = False,
    assistant_state: str | None = None,
) -> dict:
    """The whole scene, as the operator should see it.

    Cheap by construction — a dict comprehension over at most a few dozen detections, no numpy, no
    copying of image data. It is called from the telemetry assembly, which is already building a
    dict on the same thread; it adds no I/O and no lock.
    """
    dets = list(detections or [])
    age_ms = None
    if capture_ts and now_ts:
        age_ms = round(max(0.0, (now_ts - capture_ts)) * 1000.0, 1)

    return {
        "schema": SPATIAL_SCHEMA_VERSION,
        "session_id": session_id,
        "source_frame_id": frame_id,
        "capture_ts": capture_ts,
        "age_ms": age_ms,
        "object_ttl_ms": OBJECT_TTL_MS,
        "user": {
            # None, not 0.0. A heading of zero rotates the operator's entire scene to "facing due
            # north" on a device that never said so.
            "heading_deg": (round(float(heading_deg), 1)
                            if _is_finite_num(heading_deg) else None),
            "heading_source": "device" if _is_finite_num(heading_deg) else None,
            "latitude": (gps or {}).get("latitude"),
            "longitude": (gps or {}).get("longitude"),
            "position_accuracy_m": (gps or {}).get("accuracy_m"),
            "navigation_active": bool(navigation_active),
            "assistant_state": assistant_state,
        },
        "objects": [object_from_detection(d, frame_id=frame_id) for d in dets],
        "counts": {
            "total": len(dets),
            "metric": sum(1 for d in dets if _depth_kind(d) != DEPTH_RELATIVE),
            "bearing_only": sum(1 for d in dets if _depth_kind(d) == DEPTH_RELATIVE),
        },
    }
