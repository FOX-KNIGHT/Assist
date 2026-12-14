"""In-process vectorized NumPy physics & collision engine.

Replaces the external Julia ZMQ bridge (:5555) on the hot path with sub-millisecond
vectorized physics while keeping exact wire compatibility for all 12 modes plus 2D
Closest-Point-of-Approach (TCPA/DCPA) collision prediction and VO-style crowd avoidance.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

MAX_FINITE_TTC_S = 99.9

_ERRATISM_MAP = {
    "stray_dog": 2.5,
    "stray dog": 2.5,
    "dog": 2.5,
    "cattle": 2.2,
    "cow": 2.2,
    "horse": 2.0,
    "autorickshaw": 2.0,
    "two_wheeler": 1.8,
    "two-wheeler": 1.8,
    "motorcycle": 1.8,
    "cycle": 1.5,
    "bicycle": 1.5,
    "truck": 1.3,
    "bus": 1.2,
    "pedestrian": 1.1,
    "person": 1.1,
    "parked_car": 1.0,
    "car": 1.0,
}


def _finite(val: float, default: float = 0.0) -> float:
    try:
        f = float(val)
    except (TypeError, ValueError):
        return default
    return f if math.isfinite(f) else default


def estimate_dynamic_mass(
    bbox_w_m: float,
    bbox_h_m: float,
    bbox_d_m: float,
    density_kg_m3: float = 300.0,
) -> float:
    w = max(0.0, _finite(bbox_w_m, 0.0))
    h = max(0.0, _finite(bbox_h_m, 0.0))
    d = max(0.0, _finite(bbox_d_m, 0.0))
    rho = max(0.0, _finite(density_kg_m3, 300.0))
    return float(w * h * d * rho)


def calculate_semantic_lethality(
    mass_kg: float,
    velocity_ms: float,
    intercept_prob: float,
) -> float:
    m = max(0.0, _finite(mass_kg, 0.0))
    v = _finite(velocity_ms, 0.0)
    p = min(1.0, max(0.0, _finite(intercept_prob, 0.0)))
    return float(0.5 * m * (v * v) * p)


def calculate_ttc(distance_m: float, closing_velocity_ms: float) -> float:
    d = max(0.0, _finite(distance_m, 100.0))
    v = _finite(closing_velocity_ms, 0.0)
    if v <= 1e-4:
        return MAX_FINITE_TTC_S
    return float(min(MAX_FINITE_TTC_S, d / v))


def calculate_2d_cpa(
    lateral_x_m: float,
    depth_z_m: float,
    rel_vx_mps: float,
    rel_vz_mps: float,
    corridor_radius_m: float = 0.85,
) -> tuple[float, float, bool]:
    """Return (tcpa_s, dcpa_m, intersects_corridor) in the horizontal XZ ground plane.

    Convention: obstacle position p = (lateral_x, depth_z), relative velocity v = (rel_vx, rel_vz)
    where negative rel_vz means closing toward user at origin.
    """
    p = np.array([_finite(lateral_x_m), max(0.0, _finite(depth_z_m))], dtype=np.float64)
    v = np.array([_finite(rel_vx_mps), _finite(rel_vz_mps)], dtype=np.float64)
    v_sq = float(np.dot(v, v))
    if v_sq <= 1e-8:
        dcpa = float(np.linalg.norm(p))
        return MAX_FINITE_TTC_S, dcpa, (dcpa <= corridor_radius_m)

    tcpa = float(max(0.0, -np.dot(p, v) / v_sq))
    dcpa = float(np.linalg.norm(p + v * tcpa))
    if tcpa <= 0.0 and float(np.dot(p, v)) >= 0.0:
        # Already diverging
        return MAX_FINITE_TTC_S, dcpa, False
    return float(min(MAX_FINITE_TTC_S, tcpa)), dcpa, (dcpa <= corridor_radius_m)


def is_critical_threat(
    ttc_s: float,
    human_ttr_s: float = 1.2,
    dcpa_m: float | None = None,
    corridor_radius_m: float = 0.9,
) -> bool:
    if ttc_s > (human_ttr_s + 0.5):
        return False
    if dcpa_m is not None:
        return dcpa_m <= corridor_radius_m
    return True


def calculate_erratism_score(target_type: str) -> float:
    norm = (target_type or "").strip().lower().replace(" ", "_")
    return float(_ERRATISM_MAP.get(norm, 1.2))


def project_linear_trajectory(
    origin: list[float],
    velocity: list[float],
    time_sec: float,
) -> list[float]:
    o = np.asarray(origin, dtype=np.float64)
    v = np.asarray(velocity, dtype=np.float64)
    return [float(x) for x in (o + v * _finite(time_sec, 0.0))]


def predict_gap_exploitation(gap_width: float, two_wheeler_width: float = 0.7) -> float:
    gw = _finite(gap_width, 0.0)
    tw = _finite(two_wheeler_width, 0.7)
    return 0.85 if gw > (tw + 0.2) else 0.10


def predict_hidden_threats(detected_objects: list[dict[str, Any]]) -> list[dict[str, Any]]:
    predictions = []
    for obj in detected_objects:
        if str(obj.get("label", "")).lower() == "ball" and _finite(obj.get("velocity", 0.0)) > 1.5:
            vel = _finite(obj.get("velocity", 0.0))
            predictions.append({
                "label": "Predicted Hidden Child",
                "x": _finite(obj.get("x", 0.0)) - (vel * 1.5),
                "y": _finite(obj.get("y", 0.0)),
                "threat_radius_inflation": 2.5,
            })
    return predictions


def predict_bounce_trajectory(
    mass: float,
    init_velocity: list[float],
    drop_height: float,
    restitution: float,
) -> list[float]:
    _ = mass
    vx = _finite(init_velocity[0] if len(init_velocity) > 0 else 0.0)
    vy = _finite(init_velocity[1] if len(init_velocity) > 1 else 0.0)
    vz = _finite(init_velocity[2] if len(init_velocity) > 2 else 0.0)
    g = 9.81
    h = max(0.0, _finite(drop_height, 0.0))
    e = min(1.0, max(0.0, _finite(restitution, 0.5)))
    t_fall = math.sqrt((2.0 * h) / g)
    bounce_vel = abs(vy - (g * t_fall)) * e
    t_bounce = (2.0 * bounce_vel) / g
    total_t = t_fall + t_bounce
    return [float(vx * total_t), 0.0, float(vz * total_t)]


def calculate_trailer_swing(
    velocity: float,
    turning_radius: float,
    trailer_length: float,
    is_large_vehicle: bool,
) -> float:
    if not is_large_vehicle:
        return 0.0
    r = abs(_finite(turning_radius, 0.0))
    if r <= 1e-4:
        return 0.0
    omega = abs(_finite(velocity, 0.0)) / r
    # Bounded sweep angle in [0, pi/2] prevents high-speed sinusoidal sign wraparound
    theta = min(math.pi * 0.5, omega * 1.5)
    return float(max(0.0, _finite(trailer_length, 0.0)) * math.sin(theta))


def find_safest_grid_center(density_grid: list[list[float]]) -> tuple[int, int]:
    if not density_grid or not density_grid[0]:
        return (1, 1)
    arr = np.asarray(density_grid, dtype=np.float64)
    idx = np.unravel_index(int(np.argmin(arr)), arr.shape)
    return (int(idx[0]) + 1, int(idx[1]) + 1)


def estimate_slipperiness(optical_reflection: float) -> float:
    return 0.95 if _finite(optical_reflection, 0.0) > 0.8 else 0.10


def calculate_crowd_optimal_path(
    user_pos: tuple[float, float],
    destination: tuple[float, float],
    pedestrians: list[tuple[float, float]],
    user_radius: float = 0.3,
    ped_radius: float = 0.3,
) -> tuple[float, float, str]:
    """Vectorized social force + VO heading cone check.

    Fixes symmetric front-cancellation where two pedestrians at (-x, +y) and (+x, +y)
    summed their lateral repulsive forces to zero and wrongly emitted "Path clear".
    """
    ux, uy = _finite(user_pos[0]), _finite(user_pos[1])
    gx, gy = _finite(destination[0]), _finite(destination[1])
    dx_g, dy_g = gx - ux, gy - uy
    goal_dist = math.hypot(dx_g, dy_g)

    fx = (dx_g / goal_dist) * 1000.0 if goal_dist > 1e-6 else 0.0
    fy = (dy_g / goal_dist) * 1000.0 if goal_dist > 1e-6 else 0.0

    blocking_front = False
    left_density = 0.0
    right_density = 0.0

    if pedestrians:
        peds = np.asarray(pedestrians, dtype=np.float64).reshape(-1, 2)
        diff = np.array([ux, uy], dtype=np.float64) - peds  # vector from ped -> user
        dists = np.linalg.norm(diff, axis=1)
        valid = dists > 1e-4
        if np.any(valid):
            vdiff = diff[valid]
            vdists = dists[valid]
            vpeds = peds[valid]
            r_ij = user_radius + ped_radius
            exps = np.clip((r_ij - vdists) / 0.08, -40.0, 6.0)
            mags = 2000.0 * np.exp(exps)
            normals = vdiff / vdists[:, None]
            repulse = (normals * mags[:, None]).sum(axis=0)
            fx += float(repulse[0])
            fy += float(repulse[1])

            # Forward corridor cone check relative to user (+Y ahead, +/- X lateral)
            rel = vpeds - np.array([ux, uy], dtype=np.float64)
            front_mask = (rel[:, 1] > 0.0) & (rel[:, 1] < 2.2) & (np.abs(rel[:, 0]) < 0.70)
            blocking_front = bool(np.any(front_mask))
            if blocking_front:
                near_band = (rel[:, 1] > 0.0) & (rel[:, 1] < 3.0)
                left_mask = near_band & (rel[:, 0] < -0.1) & (rel[:, 0] > -2.5)
                right_mask = near_band & (rel[:, 0] > 0.1) & (rel[:, 0] < 2.5)
                left_density = float(np.sum(1.0 / np.maximum(0.3, rel[left_mask, 1])))
                right_density = float(np.sum(1.0 / np.maximum(0.3, rel[right_mask, 1])))

    fx = _finite(fx, 0.0)
    fy = _finite(fy, 0.0)

    if fy < -1000.0 or (blocking_front and left_density > 1.8 and right_density > 1.8):
        return fx, fy, "Stop. Dense crowd ahead."

    if blocking_front:
        if left_density <= right_density:
            return fx, fy, "Step left to pass crowd gap."
        return fx, fy, "Step right to pass crowd gap."

    steering_mag = math.hypot(fx, fy)
    if steering_mag < 100.0:
        return fx, fy, "Path clear. Continue straight."
    if fx > 500.0:
        return fx, fy, "Step right to pass crowd gap."
    if fx < -500.0:
        return fx, fy, "Step left to pass crowd gap."
    return fx, fy, "Maintain course."


def dispatch(payload: dict[str, Any]) -> dict[str, Any]:
    """Dispatch one physics request synchronously in-process (< 0.2 ms)."""
    req_type = str(payload.get("type", "") or "").strip()

    if req_type == "trailer_swing":
        swing = calculate_trailer_swing(
            float(payload.get("velocity", 0.0)),
            float(payload.get("turn_radius", 12.0)),
            float(payload.get("trailer_length", 8.0)),
            bool(payload.get("is_large_vehicle", True)),
        )
        return {
            "outward_swing_m": swing,
            "encroaches_sidewalk": abs(swing) > 1.2,
            "status": "success",
            "backend": "native",
        }

    if req_type == "slipperiness":
        slip = estimate_slipperiness(float(payload.get("optical_reflection", 0.0)))
        return {
            "slipperiness": slip,
            "advice": "Slippery surface. Shorten your steps." if slip > 0.5 else "",
            "status": "success",
            "backend": "native",
        }

    if req_type == "hidden_threats":
        objects = [
            {
                "label": str(o.get("label", "")),
                "velocity": float(o.get("velocity", 0.0)),
                "x": float(o.get("x", 0.0)),
                "y": float(o.get("y", 0.0)),
            }
            for o in (payload.get("objects") or [])
        ]
        preds = predict_hidden_threats(objects)
        return {"predictions": preds, "count": len(preds), "status": "success", "backend": "native"}

    if req_type == "safest_grid":
        rows = payload.get("crowd_density_grid") or []
        if not rows:
            return {"row": 1, "col": 1, "status": "success", "note": "empty grid", "backend": "native"}
        r, c = find_safest_grid_center(rows)
        return {"row": r, "col": c, "status": "success", "backend": "native"}

    if req_type == "bounce_trajectory":
        vel = payload.get("velocity", [0.0, 0.0, 0.0])
        resting = predict_bounce_trajectory(
            float(payload.get("mass", 0.2)),
            vel,
            float(payload.get("height", 1.0)),
            float(payload.get("restitution", 0.6)),
        )
        return {
            "resting_x": resting[0],
            "resting_y": resting[1],
            "resting_z": resting[2],
            "status": "success",
            "backend": "native",
        }

    if req_type == "erratism_score":
        score = calculate_erratism_score(str(payload.get("target_type", "unknown")))
        return {"erratism": score, "buffer_multiplier": score, "status": "success", "backend": "native"}

    if req_type == "gap_exploitation":
        prob = predict_gap_exploitation(
            float(payload.get("gap_width", 0.0)),
            float(payload.get("two_wheeler_width", 0.7)),
        )
        return {"exploitation_probability": prob, "likely": prob > 0.5, "status": "success", "backend": "native"}

    if req_type == "limb_extension":
        cm = np.asarray(payload.get("center_mass", [0.0, 0.0, 0.0]), dtype=np.float64)
        lv = np.asarray(payload.get("limb_vector", [0.0, 0.0, 0.0]), dtype=np.float64)
        reach = cm + lv
        return {
            "reach_x": float(reach[0]),
            "reach_y": float(reach[1]),
            "reach_z": float(reach[2]),
            "status": "success",
            "backend": "native",
        }

    if req_type == "bbox_flexibility":
        bb = np.asarray(payload.get("bbox", [0.0, 0.0, 0.0, 0.0]), dtype=np.float64)
        adj = bb * 1.2 if bool(payload.get("is_flexible", False)) else bb
        return {"bbox": [float(v) for v in adj], "status": "success", "backend": "native"}

    if req_type == "linear_trajectory":
        proj = project_linear_trajectory(
            payload.get("origin", [0.0, 0.0, 0.0]),
            payload.get("velocity", [0.0, 0.0, 0.0]),
            float(payload.get("time_sec", 1.0)),
        )
        return {"x": proj[0], "y": proj[1], "z": proj[2], "status": "success", "backend": "native"}

    if req_type == "crowd_nav":
        peds = [
            (float(p["x"]), float(p["y"]))
            for p in (payload.get("pedestrians") or [])
            if isinstance(p, dict) and "x" in p and "y" in p
        ]
        dest = (float(payload.get("goal_x", 0.0)), float(payload.get("goal_y", 5.0)))
        fx, fy, instruction = calculate_crowd_optimal_path((0.0, 0.0), dest, peds)
        return {
            "force_x": fx,
            "force_y": fy,
            "instruction": instruction,
            "status": "success",
            "backend": "native",
        }

    # Default Kalman / 2D CPA lethality & TTC evaluation
    mass = float(payload.get("mass", 0.0) or 0.0)
    if mass <= 0.0:
        mass = estimate_dynamic_mass(
            float(payload.get("bbox_w_m", 1.8)),
            float(payload.get("bbox_h_m", 1.5)),
            float(payload.get("bbox_d_m", 4.0)),
        )

    vel = float(payload.get("velocity", 0.0) or 0.0)
    dist = float(payload.get("distance", 100.0) or 100.0)
    lateral_x = payload.get("lateral_m")
    rel_vx = payload.get("lateral_velocity")
    intercept_prob = 0.95

    if lateral_x is not None and rel_vx is not None:
        tcpa, dcpa, intersects = calculate_2d_cpa(float(lateral_x), dist, float(rel_vx), -vel)
        ttc = tcpa if vel > 1e-4 else calculate_ttc(dist, vel)
        intercept_prob = 0.95 if intersects else max(0.05, 0.95 * math.exp(-max(0.0, dcpa - 0.85)))
        is_crit = is_critical_threat(ttc, dcpa_m=dcpa)
    else:
        dcpa = None
        ttc = calculate_ttc(dist, vel)
        is_crit = is_critical_threat(ttc)

    lethality = calculate_semantic_lethality(mass, vel, intercept_prob)
    out = {
        "lethality_index": lethality,
        "ttc_seconds": ttc,
        "critical_threat_flag": is_crit,
        "status": "success",
        "backend": "native",
    }
    if dcpa is not None:
        out["dcpa_m"] = float(dcpa)
    return out
