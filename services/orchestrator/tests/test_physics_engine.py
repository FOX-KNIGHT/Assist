"""Tests for the in-process NumPy physics & collision engine (Step 4)."""

import json
import os
import sys
import time

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE = os.path.dirname(HERE)
sys.path.insert(0, ENGINE)

import physics_engine  # noqa: E402


def test_lethality_trusts_explicit_car_mass_1500kg():
    r1500 = physics_engine.dispatch({"mass": 1500.0, "velocity": 10.0, "distance": 5.0})
    r_unk = physics_engine.dispatch({
        "mass": 0.0, "bbox_w_m": 1.8, "bbox_h_m": 1.5, "bbox_d_m": 4.0,
        "velocity": 10.0, "distance": 5.0,
    })
    assert r1500["status"] == "success"
    assert r1500["lethality_index"] == pytest.approx(0.5 * 1500.0 * 100.0 * 0.95)
    assert r_unk["lethality_index"] > r1500["lethality_index"]
    assert r1500["ttc_seconds"] == pytest.approx(0.5)
    assert r1500["critical_threat_flag"] is True


def test_outputs_are_always_strict_json_finite():
    r = physics_engine.dispatch({"mass": 1500.0, "velocity": 0.0, "distance": 5.0})
    assert r["ttc_seconds"] == 99.9
    dumped = json.dumps(r, allow_nan=False)
    assert "Infinity" not in dumped and "NaN" not in dumped


def test_2d_cpa_avoids_false_alarm_when_lateral_miss_distance_large():
    # Fast car 10m ahead moving fast laterally away so DCPA > 0.9m -> not critical
    r = physics_engine.dispatch({
        "mass": 1500.0, "velocity": 12.0, "distance": 6.0,
        "lateral_m": 2.5, "lateral_velocity": 8.0,
    })
    assert r["dcpa_m"] > 0.9
    assert r["critical_threat_flag"] is False


def test_crowd_nav_does_not_cancel_symmetric_front_blockers():
    r = physics_engine.dispatch({
        "type": "crowd_nav",
        "pedestrians": [{"x": -0.35, "y": 1.5}, {"x": 0.35, "y": 1.5}],
    })
    assert r["status"] == "success"
    assert "Path clear" not in r["instruction"]


def test_trailer_swing_stays_monotonically_positive_at_high_speed():
    slow_swing = physics_engine.calculate_trailer_swing(5.0, 10.0, 8.0, True)
    fast_swing = physics_engine.calculate_trailer_swing(35.0, 10.0, 8.0, True)
    assert slow_swing > 0.0
    assert fast_swing >= slow_swing


def test_all_twelve_modes_and_submillisecond_latency():
    cases = [
        {"type": "trailer_swing", "velocity": 10.0, "turn_radius": 8.0},
        {"type": "slipperiness", "optical_reflection": 0.9},
        {"type": "hidden_threats", "objects": [{"label": "ball", "velocity": 3.0, "x": 1.0, "y": 2.0}]},
        {"type": "safest_grid", "crowd_density_grid": [[0.9, 0.2], [0.1, 0.8]]},
        {"type": "bounce_trajectory", "mass": 0.5, "velocity": [1.0, 0.0, 2.0], "height": 1.0, "restitution": 0.6},
        {"type": "erratism_score", "target_type": "autorickshaw"},
        {"type": "gap_exploitation", "gap_width": 1.4, "two_wheeler_width": 0.7},
        {"type": "limb_extension", "center_mass": [1.0, 1.0, 1.0], "limb_vector": [0.5, 0.0, 0.2]},
        {"type": "bbox_flexibility", "bbox": [10, 20, 30, 40], "is_flexible": True},
        {"type": "linear_trajectory", "origin": [0.0, 0.0, 5.0], "velocity": [0.0, 0.0, -2.0], "time_sec": 1.0},
        {"type": "crowd_nav", "pedestrians": [{"x": 0.2, "y": 1.8}]},
        {"mass": 1500.0, "velocity": 12.0, "distance": 6.0},
    ]
    for p in cases:
        res = physics_engine.dispatch(p)
        assert res["status"] == "success"
        json.dumps(res, allow_nan=False)

    # Benchmark 500 mixed dispatches to verify < 0.2 ms average
    t0 = time.perf_counter()
    for _ in range(500):
        physics_engine.dispatch(cases[-1])
        physics_engine.dispatch(cases[-2])
    elapsed_ms = (time.perf_counter() - t0) * 1000.0 / 1000.0
    assert elapsed_ms < 0.2, f"Expected <0.2ms per physics call, measured {elapsed_ms:.3f}ms"
