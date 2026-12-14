"""GENERATED FILE — DO NOT EDIT DIRECTLY.

Source: packages/contracts/vision_contract.json
Regenerate via: python packages/contracts/generate_contracts.py
"""

import re

CONTRACT_VERSION = '1.0.0'
DEFAULT_FOCAL_LENGTH_PX = 520.0
DEFAULT_FRAME_WIDTH = 640.0
DEFAULT_FRAME_HEIGHT = 480.0
MOG2_THRESHOLD = 128.0
HOG_SVM_THRESHOLD = 1.35
YOLO_CONFIDENCE_THRESHOLD = 0.5
YOLO_NMS_IOU_THRESHOLD = 0.45
FULL_FRAME_SAFETY_SCAN_INTERVAL_FRAMES = 15
MODEL_INPUT_SIZE = 416
MAX_MISSED_FRAMES = 5
TRACK_IOU_THRESHOLD = 0.25
MIN_HITS_TO_CONFIRM = 2
MAX_SPEED_CAP_MPS = 25.0
SPEED_OF_SOUND_MPS = 343.0

DEFAULT_UNKNOWN_HEIGHT_M = 1.5
CRITICAL_TTC_S = 1.5
CRITICAL_LATERAL_M = 0.6
HIGH_TTC_S = 3.0
HIGH_LATERAL_M = 0.85
MEDIUM_DEPTH_M = 2.2
MEDIUM_LATERAL_M = 0.75

COCO_CLASSES = ['person', 'bicycle', 'car', 'motorcycle', 'airplane', 'bus', 'train', 'truck', 'boat', 'traffic light', 'fire hydrant', 'stop sign', 'parking meter', 'bench', 'bird', 'cat', 'dog', 'horse', 'sheep', 'cow', 'elephant', 'bear', 'zebra', 'giraffe', 'backpack', 'umbrella', 'handbag', 'tie', 'suitcase', 'frisbee', 'skis', 'snowboard', 'sports ball', 'kite', 'baseball bat', 'baseball glove', 'skateboard', 'surfboard', 'tennis racket', 'bottle', 'wine glass', 'cup', 'fork', 'knife', 'spoon', 'bowl', 'banana', 'apple', 'sandwich', 'orange', 'broccoli', 'carrot', 'hot dog', 'pizza', 'donut', 'cake', 'chair', 'couch', 'potted plant', 'bed', 'dining table', 'toilet', 'tv', 'laptop', 'mouse', 'remote', 'keyboard', 'cell phone', 'microwave', 'oven', 'toaster', 'sink', 'refrigerator', 'book', 'clock', 'vase', 'scissors', 'teddy bear', 'hair drier', 'toothbrush']
COCO_CLASS_SET = frozenset(COCO_CLASSES)

EXACT_PRIORS = {'person': (1.5, 75.0, True), 'person ahead': (1.5, 75.0, True), 'approaching pedestrian': (1.5, 75.0, True), 'pedestrian': (1.5, 75.0, True), 'child': (1.5, 75.0, True), 'bicycle': (1.1, 100.0, True), 'cycle': (1.1, 100.0, True), 'two-wheeler': (1.1, 100.0, True), 'car': (1.4, 1500.0, True), 'parked car': (1.4, 1500.0, True), 'motorcycle': (1.1, 200.0, True), 'motorbike': (1.1, 200.0, True), 'bike': (1.1, 200.0, True), 'bus': (3.2, 5000.0, True), 'truck': (2.8, 3000.0, True), 'train': (3.8, 40000.0, True), 'autorickshaw': (1.7, 600.0, True), 'dog': (0.6, 20.0, True), 'stray dog': (0.6, 20.0, True), 'animal': (0.6, 20.0, True), 'cow': (1.4, 400.0, True), 'cattle': (1.4, 400.0, True), 'horse': (1.6, 450.0, True), 'overhang': (0.3, 0.0, True), 'overhang hazard (head-level)': (0.3, 0.0, True), 'branch': (0.3, 0.0, True), 'drop-off': (0.1, 0.0, True), 'negative obstacle (drop-off)': (0.1, 0.0, True), 'pothole': (0.1, 0.0, True), 'door': (2.1, 0.0, True), 'doorway': (2.1, 0.0, True)}
TOKEN_PRIORS = {'person': (1.5, 75.0, True), 'pedestrian': (1.5, 75.0, True), 'bicycle': (1.1, 100.0, True), 'cycle': (1.1, 100.0, True), 'car': (1.4, 1500.0, True), 'motorcycle': (1.1, 200.0, True), 'motorbike': (1.1, 200.0, True), 'bike': (1.1, 200.0, True), 'bus': (3.2, 5000.0, True), 'truck': (2.8, 3000.0, True), 'train': (3.8, 40000.0, True), 'autorickshaw': (1.7, 600.0, True), 'dog': (0.6, 20.0, True), 'animal': (0.6, 20.0, True), 'cow': (1.4, 400.0, True), 'cattle': (1.4, 400.0, True), 'horse': (1.6, 450.0, True), 'overhang': (0.3, 0.0, True), 'branch': (0.3, 0.0, True), 'drop-off': (0.1, 0.0, True), 'pothole': (0.1, 0.0, True), 'door': (2.1, 0.0, True), 'doorway': (2.1, 0.0, True)}

REQUIRED_DETECTION_FIELDS = ('id', 'track_id', 'label', 'x', 'y', 'width', 'height', 'confidence', 'velocity', 'lateral_velocity', 'speed', 'hazard_level', 'time_to_collision', 'ttc_s', 'mass', 'depth_m', 'lateral_m', 'depth_from_real_intrinsics', 'depth_from_assumed_height', 'depth_is_trustworthy', 'depth_is_relative', 'backend')

_TOKEN_SPLIT_RE = re.compile(r"[^a-z0-9-]+")


def lookup_physical_prior(label: str) -> tuple[float, float, bool]:
    """Return (height_m, mass_kg, height_known) matching the C++ LUT.

    1. Exact match on alias table (so 'bicycle', 'car', 'person', 'motorbike',
       'overhang hazard (head-level)' resolve identically in C++ and Python).
    2. Known COCO class not in the prior table (e.g. 'carrot', 'hot dog',
       'toothbrush') immediately returns untrusted default height without
       substring contamination ('carrot' != 'car', 'hot dog' != 'dog').
    3. Free-form descriptive labels (e.g. 'parked car', 'delivery truck')
       match whole words against TOKEN_PRIORS.
    """
    norm = (label or "").strip().lower()
    if norm in EXACT_PRIORS:
        return EXACT_PRIORS[norm]
    if norm in COCO_CLASS_SET:
        return (DEFAULT_UNKNOWN_HEIGHT_M, 0.0, False)
    for tok in _TOKEN_SPLIT_RE.split(norm):
        if tok in TOKEN_PRIORS:
            return TOKEN_PRIORS[tok]
    return (DEFAULT_UNKNOWN_HEIGHT_M, 0.0, False)


def known_physical_height_m(label: str) -> float:
    return lookup_physical_prior(label)[0]


def height_is_known(label: str) -> bool:
    return lookup_physical_prior(label)[2]


def estimate_dynamic_mass(label: str) -> float:
    return lookup_physical_prior(label)[1]


def evaluate_threat(
    ttc: float,
    depth_z: float,
    lateral_x: float,
    depth_is_trustworthy: bool = True,
) -> int:
    """Evaluate LOW=0, MEDIUM=1, HIGH=2, CRITICAL=3 per vision_contract.json."""
    if not depth_is_trustworthy:
        return 1 if abs(lateral_x) <= MEDIUM_LATERAL_M else 0
    if ttc <= CRITICAL_TTC_S and abs(lateral_x) <= CRITICAL_LATERAL_M:
        return 3
    if ttc <= HIGH_TTC_S and abs(lateral_x) <= HIGH_LATERAL_M:
        return 2
    if depth_z <= MEDIUM_DEPTH_M and abs(lateral_x) <= MEDIUM_LATERAL_M:
        return 1
    return 0
