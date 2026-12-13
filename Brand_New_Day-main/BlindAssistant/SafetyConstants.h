#pragma once

namespace Safety {
    // Vision & Camera Defaults
    constexpr float DEFAULT_FOCAL_LENGTH_PX = 520.0f;
    constexpr float DEFAULT_FRAME_WIDTH = 640.0f;

    // Detection Thresholds
    constexpr double MOG2_THRESHOLD = 128.0;
    constexpr double HOG_SVM_THRESHOLD = 1.35;

    // YOLO decode thresholds (previously hardcoded inline in HybridVisionEngine.cpp,
    // contrary to this header's stated role as the single home for tunable constants).
    constexpr float YOLO_CONFIDENCE_THRESHOLD = 0.50f;
    constexpr float YOLO_NMS_IOU_THRESHOLD = 0.45f;

    // Deep-scan fix: MOG2 background subtraction (history=500 frames, ~16s at 30fps) only ever
    // flags *moving* foreground — a stationary hazard present since before the background model
    // converged (a pole, a parked car, a closed door) never registers as motion again, and the
    // production call sites (BlindAssistant_Headless.cpp, BlindAssistant_VC.cpp) always pass
    // enableMOG2Motion=true, so the HOG/Haar full-frame fallback in HybridVisionEngine::DetectFrame
    // is never reached either. This is the interval, in frames, at which a full-frame (not
    // motion-cropped) YOLO pass runs as a bounded-cost safety net so a stationary obstacle gets
    // re-detected periodically rather than becoming permanently invisible once it stops moving.
    // 45 frames is ~1.5s at 30fps / ~0.75s at 60fps — frequent enough to matter for someone
    // walking at a normal pace, infrequent enough to not double the steady-state YOLO cost.
    constexpr int FULL_FRAME_SAFETY_SCAN_INTERVAL_FRAMES = 45;

    // Tracker Thresholds
    constexpr int MAX_MISSED_FRAMES = 5;
    constexpr float IOU_THRESHOLD = 0.25f;

    // Deep-scan fix (informed by an empirical VerifyPipeline run, not just reading the code):
    // `BlindAssistant.exe --verify` measured 50% tracking precision. Root cause traced by hand: a
    // track needs only ONE matching detection to be spawned and reported, and once spawned it
    // survives up to MAX_MISSED_FRAMES frames of Kalman-predicted coasting even with no further
    // matches — so a single spurious blob (a flicker, a leaf, one bad frame) that happens to get
    // re-matched occasionally is indistinguishable from a real object and gets reported as
    // confirmed on every frame it coasts through, not just the frame it first appeared. This was
    // an explicitly open, deliberately-not-silently-fixed question (docs/progress.md: "a team
    // decision, not a bug" — the tradeoff being confirmation delay vs. false-positive rate).
    // MIN_HITS_TO_CONFIRM=2 is the smallest value that changes anything: a track must be matched
    // on a second frame (not just spawned) before KalmanTracker::UpdateTracks reports it to
    // OccupancyGrid / the pybind output / UDP telemetry. Internally every track — confirmed or
    // not — keeps getting predicted and updated every frame regardless, so a real object is not
    // "lost" while waiting to confirm; it just is not yet trusted for STOP_IMMEDIATE / alerts.
    // Cost: one extra frame of latency before a brand-new object can trigger an alert — at 30fps,
    // ~33ms, well under human reaction time and far less than the multi-frame confirmation
    // schemes production trackers (SORT/DeepSORT/ByteTrack) commonly use. If a future team
    // decision wants zero confirmation delay (report on first sight, accept more false alarms)
    // or a stricter multi-frame gate (more delay, cleaner signal), this is the one constant to
    // change — VerifyPipeline::RunComprehensiveQA measures the resulting precision/recall/F1
    // directly, so the tradeoff is visible, not guessed at.
    constexpr int MIN_HITS_TO_CONFIRM = 2;
    
    // Kinematics & Physics
    constexpr float MAX_SPEED_CAP_MPS = 25.0f;
    constexpr float SPEED_OF_SOUND_MPS = 343.0f;
}
