"""Generate shared C++ and Python safety contracts from vision_contract.json.

Run directly:
    python packages/contracts/generate_contracts.py
Check without writing (CI / test guard):
    python packages/contracts/generate_contracts.py --check
"""

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
CONTRACT_PATH = os.path.join(HERE, "vision_contract.json")
CPP_HEADER_PATH = os.path.join(REPO, "native", "vision_core", "SafetyConstants.h")
PY_MODULE_PATH = os.path.join(REPO, "services", "orchestrator", "safety_contract.py")


def _load_contract() -> dict:
    with open(CONTRACT_PATH, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _render_cpp_header(contract: dict) -> str:
    c = contract["constants"]
    t = contract["threat_thresholds"]
    coco = contract["coco_classes"]
    priors = contract["priors"]

    alias_rows = []
    token_rows = []
    for p in priors:
        h = float(p["height_m"])
        m = float(p["mass_kg"])
        hk = "true" if p["height_known"] else "false"
        for a in p["aliases"]:
            alias_rows.append(f'        {{ "{a}", {{ {h:.2f}f, {m:.1f}f, {hk} }} }}')
        for tok in p["tokens"]:
            token_rows.append(f'        {{ "{tok}", {{ {h:.2f}f, {m:.1f}f, {hk} }} }}')

    coco_rows = []
    for i in range(0, len(coco), 6):
        chunk = ", ".join(f'"{name}"' for name in coco[i : i + 6])
        coco_rows.append(f"        {chunk}")

    return f"""// GENERATED FILE — DO NOT EDIT DIRECTLY.
// Source: packages/contracts/vision_contract.json
// Regenerate via: python packages/contracts/generate_contracts.py

#pragma once

namespace Safety {{
    // Camera Geometry & Calibration Defaults
    constexpr float DEFAULT_FOCAL_LENGTH_PX = {float(c["DEFAULT_FOCAL_LENGTH_PX"]):.1f}f;
    constexpr float DEFAULT_FRAME_WIDTH = {float(c["DEFAULT_FRAME_WIDTH"]):.1f}f;
    constexpr float DEFAULT_FRAME_HEIGHT = {float(c["DEFAULT_FRAME_HEIGHT"]):.1f}f;
    constexpr int   MODEL_INPUT_SIZE = {int(c["MODEL_INPUT_SIZE"])};

    // Motion & Feature Extraction Thresholds
    constexpr double MOG2_THRESHOLD = {float(c["MOG2_THRESHOLD"]):.1f};
    constexpr double HOG_SVM_THRESHOLD = {float(c["HOG_SVM_THRESHOLD"]):.2f};
    constexpr float  YOLO_CONFIDENCE_THRESHOLD = {float(c["YOLO_CONFIDENCE_THRESHOLD"]):.2f}f;
    constexpr float  YOLO_NMS_IOU_THRESHOLD = {float(c["YOLO_NMS_IOU_THRESHOLD"]):.2f}f;
    constexpr int    FULL_FRAME_SAFETY_SCAN_INTERVAL_FRAMES = {int(c["FULL_FRAME_SAFETY_SCAN_INTERVAL_FRAMES"])};

    // Tracker Association & Lifecycle
    constexpr int   MAX_MISSED_FRAMES = {int(c["MAX_MISSED_FRAMES"])};
    constexpr float IOU_THRESHOLD = {float(c["IOU_THRESHOLD"]):.2f}f;
    constexpr int   MIN_HITS_TO_CONFIRM = {int(c["MIN_HITS_TO_CONFIRM"])};

    // Kinematics & Safety Thresholds
    constexpr float DEFAULT_UNKNOWN_HEIGHT_M = {float(contract["default_unknown_height_m"]):.2f}f;
    constexpr float CRITICAL_TTC_S = {float(t["critical_ttc_s"]):.2f}f;
    constexpr float CRITICAL_LATERAL_M = {float(t["critical_lateral_m"]):.2f}f;
    constexpr float HIGH_TTC_S = {float(t["high_ttc_s"]):.2f}f;
    constexpr float HIGH_LATERAL_M = {float(t["high_lateral_m"]):.2f}f;
    constexpr float MEDIUM_DEPTH_M = {float(t["medium_depth_m"]):.2f}f;
    constexpr float MEDIUM_LATERAL_M = {float(t["medium_lateral_m"]):.2f}f;

    // Velocity Sanity Bounds (max physical speed allowed for tracked obstacle)
    constexpr float MAX_SPEED_CAP_MPS = {float(c["MAX_SPEED_CAP_MPS"]):.1f}f;

    // Acoustic Speed of Sound Constant
    constexpr float SPEED_OF_SOUND_MPS = {float(c["SPEED_OF_SOUND_MPS"]):.1f}f;

    struct PhysicalPrior {{
        float heightMeters;
        float massKg;
        bool heightKnown;
    }};

    struct PriorEntry {{
        const char* key;
        PhysicalPrior prior;
    }};

    static constexpr const char* const COCO_CLASS_NAMES[] = {{
{("," + chr(10)).join(coco_rows)}
    }};
    static constexpr int COCO_CLASS_COUNT = (int)(sizeof(COCO_CLASS_NAMES) / sizeof(COCO_CLASS_NAMES[0]));

    static constexpr PriorEntry EXACT_PRIORS[] = {{
{("," + chr(10)).join(alias_rows)}
    }};
    static constexpr int EXACT_PRIOR_COUNT = (int)(sizeof(EXACT_PRIORS) / sizeof(EXACT_PRIORS[0]));

    static constexpr PriorEntry TOKEN_PRIORS[] = {{
{("," + chr(10)).join(token_rows)}
    }};
    static constexpr int TOKEN_PRIOR_COUNT = (int)(sizeof(TOKEN_PRIORS) / sizeof(TOKEN_PRIORS[0]));
}}
"""


def _render_python_contract(contract: dict) -> str:
    c = contract["constants"]
    t = contract["threat_thresholds"]
    coco = contract["coco_classes"]
    priors = contract["priors"]

    exact_map = {}
    token_map = {}
    for p in priors:
        entry = (float(p["height_m"]), float(p["mass_kg"]), bool(p["height_known"]))
        for a in p["aliases"]:
            exact_map[a.lower()] = entry
        for tok in p["tokens"]:
            token_map[tok.lower()] = entry

    lines = [
        '"""GENERATED FILE — DO NOT EDIT DIRECTLY.',
        "",
        "Source: packages/contracts/vision_contract.json",
        "Regenerate via: python packages/contracts/generate_contracts.py",
        '"""',
        "",
        "import re",
        "",
        f"CONTRACT_VERSION = {contract['version']!r}",
        f"DEFAULT_FOCAL_LENGTH_PX = {float(c['DEFAULT_FOCAL_LENGTH_PX'])!r}",
        f"DEFAULT_FRAME_WIDTH = {float(c['DEFAULT_FRAME_WIDTH'])!r}",
        f"DEFAULT_FRAME_HEIGHT = {float(c['DEFAULT_FRAME_HEIGHT'])!r}",
        f"MOG2_THRESHOLD = {float(c['MOG2_THRESHOLD'])!r}",
        f"HOG_SVM_THRESHOLD = {float(c['HOG_SVM_THRESHOLD'])!r}",
        f"YOLO_CONFIDENCE_THRESHOLD = {float(c['YOLO_CONFIDENCE_THRESHOLD'])!r}",
        f"YOLO_NMS_IOU_THRESHOLD = {float(c['YOLO_NMS_IOU_THRESHOLD'])!r}",
        f"FULL_FRAME_SAFETY_SCAN_INTERVAL_FRAMES = {int(c['FULL_FRAME_SAFETY_SCAN_INTERVAL_FRAMES'])!r}",
        f"MODEL_INPUT_SIZE = {int(c['MODEL_INPUT_SIZE'])!r}",
        f"MAX_MISSED_FRAMES = {int(c['MAX_MISSED_FRAMES'])!r}",
        f"TRACK_IOU_THRESHOLD = {float(c['IOU_THRESHOLD'])!r}",
        f"MIN_HITS_TO_CONFIRM = {int(c['MIN_HITS_TO_CONFIRM'])!r}",
        f"MAX_SPEED_CAP_MPS = {float(c['MAX_SPEED_CAP_MPS'])!r}",
        f"SPEED_OF_SOUND_MPS = {float(c['SPEED_OF_SOUND_MPS'])!r}",
        "",
        f"DEFAULT_UNKNOWN_HEIGHT_M = {float(contract['default_unknown_height_m'])!r}",
        f"CRITICAL_TTC_S = {float(t['critical_ttc_s'])!r}",
        f"CRITICAL_LATERAL_M = {float(t['critical_lateral_m'])!r}",
        f"HIGH_TTC_S = {float(t['high_ttc_s'])!r}",
        f"HIGH_LATERAL_M = {float(t['high_lateral_m'])!r}",
        f"MEDIUM_DEPTH_M = {float(t['medium_depth_m'])!r}",
        f"MEDIUM_LATERAL_M = {float(t['medium_lateral_m'])!r}",
        "",
        f"COCO_CLASSES = {coco!r}",
        "COCO_CLASS_SET = frozenset(COCO_CLASSES)",
        "",
        f"EXACT_PRIORS = {exact_map!r}",
        f"TOKEN_PRIORS = {token_map!r}",
        "",
        f"REQUIRED_DETECTION_FIELDS = {tuple(contract['detection_schema']['required_fields'])!r}",
        "",
        "_TOKEN_SPLIT_RE = re.compile(r\"[^a-z0-9-]+\")",
        "",
        "",
        "def lookup_physical_prior(label: str) -> tuple[float, float, bool]:",
        '    """Return (height_m, mass_kg, height_known) matching the C++ LUT.',
        "",
        "    1. Exact match on alias table (so 'bicycle', 'car', 'person', 'motorbike',",
        "       'overhang hazard (head-level)' resolve identically in C++ and Python).",
        "    2. Known COCO class not in the prior table (e.g. 'carrot', 'hot dog',",
        "       'toothbrush') immediately returns untrusted default height without",
        "       substring contamination ('carrot' != 'car', 'hot dog' != 'dog').",
        "    3. Free-form descriptive labels (e.g. 'parked car', 'delivery truck')",
        "       match whole words against TOKEN_PRIORS.",
        '    """',
        '    norm = (label or "").strip().lower()',
        "    if norm in EXACT_PRIORS:",
        "        return EXACT_PRIORS[norm]",
        "    if norm in COCO_CLASS_SET:",
        "        return (DEFAULT_UNKNOWN_HEIGHT_M, 0.0, False)",
        '    for tok in _TOKEN_SPLIT_RE.split(norm):',
        "        if tok in TOKEN_PRIORS:",
        "            return TOKEN_PRIORS[tok]",
        "    return (DEFAULT_UNKNOWN_HEIGHT_M, 0.0, False)",
        "",
        "",
        "def known_physical_height_m(label: str) -> float:",
        "    return lookup_physical_prior(label)[0]",
        "",
        "",
        "def height_is_known(label: str) -> bool:",
        "    return lookup_physical_prior(label)[2]",
        "",
        "",
        "def estimate_dynamic_mass(label: str) -> float:",
        "    return lookup_physical_prior(label)[1]",
        "",
        "",
        "def evaluate_threat(",
        "    ttc: float,",
        "    depth_z: float,",
        "    lateral_x: float,",
        "    depth_is_trustworthy: bool = True,",
        ") -> int:",
        '    """Evaluate LOW=0, MEDIUM=1, HIGH=2, CRITICAL=3 per vision_contract.json."""',
        "    if not depth_is_trustworthy:",
        "        return 1 if abs(lateral_x) <= MEDIUM_LATERAL_M else 0",
        "    if ttc <= CRITICAL_TTC_S and abs(lateral_x) <= CRITICAL_LATERAL_M:",
        "        return 3",
        "    if ttc <= HIGH_TTC_S and abs(lateral_x) <= HIGH_LATERAL_M:",
        "        return 2",
        "    if depth_z <= MEDIUM_DEPTH_M and abs(lateral_x) <= MEDIUM_LATERAL_M:",
        "        return 1",
        "    return 0",
        "",
    ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate or verify shared C++/Python vision contracts.")
    parser.add_argument("--check", action="store_true", help="Verify generated files match contract without editing.")
    args = parser.parse_args()

    contract = _load_contract()
    cpp_content = _render_cpp_header(contract)
    py_content = _render_python_contract(contract)

    targets = [
        (CPP_HEADER_PATH, cpp_content),
        (PY_MODULE_PATH, py_content),
    ]

    if args.check:
        mismatches = []
        for path, expected in targets:
            if not os.path.exists(path):
                mismatches.append(f"{path} (missing)")
                continue
            with open(path, "r", encoding="utf-8") as fh:
                actual = fh.read()
            if actual != expected:
                mismatches.append(path)
        if mismatches:
            print(f"[CONTRACT CHECK FAILED] Out of sync: {', '.join(mismatches)}", file=sys.stderr)
            return 1
        print("[CONTRACT CHECK OK] C++ and Python safety contracts match vision_contract.json.")
        return 0

    for path, content in targets:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        print(f"[CONTRACT GENERATED] {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
