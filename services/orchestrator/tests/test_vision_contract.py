"""Regression tests for the unified C++/Python vision contract and Step 3 perception fixes."""

import os
import subprocess
import sys

import numpy as np
import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE = os.path.dirname(HERE)
REPO = os.path.dirname(os.path.dirname(ENGINE))

sys.path.insert(0, ENGINE)


def test_generated_contracts_match_vision_contract_json():
    """SafetyConstants.h and safety_contract.py must stay 100% synced with vision_contract.json."""
    script = os.path.join(REPO, "packages", "contracts", "generate_contracts.py")
    proc = subprocess.run([sys.executable, script, "--check"], capture_output=True, text=True)
    assert proc.returncode == 0, f"Contract check failed:\n{proc.stdout}\n{proc.stderr}"


def test_coco_substring_false_matches_are_eliminated():
    """'carrot' must never match 'car' and 'hot dog' must never match 'dog'; bicycle is known."""
    from gpu_detector import estimate_dynamic_mass, height_is_known, known_physical_height_m

    assert estimate_dynamic_mass("carrot") == 0.0
    assert height_is_known("carrot") is False
    assert estimate_dynamic_mass("hot dog") == 0.0
    assert height_is_known("hot dog") is False

    assert estimate_dynamic_mass("bicycle") == 100.0
    assert known_physical_height_m("bicycle") == 1.1
    assert height_is_known("bicycle") is True

    # Descriptive compound labels and aliases continue working uniformly
    assert estimate_dynamic_mass("motorbike") == 200.0
    assert known_physical_height_m("parked car") == 1.4
    assert height_is_known("parked car") is True


def test_gpu_detector_box_clamping_preserves_right_and_bottom_edges():
    """Clamping left < 0 or top < 0 must shrink width/height instead of shifting far edges."""
    import gpu_detector
    from model_paths import YOLO_ONNX

    if not os.path.exists(YOLO_ONNX):
        pytest.skip("yolo11s.onnx not downloaded")

    eng = gpu_detector.GpuVisionEngine(YOLO_ONNX, providers=["CPUExecutionProvider"])
    # Craft raw YOLO anchor output with center slightly left/above origin so x < 0, width covers 0..80
    # Wait: test via _associate + _infer mock session returning one off-left box:
    # box center cx=30, bw=100 at scale=1, dx=0, dy=0 -> x1=-20, x2=80 -> clamped x=0, w=80!
    fake_pred = np.zeros((1, 84, 1), dtype=np.float32)
    fake_pred[0, 0, 0] = 30.0
    fake_pred[0, 1, 0] = 20.0
    fake_pred[0, 2, 0] = 100.0
    fake_pred[0, 3, 0] = 100.0
    fake_pred[0, 4, 0] = 0.95  # COCO class 0 ("person")

    class _FakeSess:
        def run(self, *_args, **_kwargs):
            return [fake_pred]

    eng.session = _FakeSess()
    frame = np.zeros((416, 416, 3), dtype=np.uint8)
    dets = eng._infer(frame)
    assert len(dets) == 1
    x, y, w, h = dets[0]["bbox"]
    assert x == 0 and y == 0
    assert w == 80 and h == 70


def test_required_detection_schema_on_gpu_or_coreml_engine():
    from gpu_detector import GpuVisionEngine
    from model_paths import YOLO_ONNX
    from safety_contract import REQUIRED_DETECTION_FIELDS
    import cv2

    if not os.path.exists(YOLO_ONNX):
        pytest.skip("yolo11s.onnx not downloaded")

    eng = GpuVisionEngine(YOLO_ONNX)
    assert eng.providers, "ONNX Runtime reported no active execution providers"
    img = np.zeros((480, 640, 3), dtype=np.uint8)
    jpeg = cv2.imencode(".jpg", img)[1].tobytes()
    dets, _ = eng.process_frame(jpeg, 0.033)
    for det in dets:
        assert set(REQUIRED_DETECTION_FIELDS) <= set(det)


def test_gpu_detector_association_is_strictly_one_to_one():
    """Two detections in one frame must not update the same track twice."""
    from gpu_detector import GpuVisionEngine
    from model_paths import YOLO_ONNX

    if not os.path.exists(YOLO_ONNX):
        pytest.skip("yolo11s.onnx not downloaded")

    eng = GpuVisionEngine(YOLO_ONNX, providers=["CPUExecutionProvider"])
    eng._associate([{"bbox": (100, 100, 80, 160), "label": "person", "confidence": 0.9}], t=1.0)
    assert len(eng._tracks) == 1

    # Two overlapping detections both overlapping track #1
    dets = [
        {"bbox": (102, 100, 80, 160), "label": "person", "confidence": 0.95},
        {"bbox": (110, 100, 80, 160), "label": "person", "confidence": 0.90},
    ]
    eng._associate(dets, t=1.1)
    assert len(eng._tracks) == 2
    assert eng._tracks[0].hits == 2
    assert eng._tracks[1].hits == 1


def test_set_intrinsics_invalidates_depth_scale_k_and_checks_fx_cx():
    from gpu_detector import GpuVisionEngine
    from model_paths import YOLO_ONNX

    if not os.path.exists(YOLO_ONNX):
        pytest.skip("yolo11s.onnx not downloaded")

    eng = GpuVisionEngine(YOLO_ONNX, providers=["CPUExecutionProvider"])
    eng.set_intrinsics(450.0, 450.0, 320.0, 640)
    if eng.depth is not None:
        eng.depth.scale_k = 12.3
    # Same fy, changed fx and cx -> must adopt new fx/cx and clear stale scale_k
    eng.set_intrinsics(480.0, 450.0, 310.0, 640)
    assert eng.focal_x == 480.0
    assert eng.principal_x == 310.0
    if eng.depth is not None:
        assert eng.depth.scale_k is None


def test_depth_calibration_rejects_assumed_height_and_computes_lateral_m():
    from depth_estimator import DepthEstimator
    from model_paths import DEPTH_MODEL

    if not os.path.exists(DEPTH_MODEL):
        pytest.skip("depth model not downloaded")

    est = DepthEstimator(DEPTH_MODEL, providers=["CPUExecutionProvider"])
    disp = np.full((64, 64), 2.0, dtype=np.float32)

    # Real intrinsics BUT guessed height (e.g. toothbrush) must NOT calibrate scale_k
    untrusted = [{
        "x": 100, "y": 100, "width": 180, "height": 180,
        "depth_m": 11.2,
        "depth_from_real_intrinsics": True,
        "depth_from_assumed_height": True,
    }]
    assert est.calibrate(disp, untrusted, 640, 480) is False
    assert est.scale_k is None

    # Blob shifted toward right side of corridor (x in cols 34..46 of 64) -> positive lateral_m
    disp = np.full((64, 64), 1.0, dtype=np.float32)
    disp[30:45, 34:46] = 6.0
    found = est.find_obstacles(disp, 640, 480, focal_x=520.0, principal_x=320.0)
    assert found
    assert found[0]["lateral_m"] > 0.0
    assert found[0]["track_id"] == -1
    assert found[0]["ttc_s"] == 99.9
    assert found[0]["depth_from_assumed_height"] is False
    assert found[0]["depth_is_trustworthy"] is False
