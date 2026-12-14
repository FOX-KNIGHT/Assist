// GENERATED FILE — DO NOT EDIT DIRECTLY.
// Source: packages/contracts/vision_contract.json
// Regenerate via: python packages/contracts/generate_contracts.py

#pragma once

namespace Safety {
    // Camera Geometry & Calibration Defaults
    constexpr float DEFAULT_FOCAL_LENGTH_PX = 520.0f;
    constexpr float DEFAULT_FRAME_WIDTH = 640.0f;
    constexpr float DEFAULT_FRAME_HEIGHT = 480.0f;
    constexpr int   MODEL_INPUT_SIZE = 416;

    // Motion & Feature Extraction Thresholds
    constexpr double MOG2_THRESHOLD = 128.0;
    constexpr double HOG_SVM_THRESHOLD = 1.35;
    constexpr float  YOLO_CONFIDENCE_THRESHOLD = 0.50f;
    constexpr float  YOLO_NMS_IOU_THRESHOLD = 0.45f;
    constexpr int    FULL_FRAME_SAFETY_SCAN_INTERVAL_FRAMES = 15;

    // Tracker Association & Lifecycle
    constexpr int   MAX_MISSED_FRAMES = 5;
    constexpr float IOU_THRESHOLD = 0.25f;
    constexpr int   MIN_HITS_TO_CONFIRM = 2;

    // Kinematics & Safety Thresholds
    constexpr float DEFAULT_UNKNOWN_HEIGHT_M = 1.50f;
    constexpr float CRITICAL_TTC_S = 1.50f;
    constexpr float CRITICAL_LATERAL_M = 0.60f;
    constexpr float HIGH_TTC_S = 3.00f;
    constexpr float HIGH_LATERAL_M = 0.85f;
    constexpr float MEDIUM_DEPTH_M = 2.20f;
    constexpr float MEDIUM_LATERAL_M = 0.75f;

    // Velocity Sanity Bounds (max physical speed allowed for tracked obstacle)
    constexpr float MAX_SPEED_CAP_MPS = 25.0f;

    // Acoustic Speed of Sound Constant
    constexpr float SPEED_OF_SOUND_MPS = 343.0f;

    struct PhysicalPrior {
        float heightMeters;
        float massKg;
        bool heightKnown;
    };

    struct PriorEntry {
        const char* key;
        PhysicalPrior prior;
    };

    static constexpr const char* const COCO_CLASS_NAMES[] = {
        "person", "bicycle", "car", "motorcycle", "airplane", "bus",
        "train", "truck", "boat", "traffic light", "fire hydrant", "stop sign",
        "parking meter", "bench", "bird", "cat", "dog", "horse",
        "sheep", "cow", "elephant", "bear", "zebra", "giraffe",
        "backpack", "umbrella", "handbag", "tie", "suitcase", "frisbee",
        "skis", "snowboard", "sports ball", "kite", "baseball bat", "baseball glove",
        "skateboard", "surfboard", "tennis racket", "bottle", "wine glass", "cup",
        "fork", "knife", "spoon", "bowl", "banana", "apple",
        "sandwich", "orange", "broccoli", "carrot", "hot dog", "pizza",
        "donut", "cake", "chair", "couch", "potted plant", "bed",
        "dining table", "toilet", "tv", "laptop", "mouse", "remote",
        "keyboard", "cell phone", "microwave", "oven", "toaster", "sink",
        "refrigerator", "book", "clock", "vase", "scissors", "teddy bear",
        "hair drier", "toothbrush"
    };
    static constexpr int COCO_CLASS_COUNT = (int)(sizeof(COCO_CLASS_NAMES) / sizeof(COCO_CLASS_NAMES[0]));

    static constexpr PriorEntry EXACT_PRIORS[] = {
        { "person", { 1.50f, 75.0f, true } },
        { "person ahead", { 1.50f, 75.0f, true } },
        { "approaching pedestrian", { 1.50f, 75.0f, true } },
        { "pedestrian", { 1.50f, 75.0f, true } },
        { "child", { 1.50f, 75.0f, true } },
        { "bicycle", { 1.10f, 100.0f, true } },
        { "cycle", { 1.10f, 100.0f, true } },
        { "two-wheeler", { 1.10f, 100.0f, true } },
        { "car", { 1.40f, 1500.0f, true } },
        { "parked car", { 1.40f, 1500.0f, true } },
        { "motorcycle", { 1.10f, 200.0f, true } },
        { "motorbike", { 1.10f, 200.0f, true } },
        { "bike", { 1.10f, 200.0f, true } },
        { "bus", { 3.20f, 5000.0f, true } },
        { "truck", { 2.80f, 3000.0f, true } },
        { "train", { 3.80f, 40000.0f, true } },
        { "autorickshaw", { 1.70f, 600.0f, true } },
        { "dog", { 0.60f, 20.0f, true } },
        { "stray dog", { 0.60f, 20.0f, true } },
        { "animal", { 0.60f, 20.0f, true } },
        { "cow", { 1.40f, 400.0f, true } },
        { "cattle", { 1.40f, 400.0f, true } },
        { "horse", { 1.60f, 450.0f, true } },
        { "overhang", { 0.30f, 0.0f, true } },
        { "overhang hazard (head-level)", { 0.30f, 0.0f, true } },
        { "branch", { 0.30f, 0.0f, true } },
        { "drop-off", { 0.10f, 0.0f, true } },
        { "negative obstacle (drop-off)", { 0.10f, 0.0f, true } },
        { "pothole", { 0.10f, 0.0f, true } },
        { "door", { 2.10f, 0.0f, true } },
        { "doorway", { 2.10f, 0.0f, true } }
    };
    static constexpr int EXACT_PRIOR_COUNT = (int)(sizeof(EXACT_PRIORS) / sizeof(EXACT_PRIORS[0]));

    static constexpr PriorEntry TOKEN_PRIORS[] = {
        { "person", { 1.50f, 75.0f, true } },
        { "pedestrian", { 1.50f, 75.0f, true } },
        { "bicycle", { 1.10f, 100.0f, true } },
        { "cycle", { 1.10f, 100.0f, true } },
        { "car", { 1.40f, 1500.0f, true } },
        { "motorcycle", { 1.10f, 200.0f, true } },
        { "motorbike", { 1.10f, 200.0f, true } },
        { "bike", { 1.10f, 200.0f, true } },
        { "bus", { 3.20f, 5000.0f, true } },
        { "truck", { 2.80f, 3000.0f, true } },
        { "train", { 3.80f, 40000.0f, true } },
        { "autorickshaw", { 1.70f, 600.0f, true } },
        { "dog", { 0.60f, 20.0f, true } },
        { "animal", { 0.60f, 20.0f, true } },
        { "cow", { 1.40f, 400.0f, true } },
        { "cattle", { 1.40f, 400.0f, true } },
        { "horse", { 1.60f, 450.0f, true } },
        { "overhang", { 0.30f, 0.0f, true } },
        { "branch", { 0.30f, 0.0f, true } },
        { "drop-off", { 0.10f, 0.0f, true } },
        { "pothole", { 0.10f, 0.0f, true } },
        { "door", { 2.10f, 0.0f, true } },
        { "doorway", { 2.10f, 0.0f, true } }
    };
    static constexpr int TOKEN_PRIOR_COUNT = (int)(sizeof(TOKEN_PRIORS) / sizeof(TOKEN_PRIORS[0]));
}
